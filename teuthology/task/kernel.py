"""
Kernel installation task
"""

import contextlib
import logging
import os
import re
import shlex
from io import StringIO
from collections.abc import Generator

from teuthology.util.compat import urljoin

from teuthology import misc as teuthology
from teuthology.parallel import parallel
from teuthology.config import config as teuth_config
from teuthology.orchestra import run
from teuthology.exceptions import (
    UnsupportedPackageTypeError,
    ConfigError,
    VersionNotFoundError,
)
from teuthology.packaging import (
    install_package,
    get_koji_build_info,
    get_kojiroot_base_url,
    get_koji_package_name,
    get_koji_task_rpm_info,
    get_koji_task_result,
    get_builder_project,
)
from teuthology.task.install.deb import install_dep_packages

log = logging.getLogger(__name__)

CONFIG_DEFAULT = {'branch': 'distro', 'sha1': 'distro'}
TIMEOUT_DEFAULT = 300

VERSION_KEYS = ['branch', 'tag', 'sha1', 'deb', 'rpm', 'koji', 'koji_task']


def normalize_config(ctx, config):
    """
    Returns a config whose keys are all real roles.
    Generic roles (client, mon, osd, etc.) are replaced with
    the actual roles (client.0, client.1, etc.). If the config
    specifies a different version for a specific role, this is
    unchanged.

    For example, with 4 OSDs this::

         osd:
           tag: v3.0
           kdb: true
         osd.1:
           branch: new_btrfs
           kdb: false
         osd.3:
           deb: /path/to/linux-whatever.deb

    is transformed into::

         osd.0:
           tag: v3.0
           kdb: true
         osd.1:
           branch: new_btrfs
           kdb: false
         osd.2:
           tag: v3.0
           kdb: true
         osd.3:
           deb: /path/to/linux-whatever.deb

    If config is None or just specifies a version to use,
    it is applied to all nodes.

    :param ctx: Context
    :param config: Configuration
    """
    log.info(f'normalize config orig: {config}')
    if not config or \
            len([x for x in config.keys() if x in
                VERSION_KEYS + ['kdb', 'flavor', 'hwe']]) == len(config.keys()):
        new_config = {}
        if not config:
            config = CONFIG_DEFAULT
        for role in teuthology.all_roles(ctx.cluster):
            new_config[role] = config.copy()
        return new_config

    new_config = {}
    for role, role_config in config.items():
        if role_config is None:
            role_config = CONFIG_DEFAULT
        if '.' in role:
            new_config[role] = role_config.copy()
        else:
            for id_ in teuthology.all_roles_of_type(ctx.cluster, role):
                name = '{type}.{id}'.format(type=role, id=id_)
                # specific overrides generic
                if name not in config:
                    new_config[name] = role_config.copy()
    log.info(f'normalize config final: {new_config}')
    return new_config


def normalize_and_apply_overrides(ctx, config, overrides):
    """
    kernel task config is hierarchical and needs to be transformed into
    a normal form, see normalize_config() for details.  Applying overrides is
    also more involved compared to other tasks because of the number of ways
    a version of the kernel to install can be specified.

    Returns a (normalized config, timeout) tuple.

    :param ctx: Context
    :param config: Configuration
    """
    timeout = TIMEOUT_DEFAULT
    if 'timeout' in config:
        timeout = config.pop('timeout')
    config = normalize_config(ctx, config)

    if 'timeout' in overrides:
        timeout = overrides.pop('timeout')
    if overrides:
        overrides = normalize_config(ctx, overrides)
        log.debug('normalized overrides %s' % overrides)

        # Handle a case when a version specified with one type of version key
        # is overridden by a version specified with another type of version key
        # (e.g. 'branch: foo' is overridden with 'tag: bar').  To be able to
        # use deep_merge(), drop all version keys from the original config if
        # the corresponding override has a version key.
        for role, role_config in config.items():
            if (role in overrides and
                    any(k in overrides[role] for k in VERSION_KEYS)):
                for k in VERSION_KEYS:
                    role_config.pop(k, None)
        teuthology.deep_merge(config, overrides)

    return (config, timeout)


def validate_config(ctx, config):
    """
    Make sure that all kernels in the list of remove kernels
    refer to the same kernel.

    :param ctx: Context
    :param config: Configuration
    """
    for _, roles_for_host in ctx.cluster.remotes.items():
        kernel = None
        for role in roles_for_host:
            role_kernel = config.get(role, kernel)
            if kernel is None:
                kernel = role_kernel
            elif role_kernel is not None:
                assert kernel == role_kernel, \
                    "everything on the same host must use the same kernel"
                if role in config:
                    del config[role]


def need_to_install(ctx, role, version):
    """
    Check to see if we need to install a kernel.  Get the version of the
    currently running kernel, and compare it against the value passed in.

    :param ctx: Context
    :param role: Role
    :param version: value to compare against (used in checking), can be either
                    a utsrelease string (e.g. '3.13.0-rc3-ceph-00049-ge2817b3')
                    or a sha1.
    """
    ret = True
    log.info('Checking kernel version of {role}, want "{ver}"...'.format(
             role=role, ver=version))
    uname_fp = StringIO()
    ctx.cluster.only(role).run(
        args=[
            'uname',
            '-r',
            ],
        stdout=uname_fp,
        )
    cur_version = uname_fp.getvalue().rstrip('\n')
    log.debug('current kernel version is {ver} vs {want}'.format(ver=cur_version,
                                                                 want=version))

    if '.' in str(version):
        if cur_version == version:
            log.debug('utsrelease strings match, do not need to install')
            ret = False
        os_type = teuthology.get_distro(ctx)
        log.debug("Distro of this test job: {}".format(os_type))
        if os_type in ['sle', 'opensuse']:
            cur_version_match = re.search('(.*)-default$', cur_version)
            if cur_version_match:
                cur_version_rp = cur_version_match.group(1)
                if cur_version_rp in version:
                    log.debug('"{}" is a substring of "{}" - the latest {} kernel is running'
                              .format(cur_version_rp, version, os_type))
                    ret = False
            else:
                log.debug('failed to parse current kernel version {} (os_type is "{}")'
                          .format(cur_version, os_type))
    else:
        # version is sha1, need to try to extract sha1 from cur_version
        match = re.search('[-_]g([0-9a-f]{6,40})', cur_version)
        if match:
            cur_sha1 = match.group(1)
            log.debug('extracting sha1, {ver} -> {sha1}'.format(
                      ver=cur_version, sha1=cur_sha1))
            m = min(len(cur_sha1), len(version))
            assert m >= 6, "cur_sha1 and/or version is too short, m = %d" % m
            if cur_sha1[0:m] == version[0:m]:
                log.debug('extracted sha1 matches, do not need to install')
                ret = False
        else:
            log.debug('failed to parse current kernel version')
    uname_fp.close()
    return ret


