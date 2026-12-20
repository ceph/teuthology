# this file is responsible for submitting tests into the queue
# by generating combinations of facets found in
# https://github.com/ceph/ceph-qa-suite.git

import logging
import os
import random
import sys
import time

from collections.abc import Iterable

import teuthology
from teuthology.config import config, YamlConfig
from teuthology.report import ResultsReporter
from teuthology.results import UNFINISHED_STATUSES

from teuthology.suite.run import Run
from teuthology.suite.util import schedule_fail
from teuthology.util.strtobool import strtobool

log = logging.getLogger(__name__)


def normalize_tags(value: str | Iterable[str] | None) -> list[str]:
    """
    Normalize --tag / config input.

    Accepts a comma-separated string or an iterable of strings. Tag values are
    lowercased to match teuthology-suite argument handling.

    :param value: Tag string(s) from the CLI or config, or ``None`` if omitted.
    :returns: List of tags — non-empty strings in lowercase.
    :rtype: list[str]

    ``[]`` means no usable tags remained after normalization (omitted input, or
    only whitespace and comma separators). If the user passed ``--tag`` but
    normalization yields ``[]``, that is invalid; omitting ``--tag`` is not.
    """
    if not value:
        return []
    if isinstance(value, str):
        parts = value.split(',')
    else:
        parts = []
        for item in value:
            parts.extend(str(item).split(','))
    return [str(t).strip().lower() for t in parts if str(t).strip()]


def override_arg_defaults(name, default, env=os.environ):
    env_arg = {
        '--ceph-repo'         : 'TEUTH_CEPH_REPO',
        '--suite-repo'        : 'TEUTH_SUITE_REPO',
        '--ceph-branch'       : 'TEUTH_CEPH_BRANCH',
        '--suite-branch'      : 'TEUTH_SUITE_BRANCH',
    }
    if name in env_arg and env_arg[name] in env.keys():
        variable = env_arg[name]
        value = env[variable]
        log.debug("Default value for '{arg}' is overridden "
                  "from environment with: {val}"
                  .format(arg=name, val=value))
        return value
    else:
        return default


def process_args(args):
    conf = YamlConfig()
    rename_args = {
        'ceph': 'ceph_branch',
        'sha1': 'ceph_sha1',
        'kernel': 'kernel_branch',
        '<config_yaml>': 'base_yaml_paths',
        'filter': 'filter_in',
    }
    for (key, value) in args.items():
        # Translate --foo-bar to foo_bar
        key = key.lstrip('--').replace('-', '_')
        # Rename the key if necessary
        key = rename_args.get(key) or key
        if key == 'suite_branch':
            value = value or override_arg_defaults('--suite-branch', None)
        if key == 'tag':
            tags = normalize_tags(value)
            if value and not tags:
                schedule_fail(
                    "--tag was given but no valid tag values remain "
                    "(use non-empty labels; comma-separated list)",
                    dry_run=args.get('--dry-run', False),
                )
            value = tags
        if key == 'suite' and value is not None:
            value = normalize_suite_name(value)
        if key == 'suite_relpath' and value is None:
            value = ''
        elif key in ('limit', 'priority', 'num', 'newest', 'seed', 'job_threshold'):
            value = int(value)
        elif key == 'subset' and value is not None:
            # take input string '2/3' and turn into (2, 3)
            value = tuple(map(int, value.split('/')))
        elif key == 'expire' and value is None:
            # Skip empty 'expire' values
            continue
        elif key in ('filter_all', 'filter_in', 'filter_out', 'rerun_statuses'):
            if not value:
                value = []
            else:
                value = [x.strip() for x in value.split(',')]
        elif key == 'ceph_repo':
            value = expand_short_repo_name(
                value,
                config.get_ceph_git_url())
        elif key == 'suite_repo':
            value = expand_short_repo_name(
                value,
                config.get_ceph_qa_suite_git_url())
        elif key in ('validate_sha1', 'filter_fragments', 'kdb'):
            value = strtobool(value)
        elif key == 'package_source' and value is not None:
            if value not in ('shaman', 'pulp'):
                schedule_fail(
                    "--package-source must be 'shaman' or 'pulp'",
                    dry_run=args.get('--dry-run', False),
                )
        conf[key] = value
    return conf


def normalize_suite_name(name):
    return name.replace('/', ':')

def expand_short_repo_name(name, orig):
    # Allow shortname repo name 'foo' or 'foo/bar'.  This works with
    # github URLs, e.g.
    #
    #   foo -> https://github.com/ceph/foo
    #   foo/bar -> https://github.com/foo/bar
    #
    # when the orig URL is also github.  The two-level substitution may not
    # work with some configs.
    name_vec = name.split('/')
    if name_vec[-1] == '':
        del name_vec[-1]
    if len(name_vec) <= 2 and name.count(':') == 0:
        orig_vec = orig.split('/')
        if orig_vec[-1] == '':
            del orig_vec[-1]
        return '/'.join(orig_vec[:-len(name_vec)] + name_vec) + '.git'
    # otherwise, assume a full URL
    return name

