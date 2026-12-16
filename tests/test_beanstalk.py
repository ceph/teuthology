from unittest.mock import patch

import pytest

from teuthology import beanstalk
from tests.fake_beanstalkd import FakeBeanstalkd


@pytest.fixture
def server():
    return FakeBeanstalkd()


@pytest.fixture(autouse=True)
def small_batches():
    with patch.object(beanstalk, 'SCAN_BATCH_SIZE', 3):
        yield


@pytest.fixture
def m_delete_jobs():
    with patch('teuthology.beanstalk.report.try_delete_jobs') as m:
        yield m


class TestReadyJobs:
    def test_priority_order(self, server):
        ids = [server.add_job('run', pri) for pri in (200, 70, 100, 70, 150)]
        assert beanstalk.ready_job_ids(server, 'trial') == \
            [ids[1], ids[3], ids[2], ids[4], ids[0]]

    def test_only_ready_jobs_in_tube(self, server):
        server.add_job('run', state='buried')
        server.add_job('run', state='reserved')
        server.add_job('run', state='delayed')
        server.add_job('run', tube='other')
        job_id = server.add_job('run')
        jobs = list(beanstalk.ready_jobs(server, 'trial'))
        assert [job.jid for job in jobs] == [job_id]

    def test_finds_oldest_and_newest(self, server):
        oldest = server.add_job('run')
        server.next_id = 1000
        newest = server.add_job('run')
        assert beanstalk.ready_job_ids(server, 'trial') == [oldest, newest]

    def test_stops_when_all_found(self, server):
        server.next_id = 1000
        server.add_job('run')
        beanstalk.ready_job_ids(server, 'trial')
        assert server.commands.count('stats-job') == 3

    def test_job_released_during_scan(self, server):
        old = server.add_job('run', state='reserved')
        server.next_id = 1000
        new = server.add_job('run')

        def release(command, args):
            if command == 'stats-job':
                server.jobs[old]['state'] = 'ready'

        server.on_command = release
        assert beanstalk.ready_job_ids(server, 'trial') == [old, new]

    def test_job_gone_before_peek(self, server):
        gone = server.add_job('run')
        kept = server.add_job('run')
        jobs = beanstalk.ready_jobs(server, 'trial')

        def remove(command, args):
            if command == 'peek':
                server.jobs.pop(gone, None)

        server.on_command = remove
        assert [job.jid for job in jobs] == [kept]

    def test_probe_job_is_deleted(self, server):
        job_id = server.add_job('run')
        assert beanstalk.newest_job_id(server) > job_id
        assert list(server.jobs) == [job_id]


class TestDeleteReadyJob:
    def test_ready(self, server):
        job_id = server.add_job('run')
        assert beanstalk.delete_ready_job(server.peek(job_id))
        assert not server.jobs

    @pytest.mark.parametrize('state', ['buried', 'reserved'])
    def test_started(self, server, state):
        job_id = server.add_job('run')
        job = server.peek(job_id)
        server.jobs[job_id]['state'] = state
        assert not beanstalk.delete_ready_job(job)
        assert job_id in server.jobs

    def test_gone(self, server):
        job = server.peek(server.add_job('run'))
        server.jobs.clear()
        assert not beanstalk.delete_ready_job(job)


class TestWalkJobs:
    def test_empty(self, server):
        beanstalk.walk_jobs(server, 'trial', beanstalk.JobPrinter())
        assert server.commands == ['stats-tube']

    def test_job_printer(self, server, capsys):
        server.add_job('low', 200)
        server.add_job('high', 70)
        beanstalk.walk_jobs(server, 'trial', beanstalk.JobPrinter())
        assert capsys.readouterr().out.splitlines() == [
            'Job:    1 priority:   70 high/2',
            'Job:    2 priority:  200 low/1',
        ]

    def test_run_printer(self, server, capsys):
        for name, pri in [('b', 200), ('a', 70), ('b', 100), ('a', 300)]:
            server.add_job(name, pri)
        beanstalk.walk_jobs(server, 'trial', beanstalk.RunPrinter())
        assert capsys.readouterr().out.splitlines() == ['a', 'b']

    def test_pattern(self, server):
        server.add_job('one')
        two = server.add_job('two')
        processor = beanstalk.JobProcessor()
        beanstalk.walk_jobs(server, 'trial', processor, pattern='tw')
        assert list(processor.jobs) == [str(two)]

    def test_deleter(self, server, m_delete_jobs):
        mine = server.add_job('my-run')
        other = server.add_job('other')
        beanstalk.walk_jobs(server, 'trial', beanstalk.JobDeleter('my-'))
        assert list(server.jobs) == [other]
        m_delete_jobs.assert_called_once_with('my-run', str(mine))

    def test_deleter_skips_started_job(self, server, m_delete_jobs):
        job_id = server.add_job('my-run')

        def start(command, args):
            if command == 'peek':
                server.jobs[job_id]['state'] = 'buried'

        server.on_command = start
        beanstalk.walk_jobs(server, 'trial', beanstalk.JobDeleter('my-'))
        assert job_id in server.jobs
        m_delete_jobs.assert_not_called()