def install_firmware(ctx, config):
    """
    Go to the github to get the latest firmware.

    :param ctx: Context
    :param config: Configuration
    """
    linux_firmware_git_upstream = 'git://git.kernel.org/pub/scm/linux/kernel/git/firmware/linux-firmware.git'
    uri = teuth_config.linux_firmware_git_url or linux_firmware_git_upstream
    fw_dir = '/lib/firmware/updates'

    for role in config.keys():
        if isinstance(config[role], str) and config[role].find('distro') >= 0:
            log.info('Skipping firmware on distro kernel');
            return
        (role_remote,) = ctx.cluster.only(role).remotes.keys()
        package_type = role_remote.os.package_type
        if package_type == 'rpm':
            role_remote.run(args=[
                'sudo', 'yum', 'upgrade', '-y', 'linux-firmware',
            ])
            continue
        log.info('Installing linux-firmware on {role}...'.format(role=role))
        role_remote.run(
            args=[
                # kludge around mysterious 0-byte .git/HEAD files
                'cd', fw_dir,
                run.Raw('&&'),
                'test', '-d', '.git',
                run.Raw('&&'),
                'test', '!', '-s', '.git/HEAD',
                run.Raw('&&'),
                'sudo', 'rm', '-rf', '.git',
                run.Raw(';'),
                # init
                'sudo', 'install', '-d', '-m0755', fw_dir,
                run.Raw('&&'),
                'cd', fw_dir,
                run.Raw('&&'),
                'sudo', 'git', 'init',
                ],
            )
        role_remote.run(
            args=[
                'sudo', 'git', '--git-dir=%s/.git' % fw_dir, 'config',
                '--get', 'remote.origin.url', run.Raw('>/dev/null'),
                run.Raw('||'),
                'sudo', 'git', '--git-dir=%s/.git' % fw_dir,
                'remote', 'add', 'origin', uri,
                ],
            )
        # In case the remote already existed, set its url
        role_remote.run(
                args=[
                    'sudo', 'git', '--git-dir=%s/.git' % fw_dir, 'remote',
                    'set-url', 'origin', uri, run.Raw('>/dev/null')
                    ]
                )
        role_remote.run(
            args=[
                'cd', fw_dir,
                run.Raw('&&'),
                'sudo', 'git', 'fetch', 'origin',
                run.Raw('&&'),
                'sudo', 'git', 'reset', '--hard', 'origin/main'
                ],
            )


def gitbuilder_pkg_name(remote):
    if remote.os.package_type == 'rpm':
        pkg_name = 'kernel.x86_64.rpm'
    elif remote.os.package_type == 'deb':
        pkg_name = 'linux-image.deb'
    else:
        raise UnsupportedPackageTypeError(remote)
    return pkg_name


def remote_pkg_path(remote):
    """
    This is where kernel packages are copied over (in case of local
    packages) or downloaded to (in case of gitbuilder packages) and
    then installed from.
    """
    return os.path.join('/tmp', gitbuilder_pkg_name(remote))


def download_kernel(ctx, config):
    """
    Supply each remote with a kernel package:
      - local kernels are copied over
      - gitbuilder kernels are downloaded
      - nothing is done for distro kernels

    :param ctx: Context
    :param config: Configuration
    """
    procs = {}
    for role, src in config.items():
        needs_download = False

        if src == 'distro':
            # don't need to download distro kernels
            log.debug("src is distro, skipping download");
            continue

        (role_remote,) = ctx.cluster.only(role).remotes.keys()
        if isinstance(src, dict):
            # we're downloading a kernel from koji, the src dict here
            # is the build_info retrieved from koji using get_koji_build_info
            if src.get("id"):
                build_id = src["id"]
                log.info("Downloading kernel with build_id {build_id} on {role}...".format(
                    build_id=build_id,
                    role=role
                ))
                needs_download = True
                baseurl = get_kojiroot_base_url(src)
                pkg_name = get_koji_package_name("kernel", src)
            elif src.get("task_id"):
                needs_download = True
                log.info("Downloading kernel with task_id {task_id} on {role}...".format(
                    task_id=src["task_id"],
                    role=role
                ))
                baseurl = src["base_url"]
                # this var is also poorly named as it's not the package name,
                # but the full name of the rpm file to download.
                pkg_name = src["rpm_name"]
        elif src.find('/') >= 0:
            # local package - src is path
            log.info('Copying kernel package {path} to {role}...'.format(
                path=src, role=role))
            role_remote.put_file(src,remote_pkg_path(role_remote))
        else:
            # gitbuilder package - src is sha1
            log.info('Downloading kernel {sha1} on {role}...'.format(
                sha1=src,
                role=role,
            ))
            needs_download = True

            builder = get_builder_project()(
                'kernel',
                {'sha1': src},
                ctx=ctx,
                remote=role_remote,
            )
            if teuth_config.package_source in ['shaman', 'pulp']:
                if role_remote.os.package_type == 'rpm':
                    arch = builder.arch
                    baseurl = urljoin(
                        builder.base_url,
                        '/'.join([arch, ''])
                    )
                    pkg_name = "kernel-%s.%s.rpm" % (
                        builder.version,
                        arch,
                    )
                elif role_remote.os.package_type == 'deb':
                    arch = 'amd64'  # FIXME
                    baseurl = urljoin(
                        builder.base_url,
                        '/'.join([
                            'pool', 'main', 'l',
                            'linux-%s' % builder.scm_version, ''
                        ])
                    )
                    pkg_name = 'linux-image-%s_%s_%s.deb' % (
                        builder.scm_version,
                        builder.version,
                        arch,
                    )
            else:
                baseurl = builder.base_url + "/"
                pkg_name = gitbuilder_pkg_name(role_remote)

            log.info("fetching, builder baseurl is %s", baseurl)

        if needs_download:
            proc = role_remote.run(
                args=[
                    'rm', '-f', remote_pkg_path(role_remote),
                    run.Raw('&&'),
                    'echo',
                    pkg_name,
                    run.Raw('|'),
                    'wget',
                    '-nv',
                    '-O',
                    remote_pkg_path(role_remote),
                    '--base={url}'.format(url=baseurl),
                    '--input-file=-',
                    ],
                wait=False)
            procs[role_remote.name] = proc

    for name, proc in procs.items():
        log.debug('Waiting for download/copy to %s to complete...', name)
        proc.wait()


