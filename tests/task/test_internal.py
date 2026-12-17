from unittest.mock import Mock

import pytest

from teuthology.config import FakeNamespace
from teuthology.exceptions import CommandFailedError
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

    def _stale_and_clean_procs(self):
        stale, clean = Mock(), Mock()
        stale.wait.side_effect = CommandFailedError('test ! -e', 1)
        self.ctx.cluster = Mock()
        self.ctx.cluster.run.return_value = [stale, clean]
        return stale, clean

    def test_check_conflict_stale_fails_by_default(self):
        stale, clean = self._stale_and_clean_procs()
        with pytest.raises(RuntimeError):
            internal.check_conflict(self.ctx, None)
        stale.remote.run.assert_not_called()
        clean.remote.run.assert_not_called()

    def test_check_conflict_clean_stale_testdir(self):
        self.ctx.config = {'clean_stale_testdir': True}
        stale, clean = self._stale_and_clean_procs()
        internal.check_conflict(self.ctx, None)
        stale.remote.run.assert_called_once_with(
            args=['sudo', 'rm', '-rf', '--one-file-system', '--',
                  '/home/ubuntu/cephtest'],
        )
        clean.remote.run.assert_not_called()

    def test_check_conflict_clean_failure_fails_job(self):
        self.ctx.config = {'clean_stale_testdir': True}
        stale, _ = self._stale_and_clean_procs()
        stale.remote.run.side_effect = CommandFailedError('rm', 1)
        with pytest.raises(CommandFailedError):
            internal.check_conflict(self.ctx, None)
