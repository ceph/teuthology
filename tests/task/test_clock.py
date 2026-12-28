from mock import patch
from pytest import raises

from teuthology.config import FakeNamespace
from teuthology.orchestra.cluster import Cluster
from teuthology.orchestra.remote import Remote
from teuthology.task import clock


class TestClock(object):
    def setup_method(self):
        self.ctx = FakeNamespace()
        self.ctx.cluster = Cluster()
        self.ctx.cluster.add(Remote('user@remote1'), ['role1'])
        patches = [
            patch.object(clock, 'filter_out_containers', lambda c: c),
            patch.object(Cluster, 'run'),
            patch.object(clock.run, 'wait'),
        ]
        for p in patches:
            p.start()
        self.patches = patches
        self.wait = clock.run.wait

    def teardown_method(self):
        for p in self.patches:
            p.stop()

    def test_final_check_failure_is_ignored(self):
        # The final ntpq/chronyc listing has died in teardown on a gevent
        # AssertionError while copying a remote's output
        self.wait.side_effect = [None, AssertionError(0, True, None, True)]
        with clock.task(self.ctx, {}):
            pass
        assert self.wait.call_count == 2

    def test_check_failures_are_ignored(self):
        self.wait.side_effect = RuntimeError('Semaphore released too many times')
        with clock.check(self.ctx, {}):
            pass
        assert self.wait.call_count == 2

    def test_sync_failure_still_raises(self):
        self.wait.side_effect = RuntimeError('sync failed')
        with raises(RuntimeError):
            with clock.task(self.ctx, {}):
                pass