def _no_grub_link(in_file, remote, kernel_ver):
    """
    Copy and link kernel related files if grub cannot be used
    (as is the case in Arm kernels)

    :param infile: kernel file or image file to be copied.
    :param remote: remote machine
    :param kernel_ver: kernel version
    """
    boot1 = '/boot/%s' % in_file
    boot2 = '%s.old' % boot1
    remote.run(
        args=[
            'if', 'test', '-e', boot1, run.Raw(';'), 'then',
            'sudo', 'mv', boot1, boot2, run.Raw(';'), 'fi',],
    )
    remote.run(
        args=['sudo', 'ln', '-s', '%s-%s' % (in_file, kernel_ver) , boot1, ],
    )


def install_latest_rh_kernel(ctx, config):
    """
    Installs the lastest z stream kernel
    Reboot for the new kernel to take effect
    """
    if config is None:
        config = {}
    if config.get('skip'):
        return
    with parallel() as p:
        for remote in ctx.cluster.remotes.keys():
            p.spawn(update_rh_kernel, remote)

def update_rh_kernel(remote):
    package_type = remote.os.package_type
    remote.run(args=['uname', '-a'])
    import time
    if package_type == 'rpm':
        update_log = remote.sh('sudo yum update -y kernel')
        log.info(update_log)
        if not update_log.find("Installed") == -1:
            log.info("Kernel updated to latest z stream on %s", remote.shortname)
            log.info("Rebooting %s", remote.shortname)
            remote.safe_hard_reboot()
            time.sleep(40)
            log.info("Reconnecting after reboot")
            remote.reconnect(timeout=300)
            remote.run(args=['uname', '-a'])
        elif not update_log.find('No packages marked for update') == -1:
            log.info("Latest version already installed on %s", remote.shortname)


def install_and_reboot(ctx, need_install, config):
    """
    Install and reboot the kernel.  This mostly performs remote
    installation operations.   The code does check for Arm images
    and skips grub operations if the kernel is Arm.  Otherwise, it
    extracts kernel titles from submenu entries and makes the appropriate
    grub calls.   The assumptions here are somewhat simplified in that
    it expects kernel entries to be present under submenu entries.

    :param ctx: Context
    :param need_install: map from caller
    :param config: Configuration
    """
    procs = {}
    kernel_title = ''
    for role, src in need_install.items():
        (role_remote,) = ctx.cluster.only(role).remotes.keys()
        if isinstance(src, str) and src.find('distro') >= 0:
            log.info('Installing distro kernel on {role}...'.format(role=role))
            install_kernel(role_remote, config[role], version=src)
            continue

        log.info('Installing kernel {src} on {role}...'.format(src=src,
                                                               role=role))
        package_type = role_remote.os.package_type
        if package_type == 'rpm':
            proc = role_remote.run(
                args=[
                    'sudo',
                    'rpm',
                    '-ivh',
                    '--oldpackage',
                    '--replacefiles',
                    '--replacepkgs',
                    remote_pkg_path(role_remote),
                ])
            install_kernel(role_remote, config[role], path=remote_pkg_path(role_remote))
            continue

        # TODO: Refactor this into install_kernel() so that it handles all
        # cases for both rpm and deb packages.
        proc = role_remote.run(
            args=[
                # install the kernel deb
                'sudo',
                'dpkg',
                '-i',
                remote_pkg_path(role_remote),
                ],
            )

        # collect kernel image name from the .deb
        kernel_title = get_image_version(role_remote,
                                         remote_pkg_path(role_remote))
        log.info('searching for kernel {}'.format(kernel_title))

        if kernel_title.endswith("-highbank"):
            _no_grub_link('vmlinuz', role_remote, kernel_title)
            _no_grub_link('initrd.img', role_remote, kernel_title)
            procs[role_remote.name] = role_remote.safe_hard_reboot()
            continue

        # look for menuentry for our kernel, and collect any
        # submenu entries for their titles.  Assume that if our
        # kernel entry appears later in the file than a submenu entry,
        # it's actually nested under that submenu.  If it gets more
        # complex this will totally break.

        kernel_entries = role_remote.sh([
                'sudo',
                'grep', '-E',
                '(submenu|menuentry.*' + kernel_title + ').*{',
                '/boot/grub/grub.cfg'
            ]).split('\n')
        submenu_title = ''
        default_title = ''
        for l in kernel_entries:
            fields = shlex.split(l)
            if len(fields) >= 2:
                command, title = fields[:2]
                if command == 'submenu':
                    submenu_title = title + '>'
                if command == 'menuentry':
                    if title.endswith(kernel_title):
                        default_title = title
                        break
        log.info('submenu_title:{}'.format(submenu_title))
        log.info('default_title:{}'.format(default_title))

        procs[role_remote.name] = role_remote.run(
            args=[
                # use the title(s) to construct the content of
                # the grub menu entry, so we can default to it.
                '/bin/echo',
                '-e',
                r'cat <<EOF\nset default="' + submenu_title + \
                    default_title + r'"\nEOF\n',
                # make it look like an emacs backup file so
                # unfortunately timed update-grub runs don't pick it
                # up yet; use sudo tee so we are able to write to /etc
                run.Raw('|'),
                'sudo',
                'tee',
                '--',
                '/etc/grub.d/01_ceph_kernel.tmp~',
                run.Raw('>/dev/null'),
                run.Raw('&&'),
                'sudo',
                'chmod',
                'a+x',
                '--',
                '/etc/grub.d/01_ceph_kernel.tmp~',
                run.Raw('&&'),
                'sudo',
                'mv',
                '--',
                '/etc/grub.d/01_ceph_kernel.tmp~',
                '/etc/grub.d/01_ceph_kernel',
                # update grub again so it accepts our default
                run.Raw('&&'),
                'sudo',
                'update-grub',
                run.Raw('&&'),
                'rm',
                remote_pkg_path(role_remote),
                ],
                wait=False,
            )

    for name, proc in procs.items():
        log.debug('Waiting for install on %s to complete...', name)
        proc.wait()
        proc.remote.safe_hard_reboot()