def main(args):
    conf = process_args(args)
    if conf.verbose:
        teuthology.log.setLevel(logging.DEBUG)

    dry_run = conf.dry_run
    if not conf.machine_type or conf.machine_type == 'None':
        if not config.default_machine_type or config.default_machine_type == 'None':
            schedule_fail("Must specify a machine_type", dry_run=dry_run)
        else:
           conf.machine_type = config.default_machine_type
    elif 'multi' in conf.machine_type:
        schedule_fail("'multi' is not a valid machine_type. " +
                      "Maybe you want 'gibba,smithi,mira' or similar", dry_run=dry_run)

    if conf.email:
        config.results_email = conf.email
    if conf.archive_upload:
        config.archive_upload = conf.archive_upload
        log.info('Will upload archives to ' + conf.archive_upload)

    if conf.rerun:
        get_rerun_conf_overrides(conf)
    if conf.seed < 0:
        conf.seed = random.randint(0, 9999)
        log.info('Using random seed=%s', conf.seed)

    run = Run(conf)
    name = run.name
    run.prepare_and_schedule()
    if not conf.dry_run and conf.wait:
        return wait(name, config.max_job_time,
                    conf.archive_upload_url)


def get_rerun_conf_overrides(conf):
    reporter = ResultsReporter()
    run = reporter.get_run(conf.rerun)

    conf.suite = normalize_suite_name(run['suite'])

    try:
        job0 = run['jobs'][0]
        ceph_branch = run['branch']
        ceph_sha1 = run['sha1']
    except IndexError:
        job0 = None

    seed = None if job0 is None else job0.get('seed')
    if conf.seed >= 0 and conf.seed != seed:
        log.error('--seed %s does not match with rerun seed: %s',
                  conf.seed, seed)
        sys.exit(1)
    else:
        log.info('Using rerun seed=%s', seed)
        conf.seed = seed

    if job0 is not None:
        subset = job0.get('subset', '1/1')
        if subset is None:
            subset = '1/1'
        subset =  tuple(map(int, subset.split('/')))
    else:
        subset = None
    if conf.subset is not None and conf.subset != subset:
        log.error('--subset %s does not match with '
                  'rerun subset: %s',
                  conf.subset, subset)
        sys.exit(1)
    else:
        if subset == (1, 1):
            conf.subset = None
        else:
            log.info('Using rerun subset=%s', subset)
            conf.subset = subset

    no_nested_subset = False if job0 is None else job0.get('no_nested_subset', False)
    if conf.no_nested_subset is not None and conf.no_nested_subset != no_nested_subset:
        log.error('--no-nested-subset specified but does not match with '
                  'rerun --no-nested-subset: %s',
                  no_nested_subset)
        sys.exit(1)
    else:
        log.info('Using rerun no_nested_subset=%s', no_nested_subset)
        conf.no_nested_subset = no_nested_subset
    if conf.ceph_branch is None:
        conf.ceph_branch = ceph_branch
    else:
        if conf.ceph_branch != ceph_branch:
            log.warning(f"--ceph specified but does not match the rerun job's branch {ceph_branch}")
    log.info(f"Using ceph branch={conf.ceph_branch}")

    # Handle sha1
    if conf.ceph_sha1 is None:
        conf.ceph_sha1 = ceph_sha1
        if ceph_sha1:
            log.info(f"Using rerun ceph sha1={ceph_sha1}")
    else:
        if conf.ceph_sha1 != ceph_sha1:
            log.warning(f"--sha1 specified ({conf.ceph_sha1}) does not match rerun job's sha1 ({ceph_sha1})")
        else:
            log.info(f"Using ceph sha1={conf.ceph_sha1}")


    rerun_filters = get_rerun_filters(run, conf.rerun_statuses)
    if len(rerun_filters['descriptions']) == 0:
        log.warning(
            "No jobs matched the status filters: %s",
            conf.rerun_statuses,
        )
        return

    conf.filter_in.extend(rerun_filters['descriptions'])


def get_rerun_filters(run, statuses):
    filters = dict()
    jobs = []
    for job in run['jobs']:
        if job['status'] in statuses:
            jobs.append(job)
    filters['descriptions'] = [job['description'] for job in jobs if job['description']]
    return filters


class WaitException(Exception):
    pass


def wait(name, max_job_time, upload_url):
    stale_job = max_job_time + Run.WAIT_MAX_JOB_TIME
    reporter = ResultsReporter()
    past_unfinished_jobs = []
    progress = time.time()
    log.info(f"waiting for the run {name} to complete")
    log.debug("the list of unfinished jobs will be displayed "
              "every " + str(Run.WAIT_PAUSE / 60) + " minutes")
    exit_code = 0
    while True:
        jobs = reporter.get_jobs(name, fields=['job_id', 'status'])
        unfinished_jobs = []
        for job in jobs:
            if job['status'] in UNFINISHED_STATUSES:
                unfinished_jobs.append(job)
            elif job['status'] != 'pass':
                exit_code = 1
        if len(unfinished_jobs) == 0:
            log.info("wait is done")
            break
        if (len(past_unfinished_jobs) == len(unfinished_jobs) and
                time.time() - progress > stale_job):
            raise WaitException(
                "no progress since " + str(config.max_job_time) +
                " + " + str(Run.WAIT_PAUSE) + " seconds")
        if len(past_unfinished_jobs) != len(unfinished_jobs):
            past_unfinished_jobs = unfinished_jobs
            progress = time.time()
        time.sleep(Run.WAIT_PAUSE)
        job_ids = [job['job_id'] for job in unfinished_jobs]
        log.debug('wait for jobs ' + str(job_ids))
    jobs = reporter.get_jobs(name, fields=['job_id', 'status',
                                           'description', 'log_href'])
    # dead, fail, pass : show fail/dead jobs first
    jobs = sorted(jobs, key=lambda x: x['status'])
    for job in jobs:
        if upload_url:
            url = os.path.join(upload_url, name, job['job_id'])
        else:
            url = job['log_href']
        log.info(f"{job['status']} {url} {job['description']}")
    return exit_code
