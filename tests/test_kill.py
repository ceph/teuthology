from unittest.mock import patch

from teuthology.kill import find_targets, remove_beanstalk_jobs
from tests.fake_beanstalkd import FakeBeanstalkd


class TestFindTargets(object):
    """ Tests for teuthology.kill.find_targets """

    @patch('teuthology.kill.report.ResultsReporter.get_jobs')
    def test_missing_run_find_targets(self, m_get_jobs):
        m_get_jobs.return_value = [] 
        run_targets = find_targets("run-name")
        assert run_targets == {}
    
    @patch('teuthology.kill.report.ResultsReporter.get_jobs')
    def test_missing_job_find_targets(self, m_get_jobs):
        m_get_jobs.return_value = {} 
        job_targets = find_targets("run-name", "3")
        assert job_targets == {}

    @patch('teuthology.kill.report.ResultsReporter.get_jobs')
    def test_missing_run_targets_find_targets(self, m_get_jobs):
        m_get_jobs.return_value = [{"targets": None, "status": "waiting"}] 
        run_targets = find_targets("run-name")
        assert run_targets == {}
    
    @patch('teuthology.kill.report.ResultsReporter.get_jobs')
    def test_missing_job_targets_find_targets(self, m_get_jobs):
        m_get_jobs.return_value = {"targets": None} 
        job_targets = find_targets("run-name", "3")
        assert job_targets == {}

    @patch('teuthology.kill.report.ResultsReporter.get_jobs')
    def test_run_find_targets(self, m_get_jobs):
        m_get_jobs.return_value = [{"targets": {"node1": ""}, "status": "running"}]
        run_targets = find_targets("run-name")
        assert run_targets == {"node1": ""}
        m_get_jobs.return_value = [{"targets": {"node1": ""}}]
        run_targets = find_targets("run-name")
        assert run_targets == {}

    @patch('teuthology.kill.report.ResultsReporter.get_jobs')
    def test_job_find_targets(self, m_get_jobs):
        m_get_jobs.return_value = {"targets": {"node1": ""}}
        job_targets = find_targets("run-name", "3")
        assert job_targets == {"node1": ""}


class TestRemoveBeanstalkJobs(object):
    """ Tests for teuthology.kill.remove_beanstalk_jobs """

    def remove(self, server, run_name, tube='trial'):
        with patch('teuthology.kill.config') as m_config, \
                patch('teuthology.kill.beanstalk.connect', return_value=server):
            m_config.queue_host = 'localhost'
            m_config.queue_port = 11300
            remove_beanstalk_jobs(run_name, tube)

    def test_removes_every_job_in_run(self):
        server = FakeBeanstalkd()
        server.add_job('run', 70)
        other = server.add_job('run-2', 100)
        server.add_job('run', 200)
        self.remove(server, 'run')
        assert list(server.jobs) == [other]

    def test_removes_only_job_in_queue(self):
        server = FakeBeanstalkd()
        server.add_job('run')
        self.remove(server, 'run')
        assert not server.jobs

    def test_keeps_started_job(self):
        server = FakeBeanstalkd()
        started = server.add_job('run', state='buried')
        server.add_job('run')
        self.remove(server, 'run')
        assert list(server.jobs) == [started]

    def test_multi_tube(self):
        server = FakeBeanstalkd()
        server.add_job('run', tube='multi')
        self.remove(server, 'run', 'smithi,mira')
        assert not server.jobs

    def test_empty_queue(self):
        server = FakeBeanstalkd()
        self.remove(server, 'run')
        assert 'put' not in server.commands