def enable_disable_kdb(ctx, config):
    """
    Enable kdb on remote machines in use.  Disable on those that are
    not in use.

    :param ctx: Context
    :param config: Configuration
    """
    for role, enable in config.items():
        (role_remote,) = ctx.cluster.only(role).remotes.keys()
        if "mira" in role_remote.name:
            serialdev = "ttyS2"
        else:
            serialdev = "ttyS1"
        if enable:
            log.info('Enabling kdb on {role}...'.format(role=role))
            try:
                role_remote.run(
                    args=[
                        'echo', serialdev,
                        run.Raw('|'),
                        'sudo', 'tee', '/sys/module/kgdboc/parameters/kgdboc'
                        ])
            except run.CommandFailedError:
                log.warning('Kernel does not support kdb')
        else:
            log.info('Disabling kdb on {role}...'.format(role=role))
            # Add true pipe so command doesn't fail on kernel without kdb support.
            try:
                role_remote.run(
                    args=[
                        'echo', '',
                        run.Raw('|'),
                        'sudo', 'tee', '/sys/module/kgdboc/parameters/kgdboc',
                        run.Raw('|'),
                        'true',
                        ])
            except run.CommandFailedError:
                log.warning('Kernel does not support kdb')


def wait_for_reboot(ctx, need_install, timeout, config, distro=False):
    """
    Loop reconnecting and checking kernel versions until
    they're all correct or the timeout is exceeded.

    :param ctx: Context
    :param need_install: list of packages that we need to reinstall.
    :param timeout: number of second before we timeout.
    """
    import time
    # do not try to reconnect immediately after triggering the reboot,
    # because the reboot sequence might not have started yet (!) --
    # see https://tracker.ceph.com/issues/44187
    time.sleep(30)
    starttime = time.time()
    power_cycled = set()
    while need_install:
        for client in list(need_install.keys()):
            if 'distro' in str(need_install[client]):
                 distro = True
            log.info('Checking client {client} for new kernel version...'.format(client=client))
            try:
                (remote,) = ctx.cluster.only(client).remotes.keys()
                if not remote.reconnect(timeout=timeout) and \
                        client not in power_cycled:
                    # Nodes have come back from the SysRq reset without
                    # their network (uplink NIC failed to initialise); try
                    # one cold boot before giving up.
                    power_cycled.add(client)
                    log.warning('%s is not reachable after the reboot; '
                                'power cycling it', remote.shortname)
                    try:
                        remote.console.power_cycle()
                    except Exception:
                        log.exception('power cycle of %s failed',
                                      remote.shortname)
                    starttime = time.time()
                    continue
                if distro:
                    assert not need_to_install_distro(remote, config[client]), \
                            'failed to install new distro kernel version within timeout'

                else:
                    assert not need_to_install(ctx, client, need_install[client]), \
                            'failed to install new kernel version within timeout'
                del need_install[client]
            except Exception:
                log.exception("Saw exception")
                # ignore connection resets and asserts while time is left
                if time.time() - starttime > timeout:
                    raise
        time.sleep(1)


def get_version_of_running_kernel(remote):
    """
    Get the current running kernel version in a format that can be compared
    with the output of "rpm -q kernel..."
    """
    dist_release = remote.os.name
    uname_r = remote.sh("uname -r").strip()
    current = None
    if dist_release in ['opensuse', 'sle']:
        # "uname -r" returns              4.12.14-lp151.28.36-default
        # "rpm -q kernel-default" returns 4.12.14-lp151.28.36.1.x86_64
        # In order to be able to meaningfully check whether the former
        # is "in" the latter, we have to chop off the "-default".
        current = re.sub(r"-default$", "", uname_r)
    else:
        current = uname_r
    return current


def need_to_install_distro(remote, role_config):
    """
    Installing kernels on rpm won't setup grub/boot into them.  This installs
    the newest kernel package and checks its version and compares against
    the running kernel (uname -r).  Similar check for deb.

    :returns: False if running the newest distro kernel. Returns the version of
              the newest if it is not running.
    """
    dist_release = remote.os.name
    package_type = remote.os.package_type
    current = get_version_of_running_kernel(remote)
    log.info("Running kernel on {node}: {version}".format(
        node=remote.shortname, version=current))
    installed_version = None
    if package_type == 'rpm':
        if dist_release in ['opensuse', 'sle']:
            install_stdout = remote.sh(
                'sudo zypper --non-interactive install kernel-default'
                )
        else:
            install_stdout = remote.sh(
                'sudo yum install -y kernel'
                )
            match = re.search(
                "Package (.*) already installed",
                install_stdout, flags=re.MULTILINE)
            if 'Nothing to do' in install_stdout:
                installed_version = match.groups()[0] if match else ''
                err_mess = StringIO()
                err_mess.truncate(0)
                remote.run(args=['echo', 'no', run.Raw('|'), 'sudo', 'yum',
                                 'reinstall', 'kernel', run.Raw('||'), 'true'],
                           stderr=err_mess)
                reinstall_stderr = err_mess.getvalue()
                err_mess.close()
                if 'Skipping the running kernel' in reinstall_stderr:
                    running_version = re.search(
                        "Skipping the running kernel: (.*)",
                        reinstall_stderr, flags=re.MULTILINE).groups()[0]
                    if installed_version == running_version:
                        log.info(
                            'Newest distro kernel already installed and running')
                        return False
                else:
                    remote.run(args=['sudo', 'yum', 'reinstall', '-y', 'kernel',
                                     run.Raw('||'), 'true'])
        newest = get_latest_image_version_rpm(remote)

    if package_type == 'deb':
        newest = get_latest_image_version_deb(remote, dist_release, role_config)

    if current in newest or current.replace('-', '_') in newest:
        log.info('Newest distro kernel installed and running')
        return False
    log.info(
        'Not newest distro kernel. Current: {cur} Expected: {new}'.format(
            cur=current, new=newest))
    return newest


