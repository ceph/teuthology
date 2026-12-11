import pytest

from unittest.mock import patch, Mock, PropertyMock

from teuthology import packaging
from teuthology.exceptions import VersionNotFoundError

KOJI_TASK_RPMS_MATRIX = [
    ('tasks/6745/9666745/kernel-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'kernel'),
    ('tasks/6745/9666745/kernel-modules-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'kernel-modules'),
    ('tasks/6745/9666745/kernel-tools-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'kernel-tools'),
    ('tasks/6745/9666745/kernel-tools-libs-devel-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'kernel-tools-libs-devel'),
    ('tasks/6745/9666745/kernel-headers-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'kernel-headers'),
    ('tasks/6745/9666745/kernel-tools-debuginfo-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'kernel-tools-debuginfo'),
    ('tasks/6745/9666745/kernel-debuginfo-common-x86_64-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'kernel-debuginfo-common-x86_64'),
    ('tasks/6745/9666745/perf-debuginfo-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'perf-debuginfo'),
    ('tasks/6745/9666745/kernel-modules-extra-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'kernel-modules-extra'),
    ('tasks/6745/9666745/kernel-tools-libs-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'kernel-tools-libs'),
    ('tasks/6745/9666745/kernel-core-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'kernel-core'),
    ('tasks/6745/9666745/kernel-debuginfo-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'kernel-debuginfo'),
    ('tasks/6745/9666745/python-perf-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'python-perf'),
    ('tasks/6745/9666745/kernel-devel-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'kernel-devel'),
    ('tasks/6745/9666745/python-perf-debuginfo-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'python-perf-debuginfo'),
    ('tasks/6745/9666745/perf-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm', 'perf'),
]

KOJI_TASK_RPMS = [rpm[0] for rpm in KOJI_TASK_RPMS_MATRIX]


class TestPackaging(object):

    def test_get_package_name_deb(self):
        remote = Mock()
        remote.os.package_type = "deb"
        assert packaging.get_package_name('sqlite', remote) == "sqlite3"

    def test_get_package_name_rpm(self):
        remote = Mock()
        remote.os.package_type = "rpm"
        assert packaging.get_package_name('sqlite', remote) is None

    def test_get_package_name_not_found(self):
        remote = Mock()
        remote.os.package_type = "rpm"
        assert packaging.get_package_name('notthere', remote) is None

    def test_get_service_name_deb(self):
        remote = Mock()
        remote.os.package_type = "deb"
        assert packaging.get_service_name('httpd', remote) == 'apache2'

    def test_get_service_name_rpm(self):
        remote = Mock()
        remote.os.package_type = "rpm"
        assert packaging.get_service_name('httpd', remote) == 'httpd'

    def test_get_service_name_not_found(self):
        remote = Mock()
        remote.os.package_type = "rpm"
        assert packaging.get_service_name('notthere', remote) is None

    def test_install_package_deb(self):
        m_remote = Mock()
        m_remote.os.package_type = "deb"
        expected = [
            'DEBIAN_FRONTEND=noninteractive',
            'sudo',
            '-E',
            'apt-get',
            '-y',
            '--force-yes',
            'install',
            'apache2'
        ]
        packaging.install_package('apache2', m_remote)
        m_remote.run.assert_called_with(args=expected)

    def test_install_package_rpm(self):
        m_remote = Mock()
        m_remote.os.package_type = "rpm"
        expected = [
            'sudo',
            'yum',
            '-y',
            'install',
            'httpd'
        ]
        packaging.install_package('httpd', m_remote)
        m_remote.run.assert_called_with(args=expected)

    def test_remove_package_deb(self):
        m_remote = Mock()
        m_remote.os.package_type = "deb"
        expected = [
            'DEBIAN_FRONTEND=noninteractive',
            'sudo',
            '-E',
            'apt-get',
            '-y',
            'purge',
            'apache2'
        ]
        packaging.remove_package('apache2', m_remote)
        m_remote.run.assert_called_with(args=expected)

    def test_remove_package_rpm(self):
        m_remote = Mock()
        m_remote.os.package_type = "rpm"
        expected = [
            'sudo',
            'yum',
            '-y',
            'erase',
            'httpd'
        ]
        packaging.remove_package('httpd', m_remote)
        m_remote.run.assert_called_with(args=expected)

    def test_get_koji_package_name(self):
        build_info = dict(version="3.10.0", release="123.20.1")
        result = packaging.get_koji_package_name("kernel", build_info)
        assert result == "kernel-3.10.0-123.20.1.x86_64.rpm"

    @patch("teuthology.packaging.config")
    def test_get_kojiroot_base_url(self, m_config):
        m_config.kojiroot_url = "http://kojiroot.com"
        build_info = dict(
            package_name="kernel",
            version="3.10.0",
            release="123.20.1",
        )
        result = packaging.get_kojiroot_base_url(build_info)
        expected = "http://kojiroot.com/kernel/3.10.0/123.20.1/x86_64/"
        assert result == expected

    @patch("teuthology.packaging.config")
    def test_get_koji_build_info_success(self, m_config):
        m_config.kojihub_url = "http://kojihub.com"
        m_proc = Mock()
        expected = dict(foo="bar")
        m_proc.exitstatus = 0
        m_proc.stdout.getvalue.return_value = str(expected)
        m_remote = Mock()
        m_remote.run.return_value = m_proc
        result = packaging.get_koji_build_info(1, m_remote, dict())
        assert result == expected
        args, kwargs = m_remote.run.call_args
        expected_args = [
            'python', '-c',
            'import koji; '
            'hub = koji.ClientSession("http://kojihub.com"); '
            'print(hub.getBuild(1))',
        ]
        assert expected_args == kwargs['args']

    @patch("teuthology.packaging.config")
    def test_get_koji_build_info_fail(self, m_config):
        m_config.kojihub_url = "http://kojihub.com"
        m_proc = Mock()
        m_proc.exitstatus = 1
        m_remote = Mock()
        m_remote.run.return_value = m_proc
        m_ctx = Mock()
        m_ctx.summary = dict()
        with pytest.raises(RuntimeError):
            packaging.get_koji_build_info(1, m_remote, m_ctx)

    @patch("teuthology.packaging.config")
    def test_get_koji_task_result_success(self, m_config):
        m_config.kojihub_url = "http://kojihub.com"
        m_proc = Mock()
        expected = dict(foo="bar")
        m_proc.exitstatus = 0
        m_proc.stdout.getvalue.return_value = str(expected)
        m_remote = Mock()
        m_remote.run.return_value = m_proc
        result = packaging.get_koji_task_result(1, m_remote, dict())
        assert result == expected
        args, kwargs = m_remote.run.call_args
        expected_args = [
            'python', '-c',
            'import koji; '
            'hub = koji.ClientSession("http://kojihub.com"); '
            'print(hub.getTaskResult(1))',
        ]
        assert expected_args == kwargs['args']

    @patch("teuthology.packaging.config")
    def test_get_koji_task_result_fail(self, m_config):
        m_config.kojihub_url = "http://kojihub.com"
        m_proc = Mock()
        m_proc.exitstatus = 1
        m_remote = Mock()
        m_remote.run.return_value = m_proc
        m_ctx = Mock()
        m_ctx.summary = dict()
        with pytest.raises(RuntimeError):
            packaging.get_koji_task_result(1, m_remote, m_ctx)

    @patch("teuthology.packaging.config")
    def test_get_koji_task_rpm_info_success(self, m_config):
        m_config.koji_task_url = "http://kojihub.com/work"
        expected = dict(
            base_url="http://kojihub.com/work/tasks/6745/9666745/",
            version="4.1.0-0.rc2.git2.1.fc23.x86_64",
            rpm_name="kernel-4.1.0-0.rc2.git2.1.fc23.x86_64.rpm",
            package_name="kernel",
        )
        result = packaging.get_koji_task_rpm_info('kernel', KOJI_TASK_RPMS)
        assert expected == result

    @patch("teuthology.packaging.config")
    def test_get_koji_task_rpm_info_fail(self, m_config):
        m_config.koji_task_url = "http://kojihub.com/work"
        with pytest.raises(RuntimeError):
            packaging.get_koji_task_rpm_info('ceph', KOJI_TASK_RPMS)

    def test_get_package_version_deb_found(self):
        remote = Mock()
        remote.os.package_type = "deb"
        proc = Mock()
        proc.exitstatus = 0
        proc.stdout.getvalue.return_value = "2.2"
        remote.run.return_value = proc
        result = packaging.get_package_version(remote, "apache2")
        assert result == "2.2"

    def test_get_package_version_deb_command(self):
        remote = Mock()
        remote.os.package_type = "deb"
        packaging.get_package_version(remote, "apache2")
        args, kwargs = remote.run.call_args
        expected_args = ['dpkg-query', '-W', '-f', '${Version}', 'apache2']
        assert expected_args == kwargs['args']

    def test_get_package_version_rpm_found(self):
        remote = Mock()
        remote.os.package_type = "rpm"
        proc = Mock()
        proc.exitstatus = 0
        proc.stdout.getvalue.return_value = "2.2"
        remote.run.return_value = proc
        result = packaging.get_package_version(remote, "httpd")
        assert result == "2.2"

    def test_get_package_version_rpm_command(self):
        remote = Mock()
        remote.os.package_type = "rpm"
        packaging.get_package_version(remote, "httpd")
        args, kwargs = remote.run.call_args
        expected_args = ['rpm', '-q', 'httpd', '--qf', '%{VERSION}-%{RELEASE}']
        assert expected_args == kwargs['args']

    def test_get_package_version_not_found(self):
        remote = Mock()
        remote.os.package_type = "rpm"
        proc = Mock()
        proc.exitstatus = 1
        proc.stdout.getvalue.return_value = "not installed"
        remote.run.return_value = proc
        result = packaging.get_package_version(remote, "httpd")
        assert result is None

    def test_get_package_version_invalid_version(self):
        # this tests the possibility that the package is not found
        # but the exitstatus is still 0.  Not entirely sure we'll ever
        # hit this condition, but I want to test the codepath regardless
        remote = Mock()
        remote.os.package_type = "rpm"
        proc = Mock()
        proc.exitstatus = 0
        proc.stdout.getvalue.return_value = "not installed"
        remote.run.return_value = proc
        result = packaging.get_package_version(remote, "httpd")
        assert result is None

    @pytest.mark.parametrize("input, expected", KOJI_TASK_RPMS_MATRIX)
    def test_get_koji_task_result_package_name(self, input, expected):
        assert packaging._get_koji_task_result_package_name(input) == expected

    @patch("requests.get")
    def test_get_response_success(self, m_get):
        resp = Mock()
        resp.ok = True
        m_get.return_value = resp
        result = packaging._get_response("google.com")
        assert result == resp

    @patch("requests.get")
    def test_get_response_failed_wait(self, m_get):
        resp = Mock()
        resp.ok = False
        m_get.return_value = resp
        packaging._get_response("google.com", wait=True, sleep=1, tries=2)
        assert m_get.call_count == 2

    @patch("requests.get")
    def test_get_response_failed_no_wait(self, m_get):
        resp = Mock()
        resp.ok = False
        m_get.return_value = resp
        packaging._get_response("google.com", sleep=1, tries=2)
        assert m_get.call_count == 1

    @patch('teuthology.packaging.config')
    def test_get_builder_project_pulp(self, m_config):
        m_config.package_source = 'pulp'
        assert packaging.get_builder_project() is packaging.PulpProject


class TestBuilderProject(object):
    klass = None

    def setup_method(self):
        if self.klass is None:
            pytest.skip()

    def _get_remote(self, arch="x86_64", system_type="deb", distro="ubuntu",
                    codename="focal", version="20.04"):
        rem = Mock()
        rem.system_type = system_type
        rem.os.name = distro
        rem.os.codename = codename
        rem.os.version = version
        rem.arch = arch

        return rem

    def test_init_from_remote_base_url(self, expected=None):
        assert expected is not None
        rem = self._get_remote()
        ctx = dict(foo="bar")
        gp = self.klass("ceph", {}, ctx=ctx, remote=rem)
        result = gp.base_url
        assert result == expected

    def test_init_from_remote_base_url_debian(self, expected=None):
        assert expected is not None
        # remote.os.codename returns and empty string on debian
        rem = self._get_remote(distro="debian", codename='', version="7.1")
        ctx = dict(foo="bar")
        gp = self.klass("ceph", {}, ctx=ctx, remote=rem)
        result = gp.base_url
        assert result == expected

    def test_init_from_config_base_url(self, expected=None):
        assert expected is not None
        config = dict(
            os_type="ubuntu",
            os_version="20.04",
            sha1="sha1",
        )
        gp = self.klass("ceph", config)
        result = gp.base_url
        print(self.m_get.call_args_list)
        assert result == expected

    def test_init_from_config_branch_ref(self):
        config = dict(
            os_type="ubuntu",
            os_version="20.04",
            branch='jewel',
        )
        gp = self.klass("ceph", config)
        result = gp.uri_reference
        expected = 'ref/jewel'
        assert result == expected

    def test_init_from_config_tag_ref(self):
        config = dict(
            os_type="ubuntu",
            os_version="20.04",
            tag='v10.0.1',
        )
        gp = self.klass("ceph", config)
        result = gp.uri_reference
        expected = 'ref/v10.0.1'
        assert result == expected

    def test_init_from_config_tag_overrides_branch_ref(self, caplog):
        config = dict(
            os_type="ubuntu",
            os_version="20.04",
            branch='jewel',
            tag='v10.0.1',
        )
        gp = self.klass("ceph", config)
        result = gp.uri_reference
        expected = 'ref/v10.0.1'
        assert result == expected
        expected_log = 'More than one of ref, tag, branch, or sha1 supplied; using tag'
        assert expected_log in caplog.text
        return gp

    def test_init_from_config_branch_overrides_sha1(self, caplog):
        config = dict(
            os_type="ubuntu",
            os_version="20.04",
            branch='jewel',
            sha1='sha1',
        )
        gp = self.klass("ceph", config)
        result = gp.uri_reference
        expected = 'ref/jewel'
        assert result == expected
        expected_log = 'More than one of ref, tag, branch, or sha1 supplied; using branch'
        assert expected_log in caplog.text
        return gp

    REFERENCE_MATRIX = [
        ('the_ref', 'the_tag', 'the_branch', 'the_sha1', dict(ref='the_ref')),
        (None, 'the_tag', 'the_branch', 'the_sha1', dict(tag='the_tag')),
        (None, None, 'the_branch', 'the_sha1', dict(branch='the_branch')),
        (None, None, None, 'the_sha1', dict(sha1='the_sha1')),
        (None, None, 'the_branch', None, dict(branch='the_branch')),
    ]

    @pytest.mark.parametrize(
        "ref, tag, branch, sha1, expected",
        REFERENCE_MATRIX,
    )
    def test_choose_reference(self, ref, tag, branch, sha1, expected):
        config = dict(
            os_type='ubuntu',
            os_version='18.04',
        )
        if ref:
            config['ref'] = ref
        if tag:
            config['tag'] = tag
        if branch:
            config['branch'] = branch
        if sha1:
            config['sha1'] = sha1
        gp = self.klass("ceph", config)
        assert gp._choose_reference() == expected

    def test_get_package_version_found(self):
        rem = self._get_remote()
        ctx = dict(foo="bar")
        gp = self.klass("ceph", {}, ctx=ctx, remote=rem)
        assert gp.version == "0.90.0"

    @patch("teuthology.packaging._get_response")
    def test_get_package_version_not_found(self, m_get_response):
        rem = self._get_remote()
        ctx = dict(foo="bar")
        resp = Mock()
        resp.ok = False
        m_get_response.return_value = resp
        gp = self.klass("ceph", {}, ctx=ctx, remote=rem)
        with pytest.raises(VersionNotFoundError):
            gp.version

    def test_get_package_sha1_fetched_found(self):
        rem = self._get_remote()
        ctx = dict(foo="bar")
        gp = self.klass("ceph", {}, ctx=ctx, remote=rem)
        assert gp.sha1 == "the_sha1"

    def test_get_package_sha1_fetched_not_found(self):
        rem = self._get_remote()
        ctx = dict(foo="bar")
        gp = self.klass("ceph", {}, ctx=ctx, remote=rem)
        assert not gp.sha1

    DISTRO_MATRIX = [None] * 12

    @pytest.mark.parametrize(
        "matrix_index",
        range(len(DISTRO_MATRIX)),
    )
    def test_get_distro_remote(self, matrix_index):
        (distro, version, codename, expected) = \
            self.DISTRO_MATRIX[matrix_index]
        rem = self._get_remote(distro=distro, version=version,
                               codename=codename)
        ctx = dict(foo="bar")
        gp = self.klass("ceph", {}, ctx=ctx, remote=rem)
        assert gp.distro == expected

    DISTRO_MATRIX_NOVER = [
        ('rhel', None, None, 'centos8'),
        ('centos', None, None, 'centos8'),
        ('fedora', None, None, 'fedora25'),
        ('ubuntu', None, None, 'focal'),
        ('debian', None, None, 'jessie'),
    ]

    @pytest.mark.parametrize(
        "matrix_index",
        range(len(DISTRO_MATRIX) + len(DISTRO_MATRIX_NOVER)),
    )
    def test_get_distro_config(self, matrix_index):
        (distro, version, codename, expected) = \
            (self.DISTRO_MATRIX + self.DISTRO_MATRIX_NOVER)[matrix_index]
        config = dict(
            os_type=distro,
            os_version=version
        )
        gp = self.klass("ceph", config)
        assert gp.distro == expected

    DIST_RELEASE_MATRIX = [
        ('rhel', '7.0', None, 'el7'),
        ('centos', '6.5', None, 'el6'),
        ('centos', '7.0', None, 'el7'),
        ('centos', '7.1', None, 'el7'),
        ('centos', '8.1', None, 'el8'),
        ('fedora', '20', None, 'fc20'),
        ('debian', '7.0', None, 'debian'),
        ('debian', '7', None, 'debian'),
        ('debian', '7.1', None, 'debian'),
        ('ubuntu', '12.04', None, 'ubuntu'),
        ('ubuntu', '14.04', None, 'ubuntu'),
        ('ubuntu', '16.04', None, 'ubuntu'),
        ('ubuntu', '18.04', None, 'ubuntu'),
        ('ubuntu', '20.04', None, 'ubuntu'),
    ]

    @pytest.mark.parametrize(
        "matrix_index",
        range(len(DIST_RELEASE_MATRIX)),
    )
    def test_get_dist_release(self, matrix_index):
        (distro, version, codename, expected) = \
            (self.DIST_RELEASE_MATRIX)[matrix_index]
        rem = self._get_remote(distro=distro, version=version,
                               codename=codename)
        ctx = dict(foo="bar")
        gp = self.klass("ceph", {}, ctx=ctx, remote=rem)
        assert gp.dist_release == expected


class TestShamanProject(TestBuilderProject):
    klass = packaging.ShamanProject

    def setup_method(self):
        self.p_config = patch('teuthology.packaging.config')
        self.m_config = self.p_config.start()
        self.m_config.package_source = 'shaman'
        self.m_config.shaman = {'endpoint': 'https://shaman.ceph.com/api/'}
        self.p_get_config_value = \
            patch('teuthology.packaging._get_config_value_for_remote')
        self.m_get_config_value = self.p_get_config_value.start()
        self.m_get_config_value.return_value = None
        self.p_get = patch('requests.get')
        self.m_get = self.p_get.start()

    def teardown_method(self):
        self.p_config.stop()
        self.p_get_config_value.stop()
        self.p_get.stop()

    def test_init_from_remote_base_url(self):
        # Here, we really just need to make sure ShamanProject._search()
        # queries the right URL. So let's make _get_base_url() just pass that
        # URL through and test that value.
        def m_get_base_url(obj):
            obj._search()
            return self.m_get.call_args_list[0][0][0]
        with patch(
            'teuthology.packaging.ShamanProject._get_base_url',
            new=m_get_base_url,
        ):
            super(TestShamanProject, self)\
                .test_init_from_remote_base_url(
                    "https://shaman.ceph.com/api/search?status=ready"
                    "&project=ceph&flavor=default"
                    "&distros=ubuntu%2F20.04%2Fx86_64&ref=main"
                )

    def test_init_from_remote_base_url_debian(self):
        # Here, we really just need to make sure ShamanProject._search()
        # queries the right URL. So let's make _get_base_url() just pass that
        # URL through and test that value.
        def m_get_base_url(obj):
            obj._search()
            return self.m_get.call_args_list[0][0][0]
        with patch(
            'teuthology.packaging.ShamanProject._get_base_url',
            new=m_get_base_url,
        ):
            super(TestShamanProject, self)\
                .test_init_from_remote_base_url_debian(
                    "https://shaman.ceph.com/api/search?status=ready"
                    "&project=ceph&flavor=default"
                    "&distros=debian%2F7.1%2Fx86_64&ref=main"
                )

    def test_init_from_config_base_url(self):
        # Here, we really just need to make sure ShamanProject._search()
        # queries the right URL. So let's make _get_base_url() just pass that
        # URL through and test that value.
        def m_get_base_url(obj):
            obj._search()
            return self.m_get.call_args_list[0][0][0]
        with patch(
            'teuthology.packaging.ShamanProject._get_base_url',
            new=m_get_base_url,
        ):
            super(TestShamanProject, self).test_init_from_config_base_url(
                "https://shaman.ceph.com/api/search?status=ready&project=ceph" \
                "&flavor=default&distros=ubuntu%2F20.04%2Fx86_64&sha1=sha1"
            )

    @patch('teuthology.packaging.ShamanProject._get_package_sha1')
    def test_init_from_config_tag_ref(self, m_get_package_sha1):
        m_get_package_sha1.return_value = 'the_sha1'
        super(TestShamanProject, self).test_init_from_config_tag_ref()

    def test_init_from_config_tag_overrides_branch_ref(self, caplog):
        with patch(
            'teuthology.packaging.repo_utils.ls_remote',
        ) as m_ls_remote:
            m_ls_remote.return_value = 'sha1_from_my_tag'
            obj = super(TestShamanProject, self)\
                .test_init_from_config_tag_overrides_branch_ref(caplog)
            search_uri = obj._search_uri
        assert 'sha1=sha1_from_my_tag' in search_uri
        assert 'jewel' not in search_uri

    def test_init_from_config_branch_overrides_sha1(self, caplog):
        obj = super(TestShamanProject, self)\
            .test_init_from_config_branch_overrides_sha1(caplog)
        search_uri = obj._search_uri
        assert 'jewel' in search_uri
        assert 'sha1' not in search_uri

    def test_get_package_version_found(self):
        resp = Mock()
        resp.ok = True
        resp.json.return_value = [
            dict(
                sha1='the_sha1',
                extra=dict(package_manager_version='0.90.0'),
            )
        ]
        self.m_get.return_value = resp
        super(TestShamanProject, self)\
            .test_get_package_version_found()

    def test_get_package_sha1_fetched_found(self):
        resp = Mock()
        resp.ok = True
        resp.json.return_value = [dict(sha1='the_sha1')]
        self.m_get.return_value = resp
        super(TestShamanProject, self)\
            .test_get_package_sha1_fetched_found()

    @patch('teuthology.contextutil.time.sleep')
    def test_search_retries_connection_error(self, m_sleep):
        resp = Mock()
        self.m_get.side_effect = [
            packaging.requests.ConnectionError('Connection refused'),
            resp,
        ]
        obj = self.klass("ceph", {}, ctx=dict(foo="bar"),
                         remote=self._get_remote())
        assert obj._search() is resp
        assert self.m_get.call_count == 2

    @patch('teuthology.contextutil.time.sleep')
    def test_search_does_not_retry_client_error(self, m_sleep):
        resp = Mock()
        resp.raise_for_status.side_effect = packaging.requests.HTTPError(
            response=Mock(status_code=404))
        self.m_get.return_value = resp
        obj = self.klass("ceph", {}, ctx=dict(foo="bar"),
                         remote=self._get_remote())
        with pytest.raises(packaging.requests.HTTPError):
            obj._search()
        assert self.m_get.call_count == 1

    def test_get_package_sha1_fetched_not_found(self):
        resp = Mock()
        resp.json.return_value = []
        self.m_get.return_value = resp
        super(TestShamanProject, self)\
            .test_get_package_sha1_fetched_not_found()

    SHAMAN_SEARCH_RESPONSE = [
        {
            "status": "ready",
            "sha1": "534fc6d936bd506119f9e0921ff8cf8d47caa323",
            "extra": {
                "build_url": "https://jenkins.ceph.com/job/ceph-dev-build/ARCH=x86_64,AVAILABLE_ARCH=x86_64,AVAILABLE_DIST=centos8,DIST=centos8,MACHINE_SIZE=gigantic/48556/",
                "root_build_cause": "SCMTRIGGER",
                "version": "17.0.0-8856-g534fc6d9",
                "node_name": "172.21.2.7+braggi07",
                "job_name": "ceph-dev-build/ARCH=x86_64,AVAILABLE_ARCH=x86_64,AVAILABLE_DIST=centos8,DIST=centos8,MACHINE_SIZE=gigantic",
                "package_manager_version": "17.0.0-8856.g534fc6d9"
            },
            "url": "https://3.chacra.ceph.com/r/ceph/main/534fc6d936bd506119f9e0921ff8cf8d47caa323/centos/8/flavors/default/",
            "modified": "2021-11-06 21:40:40.669823",
            "distro_version": "8",
            "project": "ceph",
            "flavor": "default",
            "ref": "main",
            "chacra_url": "https://3.chacra.ceph.com/repos/ceph/main/534fc6d936bd506119f9e0921ff8cf8d47caa323/centos/8/flavors/default/",
            "archs": [
                "x86_64",
                "arm64",
                "source"
            ],
            "distro": "centos"
          }
    ]

    SHAMAN_BUILDS_RESPONSE = [
        {
            "status": "completed",
            "sha1": "534fc6d936bd506119f9e0921ff8cf8d47caa323",
            "distro_arch": "arm64",
            "started": "2021-11-06 20:20:15.121203",
            "completed": "2021-11-06 22:36:27.115950",
            "extra": {
                "node_name": "172.21.4.66+confusa04",
                "version": "17.0.0-8856-g534fc6d9",
                "build_user": "",
                "root_build_cause": "SCMTRIGGER",

                "job_name": "ceph-dev-build/ARCH=arm64,AVAILABLE_ARCH=arm64,AVAILABLE_DIST=centos8,DIST=centos8,MACHINE_SIZE=gigantic"
            },
            "modified": "2021-11-06 22:36:27.118043",
            "distro_version": "8",
            "project": "ceph",
            "url": "https://jenkins.ceph.com/job/ceph-dev-build/ARCH=arm64,AVAILABLE_ARCH=arm64,AVAILABLE_DIST=centos8,DIST=centos8,MACHINE_SIZE=gigantic/48556/",
            "log_url": "https://jenkins.ceph.com/job/ceph-dev-build/ARCH=arm64,AVAILABLE_ARCH=arm64,AVAILABLE_DIST=centos8,DIST=centos8,MACHINE_SIZE=gigantic/48556//consoleFull",
            "flavor": "default",
            "ref": "main",
            "distro": "centos"
        },
        {
            "status": "completed",
            "sha1": "534fc6d936bd506119f9e0921ff8cf8d47caa323",
            "distro_arch": "x86_64",
            "started": "2021-11-06 20:20:06.740692",
            "completed": "2021-11-06 21:43:51.711970",
            "extra": {
                "node_name": "172.21.2.7+braggi07",
                "version": "17.0.0-8856-g534fc6d9",
                "build_user": "",
                "root_build_cause": "SCMTRIGGER",
                "job_name": "ceph-dev-build/ARCH=x86_64,AVAILABLE_ARCH=x86_64,AVAILABLE_DIST=centos8,DIST=centos8,MACHINE_SIZE=gigantic"
            },
            "modified": "2021-11-06 21:43:51.713487",
            "distro_version": "8",
            "project": "ceph",
            "url": "https://jenkins.ceph.com/job/ceph-dev-build/ARCH=x86_64,AVAILABLE_ARCH=x86_64,AVAILABLE_DIST=centos8,DIST=centos8,MACHINE_SIZE=gigantic/48556/",
            "log_url": "https://jenkins.ceph.com/job/ceph-dev-build/ARCH=x86_64,AVAILABLE_ARCH=x86_64,AVAILABLE_DIST=centos8,DIST=centos8,MACHINE_SIZE=gigantic/48556//consoleFull",
            "flavor": "default",
            "ref": "main",
            "distro": "centos"
        }
    ]

    # A sha1 that was built both by the cve-pipeline (repos on Pulp; newest,
    # so shaman lists it first) and by the regular pipeline (repos on chacra).
    SHAMAN_SEARCH_RESPONSE_PULP_AND_CHACRA = [
        {
            "url": "https://pulp.front.sepia.ceph.com/pulp/content/repos/ceph/wip-cve-dryrun_tentacle/66f67bca/rocky/10/flavors/default/",
            "chacra_url": "https://pulp.front.sepia.ceph.com/pulp/api/v3/repositories/rpm/rpm/019fedb6-4793-72bd-895b-d0aa8effb7ad/",
            "ref": "wip-cve-dryrun_tentacle",
            "sha1": "66f67bca",
            "distro": "rocky",
            "distro_version": "10",
            "status": "ready",
            "flavor": "default",
            "project": "ceph",
            "archs": ["x86_64", "source"],
            "extra": {
                "version": "20.2.3-1-g66f67bca",
                "package_manager_version": "20.2.3-1.g66f67bca",
                "job_name": "cve-pipeline",
            },
        },
        {
            "url": "https://3.chacra.ceph.com/r/ceph/tentacle/66f67bca/rocky/10/flavors/default/",
            "chacra_url": "https://3.chacra.ceph.com/repos/ceph/tentacle/66f67bca/rocky/10/flavors/default/",
            "ref": "tentacle",
            "sha1": "66f67bca",
            "distro": "rocky",
            "distro_version": "10",
            "status": "ready",
            "flavor": "default",
            "project": "ceph",
            "archs": ["x86_64", "source"],
            "extra": {
                "version": "20.2.3-1-g66f67bca",
                "package_manager_version": "20.2.3-1.g66f67bca",
                "job_name": "ceph-dev-pipeline",
            },
        },
    ]

    def _builder_with_search_response(self, response):
        config = dict(
            os_type="rocky",
            os_version="10.1",
            sha1='66f67bca',
            arch='x86_64',
            flavor='default',
        )
        builder = self.klass("ceph", config)
        search_resp = Mock()
        search_resp.ok = True
        search_resp.url = 'https://shaman.ceph.com/api/search/?...'
        search_resp.json.return_value = response
        self.m_get.return_value = search_resp
        return builder

    def test_pulp_hosted_results_are_skipped(self):
        builder = self._builder_with_search_response(
            self.SHAMAN_SEARCH_RESPONSE_PULP_AND_CHACRA)
        # the chacra-hosted entry is used even though it is listed second
        assert builder.repo_url == \
            "https://3.chacra.ceph.com/repos/ceph/tentacle/66f67bca/rocky/10/flavors/default/repo"
        assert builder.base_url == \
            "https://3.chacra.ceph.com/r/ceph/tentacle/66f67bca/rocky/10/flavors/default/"
        assert builder.version == "20.2.3-1.g66f67bca"
        assert builder.sha1 == "66f67bca"
        assert not builder.pulp_only

    def test_pulp_only_results(self):
        builder = self._builder_with_search_response(
            self.SHAMAN_SEARCH_RESPONSE_PULP_AND_CHACRA[:1])
        assert builder.pulp_only
        assert not builder.build_complete
        with pytest.raises(packaging.VersionNotFoundError):
            builder.repo_url
        with pytest.raises(packaging.VersionNotFoundError):
            builder.version

    def test_no_results_not_pulp_only(self):
        builder = self._builder_with_search_response([])
        assert not builder.pulp_only
        with pytest.raises(packaging.VersionNotFoundError):
            builder.version

    def test_build_complete_success(self):
        config = dict(
            os_type="centos",
            os_version="8",
            branch='main',
            arch='x86_64',
            flavor='default',
        )
        builder = self.klass("ceph", config)

        search_resp = Mock()
        search_resp.ok = True
        search_resp.json.return_value = self.SHAMAN_SEARCH_RESPONSE
        self.m_get.return_value = search_resp
        # cause builder to call requests.get and cache search_resp
        builder.assert_result()

        build_resp = Mock()
        build_resp.ok = True
        self.m_get.return_value = build_resp

        # both archs completed, so x86_64 build is complete
        builds = build_resp.json.return_value = self.SHAMAN_BUILDS_RESPONSE
        assert builder.build_complete

        # mark the arm64 build failed, x86_64 should still be complete
        builds[0]['status'] = "failed"
        build_resp.json.return_value = builds
        assert builder.build_complete

        # mark the x86_64 build failed, should show incomplete
        builds[1]['status'] = "failed"
        build_resp.json.return_value = builds
        assert not builder.build_complete

        # mark the arm64 build complete again, x86_64 still incomplete
        builds[0]['status'] = "completed"
        build_resp.json.return_value = builds
        assert not builder.build_complete

    DISTRO_MATRIX = [
        ('rhel', '7.0', None, 'centos/7'),
        ('alma', '9.7', None, 'alma/9'),
        ('rocky', '9.7', None, 'rocky/9'),
        ('rocky', '10.1', None, 'rocky/10'),
        ('centos', '6.5', None, 'centos/6'),
        ('centos', '7.0', None, 'centos/7'),
        ('centos', '7.1', None, 'centos/7'),
        ('centos', '8.1', None, 'centos/8'),
        ('fedora', '20', None, 'fedora/20'),
        ('ubuntu', '14.04', 'trusty', 'ubuntu/14.04'),
        ('ubuntu', '14.04', None, 'ubuntu/14.04'),
        ('debian', '7.0', None, 'debian/7.0'),
        ('debian', '7', None, 'debian/7'),
        ('debian', '7.1', None, 'debian/7.1'),
        ('ubuntu', '12.04', None, 'ubuntu/12.04'),
        ('ubuntu', '14.04', None, 'ubuntu/14.04'),
        ('ubuntu', '16.04', None, 'ubuntu/16.04'),
        ('ubuntu', '18.04', None, 'ubuntu/18.04'),
        ('ubuntu', '20.04', None, 'ubuntu/20.04'),
        ('opensuse', '15.6', None, 'opensuse/15.6'),
        ('sle', '15.5', None, 'sle/15.5'),
    ]
    @pytest.mark.parametrize(
        "matrix_index",
        range(len(DISTRO_MATRIX)),
    )
    def test_get_distro_remote(self, matrix_index):
        super().test_get_distro_remote(matrix_index)

    DISTRO_MATRIX_NOVER = [
        ('rhel', None, None, 'centos/8'),
        ('centos', None, None, 'centos/9'),
        ('fedora', None, None, 'fedora/25'),
        ('ubuntu', None, None, 'ubuntu/22.04'),
        ('alma', None, None, 'alma/9'),
        ('rocky', None, None, 'rocky/9'),
    ]
    @pytest.mark.parametrize(
        "matrix_index",
        range(len(DISTRO_MATRIX) + len(DISTRO_MATRIX_NOVER)),
    )
    def test_get_distro_config(self, matrix_index):
        super().test_get_distro_config(matrix_index)


class TestPulpProject(TestBuilderProject):
    klass = packaging.PulpProject

    def setup_method(self):
        self.p_config = patch('teuthology.packaging.config')
        self.m_config = self.p_config.start()
        self.m_config.package_source = 'pulp'
        self.m_config.pulp = {
            'endpoint': 'https://pulp.example.com/pulp/api/v3/',
            'username': 'u',
            'password': 'p',
        }
        self.p_get_config_value = \
            patch('teuthology.packaging._get_config_value_for_remote')
        self.m_get_config_value = self.p_get_config_value.start()
        self.m_get_config_value.return_value = None
        self.p_get = patch('requests.get')
        self.m_get = self.p_get.start()

        resp = Mock()
        resp.ok = True
        resp.json.return_value = {
            'results': [{
                'base_url': 'dist/ceph/main/sha/centos/8/flavors/default/',
                'pulp_labels': {
                    'sha1': 'the_sha1',
                    'version': '0.90.0',
                },
            }],
        }
        self.m_get.return_value = resp

    def teardown_method(self):
        self.p_config.stop()
        self.p_get_config_value.stop()
        self.p_get.stop()

    def test_init_requires_pulp_credentials(self):
        self.m_config.pulp = {'username': '', 'password': 'p'}
        with pytest.raises(ValueError, match='Pulp username and password are required'):
            packaging.PulpProject('ceph', {}, ctx=dict(foo='bar'),
                                  remote=self._get_remote())

        self.m_config.pulp = {'username': 'u', 'password': ''}
        with pytest.raises(ValueError, match='Pulp username and password are required'):
            packaging.PulpProject('ceph', {}, ctx=dict(foo='bar'),
                                  remote=self._get_remote())

    def test_init_from_remote_base_url(self):
        def m_get_base_url(obj):
            obj._search()
            return self.m_get.call_args_list[0][0][0]
        with patch(
            'teuthology.packaging.PulpProject._get_base_url',
            new=m_get_base_url,
        ):
            super(TestPulpProject, self).test_init_from_remote_base_url(
                'https://pulp.example.com/pulp/api/v3/distributions/deb/apt',
            )

    def test_init_from_remote_base_url_debian(self):
        def m_get_base_url(obj):
            obj._search()
            return self.m_get.call_args_list[0][0][0]
        with patch(
            'teuthology.packaging.PulpProject._get_base_url',
            new=m_get_base_url,
        ):
            super(TestPulpProject, self).test_init_from_remote_base_url_debian(
                'https://pulp.example.com/pulp/api/v3/distributions/deb/apt',
            )

    def test_init_from_config_base_url(self):
        def m_get_base_url(obj):
            obj._search()
            return self.m_get.call_args_list[0][0][0]
        with patch(
            'teuthology.packaging.PulpProject._get_base_url',
            new=m_get_base_url,
        ):
            super(TestPulpProject, self).test_init_from_config_base_url(
                'https://pulp.example.com/pulp/api/v3/distributions/deb/apt',
            )

    @patch('teuthology.packaging.PulpProject._get_package_sha1')
    def test_init_from_config_tag_ref(self, m_get_package_sha1):
        m_get_package_sha1.return_value = 'the_sha1'
        super(TestPulpProject, self).test_init_from_config_tag_ref()

    def test_init_from_config_tag_overrides_branch_ref(self, caplog):
        obj = super(TestPulpProject, self)\
            .test_init_from_config_tag_overrides_branch_ref(caplog)
        obj._search()
        labels = self.m_get.call_args[1]['params']['pulp_label_select']
        assert 'tag=v10.0.1' in labels
        assert 'branch=jewel' not in labels

    def test_init_from_config_branch_overrides_sha1(self, caplog):
        obj = super(TestPulpProject, self)\
            .test_init_from_config_branch_overrides_sha1(caplog)
        obj._search()
        labels = self.m_get.call_args[1]['params']['pulp_label_select']
        assert 'branch=jewel' in labels
        assert 'sha1=sha1' not in labels

    @pytest.mark.parametrize(
        'os_type,os_version,codename,expected',
        [
            ('rocky', '9.7', None, 'distro_version=9'),
            ('rocky', '10.1', None, 'distro_version=10'),
            ('alma', '9.7', None, 'distro_version=9'),
            ('centos', '8.1', None, 'distro_version=8'),
            ('rhel', '7.0', None, 'distro_version=7'),
        ],
    )
    def test_search_uses_major_distro_version(
            self, os_type, os_version, codename, expected):
        config = dict(os_type=os_type, os_version=os_version)
        if codename:
            config['codename'] = codename
        gp = self.klass('ceph', config)
        gp._search()
        labels = self.m_get.call_args[1]['params']['pulp_label_select']
        assert expected in labels
        assert f'distro_version={os_version},' not in labels

    # deb distros search with the numeric version like shaman/chacra,
    # never the codename, even when the job config supplies a codename.
    @pytest.mark.parametrize(
        'os_version',
        ['20.04', 'focal'],
    )
    def test_search_uses_numeric_distro_version_for_deb(self, os_version):
        gp = self.klass('ceph', dict(os_type='ubuntu', os_version=os_version))
        gp._search()
        labels = self.m_get.call_args[1]['params']['pulp_label_select']
        assert 'distro_version=20.04,' in labels
        assert 'focal' not in labels

    def test_get_package_version_found(self):
        resp = Mock()
        resp.ok = True
        resp.json.return_value = {
            'results': [{
                'base_url': 'a/b/c/d',
                'pulp_labels': {'version': '0.90.0'},
            }],
        }
        self.m_get.return_value = resp
        super(TestPulpProject, self).test_get_package_version_found()

    def test_get_package_version_not_found(self):
        rem = self._get_remote()
        ctx = dict(foo="bar")
        resp = Mock()
        resp.ok = False
        self.m_get.return_value = resp
        gp = self.klass("ceph", {}, ctx=ctx, remote=rem)
        with pytest.raises(VersionNotFoundError):
            gp.version

    def test_result_multiple_uses_newest(self, caplog):
        # The same sha1 built under two branch names produces two
        # distributions with matching labels; the newest one wins.
        resp = Mock()
        resp.ok = True
        resp.json.return_value = {
            'results': [
                {
                    'name': 'dist-older',
                    'base_url': 'a/b/older/d',
                    'pulp_created': '2026-08-14T08:04:53.409169Z',
                    'pulp_labels': {'sha1': 'the_sha1', 'version': '0.90.0'},
                },
                {
                    'name': 'dist-newer',
                    'base_url': 'a/b/newer/d',
                    'pulp_created': '2026-08-14T13:40:53.710313Z',
                    'pulp_labels': {'sha1': 'the_sha1', 'version': '0.90.0'},
                },
            ],
        }
        self.m_get.return_value = resp
        gp = self.klass('ceph', dict(os_type='ubuntu', os_version='24.04'))
        assert gp._result['name'] == 'dist-newer'
        assert 'Multiple results found' in caplog.text

    def test_result_none_found(self):
        resp = Mock()
        resp.ok = True
        resp.json.return_value = {'results': []}
        self.m_get.return_value = resp
        gp = self.klass('ceph', dict(os_type='ubuntu', os_version='24.04'))
        with pytest.raises(VersionNotFoundError, match='No results found'):
            gp._result

    def test_get_package_sha1_fetched_found(self):
        resp = Mock()
        resp.ok = True
        resp.json.return_value = {
            'results': [{'base_url': 'a/b/c/d', 'pulp_labels': {'sha1': 'the_sha1'}}],
        }
        self.m_get.return_value = resp
        super(TestPulpProject, self).test_get_package_sha1_fetched_found()

    def test_get_package_sha1_fetched_not_found(self):
        resp = Mock()
        resp.ok = True
        resp.json.return_value = {
            'results': [{'base_url': 'a/b/c/d', 'pulp_labels': {}}],
        }
        self.m_get.return_value = resp
        super(TestPulpProject, self).test_get_package_sha1_fetched_not_found()

    DISTRO_MATRIX = [
        ('rhel', '7.0', None, 'centos/7'),
        ('alma', '9.7', None, 'alma/9'),
        ('rocky', '10.1', None, 'rocky/10'),
        ('centos', '8.1', None, 'centos/8'),
        ('fedora', '20', None, 'fedora/20'),
        ('ubuntu', '20.04', 'focal', 'ubuntu/20.04'),
    ]

    @pytest.mark.parametrize(
        "matrix_index",
        range(len(DISTRO_MATRIX)),
    )
    def test_get_distro_remote(self, matrix_index):
        super().test_get_distro_remote(matrix_index)

    DISTRO_MATRIX_NOVER = [
        ('rhel', None, None, 'centos/8'),
        ('centos', None, None, 'centos/9'),
        ('fedora', None, None, 'fedora/25'),
        ('ubuntu', None, None, 'ubuntu/22.04'),
        ('alma', None, None, 'alma/9'),
        ('rocky', None, None, 'rocky/9'),
    ]

    DISTRO_MATRIX_CONFIG = [
        ('rhel', '7.0', None, 'centos/7'),
        ('alma', '9.7', None, 'alma/9'),
        ('rocky', '10.1', None, 'rocky/10'),
        ('centos', '8.1', None, 'centos/8'),
        ('fedora', '20', None, 'fedora/20'),
        ('ubuntu', '20.04', None, 'ubuntu/20.04'),
    ]

    @pytest.mark.parametrize(
        "matrix_index",
        range(len(DISTRO_MATRIX_CONFIG) + len(DISTRO_MATRIX_NOVER)),
    )
    def test_get_distro_config(self, matrix_index):
        (distro, version, _, expected) = (
            self.DISTRO_MATRIX_CONFIG + self.DISTRO_MATRIX_NOVER
        )[matrix_index]
        config = dict(
            os_type=distro,
            os_version=version
        )
        gp = self.klass("ceph", config)
        assert gp.distro == expected

    def test_get_rpm_repo_content_uses_pulp_base_url(self):
        pulp_base = (
            'https://pulp.example.com/pulp/content/repos/ceph/tentacle/'
            'abc123/rocky/10/flavors/default'
        )
        rem = self._get_remote()
        with patch(
            'teuthology.packaging.PulpProject.base_url',
            new_callable=PropertyMock,
            return_value=pulp_base,
        ):
            gp = self.klass('ceph', {}, ctx=dict(foo='bar'), remote=rem)
            content = gp._get_rpm_repo_content()
        assert f'baseurl={pulp_base}/$basearch' in content
        assert f'baseurl={pulp_base}/noarch' in content
        assert f'baseurl={pulp_base}/SRPMS' in content
        assert 'chacra' not in content

    @patch('teuthology.packaging.sudo_write_file')
    def test_install_rpm_repo_writes_repo_file(self, m_sudo_write_file):
        pulp_base = (
            'https://pulp.example.com/pulp/content/repos/ceph/tentacle/'
            'abc123/rocky/10/flavors/default'
        )
        rem = self._get_remote()
        with patch(
            'teuthology.packaging.PulpProject.base_url',
            new_callable=PropertyMock,
            return_value=pulp_base,
        ):
            gp = self.klass('ceph', {}, ctx=dict(foo='bar'), remote=rem)
            gp._install_rpm_repo()
        m_sudo_write_file.assert_called_once()
        assert m_sudo_write_file.call_args[0][1] == '/etc/yum.repos.d/ceph.repo'
        assert pulp_base in m_sudo_write_file.call_args[0][2]

    def test_get_deb_repo_content_uses_pulp_distribution_url(self):
        pulp_dist = (
            'https://pulp.example.com/pulp/content/repos/ceph/tentacle/'
            'ff309bba/ubuntu/jammy/flavors/default/x86_64/'
        )
        rem = self._get_remote(distro='ubuntu', version='22.04', codename='jammy')
        with patch(
            'teuthology.packaging.PulpProject.repo_url',
            new_callable=PropertyMock,
            return_value=pulp_dist,
        ):
            gp = self.klass('ceph', {}, ctx=dict(foo='bar'), remote=rem)
            content = gp._get_deb_repo_content()
        assert content == (
            'deb [trusted=yes] '
            'https://pulp.example.com/pulp/content/repos/ceph/tentacle/'
            'ff309bba/ubuntu/jammy/flavors/default/x86_64/   default all\n'
        )

    @patch('teuthology.packaging.sudo_write_file')
    def test_install_deb_repo_writes_sources_list(self, m_sudo_write_file):
        pulp_dist = (
            'https://pulp.example.com/pulp/content/repos/ceph/tentacle/'
            'ff309bba/ubuntu/jammy/flavors/default/x86_64/'
        )
        rem = self._get_remote(distro='ubuntu', version='22.04', codename='jammy')
        with patch(
            'teuthology.packaging.PulpProject.repo_url',
            new_callable=PropertyMock,
            return_value=pulp_dist,
        ):
            gp = self.klass('ceph', {}, ctx=dict(foo='bar'), remote=rem)
            gp._install_deb_repo()
        m_sudo_write_file.assert_called_once()
        assert m_sudo_write_file.call_args[0][1] == '/etc/apt/sources.list.d/ceph.list'
        assert '[trusted=yes]' in m_sudo_write_file.call_args[0][2]
        assert '/x86_64/   default all' in m_sudo_write_file.call_args[0][2]
