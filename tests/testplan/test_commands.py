import itertools
import os

import pytest
import yaml

from mock import DEFAULT, patch

from scripts.testplan import main
from teuthology.config import config
from teuthology.exceptions import ScheduleFailError
from teuthology.suite.run import Run

SUITE_DIR = os.path.dirname(__file__)
PLANS_DIR = os.path.join(SUITE_DIR, 'qa', 'testplans')
SMOKE = os.path.join(PLANS_DIR, 'smoke.yaml')


class TestValidate:
    def test_file(self, capsys):
        assert main(['validate', SMOKE]) == 0
        assert capsys.readouterr().out == f"{SMOKE}: OK, 3 runs\n"

    def test_name_needs_suite_dir(self, capsys):
        assert main(['validate', 'smoke']) == 1
        assert "pass --suite-dir" in capsys.readouterr().err

    def test_name_with_suite_dir(self, capsys):
        assert main(['validate', '--suite-dir', SUITE_DIR, 'smoke']) == 0
        assert "smoke.yaml: OK, 3 runs" in capsys.readouterr().out

    def test_unknown_name(self, capsys):
        assert main(['validate', '--suite-dir', SUITE_DIR, 'nope']) == 1
        err = capsys.readouterr().err
        assert "no testplan named 'nope'" in err
        assert "broken, empty-filter, smoke" in err

    def test_yml_rejected(self, capsys):
        assert main(['validate', 'plan.yml']) == 1
        assert ".yaml extension" in capsys.readouterr().err

    def test_invalid_plan(self, capsys):
        path = os.path.join(PLANS_DIR, 'broken.yaml')
        assert main(['validate', SMOKE, path]) == 1
        out, err = capsys.readouterr()
        assert out == f"{SMOKE}: OK, 3 runs\n"
        assert err.startswith(f"{path}:4: runs[0].machine_type: ")

    def test_missing_suite(self, capsys, tmp_path):
        path = tmp_path / 'missing.yaml'
        path.write_text("name: x\nruns:\n- suite: alpha\n- suite: gamma/one\n")
        assert main(['validate', '--suite-dir', SUITE_DIR, str(path)]) == 1
        assert capsys.readouterr().err.startswith(
            f"{path}:4: runs[1].suite: suite 'gamma/one' not found in ")

    def test_jobs(self, capsys):
        assert main(['validate', '--suite-dir', SUITE_DIR, '--jobs',
                     'smoke']) == 0
        assert "smoke.yaml: OK, 3 runs, 5 jobs" in capsys.readouterr().out

    def test_jobs_require_suite_dir(self, capsys):
        assert main(['validate', '--jobs', SMOKE]) == 1
        assert "require --suite-dir" in capsys.readouterr().err

    def test_no_jobs_is_warning(self, capsys):
        assert main(['validate', '--suite-dir', SUITE_DIR, '--jobs',
                     'empty-filter']) == 0
        out, err = capsys.readouterr()
        assert "OK, 1 runs, 0 jobs" in out
        assert "empty-filter.yaml:3: runs[0]: warning: no jobs" in err

    def test_no_jobs_is_error_when_strict(self, capsys):
        assert main(['validate', '--suite-dir', SUITE_DIR, '--strict',
                     'empty-filter']) == 1
        out, err = capsys.readouterr()
        assert out == ""
        assert "empty-filter.yaml:3: runs[0]: error: no jobs" in err


def test_list(capsys):
    assert main(['list', '--suite-dir', SUITE_DIR]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "broken        (invalid; see 'teuthology-testplan validate')",
        "empty-filter  ",
        "smoke         Small plan used by the testplan tests.",
    ]