def maybe_generate_initrd_rpm(remote, path, version):
    """
    Generate initrd with mkinitrd if the hooks that should make it
    happen on its own aren't there.

    :param path: rpm package path
    :param version: kernel version to generate initrd for
                    e.g. 3.18.0-rc6-ceph-00562-g79a9fa5
    """
    out = remote.sh(['rpm', '--scripts', '-qp', path])
    if 'bin/installkernel' in out or 'bin/kernel-install' in out:
        return

    log.info("No installkernel or kernel-install hook in %s, "
             "will generate initrd for %s", path, version)
    remote.run(
        args=[
            'sudo',
            'mkinitrd',
            '--allow-missing',
            '-f', # overwrite existing initrd
            '/boot/initramfs-' + version + '.img',
            version,
        ])


def install_kernel(remote, role_config, path=None, version=None):
    """
    A bit of misnomer perhaps - the actual kernel package is installed
    elsewhere, this function deals with initrd and grub.  Currently the
    following cases are handled:
      - local, gitbuilder, distro for rpm packages
      - distro for deb packages - see TODO in install_and_reboot()

    TODO: reboots should be issued from install_and_reboot()

    :param path:    package path (for local and gitbuilder cases)
    :param version: for RPM distro kernels, pass this to update_grub_rpm
    """
    dist_release = remote.os.name
    templ = "install_kernel(remote={remote}, path={path}, version={version})"
    log.debug(templ.format(remote=remote, path=path, version=version))
    package_type = remote.os.package_type
    if package_type == 'rpm':
        if dist_release in ['opensuse', 'sle']: 
            # FIXME
            pass
        else:
            if path:
                version = get_image_version(remote, path)
                # This is either a gitbuilder or a local package and both of these
                # could have been built with upstream rpm targets with specs that
                # don't have a %post section at all, which means no initrd.
                maybe_generate_initrd_rpm(remote, path, version)
            elif not version or version == 'distro':
                version = get_latest_image_version_rpm(remote)
            update_grub_rpm(remote, version)
        remote.safe_hard_reboot()
        return

    if package_type == 'deb':
        # need_to_install_distro() has just installed the newest kernel and
        # recorded its version; installing again could pick a newer one.
        newversion = get_latest_image_version_deb(remote, dist_release,
                                                  role_config, refresh=False)
        if 'ubuntu' in dist_release:
            grub2conf = teuthology.get_file(remote,
                '/boot/grub/grub.cfg', sudo=True).decode()
            submenu = ''
            menuentry = ''
            for line in grub2conf.split('\n'):
                if 'submenu' in line:
                    submenu = line.split('submenu ')[1]
                    # Ubuntu likes to be sneaky and change formatting of
                    # grub.cfg between quotes/doublequotes between versions
                    if submenu.startswith("'"):
                        submenu = submenu.split("'")[1]
                    if submenu.startswith('"'):
                        submenu = submenu.split('"')[1]
                if 'menuentry' in line:
                    if newversion in line and 'recovery' not in line:
                        menuentry = line.split('\'')[1]
                        break
            if submenu:
                grubvalue = submenu + '>' + menuentry
            else:
                grubvalue = menuentry
            grubfile = 'cat <<EOF\nset default="' + grubvalue + '"\nEOF'
            teuthology.delete_file(remote, '/etc/grub.d/01_ceph_kernel', sudo=True, force=True)
            teuthology.sudo_write_file(remote, '/etc/grub.d/01_ceph_kernel', StringIO(grubfile), '755')
            log.info('Distro Kernel Version: {version}'.format(version=newversion))
            remote.run(args=['sudo', 'update-grub'])
            remote.safe_hard_reboot()
            return

        if 'debian' in dist_release:
            grub2_kernel_select_generic(remote, newversion, 'deb')
            log.info('Distro Kernel Version: {version}'.format(version=newversion))
            remote.safe_hard_reboot()
            return


def update_grub_rpm(remote, newversion):
    """
    Updates grub file to boot new kernel version on both legacy grub/grub2.
    """
    grub='grub2'
    # Check if grub2 is isntalled
    try:
        remote.run(args=['sudo', 'rpm', '-qi', 'grub2-tools'])
    except Exception:
        grub = 'legacy'
    log.info('Updating Grub Version: {grub}'.format(grub=grub))
    if grub == 'legacy':
        data = ''
        #Write new legacy grub entry.
        newgrub = generate_legacy_grub_entry(remote, newversion)
        for line in newgrub:
            data += line + '\n'
        temp_file_path = remote.mktemp()
        teuthology.sudo_write_file(remote, temp_file_path, StringIO(data), '755')
        teuthology.move_file(remote, temp_file_path, '/boot/grub/grub.conf', True)
    else:
        #Update grub menu entry to new version.
        grub2_kernel_select_generic(remote, newversion, 'rpm')


def _kernel_is_uefi(remote):
    """Return True if the remote is booted in UEFI mode."""
    try:
        remote.run(args=['test', '-d', '/sys/firmware/efi'])
        return True
    except Exception:
        return False


def _kernel_has_bls(remote):
    """Return True if BLS entries exist on the remote.

    We use a conservative detection approach:
      1) If /boot/loader/entries contains any *.conf files, treat as BLS.
      2) Otherwise, best-effort parse GRUB_ENABLE_BLSCFG from /etc/default/grub.
    """
    try:
        out = remote.sh(
            'sudo find /boot/loader/entries -maxdepth 1 -name "*.conf" -type f -print -quit'
        ).strip()
        if out:
            return True
    except Exception:
        pass

    try:
        val = remote.sh(
            r"sudo grep -E '^GRUB_ENABLE_BLSCFG=' /etc/default/grub | "
            r"cut -d'=' -f2 | sed \"s/^['\\\"]//; s/['\\\"]$//\" || echo ''"
        ).strip().lower()
        return val in ('1', 'y', 'yes', 'true')
    except Exception:
        return False


def _kernel_select_bls_entry_id(remote, newversion):
    """Return the BLS entry id (filename without .conf) for the requested kernel version."""
    # Fast path: grep for the version string directly
    try:
        entry = remote.sh(
            f'sudo find /boot/loader/entries -maxdepth 1 -name "*.conf" -type f | '
            f'grep -F "{newversion}" | head -n 1'
        ).strip()
        if entry:
            basename = os.path.basename(entry)
            return basename[:-5] if basename.endswith('.conf') else None
    except Exception:
        pass
    
    # fallback - grep for the version string in the entry file
    try:
        escaped_version = re.escape(newversion)
        entry = remote.sh(
            f'sudo find /boot/loader/entries -maxdepth 1 -name "*.conf" -type f -exec grep -l '
            f'-E "^(linux|version|options).*{escaped_version}" {{}} \\; | head -n 1'
        ).strip()
        if entry:
            basename = os.path.basename(entry)
            return basename[:-5] if basename.endswith('.conf') else None
    except Exception:
        pass

    return None


