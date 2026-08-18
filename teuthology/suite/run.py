import copy
import datetime
import logging
import os
import pwd
import yaml
import re
import time

from pathlib import Path

from humanfriendly import format_timespan

from teuthology import repo_utils, schedule
import teuthology.beanstalk

from teuthology.config import config, JobConfig
from teuthology.exceptions import (
    BranchMismatchError, BranchNotFoundError, CommitNotFoundError,
)
from teuthology.misc import deep_merge, get_results_url, merge_configs, update_key
from teuthology.orchestra.opsys import OS
from teuthology.repo_utils import build_git_url

from teuthology.suite import util
from teuthology.suite.merge import config_merge
from teuthology.suite.build_matrix import build_matrix
from teuthology.suite.placeholder import substitute_placeholders, dict_templ
from teuthology.util.time import parse_offset, parse_timestamp, TIMESTAMP_FMT

log = logging.getLogger(__name__)

# Some builds (currently only security builds) are published exclusively to
# the lab-internal Pulp and Quay instances rather than shaman/chacra and
# quay.io. A run that does not opt in to both of these (via a job yaml passed
# to teuthology-suite) cannot find those sha1s, and --newest will backtrack
# past them.
INTERNAL_PACKAGE_SOURCE = 'pulp'
INTERNAL_CONTAINER_REGISTRY = 'quay-int.front.sepia.ceph.com'
INTERNAL_CONTAINER_IMAGE = f'{INTERNAL_CONTAINER_REGISTRY}/ceph-ci/ceph'


