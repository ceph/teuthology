import logging
import unittest.mock as mock
import os
import os.path
from pytest import raises, mark
import re
import shutil
import subprocess
import tempfile
from packaging.version import parse

from teuthology.exceptions import BranchNotFoundError, CommitNotFoundError, GitError
from teuthology import repo_utils
from teuthology import parallel
repo_utils.log.setLevel(logging.WARNING)


class TestRepoUtils(object):

    @classmethod
    def setup_class(cls):
        cls.temp_path = tempfile.mkdtemp(prefix='test_repo-')
        cls.dest_path = cls.temp_path + '/empty_dest'
        cls.src_path = cls.temp_path + '/empty_src'

        if 'TEST_ONLINE' in os.environ:
            cls.repo_url = 'https://github.com/ceph/empty.git'
            cls.commit = '71245d8e454a06a38a00bff09d8f19607c72e8bf'
        else:
            cls.repo_url = 'file://' + cls.src_path
            cls.commit = None

        cls.git_version = parse(cls.get_system_git_version())

    @classmethod
    def teardown_class(cls):
        shutil.rmtree(cls.temp_path)

    @classmethod
    def get_system_git_version(cls):
        # parsing following patterns
        # 1) git version 2.45.2
        # 2) git version 2.39.3 (Apple Git-146)
        git_version = subprocess.check_output(('git', 'version')).decode()
        m = re.match(r"git version (?P<ver>\d+.\d+.\d+) ?", git_version)
        return m['ver']

    def setup_method(self, method):
        # In git 2.28.0, the --initial-branch flag was added.
        if self.git_version >= parse("2.28.0"):
            subprocess.check_call(
                ('git', 'init', '--initial-branch', 'main', self.src_path)
            )
        else:
            subprocess.check_call(('git', 'init', self.src_path))
            subprocess.check_call(
                ('git', 'checkout', '-b', 'main'),
                cwd=self.src_path,
            )
        proc = subprocess.Popen(
            ('git', 'config', 'user.email', 'test@ceph.com'),
            cwd=self.src_path,
            stdout=subprocess.PIPE,
        )
        assert proc.wait() == 0
        proc = subprocess.Popen(
            ('git', 'config', 'user.name', 'Test User'),
            cwd=self.src_path,
            stdout=subprocess.PIPE,
        )
        assert proc.wait() == 0
        proc = subprocess.Popen(
            ('git', 'commit', '--allow-empty', '--allow-empty-message',
             '--no-edit'),
            cwd=self.src_path,
            stdout=subprocess.PIPE,
        )
        assert proc.wait() == 0
        if not self.commit:
            result = subprocess.check_output(
                'git rev-parse HEAD',
                shell=True,
                cwd=self.src_path,
            ).split()
            assert result
            self.commit = result[0].decode()

    def teardown_method(self, method):
        shutil.rmtree(self.src_path, ignore_errors=True)
        shutil.rmtree(self.dest_path, ignore_errors=True)

    def test_clone_repo_existing_branch(self):
        repo_utils.clone_repo(self.repo_url, self.dest_path, 'main', self.commit)
        assert os.path.exists(self.dest_path)

    def test_clone_repo_non_existing_branch(self):
        with raises(BranchNotFoundError):
            repo_utils.clone_repo(self.repo_url, self.dest_path, 'nobranch', self.commit)
        assert not os.path.exists(self.dest_path)

    def test_fetch_no_repo(self):
        fake_dest_path = self.temp_path + '/not_a_repo'
        assert not os.path.exists(fake_dest_path)
        with raises(OSError):
            repo_utils.fetch(fake_dest_path)
        assert not os.path.exists(fake_dest_path)

    def test_fetch_noop(self):
        repo_utils.clone_repo(self.repo_url, self.dest_path, 'main', self.commit)
        repo_utils.fetch(self.dest_path)
        assert os.path.exists(self.dest_path)

    def test_fetch_branch_no_repo(self):
        fake_dest_path = self.temp_path + '/not_a_repo'
        assert not os.path.exists(fake_dest_path)
        with raises(OSError):
            repo_utils.fetch_branch(fake_dest_path, 'main')
        assert not os.path.exists(fake_dest_path)

    def test_fetch_branch_fake_branch(self):
        repo_utils.clone_repo(self.repo_url, self.dest_path, 'main', self.commit)
        with raises(BranchNotFoundError):
            repo_utils.fetch_branch(self.dest_path, 'nobranch')

    @mark.parametrize('git_str',
                      ["fatal: couldn't find remote ref",
                       "fatal: Couldn't find remote ref"])
    @mock.patch('subprocess.Popen')
    def test_fetch_branch_different_git_versions(self, mock_popen, git_str):
        """
        Newer git versions return a lower case string
        See: https://github.com/git/git/commit/0b9c3afdbfb629363
        """
        branch_name = 'nobranch'
        process_mock = mock.Mock()
        attrs = {
            'wait.return_value': 1,
            'stdout.read.return_value': f"{git_str} {branch_name}".encode(),
        }
        process_mock.configure_mock(**attrs)
        mock_popen.return_value = process_mock
        with raises(BranchNotFoundError):
            repo_utils.fetch_branch('', branch_name)

    def test_enforce_existing_branch(self):
        repo_utils.enforce_repo_state(self.repo_url, self.dest_path,
                                      'main')
        assert os.path.exists(self.dest_path)

    def test_enforce_existing_commit(self):
        import logging
        logging.getLogger().info(subprocess.check_output("git branch", shell=True, cwd=self.src_path))
        repo_utils.enforce_repo_state(self.repo_url, self.dest_path,
                                      'main', self.commit)
        assert os.path.exists(self.dest_path)

    def test_enforce_non_existing_branch(self):
        with raises(BranchNotFoundError):
            repo_utils.enforce_repo_state(self.repo_url, self.dest_path,
                                          'blah', self.commit)
        assert not os.path.exists(self.dest_path)

    def test_enforce_non_existing_commit(self):
        with raises(CommitNotFoundError):
            repo_utils.enforce_repo_state(self.repo_url, self.dest_path,
                                          'main', 'c69e90807d222c1719c45c8c758bf6fac3d985f1')
        assert not os.path.exists(self.dest_path)

    def test_enforce_multiple_calls_same_branch(self):
        repo_utils.enforce_repo_state(self.repo_url, self.dest_path,
                                      'main', self.commit)
        assert os.path.exists(self.dest_path)
        repo_utils.enforce_repo_state(self.repo_url, self.dest_path,
                                      'main', self.commit)
        assert os.path.exists(self.dest_path)
        repo_utils.enforce_repo_state(self.repo_url, self.dest_path,
                                      'main', self.commit)
        assert os.path.exists(self.dest_path)

    def test_enforce_multiple_calls_different_branches(self):
        with raises(BranchNotFoundError):
            repo_utils.enforce_repo_state(self.repo_url, self.dest_path,
                                          'blah1')
        assert not os.path.exists(self.dest_path)
        repo_utils.enforce_repo_state(self.repo_url, self.dest_path,
                                      'main', self.commit)
        assert os.path.exists(self.dest_path)
        repo_utils.enforce_repo_state(self.repo_url, self.dest_path,
                                      'main', self.commit)
        assert os.path.exists(self.dest_path)
        with raises(BranchNotFoundError):
            repo_utils.enforce_repo_state(self.repo_url, self.dest_path,
                                          'blah2')
        assert not os.path.exists(self.dest_path)
        repo_utils.enforce_repo_state(self.repo_url, self.dest_path,
                                      'main', self.commit)
        assert os.path.exists(self.dest_path)

    def test_enforce_invalid_branch(self):
        with raises(ValueError):
            repo_utils.enforce_repo_state(self.repo_url, self.dest_path, 'a b', self.commit)

    def test_enforce_worktree_picks_up_new_commits(self):
        bare_path = self.temp_path + '/bare_clone'
        try:
            repo_utils.enforce_repo_state(self.repo_url, self.dest_path, 'main',
                                          dest_clone=bare_path)
            assert os.path.exists(self.dest_path)

            subprocess.check_call(
                ('git', 'commit', '--allow-empty', '--allow-empty-message',
                 '--no-edit'),
                cwd=self.src_path,
                stdout=subprocess.DEVNULL,
            )
            expected = subprocess.check_output(
                ('git', 'rev-parse', 'HEAD'),
                cwd=self.src_path,
            ).decode().strip()

            repo_utils.enforce_repo_state(self.repo_url, self.dest_path, 'main',
                                          dest_clone=bare_path)
            actual = subprocess.check_output(
                ('git', 'rev-parse', 'HEAD'),
                cwd=self.dest_path,
            ).decode().strip()
            assert actual == expected
        finally:
            shutil.rmtree(bare_path, ignore_errors=True)
            shutil.rmtree(bare_path + '.lock', ignore_errors=True)

    def test_enforce_worktree_recreated_when_bare_repo_replaced(self):
        # Simulate a cleanup job removing the bare repo while the worktree
        # created from it survives: the worktree's .git file then points at
        # a worktrees/ entry that no longer exists.
        bare_path = self.temp_path + '/bare_clone'
        try:
            repo_utils.enforce_repo_state(self.repo_url, self.dest_path, 'main',
                                          dest_clone=bare_path)
            assert os.path.exists(self.dest_path)
            shutil.rmtree(bare_path)

            repo_utils.enforce_repo_state(self.repo_url, self.dest_path, 'main',
                                          dest_clone=bare_path)
            expected = subprocess.check_output(
                ('git', 'rev-parse', 'HEAD'),
                cwd=self.src_path,
            ).decode().strip()
            actual = subprocess.check_output(
                ('git', 'rev-parse', 'HEAD'),
                cwd=self.dest_path,
            ).decode().strip()
            assert actual == expected
        finally:
            shutil.rmtree(bare_path, ignore_errors=True)
            shutil.rmtree(bare_path + '.lock', ignore_errors=True)

    def _src_base(self):
        # keep commit_exists() away from the real ~/src
        return mock.patch.object(
            repo_utils, 'config', mock.Mock(src_base_path=self.temp_path))

    def test_commit_exists(self):
        with self._src_base():
            assert repo_utils.commit_exists(self.repo_url, self.commit) is True

    def test_commit_exists_not_found(self):
        with self._src_base():
            assert repo_utils.commit_exists(
                self.repo_url,
                'c69e90807d222c1719c45c8c758bf6fac3d985f1') is False

    def test_commit_exists_in_local_clone(self):
        local_clone = os.path.join(
            self.temp_path, repo_utils.url_to_dirname(self.repo_url))
        subprocess.check_call(
            ('git', 'clone', '-q', '--bare', self.repo_url, local_clone))
        try:
            # the remote must not be asked
            with self._src_base(), mock.patch.object(
                    repo_utils, 'run_subprocess', side_effect=AssertionError):
                assert repo_utils.commit_exists(
                    self.repo_url, self.commit) is True
        finally:
            shutil.rmtree(local_clone)

    @mock.patch('teuthology.repo_utils.time.sleep')
    def test_commit_exists_remote_error(self, m_sleep):
        with self._src_base(), raises(GitError) as exc:
            repo_utils.commit_exists(
                'file://' + self.temp_path + '/no_such_repo', self.commit,
                attempts=3)
        assert 'could not check' in str(exc.value)
        assert m_sleep.call_count == 2

    def test_commit_exists_needs_full_sha1(self):
        with self._src_base(), raises(GitError):
            repo_utils.commit_exists(self.repo_url, self.commit[:12])
        with self._src_base(), raises(GitError):
            repo_utils.commit_exists(self.repo_url, 'main')

    def test_simultaneous_access(self):
        count = 5
        with parallel.parallel() as p:
            for i in range(count):
                p.spawn(repo_utils.enforce_repo_state, self.repo_url,
                        self.dest_path, 'main', self.commit)
            for result in p:
                assert result is None

    def test_simultaneous_access_different_branches(self):
        branches = [('main', self.commit),  ('main', self.commit), ('nobranch', 'nocommit'),
                    ('nobranch', 'nocommit'), ('main', self.commit), ('nobranch', 'nocommit')]

        with parallel.parallel() as p:
            for branch, commit in branches:
                if branch == 'main':
                    p.spawn(repo_utils.enforce_repo_state, self.repo_url,
                            self.dest_path, branch, commit)
                else:
                    dest_path = self.dest_path + '_' + branch

                    def func():
                        repo_utils.enforce_repo_state(
                            self.repo_url, dest_path,
                            branch, commit)
                    p.spawn(
                        raises,
                        BranchNotFoundError,
                        func,
                    )
            for result in p:
                pass

    URLS_AND_DIRNAMES = [
        ('git@git.ceph.com/ceph-qa-suite.git', 'git.ceph.com_ceph-qa-suite'),
        ('git://git.ceph.com/ceph-qa-suite.git', 'git.ceph.com_ceph-qa-suite'),
        ('https://github.com/ceph/ceph', 'github.com_ceph_ceph'),
        ('https://github.com/liewegas/ceph.git', 'github.com_liewegas_ceph'),
        ('file:///my/dir/has/ceph.git', 'my_dir_has_ceph'),
    ]

    @mark.parametrize("input_, expected", URLS_AND_DIRNAMES)
    def test_url_to_dirname(self, input_, expected):
        assert repo_utils.url_to_dirname(input_) == expected

    def test_current_branch(self):
        repo_utils.clone_repo(self.repo_url, self.dest_path, 'main', self.commit)
        assert repo_utils.current_branch(self.dest_path) == "main"