def _kernel_set_default_bls(remote, newversion, ostype):
    """Set default kernel on a BLS system.

    Prefer `grubby --set-default` when available.
    Otherwise fall back to `grub2-set-default <BLS_ENTRY_ID>` using /boot/loader/entries.
    """
    # grubby is only useful on RPM distros; `command -v` prints the path on
    # success, so test for non-empty output.
    if ostype == 'rpm' and remote.sh(
            "sudo command -v grubby", check_status=False).strip() != '':
        vmlinuz = remote.sh(
            f"sudo find /boot -maxdepth 1 -name 'vmlinuz-*' -type f | "
            f"grep -F '{newversion}' | head -n 1"
        ).strip()
        if vmlinuz:
            remote.run(args=['sudo', 'grubby', '--set-default', vmlinuz])
            return True

    entry_id = _kernel_select_bls_entry_id(remote, newversion)
    if not entry_id:
        return False

    grubset = 'grub2-set-default' if ostype == 'rpm' else 'grub-set-default'
    remote.run(args=['sudo', grubset, entry_id])
    return True


def _kernel_ensure_grub_default_saved(remote):
    """Ensure /etc/default/grub has GRUB_DEFAULT=saved (RPM only).

    grubby/grub2-set-default record the chosen entry as `saved_entry` in
    grubenv, but the generated grub.cfg only consults `saved_entry` when
    GRUB_DEFAULT=saved.  Some lab images (e.g. Rocky 10 on legacy BIOS
    smithi nodes, whose bootloader is hand-installed because Rocky 10
    ships no grub2-pc) don't set it, so grub falls back to menu position
    and reboots land in the old kernel.
    """
    # Drop any existing GRUB_DEFAULT line, then append.  The leading newline
    # guards against files without a trailing newline, where a plain >> would
    # otherwise glue onto the last line (e.g. GRUB_TERMINAL_OUTPUT=console).
    remote.run(args=[
        'sudo', 'sh', '-c',
        'touch /etc/default/grub'
        ' && sed -i "/^GRUB_DEFAULT=/d" /etc/default/grub'
        ' && printf "\\nGRUB_DEFAULT=saved\\n" >> /etc/default/grub'
    ])


def _kernel_sync_uefi_grubcfg(remote, grubconfig, ostype):
    """Sync firmware-facing UEFI grub.cfg with the system grub.cfg (RPM only).

    On many RPM UEFI installs, firmware boots from /boot/efi/EFI/<vendor>/grub.cfg.
    Regenerating /boot/grub2/grub.cfg alone may not affect the file firmware reads.
    We copy the generated grub.cfg into each vendor dir's grub.cfg if it exists.

    For DEB (Ubuntu/Debian), EFI grub.cfg is frequently a small stub; overwriting it
    can break boot. So we intentionally do nothing for ostype == 'deb'.
    """
    if ostype != 'rpm':
        return
    if not _kernel_is_uefi(remote):
        return
    efi_dirs = remote.sh(
            "sudo find /boot/efi/EFI -mindepth 1 -maxdepth 1 -type d || true"
        ).splitlines()
    if not efi_dirs:
        return

    for dir in efi_dirs:
        dir = dir.strip()
        if not dir:
            continue
        target = f"{dir.rstrip('/')}/grub.cfg"
        exists = remote.sh(
            f"sudo test -f {target} && echo yes || echo no"
        ).strip() == 'yes'
        if exists:
            remote.run(args=['sudo', 'cp', '-f', grubconfig, target])


def grub2_kernel_select_generic(remote, newversion, ostype):
    """
    Can be used on DEB and RPM.

    Supports:
      * Classic GRUB menuentry selection (non-BLS) by menuentry index
      * BLS (Boot Loader Spec) systems (common on EL8+/Fedora) using grubby/BLS entry id
      * UEFI RPM systems by syncing /boot/grub2/grub.cfg into /boot/efi/EFI/*/grub.cfg
    """
    log.info("Updating grub on {node} to boot {version}".format(
        node=remote.shortname, version=newversion))
    if ostype == 'rpm':
        grubset = 'grub2-set-default'
        mkconfig = 'grub2-mkconfig'
        grubconfig = '/boot/grub2/grub.cfg'
    elif ostype == 'deb':
        grubset = 'grub-set-default'
        grubconfig = '/boot/grub/grub.cfg'
        mkconfig = 'grub-mkconfig'
    else:
        raise UnsupportedPackageTypeError(f"Unknown ostype: {ostype}")

    if ostype == 'rpm':
        # Make the generated grub.cfg honor grubenv's saved_entry, which is
        # what grubby/grub2-set-default write below.
        _kernel_ensure_grub_default_saved(remote)

    if _kernel_has_bls(remote):
        # Regenerate grub.cfg first: EL's patched grub2-mkconfig and grub.d
        # scripts can rewrite grubenv, which would clobber a default set
        # beforehand.  Set the default entry only after mkconfig has run.
        remote.run(args=['sudo', mkconfig, '-o', grubconfig])
        status_ok = _kernel_set_default_bls(remote, newversion, ostype)
        if not status_ok:
            log.warning('Unable to set default kernel on BLS system')
            return
        _kernel_sync_uefi_grubcfg(remote, grubconfig, ostype)
        return

    # Non-BLS path- regenerate grub.cfg then pick the matching menuentry index.
    remote.run(args=['sudo', mkconfig, '-o', grubconfig])
    grub2conf = teuthology.get_file(remote, grubconfig, sudo=True).decode()

    entry_num = 0
    entry = None
    for line in grub2conf.split('\n'):
        if line.startswith('menuentry '):
            if newversion in line:
                entry = str(entry_num)
                break
            entry_num += 1

    if entry is None:
        log.warning('Unable to update grub2 order')
        return

    remote.run(args=['sudo', grubset, entry])
    _kernel_sync_uefi_grubcfg(remote, grubconfig, ostype)