class Run(object):
    WAIT_MAX_JOB_TIME = 30 * 60
    WAIT_PAUSE = 5 * 60
    __slots__ = (
        'args', 'name', 'base_config', 'suite_repo_path', 'base_yaml_paths',
        'kernel_dict', 'config_input', 'timestamp', 'user', 'os',
        'extra_config',
    )

    def __init__(self, args):
        """
        args must be a config.YamlConfig object
        """
        self.args = args
        util.apply_suite_package_source(getattr(self.args, 'package_source', None))
        # We assume timestamp is a datetime.datetime object
        self.timestamp = self.args.timestamp or \
            datetime.datetime.now().strftime(TIMESTAMP_FMT)
        self.user = self.args.owner or pwd.getpwuid(os.getuid()).pw_name
        self.name = self.make_run_name()
        if self.args.ceph_repo:
            config.ceph_git_url = self.args.ceph_repo
        if self.args.suite_repo:
            config.ceph_qa_suite_git_url = self.args.suite_repo

        self.base_config = self.create_initial_config()

        # Interpret any relative paths as being relative to ceph-qa-suite
        # (absolute paths are unchanged by this)
        self.base_yaml_paths = [os.path.join(self.suite_repo_path, b) for b in
                                self.args.base_yaml_paths]
        # The extra job yamls are normally only merged into each job, but
        # scheduling needs to know about job-level settings such as
        # package_source in order to look for packages in the right place.
        self.extra_config = merge_configs(self.base_yaml_paths) or dict()
        self.apply_extra_config()

    def apply_extra_config(self):
        """
        Honor job-level settings from the extra <config_yaml> files that
        affect scheduling itself.

        Mirrors teuthology.run: a job-level ``package_source`` overrides the
        site-wide one, so that the package checks done while scheduling
        (--newest backtracking, verify_ceph_hash) look in the same place the
        jobs will.
        """
        package_source = self.extra_config.get('package_source')
        if not package_source or package_source == config.package_source:
            return
        if package_source == 'pulp':
            pulp_cfg = dict(config.pulp or dict())
            pulp_cfg.update(self.extra_config.get('pulp') or dict())
            if not (pulp_cfg.get('username') and pulp_cfg.get('password')):
                log.warning(
                    "Job yaml selects package_source: pulp but no Pulp "
                    "credentials are configured on this host; scheduling "
                    "will check for packages using package_source: %s "
                    "instead", config.package_source)
                return
        log.info("Using package_source '%s' from job yaml to check for "
                 "packages while scheduling", package_source)
        config.package_source = package_source

    def cephadm_container_image(self):
        """
        The container image the cephadm task will use, as far as scheduling
        can tell: job-level overrides, then job-level defaults, then the
        site-wide defaults. Returns None if none of them set one.
        """
        def image_from(section):
            section = section or dict()
            cephadm = section.get('cephadm') or dict()
            containers = cephadm.get('containers') or dict()
            return containers.get('image')

        for section in (
            self.extra_config.get('overrides'),
            self.extra_config.get('defaults'),
            config.get('defaults'),
        ):
            image = image_from(section)
            if image:
                return image
        return None

    def missing_internal_sources(self):
        """
        Return descriptions of the settings this run lacks in order to find
        builds published only to the lab-internal Pulp/Quay (see INTERNAL_*),
        or an empty list if the run selects all of them.
        """
        missing = []
        package_source = (
            self.extra_config.get('package_source') or config.package_source
        )
        if package_source != INTERNAL_PACKAGE_SOURCE:
            missing.append(f'package_source: {INTERNAL_PACKAGE_SOURCE}')
        image = self.cephadm_container_image() or ''
        if image.split('/')[0] != INTERNAL_CONTAINER_REGISTRY:
            missing.append(
                f'defaults.cephadm.containers.image: {INTERNAL_CONTAINER_IMAGE}'
            )
        return missing

    def warn_pulp_only_sha1(self, sha1):
        """
        Called when --newest skips a sha1 whose packages exist only in the
        lab-internal Pulp (e.g. a security build), so the user knows why it
        was skipped and, if the run does not select Pulp/Quay, how to opt in.
        """
        missing = self.missing_internal_sources()
        if missing:
            log.warning(
                "--newest: ceph sha1 %s was only built to the lab-internal "
                "Pulp/Quay (e.g. a security build), and this run does not "
                "select %s. To test that sha1, add that to a job yaml passed "
                "to teuthology-suite. Moving on to the next sha1.",
                sha1, ' and '.join(missing),
            )
        else:
            log.warning(
                "--newest: ceph sha1 %s was only built to the lab-internal "
                "Pulp/Quay and could not be verified there from this host. "
                "Moving on to the next sha1.",
                sha1,
            )

    @classmethod
    def uses_cephadm(cls, tasks):
        """
        Whether a job's task list deploys a cluster with cephadm (looking
        into sequential/parallel groups too). Only those jobs need the
        ceph-ci container for the sha1 under test.
        """
        for task in tasks or []:
            if not isinstance(task, dict):
                continue
            for name, conf in task.items():
                if name == 'cephadm' or name.startswith('cephadm.'):
                    return True
                if name in ('sequential', 'parallel') and \
                        cls.uses_cephadm(conf):
                    return True
        return False

    def cephadm_container_ref(self, sha1, flavor='default'):
        """
        The image:tag the cephadm task will pull for this sha1, following
        qa/tasks/cephadm.py: <image>:<sha1>, with crimson flavors appended.
        Returns None if no image is configured, or if the configured image
        already pins a tag/digest (then the sha1 does not matter).
        """
        image = self.cephadm_container_image()
        if not image or any(c in image for c in (':', '@')):
            return None
        tag = sha1
        if flavor in ('crimson-debug', 'crimson-release'):
            tag += f'-{flavor}'
        return f'{image}:{tag}'

    def container_missing(self, sha1, flavor='default'):
        """
        True if the registry says the cephadm container for this sha1 does
        not exist. False if it exists, is not applicable, or the registry
        could not be queried (we do not hold up scheduling on a guess).
        """
        ref = self.cephadm_container_ref(sha1, flavor)
        if ref is None:
            return False
        image, tag = ref.rsplit(':', 1)
        return util.container_image_exists(image, tag) is False

    def warn_missing_container(self, sha1, flavor='default', newest=False):
        ref = self.cephadm_container_ref(sha1, flavor)
        msg = (f"ceph sha1 {sha1} has packages but no container at {ref}. "
               f"Pending release build, or failed container build of a "
               f"passed package build?")
        if newest:
            msg += f" Moving on to the next sha1 of {self.base_config.branch}"
        else:
            msg += " cephadm jobs will fail to pull it"
        log.warning(msg)

    def make_run_name(self):
        """
        Generate a run name. A run name looks like:
            teuthology-2014-06-23_19:00:37-rados-dumpling-testing-basic-plana
        """
        worker = util.get_worker(self.args.machine_type)
        return '-'.join(
            [
                self.user,
                str(self.timestamp),
                self.args.suite,
                self.args.ceph_branch,
                self.args.kernel_branch or '-',
                self.args.flavor, worker
            ]
        ).replace('/', ':')

    def create_initial_config(self):
        """
        Put together the config file used as the basis for each job in the run.
        Grabs hashes for the latest ceph, kernel and teuthology versions in the
        branches specified and specifies them so we know exactly what we're
        testing.

        :returns: A JobConfig object
        """
        now = datetime.datetime.now(datetime.timezone.utc)
        expires = self.get_expiration()
        if expires:
            if now > expires:
                util.schedule_fail(
                    f"Refusing to schedule because the expiration date is in the past: {self.args.expire}",
                    dry_run=self.args.dry_run,
                )

        self.kernel_dict = self.choose_kernel()
        ceph_hash = self.choose_ceph_hash()
        suite_branch = self.choose_suite_branch()
        suite_hash = self.choose_suite_hash(suite_branch)
        if self.args.suite_dir:
            self.suite_repo_path = self.args.suite_dir
        else:
            self.suite_repo_path = util.fetch_repos(
                suite_branch, test_name=self.name, dry_run=self.args.dry_run, commit=suite_hash)
        teuthology_branch, teuthology_sha1 = self.choose_teuthology_branch()


        if self.args.distro and self.args.distro_version:
            self.args.distro_version, _ = \
                OS.version_codename(
                    self.args.distro,
                    self.args.distro_version,
                )
        self.config_input = dict(
            suite=self.args.suite,
            suite_branch=suite_branch,
            suite_hash=suite_hash,
            ceph_branch=self.args.ceph_branch,
            ceph_hash=ceph_hash,
            ceph_repo=config.get_ceph_git_url(),
            teuthology_branch=teuthology_branch,
            teuthology_sha1=teuthology_sha1,
            machine_type=self.args.machine_type,
            archive_upload=config.archive_upload,
            archive_upload_key=config.archive_upload_key,
            suite_repo=config.get_ceph_qa_suite_git_url(),
            suite_relpath=self.args.suite_relpath,
            flavor=self.args.flavor,
            expire=expires.strftime(TIMESTAMP_FMT) if expires else None,
        )
        if self.args.distro:
            self.config_input['os_type'] = self.args.distro.lower()
        if self.args.distro_version:
            self.config_input['os_version'] = self.args.distro_version.lower()
        self.config_input['package_source'] = config.package_source
        return self.build_base_config()

    def get_expiration(self, _base_time: datetime.datetime | None = None) -> datetime.datetime | None:
        """
        _base_time: For testing, calculate relative offsets from this base time

        :returns:   True if the job should run; False if it has expired
        """
        log.info(f"Checking for expiration ({self.args.expire})")
        expires_str = self.args.expire
        if expires_str is None:
            return None
        now = datetime.datetime.now(datetime.timezone.utc)
        if _base_time is None:
            _base_time = now
        try:
            expires = parse_timestamp(expires_str)
        except ValueError:
            expires = _base_time + parse_offset(expires_str)
        return expires

    def choose_os(self):
        os_type = self.args.distro
        os_version = self.args.distro_version
        if not (os_type and os_version):
            os_ = util.get_distro_defaults(
                self.args.distro, self.args.machine_type)[2]
        else:
            os_ = OS(os_type, os_version)
        return os_

    def choose_kernel(self):
        # Put together a stanza specifying the kernel hash
        if self.args.kernel_branch == 'distro':
            kernel_hash = 'distro'
            kernel_branch = 'distro'
        # Skip the stanza if '-k none' is given
        elif self.args.kernel_branch is None or \
             self.args.kernel_branch.lower() == 'none':
            kernel_hash = None
            kernel_branch = None
        else:
            kernel_branch = self.args.kernel_branch
            kernel_hash = util.get_gitbuilder_hash(
                'kernel', kernel_branch, 'default',
                self.args.machine_type, self.args.distro,
                self.args.distro_version,
            )
            if not kernel_hash:
                util.schedule_fail(
                    "Kernel branch '{branch}' not found".format(
                     branch=self.args.kernel_branch),
                     dry_run=self.args.dry_run,
                )
        kdb = True
        if self.args.kdb is not None:
            kdb = self.args.kdb

        if kernel_hash:
            log.info("kernel sha1: {hash}".format(hash=kernel_hash))
            kernel_dict = dict(kernel=dict(branch=kernel_branch, kdb=kdb, sha1=kernel_hash))
            if kernel_hash != 'distro':
                kernel_dict['kernel']['flavor'] = 'default'
        else:
            kernel_dict = dict()
        return kernel_dict

    def choose_ceph_hash(self):
        """
        Get the ceph hash: if --sha1/-S is supplied, use it if it is valid, and
        just keep the ceph_branch around.  Otherwise use the current git branch
        tip.
        """
        repo_name = self.ceph_repo_name

        ceph_hash = None
        if self.args.ceph_sha1:
            ceph_hash = self.args.ceph_sha1
            if self.args.validate_sha1:
                ceph_hash = util.git_validate_sha1(repo_name, ceph_hash)
            if not ceph_hash:
                exc = CommitNotFoundError(
                    self.args.ceph_sha1,
                    '%s.git' % repo_name
                )
                util.schedule_fail(message=str(exc), name=self.name, dry_run=self.args.dry_run)
            log.info("ceph sha1 explicitly supplied")

        elif self.args.ceph_branch:
            ceph_hash = util.git_ls_remote(
                self.args.ceph_repo, self.args.ceph_branch)
            if not ceph_hash:
                exc = BranchNotFoundError(
                    self.args.ceph_branch,
                    '%s.git' % repo_name
                )
                util.schedule_fail(message=str(exc), name=self.name, dry_run=self.args.dry_run)

        log.info("ceph sha1: {hash}".format(hash=ceph_hash))
        return ceph_hash

    def choose_teuthology_branch(self):
        """Select teuthology branch, check if it is present in repo and return
        tuple (branch, hash) where hash is commit sha1 corresponding
        to the HEAD of the branch.

        The branch name value is determined in the following order:

        Use ``--teuthology-branch`` argument value if supplied.

        Use ``TEUTH_BRANCH`` environment variable value if declared.

        If file ``qa/.teuthology_branch`` can be found in the suite repo
        supplied with ``--suite-repo`` or ``--suite-dir`` and contains
        non-empty string then use it as the branch name.

        Use ``teuthology_branch`` value if it is set in the one
        of the teuthology config files ``$HOME/teuthology.yaml``
        or ``/etc/teuthology.yaml`` correspondingly.

        Use ``main``.

        Generate exception if the branch is not present in the repo.

        """
        teuthology_branch = self.args.teuthology_branch
        if not teuthology_branch:
            teuthology_branch = os.environ.get('TEUTH_BRANCH', None)
        if not teuthology_branch:
            branch_file_path = self.suite_repo_path + '/qa/.teuthology_branch'
            log.debug('Check file %s exists', branch_file_path)
            if os.path.exists(branch_file_path):
                log.debug('Found teuthology branch config file %s',
                                                        branch_file_path)
                with open(branch_file_path) as f:
                    teuthology_branch = f.read().strip()
                    if teuthology_branch:
                        log.debug(
                            'The teuthology branch is overridden with %s',
                                                                teuthology_branch)
                    else:
                        log.warning(
                            'The teuthology branch config is empty, skipping')
        if not teuthology_branch:
            teuthology_branch = config.get('teuthology_branch')

        if config.teuthology_path:
            actual_branch = repo_utils.current_branch(config.teuthology_path)
            if teuthology_branch and actual_branch != teuthology_branch:
                raise BranchMismatchError(
                    teuthology_branch,
                    config.teuthology_path,
                    "config.teuthology_path is set",
                )
            if not teuthology_branch:
                teuthology_branch = actual_branch
            teuthology_sha1 = util.git_ls_remote(
                f"file://{Path(config.teuthology_path).resolve()}",
                teuthology_branch
            )
        else:
            if not teuthology_branch:
                teuthology_branch = 'main'
            teuthology_sha1 = util.git_ls_remote(
                'teuthology',
                teuthology_branch
            )
        if not teuthology_sha1:
            exc = BranchNotFoundError(teuthology_branch, build_git_url('teuthology'))
            util.schedule_fail(message=str(exc), name=self.name, dry_run=self.args.dry_run)
        log.info("teuthology branch: %s %s", teuthology_branch, teuthology_sha1)
        return teuthology_branch, teuthology_sha1

    @property
    def ceph_repo_name(self):
        if self.args.ceph_repo:
            return self._repo_name(self.args.ceph_repo)
        else:
            return 'ceph'

    @property
    def suite_repo_name(self):
        if self.args.suite_repo:
            return self._repo_name(self.args.suite_repo)
        else:
            return 'ceph-qa-suite'

    @staticmethod
    def _repo_name(url):
        return re.sub(r'\.git$', '', url.split('/')[-1])

    def choose_suite_branch(self):
        suite_repo_name = self.suite_repo_name
        suite_repo_project_or_url = self.args.suite_repo or 'ceph-qa-suite'
        suite_branch = self.args.suite_branch
        ceph_branch = self.args.ceph_branch
        if suite_branch and suite_branch != 'main':
            if not util.git_branch_exists(
                suite_repo_project_or_url,
                suite_branch
            ):
                exc = BranchNotFoundError(suite_branch, suite_repo_name)
                util.schedule_fail(message=str(exc), name=self.name, dry_run=self.args.dry_run)
        elif not suite_branch:
            # Decide what branch of the suite repo to use
            if util.git_branch_exists(suite_repo_project_or_url, ceph_branch):
                suite_branch = ceph_branch
            else:
                log.info(
                    "branch {0} not in {1}; will use main for"
                    " ceph-qa-suite".format(
                        ceph_branch,
                        suite_repo_name
                    ))
                suite_branch = 'main'
        return suite_branch

    def choose_suite_hash(self, suite_branch):
        suite_repo_name = self.suite_repo_name
        suite_hash = None
        if self.args.suite_sha1:
            suite_hash = self.args.suite_sha1
            if self.args.validate_sha1:
                suite_hash = util.git_validate_sha1(suite_repo_name, suite_hash)
            if not suite_hash:
                exc = CommitNotFoundError(
                    self.args.suite_sha1,
                    '%s.git' % suite_repo_name
                )
                util.schedule_fail(message=str(exc), name=self.name, dry_run=self.args.dry_run)
            log.info("suite sha1 explicitly supplied")
        else:
            suite_repo_project_or_url = self.args.suite_repo or 'ceph-qa-suite'
            suite_hash = util.git_ls_remote(
                suite_repo_project_or_url,
                suite_branch
            )
            if not suite_hash:
                exc = BranchNotFoundError(suite_branch, suite_repo_name)
                util.schedule_fail(message=str(exc), name=self.name, dry_run=self.args.dry_run)
        log.info("%s branch: %s %s", suite_repo_name, suite_branch, suite_hash)
        return suite_hash

    def build_base_config(self):
        conf_dict = substitute_placeholders(dict_templ, self.config_input)
        conf_dict.update(self.kernel_dict)
        job_config = JobConfig.from_dict(conf_dict)
        job_config.name = self.name
        job_config.user = self.user
        job_config.timestamp = self.timestamp
        job_config.priority = self.args.priority
        job_config.seed = self.args.seed
        if self.args.subset:
            job_config.subset = '/'.join(str(i) for i in self.args.subset)
        if self.args.email:
            job_config.email = self.args.email
        if self.args.owner:
            job_config.owner = self.args.owner
        if self.args.sleep_before_teardown:
            job_config.sleep_before_teardown = int(self.args.sleep_before_teardown)
        if self.args.rocketchat:
            job_config.rocketchat = self.args.rocketchat
        return job_config

    def build_job_config(self, conf_dict, description=None, **kwargs):
        return schedule.build_config(
            conf_dict,
            name=self.name,
            description=description,
            owner=self.args.owner,
            worker=util.get_worker(self.args.machine_type),
            priority=(self.args.priority
                      if self.args.priority is not None else 1000),
            verbose=bool(self.args.verbose),
            **kwargs
        )

    def queue_job(self, job_config, num=1, report_status=True,
                  log_prefix='', connection=None):
        """
        Queue a job, or with --dry-run, just log its config (and print it
        if --verbose was passed more than once).
        """
        if self.args.dry_run:
            log.debug('%sjob config:\n%s', log_prefix,
                      yaml.safe_dump(job_config))
            if self.args.verbose and self.args.verbose > 1:
                print('---\n' + yaml.safe_dump(job_config))
            return
        schedule.queue_job(job_config, self.args.queue_backend or 'beanstalk',
                           num, report_status, connection=connection)


    def write_rerun_memo(self):
        subset = None
        if self.args.subset:
            subset = '/'.join(str(i) for i in self.args.subset)
        job_config = self.build_job_config(
            {},
            first_in_suite=True,
            subset=subset,
            no_nested_subset=bool(self.args.no_nested_subset),
            seed=str(self.args.seed),
        )
        self.queue_job(job_config, report_status=False, log_prefix="Memo: ")


    def write_result(self):
        job_config = self.build_job_config(
            {},
            last_in_suite=True,
            email=self.base_config.email or None,
            timeout=self.args.timeout or None,
        )
        self.queue_job(job_config, report_status=False,
                       log_prefix="Results: ")
        results_url = get_results_url(self.base_config.name)
        if results_url:
            log.info("Test results viewable at %s", results_url)


    def prepare_and_schedule(self):
        """
        Calls schedule_suite() to schedule each job. Finally, schedules a
        "last-in-suite" job that sends an email to the specified address (if
        one is configured).
        """
        # Make sure the yaml paths are actually valid
        for yaml_path in self.base_yaml_paths:
            full_yaml_path = os.path.join(self.suite_repo_path, yaml_path)
            if not os.path.exists(full_yaml_path):
                raise IOError("File not found: " + full_yaml_path)

        num_jobs = self.schedule_suite()

        if num_jobs:
            self.write_result()

    def collect_jobs(self, arch, configs, newest=False, limit=0):
        jobs_to_schedule = []
        jobs_missing_packages = []
        containers_warned = set()
        for description, fragment_paths, parsed_yaml in configs:
            if limit > 0 and len(jobs_to_schedule) >= limit:
                log.info(
                    'Stopped after {limit} jobs due to --limit={limit}'.format(
                        limit=limit))
                break

            os_type = parsed_yaml.get('os_type') or self.base_config.os_type
            os_version = parsed_yaml.get('os_version') or self.base_config.os_version
            exclude_arch = parsed_yaml.get('exclude_arch')
            exclude_os_type = parsed_yaml.get('exclude_os_type')

            if exclude_arch and exclude_arch == arch:
                log.info('Skipping due to excluded_arch: %s facets %s',
                         exclude_arch, description)
                continue
            if exclude_os_type and exclude_os_type == os_type:
                log.info('Skipping due to excluded_os_type: %s facets %s',
                         exclude_os_type, description)
                continue
            update_key('sha1', parsed_yaml, self.base_config) 
            update_key('suite_sha1', parsed_yaml, self.base_config) 

            full_job_config = copy.deepcopy(self.base_config.to_dict())
            deep_merge(full_job_config, parsed_yaml)
            flavor = util.get_install_task_flavor(full_job_config)

            parsed_yaml['flavor'] = flavor

            job = dict(
                yaml=parsed_yaml,
                desc=description,
                sha1=self.base_config.sha1,
            )

            sha1 = self.base_config.sha1
            if parsed_yaml.get('verify_ceph_hash',
                               config.suite_verify_ceph_hash):
                version = util.package_version_for_hash(sha1, flavor, os_type,
                    os_version, self.args.machine_type)
                if not version:
                    jobs_missing_packages.append(job)
                    log.error(f"Packages for os_type '{os_type}', flavor {flavor} and "
                         f"ceph hash '{sha1}' not found")
                    if util.hash_only_in_pulp(sha1, flavor, os_type,
                                              os_version, self.args.machine_type):
                        job['pulp_only'] = True
                        log.error(
                            f"ceph hash '{sha1}' was only built to the "
                            f"lab-internal Pulp (e.g. a security build); it "
                            f"cannot be installed with package_source: "
                            f"{config.package_source}. Select package_source: "
                            f"{INTERNAL_PACKAGE_SOURCE} and "
                            f"defaults.cephadm.containers.image: "
                            f"{INTERNAL_CONTAINER_IMAGE} in a job yaml to "
                            f"test it")
                    # optimization: one missing package causes backtrack in newest mode;
                    # no point in continuing the search
                    if newest:
                        return jobs_missing_packages, []
                elif self.uses_cephadm(parsed_yaml.get('tasks')) and \
                        self.container_missing(sha1, flavor):
                    # Packages exist but the ceph-ci container does not, e.g.
                    # a release build (CI_CONTAINER=false). Warn once per
                    # sha1/flavor; in newest mode treat it like missing
                    # packages so we back off to the next sha1.
                    if (sha1, flavor) not in containers_warned:
                        containers_warned.add((sha1, flavor))
                        self.warn_missing_container(sha1, flavor, newest)
                    if newest:
                        jobs_missing_packages.append(job)
                        job['container_missing'] = True
                        return jobs_missing_packages, []

            jobs_to_schedule.append(job)
        return jobs_missing_packages, jobs_to_schedule

    def schedule_jobs(self, jobs_missing_packages, jobs_to_schedule, name):
        # In order overriding with extra yaml paths could possibly work,
        # merge base_yaml_paths over the parsed yaml
        base_yaml_conf = merge_configs(self.base_yaml_paths)

        connection = None
        if not self.args.dry_run and \
                (self.args.queue_backend or 'beanstalk') == 'beanstalk':
            connection = teuthology.beanstalk.connect()

        try:
            for job in jobs_to_schedule:
                log.info(
                    'Scheduling %s', job['desc']
                )

                log_prefix = ''
                if job in jobs_missing_packages:
                    log_prefix = "Missing Packages: "
                    if not config.suite_allow_missing_packages:
                        util.schedule_fail(
                            "At least one job needs packages that don't exist "
                            f"for hash {self.base_config.sha1}.",
                            name,
                            dry_run=self.args.dry_run,
                        )

                conf_dict = copy.deepcopy(job['yaml'])
                deep_merge(conf_dict, copy.deepcopy(base_yaml_conf))
                job_config = self.build_job_config(
                    conf_dict, description=job['desc'])
                self.queue_job(job_config, num=self.args.num,
                               log_prefix=log_prefix, connection=connection)

                throttle = self.args.throttle
                if not self.args.dry_run and throttle:
                    log.info("pause between jobs : --throttle " + str(throttle))
                    time.sleep(int(throttle))
        finally:
            if connection:
                connection.close()

    def check_priority(self, jobs_to_schedule):
        priority = self.args.priority
        msg=f'''Unable to schedule {jobs_to_schedule} jobs with priority {priority}.

Use the following testing priority
10 to 49: Tests which are urgent and blocking other important development.
50 to 74: Testing a particular feature/fix with less than 25 jobs and can also be used for urgent release testing.
75 to 99: Tech Leads usually schedule integration tests with this priority to verify pull requests against main.
100 to 149: QE validation of point releases.
150 to 199: Testing a particular feature/fix with less than 100 jobs and results will be available in a day or so.
200 to 1000: Large test runs that can be done over the course of a week.
Note: To force run, use --force-priority'''
        if priority < 50:
            util.schedule_fail(msg, dry_run=self.args.dry_run)
        elif priority < 75 and jobs_to_schedule > 25:
            util.schedule_fail(msg, dry_run=self.args.dry_run)
        elif priority < 150 and jobs_to_schedule > 100:
            util.schedule_fail(msg, dry_run=self.args.dry_run)

    def check_num_jobs(self, jobs_to_schedule):
        """
        Fail schedule if number of jobs exceeds job threshold.
        """
        threshold = self.args.job_threshold
        msg=f'''Unable to schedule {jobs_to_schedule} jobs, too many jobs, when maximum {threshold} jobs allowed.

Note: If you still want to go ahead, use --job-threshold 0'''
        if threshold and jobs_to_schedule > threshold:
            util.schedule_fail(msg, dry_run=self.args.dry_run)

    def schedule_suite(self):
        """
        Schedule the suite-run. Returns the number of jobs scheduled.
        """
        name = self.name
        if self.args.arch:
            arch = self.args.arch
            log.debug("Using '%s' as an arch" % arch)
        else:
            arch = util.get_arch(self.base_config.machine_type)
        suite_name = self.base_config.suite
        suite_path = os.path.normpath(os.path.join(
            self.suite_repo_path,
            self.args.suite_relpath,
            'suites',
            self.base_config.suite.replace(':', '/'),
        ))
        log.debug('Suite %s in %s' % (suite_name, suite_path))
        log.debug(f"subset = {self.args.subset}")
        log.debug(f"no_nested_subset = {self.args.no_nested_subset}")
        if self.args.dry_run:
            log.debug("Base job config:\n%s" % self.base_config)

        configs = build_matrix(suite_path,
                               subset=self.args.subset,
                               no_nested_subset=self.args.no_nested_subset,
                               seed=self.args.seed)
        generated = len(configs)
        log.info(f'Suite {suite_name} in {suite_path} generated {generated} jobs (not yet filtered or merged)')
        config_merge_kwargs = dict(
            base_config=self.base_config,
            filter_in=self.args.filter_in,
            filter_out=self.args.filter_out,
            filter_all=self.args.filter_all,
            filter_fragments=self.args.filter_fragments,
            seed=self.args.seed,
            suite_name=suite_name,
        )
        configs = list(config_merge(configs, **config_merge_kwargs))

        # compute job limit in respect of --sleep-before-teardown
        job_limit = self.args.limit or 0
        sleep_before_teardown = int(self.args.sleep_before_teardown or 0)
        if sleep_before_teardown:
            if job_limit == 0:
                log.warning('The --sleep-before-teardown option was provided: '
                            'only 1 job will be scheduled. '
                            'Use --limit to run more jobs')
                # give user a moment to read this warning
                time.sleep(5)
                job_limit = 1
            elif self.args.non_interactive:
                log.warning(
                    'The --sleep-before-teardown option is active. '
                    'There will be a maximum {} jobs running '
                    'which will fall asleep for {}'
                    .format(job_limit, format_timespan(sleep_before_teardown)))
            elif job_limit > 4:
                are_you_insane=(
                    'There are {total} configs and {maximum} job limit is used. '
                    'Do you really want to lock all machines needed for '
                    'this run for {that_long}? (y/N):'
                    .format(
                        that_long=format_timespan(sleep_before_teardown),
                        total=generated,
                        maximum=job_limit))
                while True:
                    insane=(input(are_you_insane) or 'n').lower()
                    if insane == 'y':
                        break
                    elif insane == 'n':
                        exit(0)

        # if newest, do this until there are no missing packages
        # if not, do it once
        backtrack = 0
        limit = self.args.newest
        sha1s = []
        jobs_to_schedule = []
        jobs_missing_packages = []
        while backtrack <= limit:
            jobs_missing_packages, jobs_to_schedule = \
                self.collect_jobs(arch, configs, self.args.newest, job_limit)
            if jobs_missing_packages and self.args.newest:
                if any(j.get('pulp_only') for j in jobs_missing_packages):
                    self.warn_pulp_only_sha1(self.base_config.sha1)
                if not sha1s:
                    sha1s = util.find_git_parents(
                        self.ceph_repo_name,
                        str(self.base_config.sha1),
                        self.args.newest
                    )
                if not sha1s:
                    util.schedule_fail('Backtrack for --newest failed', name, dry_run=self.args.dry_run)
                cur_sha1 = sha1s.pop(0)
                self.config_input['ceph_hash'] = cur_sha1
                # If ceph_branch and suite_branch are the same and
                # ceph_repo and suite_repo are the same, update suite_hash
                if (self.args.ceph_repo == self.args.suite_repo) and \
                   (self.args.ceph_branch == self.args.suite_branch):
                    self.config_input['suite_hash'] = cur_sha1
                self.base_config = self.build_base_config()
                backtrack += 1
                continue
            if backtrack:
                log.info("--newest supplied, backtracked %d commits to %s" %
                         (backtrack, self.base_config.sha1))
            break
        else:
            if self.args.newest:
                util.schedule_fail(
                    'Exceeded %d backtracks; raise --newest value' % limit,
                    name,
                    dry_run=self.args.dry_run,
                )

        if jobs_to_schedule:
            self.write_rerun_memo()

        # Before scheduling jobs, check the priority
        if self.args.priority and jobs_to_schedule and not self.args.force_priority:
            self.check_priority(len(jobs_to_schedule))

        self.check_num_jobs(len(jobs_to_schedule))

        self.schedule_jobs(jobs_missing_packages, jobs_to_schedule, name)

        count = len(jobs_to_schedule)
        missing_count = len(jobs_missing_packages)
        total_count = count
        if self.args.num:
            total_count *= self.args.num
        log.info(
            'Suite %s in %s scheduled %d jobs.' %
            (suite_name, suite_path, count)
        )
        log.info('%d/%d jobs were filtered out.',
                 (generated - count),
                 generated)
        if missing_count:
            log.warning('Scheduled %d/%d jobs that are missing packages!',
                     missing_count, count)
        log.info('Scheduled %d jobs in total.', total_count)
        return count