def test_show(capsys):
    assert main(['show', '--suite-dir', SUITE_DIR, 'smoke']) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"smoke: {SMOKE}"
    assert out[2:] == [
        "  Small plan used by the testplan tests.",
        "  Second line of the description.",
        "  runs[0]: alpha, 2 jobs",
        "    limit: 10  (from defaults)",
        "    filter: x",
        "  runs[1] (second): alpha, 2 jobs",
        "    seed: 42",
        "    limit: 10  (from defaults)",
        "    filter_out: x",
        "  runs[2]: beta, 1 jobs",
        "    limit: 10  (from defaults)",
        "    distro: ubuntu",
        "    distro_version: 22.04",
        "  total: 5 jobs",
        "  (Job counts are estimates: they can't account for missing "
        "packages, jobs excluded by arch at scheduling time, or seeds and "
        "subsets chosen at random when scheduling. Random subsets are "
        "counted as piece 0.)",
    ]


def test_show_random_subset(capsys, tmp_path):
    # A random subset is counted as piece 0
    path = tmp_path / 'random.yaml'
    path.write_text(
        "name: x\nruns:\n"
        "- suite: alpha\n  subset: random/2\n"
        "- suite: alpha\n  subset: 0/2\n  label: fixed\n")
    assert main(['show', '--suite-dir', SUITE_DIR, str(path)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[2:6] == [
        "  runs[0]: alpha, 4 jobs",
        "    subset: random/2",
        "  runs[1] (fixed): alpha, 4 jobs",
        "    subset: 0/2",
    ]


def test_suite_that_fails_to_build(capsys, tmp_path):
    suite = tmp_path / 'qa' / 'suites' / 'bad'
    suite.mkdir(parents=True)
    (suite / 'x.yaml').write_text("tasks: [\n")
    plan_file = tmp_path / 'plan.yaml'
    plan_file.write_text("name: x\nruns:\n- suite: alpha\n- suite: bad\n")
    (tmp_path / 'qa' / 'suites' / 'alpha').symlink_to(
        os.path.join(SUITE_DIR, 'qa', 'suites', 'alpha'))
    assert main(['validate', '--suite-dir', str(tmp_path), '--jobs',
                 str(plan_file)]) == 1
    assert capsys.readouterr().err.startswith(
        f"{plan_file}:4: runs[1]: could not build suite 'bad': ")


class TestRun:
    @pytest.fixture
    def mocks(self):
        hashes = (f'hash{i}' for i in itertools.count())
        with patch.multiple(
            'teuthology.suite.util',
            fetch_repos=DEFAULT,
            teuthology_schedule=DEFAULT,
            get_arch=lambda x: 'x86_64',
            get_gitbuilder_hash=DEFAULT,
            git_ls_remote=lambda *args: next(hashes),
            git_branch_exists=lambda *args: True,
            package_version_for_hash=DEFAULT,
        ) as m:
            config.suite_verify_ceph_hash = False
            yield m

    def run(self, *extra):
        return main(['run', '--suite-dir', SUITE_DIR, '--machine-type',
                     'smithi', '--owner', 'tester', *extra, 'smoke'])

    @staticmethod
    def scheduled(m_schedule):
        """Return (run name, job yaml or marker) for each schedule call."""
        result = []
        for call in m_schedule.call_args_list:
            args = call.kwargs['args']
            name = args[args.index('--name') + 1]
            if '--first-in-suite' in args:
                result.append((name, 'first'))
            elif '--last-in-suite' in args:
                result.append((name, 'last'))
            else:
                job = yaml.safe_load(call.kwargs['stdin'])
                job['description'] = args[args.index('--description') + 1]
                result.append((name, job))
        return result

    def test_run(self, mocks):
        assert self.run() == 0
        scheduled = self.scheduled(mocks['teuthology_schedule'])
        names = list(dict.fromkeys(name for name, _ in scheduled))
        assert len(names) == 3
        stamp = names[0].split('-')[1:3]
        for name in names:
            assert name.split('-')[1:3] == stamp
        assert names[0].startswith('tester-')
        # alpha appears twice, so both alpha runs get a suffix; beta doesn't
        assert '-alpha.0-' in names[0]
        assert '-alpha.second-' in names[1]
        assert '-beta-' in names[2]

        jobs = [(name, job) for name, job in scheduled
                if isinstance(job, dict)]
        assert len(jobs) == 5
        # Every run tests the same ceph and teuthology revisions
        assert len({(job['sha1'], job['teuthology_sha1'])
                    for _, job in jobs}) == 1
        by_run = {}
        for name, job in jobs:
            by_run.setdefault(name, []).append(job)
        alpha0, alpha1, beta = (by_run[n] for n in names)
        assert all('a/x' in j['description'] for j in alpha0)
        assert not any('a/x' in j['description'] for j in alpha1)
        assert alpha1[0]['seed'] == 42
        assert beta[0]['os_type'] == 'ubuntu'
        assert beta[0]['os_version'] == '22.04'
        assert alpha0[0]['testplan']['name'] == 'smoke'
        assert alpha0[0]['testplan']['run'] == 0
        assert 'label' not in alpha0[0]['testplan']
        assert alpha1[0]['testplan']['label'] == 'second'
        assert len(alpha1[0]['testplan']['sha256']) == 64

        for name in names:
            markers = [job for n, job in scheduled
                       if n == name and isinstance(job, str)]
            assert markers == ['first', 'last']

    def test_random_subset(self, mocks, tmp_path, caplog):
        path = tmp_path / 'random.yaml'
        path.write_text(
            "name: x\nruns:\n- suite: alpha\n  subset: random/2\n")
        with patch('teuthology.testplan.random.randrange',
                   return_value=1) as m_randrange:
            assert main(['run', '--suite-dir', SUITE_DIR, '--machine-type',
                         'smithi', str(path)]) == 0
        m_randrange.assert_called_once_with(2)
        assert "Using random subset=1/2 for runs[0]" in caplog.text
        jobs = [job for _, job in
                self.scheduled(mocks['teuthology_schedule'])
                if isinstance(job, dict)]
        assert jobs
        assert {job['subset'] for job in jobs} == {'1/2'}

    def test_job_threshold_applies_to_whole_plan(self, mocks):
        with pytest.raises(ScheduleFailError) as exc:
            self.run('--job-threshold', '4')
        assert "Unable to schedule 5 jobs" in str(exc.value)
        mocks['teuthology_schedule'].assert_not_called()

    def test_missing_packages_schedule_nothing(self, mocks):
        config.suite_verify_ceph_hash = True
        # Only the last run (beta, on ubuntu) is missing packages
        mocks['package_version_for_hash'].side_effect = (
            lambda sha1, flavor, os_type, *args:
            None if os_type == 'ubuntu' else '1.0')
        with pytest.raises(ScheduleFailError) as exc:
            self.run()
        assert "-beta-" in str(exc.value)
        mocks['teuthology_schedule'].assert_not_called()

    @pytest.mark.parametrize('extra', [
        ['--newest', '3', '-S', 'abc123'],
        ['-S', 'abc123', '--newest', '3'],
        ['--newest', '-1'],
        ['--newest', 'x'],
    ])
    def test_newest_bad_args(self, mocks, extra):
        with pytest.raises(SystemExit):
            self.run(*extra)

    @staticmethod
    def jobs_of(m_schedule):
        return [job for _, job in TestRun.scheduled(m_schedule)
                if isinstance(job, dict)]

    @pytest.fixture
    def newest(self, mocks):
        """
        The ceph branch tip is 'main-sha'; its parents are p1, p2, p3.
        Packages exist except for (sha1, os_type) pairs in the yielded set.
        """
        config.suite_verify_ceph_hash = True
        missing = set()
        mocks['package_version_for_hash'].side_effect = (
            lambda sha1, flavor, os_type, *args:
            None if (sha1, os_type) in missing
            or (sha1, None) in missing else '1.0')
        with patch('teuthology.suite.util.git_ls_remote',
                   lambda url, branch, *args: f'{branch}-sha'), \
                patch('teuthology.suite.util.find_git_parents',
                      return_value=['p1', 'p2', 'p3']) as m_parents:
            mocks['find_git_parents'] = m_parents
            yield missing

    def test_newest_tip_has_packages(self, mocks, newest):
        assert self.run('--newest', '3') == 0
        mocks['find_git_parents'].assert_not_called()
        jobs = self.jobs_of(mocks['teuthology_schedule'])
        assert len(jobs) == 5
        assert {j['sha1'] for j in jobs} == {'main-sha'}

    def test_newest_backtracks_for_whole_plan(self, mocks, newest, caplog):
        # Only the beta run (on ubuntu) lacks packages at the tip and at p1
        newest.update({('main-sha', 'ubuntu'), ('p1', 'ubuntu')})
        assert self.run('--newest', '3') == 0
        mocks['find_git_parents'].assert_called_once()
        assert mocks['find_git_parents'].call_args.args[1:] == (
            'main-sha', 3)
        jobs = self.jobs_of(mocks['teuthology_schedule'])
        assert len(jobs) == 5
        # Every run tests the same, older, build
        assert {j['sha1'] for j in jobs} == {'p2'}
        assert "backtracked 2 commits to p2" in caplog.text

    def test_newest_reads_plan_at_chosen_sha1(self, mocks, newest,
                                              tmp_path):
        # At p1, the plan only has the beta run
        p1_dir = tmp_path / 'p1'
        (p1_dir / 'qa' / 'testplans').mkdir(parents=True)
        (p1_dir / 'qa' / 'suites').symlink_to(
            os.path.join(SUITE_DIR, 'qa', 'suites'))
        (p1_dir / 'qa' / 'testplans' / 'smoke.yaml').write_text(
            "name: smoke\nruns:\n- suite: beta\n")
        mocks['fetch_repos'].side_effect = (
            lambda branch, commit, **kwargs:
            str(p1_dir) if commit == 'p1' else SUITE_DIR)
        newest.add(('main-sha', None))
        assert main(['run', '--machine-type', 'smithi',
                     '--ceph-repo', 'https://example.com/ceph.git',
                     '--suite-repo', 'https://example.com/ceph.git',
                     '--newest', '2', 'smoke']) == 0
        commits = [call.kwargs['commit']
                   for call in mocks['fetch_repos'].call_args_list]
        assert commits[0] == 'main-sha'
        assert set(commits) == {'main-sha', 'p1'}
        scheduled = self.scheduled(mocks['teuthology_schedule'])
        names = list(dict.fromkeys(name for name, _ in scheduled))
        assert len(names) == 1 and '-beta-' in names[0]
        jobs = self.jobs_of(mocks['teuthology_schedule'])
        assert {(j['sha1'], j['suite_sha1']) for j in jobs} == {('p1', 'p1')}

    def test_newest_separate_suite_repo(self, mocks, newest):
        mocks['fetch_repos'].return_value = SUITE_DIR
        newest.add(('main-sha', None))
        assert main(['run', '--machine-type', 'smithi',
                     '--ceph-repo', 'https://example.com/ceph.git',
                     '--suite-repo', 'https://example.com/ceph-qa-suite.git',
                     '--newest', '2', 'smoke']) == 0
        commits = {call.kwargs['commit']
                   for call in mocks['fetch_repos'].call_args_list}
        assert commits == {'main-sha'}
        jobs = self.jobs_of(mocks['teuthology_schedule'])
        assert len(jobs) == 5
        assert {(j['sha1'], j['suite_sha1']) for j in jobs} == {
            ('p1', 'main-sha')}

    def test_newest_all_candidates_fail(self, mocks, newest):
        newest.update({(sha1, 'ubuntu')
                       for sha1 in ('main-sha', 'p1', 'p2', 'p3')})
        with pytest.raises(ScheduleFailError) as exc:
            self.run('--newest', '3')
        assert "raise --newest" in str(exc.value)
        mocks['teuthology_schedule'].assert_not_called()

    def test_newest_no_parents_found(self, mocks, newest):
        newest.add(('main-sha', 'ubuntu'))
        mocks['find_git_parents'].return_value = []
        with pytest.raises(ScheduleFailError) as exc:
            self.run('--newest', '3')
        assert "found only 0 of 3 parent commits" in str(exc.value)
        mocks['teuthology_schedule'].assert_not_called()

    def test_newest_zero_does_not_backtrack(self, mocks, newest):
        newest.add(('main-sha', 'ubuntu'))
        with pytest.raises(ScheduleFailError) as exc:
            self.run('--newest', '0')
        assert "packages that don't exist" in str(exc.value)
        mocks['find_git_parents'].assert_not_called()
        mocks['teuthology_schedule'].assert_not_called()

    def test_newest_not_passed_to_suite_runs(self, mocks, newest):
        newest.add(('main-sha', 'ubuntu'))
        with patch('teuthology.testplan.Run', wraps=Run) as m_run:
            assert self.run('--newest', '3') == 0
        assert {call.args[0].newest for call in m_run.call_args_list} == {0}

    @pytest.mark.parametrize('flag', [
        ['-k', 'testing'], ['--kernel', 'testing'],
        ['-f', 'debug'], ['--flavor', 'debug'],
    ])
    def test_flavor_and_kernel_not_offered(self, mocks, flag):
        # They're set in the plan instead
        with pytest.raises(SystemExit):
            self.run(*flag)

    def test_flavor_and_kernel_default(self, mocks):
        assert self.run() == 0
        scheduled = self.scheduled(mocks['teuthology_schedule'])
        names = list(dict.fromkeys(name for name, _ in scheduled))
        assert all('-main-distro-default-' in name for name in names)
        jobs = [job for _, job in scheduled if isinstance(job, dict)]
        assert {job['flavor'] for job in jobs} == {'default'}
        assert {job['kernel']['sha1'] for job in jobs} == {'distro'}
        assert mocks['get_gitbuilder_hash'].call_count == 0

    def test_flavor_and_kernel_per_run(self, mocks, tmp_path):
        mocks['get_gitbuilder_hash'].side_effect = (
            lambda project, branch, *args, **kwargs: f'{project}-{branch}')
        path = tmp_path / 'plan.yaml'
        path.write_text(
            "name: x\n"
            "defaults:\n  flavor: debug\n  kernel: testing\n"
            "runs:\n"
            "- suite: alpha\n  filter: x\n"
            "- suite: alpha\n  filter: y\n  flavor: default\n"
            "  kernel: none\n"
            "- suite: beta\n  kernel: distro\n")
        assert main(['run', '--suite-dir', SUITE_DIR, '--machine-type',
                     'smithi', '--owner', 'tester', str(path)]) == 0
        scheduled = self.scheduled(mocks['teuthology_schedule'])
        names = list(dict.fromkeys(name for name, _ in scheduled))
        assert len(names) == 3
        assert '-alpha.0-main-testing-debug-' in names[0]
        assert '-alpha.1-main-none-default-' in names[1]
        assert '-beta-main-distro-debug-' in names[2]
        by_run = {}
        for name, job in scheduled:
            if isinstance(job, dict):
                by_run.setdefault(name, []).append(job)
        first, second, third = (by_run[n] for n in names)
        assert {j['flavor'] for j in first} == {'debug'}
        assert {j['kernel']['branch'] for j in first} == {'testing'}
        assert {j['kernel']['sha1'] for j in first} == {'kernel-testing'}
        assert {j['flavor'] for j in second} == {'default'}
        assert not any('kernel' in j for j in second)
        assert {j['flavor'] for j in third} == {'debug'}
        assert {j['kernel']['sha1'] for j in third} == {'distro'}
        # Every run still tests the same ceph and teuthology revisions
        jobs = first + second + third
        assert len({(j['sha1'], j['teuthology_sha1']) for j in jobs}) == 1

    def test_fetched_suite_repo(self, mocks):
        mocks['fetch_repos'].return_value = SUITE_DIR
        with patch('teuthology.suite.util.git_ls_remote',
                   lambda url, branch, *args: f'{branch}-sha'):
            assert main(['run', '--machine-type', 'smithi', '-c', 'wip-x',
                         'smoke']) == 0
        commits = {call.kwargs['commit']
                   for call in mocks['fetch_repos'].call_args_list}
        assert commits == {'wip-x-sha'}
        jobs = [job for _, job in
                self.scheduled(mocks['teuthology_schedule'])
                if isinstance(job, dict)]
        assert len(jobs) == 5
        assert {(j['sha1'], j['suite_sha1'], j['suite_branch'])
                for j in jobs} == {('wip-x-sha', 'wip-x-sha', 'wip-x')}

    @pytest.mark.parametrize('suite_repo, expected', [
        # The suite is in the ceph repo: use the commit being tested
        ('https://example.com/ceph.git', 'abc123'),
        ('https://example.com/ceph/', 'abc123'),
        # A separate suite repo: use the tip of its branch
        ('https://example.com/ceph-qa-suite.git', 'main-sha'),
    ])
    def test_sha1_picks_suite_commit(self, mocks, suite_repo, expected):
        mocks['fetch_repos'].return_value = SUITE_DIR
        with patch('teuthology.suite.util.git_ls_remote',
                   lambda url, branch, *args: f'{branch}-sha'):
            assert main(['run', '--machine-type', 'smithi',
                         '--ceph-repo', 'https://example.com/ceph.git',
                         '--suite-repo', suite_repo,
                         '-S', 'abc123', '--validate-sha1', 'false',
                         'smoke']) == 0
        commits = {call.kwargs['commit']
                   for call in mocks['fetch_repos'].call_args_list}
        assert commits == {expected}
        jobs = [job for _, job in
                self.scheduled(mocks['teuthology_schedule'])
                if isinstance(job, dict)]
        assert {(j['sha1'], j['suite_sha1']) for j in jobs} == {
            ('abc123', expected)}

    def test_sha1_with_suite_sha1(self, mocks):
        mocks['fetch_repos'].return_value = SUITE_DIR
        assert main(['run', '--machine-type', 'smithi', '-S', 'abc123',
                     '--suite-sha1', 'def456', '--validate-sha1', 'false',
                     'smoke']) == 0
        commits = {call.kwargs['commit']
                   for call in mocks['fetch_repos'].call_args_list}
        assert commits == {'def456'}

    def test_suite_branch_moved(self, mocks):
        mocks['fetch_repos'].return_value = SUITE_DIR
        suite_hashes = iter(['old', 'new'])

        def ls_remote(url, branch, *args):
            if 'ceph-qa-suite' in url:
                return next(suite_hashes)
            return f'{branch}-sha'

        with patch('teuthology.suite.util.git_ls_remote', ls_remote):
            with pytest.raises(ScheduleFailError) as exc:
                main(['run', '--machine-type', 'smithi', '--suite-repo',
                      'https://example.com/ceph-qa-suite.git', 'smoke'])
        assert "moved from old to new" in str(exc.value)
        mocks['teuthology_schedule'].assert_not_called()

    def test_invalid_plan_schedules_nothing(self, mocks, capsys):
        path = os.path.join(PLANS_DIR, 'broken.yaml')
        assert main(['run', '--suite-dir', SUITE_DIR, path]) == 1
        assert "machine_type" in capsys.readouterr().err
        mocks['teuthology_schedule'].assert_not_called()


def test_run_conf_flavor_and_kernel():
    from scripts.testplan import parse_args
    from teuthology.testplan import plan as plan_mod, run_conf
    p = plan_mod.loads(
        "name: x\ndefaults:\n  kernel: testing\nruns:\n"
        "- suite: alpha\n"
        "- suite: beta\n  flavor: debug\n  kernel: none\n", 'x.yaml')
    args = parse_args(['run', '--suite-dir', SUITE_DIR, '--machine-type',
                       'smithi', 'x.yaml'])
    first, second = (
        run_conf(args, p, run, 'stamp', None, {})
        for run in p.resolved_runs())
    assert (first.flavor, first.kernel_branch) == ('default', 'testing')
    assert (second.flavor, second.kernel_branch) == ('debug', 'none')

    p = plan_mod.loads("name: x\nruns:\n- suite: alpha\n", 'x.yaml')
    (run,) = p.resolved_runs()
    conf = run_conf(args, p, run, 'stamp', None, {})
    assert (conf.flavor, conf.kernel_branch) == ('default', 'distro')