def generate_legacy_grub_entry(remote, newversion):
    """
    This will likely need to be used for ceph kernels as well
    as legacy grub rpm distros don't have an easy way of selecting
    a kernel just via a command. This generates an entry in legacy
    grub for a new kernel version using the existing entry as a base.
    """
    grubconf = teuthology.get_file(remote,
        '/boot/grub/grub.conf', sudo=True).decode()
    titleline = ''
    rootline = ''
    kernelline = ''
    initline = ''
    kernelversion = ''
    linenum = 0
    titlelinenum = 0

    #Grab first kernel entry (title/root/kernel/init lines)
    for line in grubconf.split('\n'):
        if re.match('^title', line):
            titleline = line
            titlelinenum = linenum
        if re.match(r'(^\s+)root', line):
            rootline = line
        if re.match(r'(^\s+)kernel', line):
            kernelline = line
            for word in line.split(' '):
                if 'vmlinuz' in word:
                    kernelversion = word.split('vmlinuz-')[-1]
        if re.match(r'(^\s+)initrd', line):
            initline = line
        if (kernelline != '') and (initline != ''):
            break
        else:
            linenum += 1

    #insert new entry into grubconfnew list:
    linenum = 0
    newgrubconf = []
    for line in grubconf.split('\n'):
        line = line.rstrip('\n')
        if linenum == titlelinenum:
            newtitle = re.sub(kernelversion, newversion, titleline)
            newroot = re.sub(kernelversion, newversion, rootline)
            newkernel = re.sub(kernelversion, newversion, kernelline)
            newinit = re.sub(kernelversion, newversion, initline)
            newgrubconf.append(newtitle)
            newgrubconf.append(newroot)
            newgrubconf.append(newkernel)
            newgrubconf.append(newinit)
            newgrubconf.append('')
            newgrubconf.append(line)
        else:
            newgrubconf.append(line)
        linenum += 1
    return newgrubconf


def get_image_version(remote, path):
    """
    Get kernel image version from (rpm or deb) package.

    :param path: (rpm or deb) package path
    """
    if remote.os.package_type == 'rpm':
        files = remote.sh(['rpm', '-qlp', path])
    elif remote.os.package_type == 'deb':
        files = remote.sh(['dpkg-deb', '-c', path])
    else:
        raise UnsupportedPackageTypeError(remote)

    for file in files.split('\n'):
        match = re.search(r'/lib/modules/(.*)/modules\.order$', file)
        if match:
            version = match.group(1)
            break

    log.debug("get_image_version: %s", version)
    return version


def get_latest_image_version_rpm(remote):
    """
    Get kernel image version of the newest kernel rpm package.
    Used for distro case.
    """
    dist_release = remote.os.name
    kernel_pkg_name = None
    version = None
    if dist_release in ['opensuse', 'sle']: 
        kernel_pkg_name = "kernel-default"
    else:
        kernel_pkg_name = "kernel"
    # get tip of package list ordered by descending version
    newest_package = remote.sh(
        'rpm -q %s | sort -rV | head -n 1' % kernel_pkg_name).strip()
    for kernel in newest_package.split():
        if kernel.startswith('kernel'):
            if 'ceph' not in kernel:
                if dist_release in ['opensuse', 'sle']:
                    kernel = kernel.split()[0]
                version = kernel.split(str(kernel_pkg_name) + '-')[1]
    log.debug("get_latest_image_version_rpm: %s", version)
    return version


def get_latest_image_version_deb(remote, ostype, role_config, refresh=True):
    """
    Get kernel image version of the newest kernel deb package.
    Used for distro case.

    Round-about way to get the newest kernel uname -r compliant version string
    from the virtual package which is the newest kenel for debian/ubuntu.

    :param refresh: update the package lists and install the newest kernel
                    first. False reads the version that is installed, so that
                    it matches what need_to_install_distro() reported even if
                    the mirror has moved on since.
    """
    if refresh:
        remote.run(args=['sudo', 'apt-get', 'clean'])
        remote.run(args=['sudo', 'apt-get', 'update'])
    output = StringIO()
    newest = ''
    # Depend of virtual package has uname -r output in package name. Grab that.
    # Note that a dependency list may have multiple comma-separated entries,
    # but also each entry may be an alternative (pkg1 | pkg2)
    if 'debian' in ostype:
        if refresh:
            args=['sudo', 'apt-get', '-y', 'install', 'linux-image-amd64']
            install_dep_packages(remote, args)
        remote.run(args=['dpkg', '-s', 'linux-image-amd64'], stdout=output)
        for line in output.getvalue().split('\n'):
            if 'Depends:' in line:
                newest = line.split('linux-image-')[1]
                output.close()
                return newest
    # Ubuntu is a depend in a depend.
    if 'ubuntu' in ostype:
        name = 'linux-image-generic'
        if role_config.get('hwe'):
            name = f'linux-image-generic-hwe-{remote.os.version}'

        if refresh:
            args=['sudo', 'DEBIAN_FRONTEND=noninteractive',
                  'apt-get', '-y', 'install', name]
            install_dep_packages(remote, args)
        remote.run(args=['dpkg', '-s', name],
                   stdout=output)

        for line in output.getvalue().split('\n'):
            if 'Depends:' in line:
                newest = line.split('linux-image-')[1]
                if ',' in newest:
                    newest = newest.split(',')[0]
                if '|' in newest:
                    # not strictly correct, as any of the |-joined
                    # packages may satisfy the dependency
                    newest = newest.split('|')[0].strip()
    output.close()
    return newest


def get_sha1_from_pkg_name(path):
    """
    Get commit hash (min 12 max 40 chars) from (rpm or deb) package name.
    Example package names ("make bindeb-pkg" and "make binrpm-pkg"):
        linux-image-4.9.0-rc4-ceph-g156db39ecfbd_4.9.0-rc4-ceph-g156db39ecfbd-1_amd64.deb
        kernel-4.9.0_rc4_ceph_g156db39ecfbd-2.x86_64.rpm

    :param path: (rpm or deb) package path (only basename is used)
    """
    basename = os.path.basename(path)
    match = re.search('[-_]ceph[-_]g([0-9a-f]{12,40})', basename)
    sha1 = match.group(1) if match else None
    log.debug("get_sha1_from_pkg_name: %s -> %s -> %s", path, basename, sha1)
    return sha1


