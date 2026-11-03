import gzip
import os

from unittest.mock import Mock, patch

from teuthology.config import FakeNamespace
from teuthology.orchestra.opsys import DEFAULT_OS_TYPE, DEFAULT_OS_VERSION
from teuthology.task import internal


class TestInternal(object):
    def setup_method(self):
        self.ctx = FakeNamespace()
        self.ctx.config = dict()

    def test_buildpackages_prep(self):
        #
        # no buildpackages nor install tasks
        #
        self.ctx.config = { 'tasks': [] }
        assert internal.buildpackages_prep(self.ctx,
                                           self.ctx.config) == internal.BUILDPACKAGES_NOTHING
        #
        # make the buildpackages tasks the first to run
        #
        self.ctx.config = {
            'tasks': [ { 'atask': None },
                       { 'internal.buildpackages_prep': None },
                       { 'btask': None },
                       { 'install': None },
                       { 'buildpackages': None } ],
        }
        assert internal.buildpackages_prep(self.ctx,
                                           self.ctx.config) == internal.BUILDPACKAGES_FIRST
        assert self.ctx.config == {
            'tasks': [ { 'atask': None },
                       { 'internal.buildpackages_prep': None },
                       { 'buildpackages': None },
                       { 'btask': None },
                       { 'install': None } ],
        }
        #
        # the buildpackages task already the first task to run
        #
        assert internal.buildpackages_prep(self.ctx,
                                           self.ctx.config) == internal.BUILDPACKAGES_OK
        #
        # no buildpackages task
        #
        self.ctx.config = {
            'tasks': [ { 'install': None } ],
        }
        assert internal.buildpackages_prep(self.ctx,
                                           self.ctx.config) == internal.BUILDPACKAGES_NOTHING
        #
        # no install task: the buildpackages task must be removed
        #
        self.ctx.config = {
            'tasks': [ { 'buildpackages': None } ],
        }
        assert internal.buildpackages_prep(self.ctx,
                                           self.ctx.config) == internal.BUILDPACKAGES_REMOVED
        assert self.ctx.config == {'tasks': []}

    @patch('teuthology.task.internal.CORE_HEADER_SIZE', 1024)
    @patch('teuthology.task.internal.subprocess.Popen')
    def test_fetch_binaries_compressed_core(self, m_popen, tmp_path):
        core_dir = tmp_path / 'coredump'
        core_dir.mkdir()
        core = core_dir / '1.2.core.gz'
        with gzip.open(core, 'wb') as f:
            f.write(b'x' * 1024 * 1024)
        unpacked_sizes = []

        def fake_file(args, **kwargs):
            if args[1] == str(core):
                out = b'1.2.core.gz: gzip compressed data'
            else:
                unpacked_sizes.append(os.path.getsize(args[1]))
                out = b"ELF 64-bit LSB core file, from 'ceph-osd -f -i 1'"
            return Mock(communicate=Mock(return_value=(out, None)))

        m_popen.side_effect = fake_file
        remote = Mock(system_type='deb')
        remote.sh.return_value = '/usr/bin/ceph-osd\n'

        internal.fetch_binaries_for_coredumps(str(tmp_path), remote)

        assert unpacked_sizes == [1024]
        remote.sh.assert_called_once_with(['which', 'ceph-osd'])
        remote._sftp_get_file.assert_called_once_with(
            '/usr/bin/ceph-osd', str(core_dir / 'ceph-osd'))

    @patch("teuthology.task.internal.packaging.get_builder_project")
    def test_check_packages_default_os(self, m_get_builder_project):
        self.ctx.os_type = None
        self.ctx.os_version = None
        self.ctx.config = {'tasks': [], 'sha1': 'abc123'}
        internal.check_packages(self.ctx, self.ctx.config)
        project, job_config = m_get_builder_project.return_value.call_args.args
        assert job_config['os_type'] == DEFAULT_OS_TYPE
        assert job_config['os_version'] == DEFAULT_OS_VERSION[DEFAULT_OS_TYPE]
        assert 'os_type' not in self.ctx.config

    @patch("teuthology.task.internal.packaging.get_builder_project")
    def test_check_packages_job_os(self, m_get_builder_project):
        self.ctx.os_type = None
        self.ctx.os_version = None
        self.ctx.config = {'tasks': [], 'sha1': 'abc123',
                           'os_type': 'centos', 'os_version': '9.stream'}
        internal.check_packages(self.ctx, self.ctx.config)
        project, job_config = m_get_builder_project.return_value.call_args.args
        assert job_config['os_type'] == 'centos'
        assert job_config['os_version'] == '9.stream'