@contextlib.contextmanager
def task(ctx, config: dict | None) -> Generator[None, None, None]:
    """
    Make sure the specified kernel is installed.
    This can be a branch, tag, or sha1 of ceph-client.git or a local
    kernel package.

    To install ceph-client.git branch (default: main)::

        kernel:
          branch: testing

    To install ceph-client.git tag::

        kernel:
          tag: v3.18

    To install ceph-client.git sha1::

        kernel:
          sha1: 275dd19ea4e84c34f985ba097f9cddb539f54a50

    To install from a koji build_id::

        kernel:
          koji: 416058

    To install from a koji task_id::

        kernel:
          koji_task: 9678206

    When installing from koji you also need to set the urls for koji hub
    and the koji root in your teuthology.yaml config file. These are shown
    below with their default values::

        kojihub_url: http://koji.fedoraproject.org/kojihub
        kojiroot_url: http://kojipkgs.fedoraproject.org/packages

    When installing from a koji task_id you also need to set koji_task_url,
    which is the base url used to download rpms from koji task results::

        koji_task_url: https://kojipkgs.fedoraproject.org/work/

    To install local rpm (target should be an rpm system)::

        kernel:
          rpm: /path/to/appropriately-named.rpm

    To install local deb (target should be a deb system)::

        kernel:
          deb: /path/to/appropriately-named.deb

    For rpm: or deb: to work it should be able to figure out sha1 from
    local kernel package basename, see get_sha1_from_pkg_name().  This
    means that you can't for example install a local tag - package built
    with upstream {rpm,deb}-pkg targets won't have a sha1 in its name.

    If you want to schedule a run and use a local kernel package, you
    have to copy the package over to a box teuthology workers are
    running on and specify a path to the package on that box.

    All of the above will install a specified kernel on all targets.
    You can specify different kernels for each role or for all roles of
    a certain type (more specific roles override less specific, see
    normalize_config() for details)::

        kernel:
          client:
            tag: v3.0
          osd:
            branch: btrfs_fixes
          client.1:
            branch: more_specific
          osd.3:
            branch: main

    To wait 3 minutes for hosts to reboot (default: 300)::

        kernel:
          timeout: 180

    To enable kdb::

        kernel:
          kdb: true

    :param ctx: Context
    :param config: Configuration
    """
    if config is None:
        config = {}
    assert isinstance(config, dict), \
        "task kernel only supports a dictionary for configuration"

    overrides = ctx.config.get('overrides', {}).get('kernel', {})
    config, timeout = normalize_and_apply_overrides(ctx, config, overrides)
    validate_config(ctx, config)
    log.info('config %s, timeout %d' % (config, timeout))

    with parallel() as p:
        for role, role_config in config.items():
            p.spawn(process_role, ctx, config, timeout, role, role_config)

    try:
        yield
    finally:
        pass


def process_role(ctx, config, timeout, role, role_config):
    need_install = None  # sha1 to dl, or path to rpm or deb
    need_version = None  # utsrelease or sha1

    # gather information about this remote
    (role_remote,) = ctx.cluster.only(role).remotes.keys()
    system_type = role_remote.os.name
    if role_remote.is_container:
        log.info(f"Remote f{role_remote.shortname} is a container; skipping kernel installation")
        return
    if role_config.get('rpm') or role_config.get('deb'):
        # We only care about path - deb: vs rpm: is meaningless,
        # rpm: just happens to be parsed first.  Nothing is stopping
        # 'deb: /path/to/foo.rpm' and it will work provided remote's
        # os.package_type is 'rpm' and vice versa.
        path = role_config.get('rpm')
        if not path:
            path = role_config.get('deb')
        sha1 = get_sha1_from_pkg_name(path)
        assert sha1, "failed to extract commit hash from path %s" % path
        if need_to_install(ctx, role, sha1):
            need_install = path
            need_version = sha1
    elif role_config.get('sha1') == 'distro':
        version = need_to_install_distro(role_remote, role_config)
        if version:
            need_install = 'distro'
            need_version = version
    elif role_config.get("koji") or role_config.get('koji_task'):
        # installing a kernel from koji
        build_id = role_config.get("koji")
        task_id = role_config.get("koji_task")
        if role_remote.os.package_type != "rpm":
            msg = (
                "Installing a kernel from koji is only supported "
                "on rpm based systems. System type is {system_type}."
            )
            msg = msg.format(system_type=system_type)
            log.error(msg)
            ctx.summary["failure_reason"] = msg
            ctx.summary["status"] = "dead"
            raise ConfigError(msg)

        # FIXME: this install should probably happen somewhere else
        # but I'm not sure where, so we'll leave it here for now.
        install_package('koji', role_remote)

        if build_id:
            # get information about this build from koji
            build_info = get_koji_build_info(build_id, role_remote, ctx)
            version = "{ver}-{rel}.x86_64".format(
                ver=build_info["version"],
                rel=build_info["release"]
            )
        elif task_id:
            # get information about results of this task from koji
            task_result = get_koji_task_result(task_id, role_remote, ctx)
            # this is not really 'build_info', it's a dict of information
            # about the kernel rpm from the task results, but for the sake
            # of reusing the code below I'll still call it that.
            build_info = get_koji_task_rpm_info(
                'kernel',
                task_result['rpms']
            )
            # add task_id so we can know later that we're installing
            # from a task and not a build.
            build_info["task_id"] = task_id
            version = build_info["version"]

        if need_to_install(ctx, role, version):
            need_install = build_info
            need_version = version
    else:
        builder = get_builder_project()(
            "kernel",
            role_config,
            ctx=ctx,
            remote=role_remote,
        )
        sha1 = builder.sha1
        log.debug('sha1 for {role} is {sha1}'.format(role=role, sha1=sha1))
        ctx.summary['{role}-kernel-sha1'.format(role=role)] = sha1

        if need_to_install(ctx, role, sha1):
            if teuth_config.package_source in ('shaman', 'pulp'):
                version = builder.scm_version
            else:
                version = builder.version
            if not version:
                raise VersionNotFoundError(builder.base_url)
            need_install = sha1
            need_version = version

    if need_install:
        install_firmware(ctx, {role: need_install})
        download_kernel(ctx, {role: need_install})
        install_and_reboot(ctx, {role: need_install}, config)
        wait_for_reboot(ctx, {role: need_version}, timeout, config)

    # enable or disable kdb if specified, otherwise do not touch
    if role_config.get('kdb') is not None:
        kdb = role_config.get('kdb')
        enable_disable_kdb(ctx, {role: kdb})
            
