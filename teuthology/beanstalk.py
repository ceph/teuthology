import beanstalkc
import json
import yaml
import logging
import pprint
import sys
from collections import OrderedDict

from teuthology import report
from teuthology.config import config

log = logging.getLogger(__name__)

# Tube used by newest_job_id()
PROBE_TUBE = 'teuthology-probe'
# Number of job ids to look up per round trip
SCAN_BATCH_SIZE = 500


def connect():
    host = config.queue_host
    port = config.queue_port
    if host is None or port is None:
        raise RuntimeError(
            'Beanstalk queue information not found in {conf_path}'.format(
                conf_path=config.yaml_path))
    return beanstalkc.Connection(host=host, port=port, parse_yaml=yaml.safe_load)


def watch_tube(connection, tube_name):
    """
    Watch a given tube, potentially correcting to 'multi' if necessary. Returns
    the tube_name that was actually used.
    """
    if ',' in tube_name:
        log.debug("Correcting tube name to 'multi'")
        tube_name = 'multi'
    connection.watch(tube_name)
    connection.ignore('default')
    return tube_name


def newest_job_id(connection):
    """
    Return an id at least as high as that of any existing job.

    beanstalkd does not report this, so put a job in a tube nobody watches,
    note its id, and delete it.
    """
    connection.use(PROBE_TUBE)
    job_id = connection.put('')
    connection.delete(job_id)
    return job_id


def stats_jobs(connection, job_ids):
    """
    Return a list of the stats of those jobs in job_ids which exist.

    beanstalkc only sends one command per round trip, which is too slow for
    scanning ids, so send all the commands at once and then read the replies.
    """
    connection._socket.sendall(
        b''.join(b'stats-job %d\r\n' % job_id for job_id in job_ids))
    result = []
    for _ in job_ids:
        status, args = connection._read_response()
        if status == 'OK':
            result.append(yaml.safe_load(connection._read_body(int(args[0]))))
        elif status != 'NOT_FOUND':
            raise beanstalkc.UnexpectedResponse('stats-job', status, args)
    return result


def ready_job_ids(connection, tube_name):
    """
    Return the ids of all ready jobs in a tube, in the order in which they
    would be reserved.

    Jobs are found by scanning ids from newest to oldest. They are not
    reserved, since that would hide them from the dispatcher.
    """
    newest = newest_job_id(connection)

    def count_ready():
        return connection.stats_tube(tube_name)['current-jobs-ready']

    ready_count = count_ready()
    ready = []
    for last in range(newest, 0, -SCAN_BATCH_SIZE):
        if len(ready) >= ready_count:
            # Jobs may have become ready since we last counted
            ready_count = count_ready()
            if len(ready) >= ready_count:
                break
        print_progress(newest - last, newest, "Scanning")
        first = max(last - SCAN_BATCH_SIZE + 1, 1)
        for stats in stats_jobs(connection, range(first, last + 1)):
            if stats['tube'] == tube_name and stats['state'] == 'ready':
                ready.append((stats['pri'], stats['id']))
    end_progress()
    return [job_id for _, job_id in sorted(ready)]


def ready_jobs(connection, tube_name):
    """
    Iterate over the ready jobs in a tube, in priority order, without
    reserving them. Use delete_ready_job() to delete one.
    """
    job_ids = ready_job_ids(connection, tube_name)
    for i, job_id in enumerate(job_ids, 1):
        print_progress(i, len(job_ids), "Loading")
        job = connection.peek(job_id)
        if job is not None and job.body:
            yield job
    if job_ids:
        end_progress()


def delete_ready_job(job):
    """
    Delete a job unless it has left the ready queue. Returns whether the job
    was deleted.

    The dispatcher buries the jobs it is starting, and beanstalkd lets any
    client delete a buried job, so the state must be checked first.
    """
    try:
        if job.stats()['state'] != 'ready':
            return False
        job.delete()
    except beanstalkc.CommandFailed:
        return False
    return True


def walk_jobs(connection, tube_name, processor, pattern=None):
    """
    def callback(jobs_dict)
    """
    log.info("Checking Beanstalk Queue...")
    job_count = connection.stats_tube(tube_name)['current-jobs-ready']
    if job_count == 0:
        log.info('No jobs in Beanstalk Queue')
        return

    for job in ready_jobs(connection, tube_name):
        job_config = yaml.safe_load(job.body)
        if pattern is not None and pattern not in job_config['name']:
            continue
        processor.add_job(job.jid, job_config, job)
    processor.complete()


def print_progress(index, total, message=None):
    msg = "{m} ".format(m=message) if message else ''
    sys.stderr.write("{msg}{i}/{total}\r".format(
        msg=msg, i=index, total=total))
    sys.stderr.flush()


def end_progress():
    sys.stderr.write('\n')
    sys.stderr.flush()


class JobProcessor(object):
    def __init__(self):
        self.jobs = OrderedDict()

    def add_job(self, job_id, job_config, job_obj=None):
        job_id = str(job_id)

        job_dict = dict(
            index=(len(self.jobs) + 1),
            job_config=job_config,
        )
        if job_obj:
            job_dict['job_obj'] = job_obj
        self.jobs[job_id] = job_dict

        self.process_job(job_id)

    def process_job(self, job_id):
        pass

    def complete(self):
        pass


class JobPrinter(JobProcessor):
    def __init__(self, show_desc=False, full=False):
        super(JobPrinter, self).__init__()
        self.show_desc = show_desc
        self.full = full

    def process_job(self, job_id):
        job_config = self.jobs[job_id]['job_config']
        job_index = self.jobs[job_id]['index']
        job_priority = job_config['priority']
        job_name = job_config['name']
        job_desc = job_config['description']
        print('Job: {i:>4} priority: {pri:>4} {job_name}/{job_id}'.format(
            i=job_index,
            pri=job_priority,
            job_id=job_id,
            job_name=job_name,
            ))
        if self.full:
            pprint.pprint(job_config)
        elif job_desc and self.show_desc:
            for desc in job_desc.split():
                print('\t {}'.format(desc))


class RunPrinter(JobProcessor):
    def __init__(self):
        super(RunPrinter, self).__init__()
        self.runs = list()

    def process_job(self, job_id):
        run = self.jobs[job_id]['job_config']['name']
        if run not in self.runs:
            self.runs.append(run)
            print(run)


class JobDeleter(JobProcessor):
    def __init__(self, pattern):
        self.pattern = pattern
        super(JobDeleter, self).__init__()

    def add_job(self, job_id, job_config, job_obj=None):
        job_name = job_config['name']
        if self.pattern in job_name:
            super(JobDeleter, self).add_job(job_id, job_config, job_obj)

    def process_job(self, job_id):
        job_config = self.jobs[job_id]['job_config']
        job_name = job_config['name']
        job_obj = self.jobs[job_id].get('job_obj')
        if job_obj and not delete_ready_job(job_obj):
            print('Not deleting {job_name}/{job_id}: no longer queued'.format(
                job_id=job_id,
                job_name=job_name,
                ))
            return
        print('Deleting {job_name}/{job_id}'.format(
            job_id=job_id,
            job_name=job_name,
            ))
        report.try_delete_jobs(job_name, job_id)


def pause_tube(connection, tube, duration):
    duration = int(duration)
    if not tube:
        tubes = sorted(connection.tubes())
    else:
        tubes = [tube]

    prefix = 'Unpausing' if duration == 0 else "Pausing for {dur}s"
    templ = prefix + ": {tubes}"
    log.info(templ.format(dur=duration, tubes=tubes))
    for tube in tubes:
        connection.pause_tube(tube, duration)


def stats_tube(connection, tube):
    stats = connection.stats_tube(tube)
    result = dict(
        name=tube,
        count=stats['current-jobs-ready'],
        paused=(stats['pause'] != 0),
    )
    return result


def main(args):
    machine_type = args['--machine_type']
    status = args['--status']
    delete = args['--delete']
    runs = args['--runs']
    show_desc = args['--description']
    full = args['--full']
    pause_duration = args['--pause']
    try:
        connection = connect()
        if machine_type and not pause_duration:
            # watch_tube needs to be run before we inspect individual jobs;
            # it is not needed for pausing tubes
            watch_tube(connection, machine_type)
        if status:
            print(json.dumps(stats_tube(connection, machine_type)))
        elif pause_duration:
            pause_tube(connection, machine_type, pause_duration)
        elif delete:
            walk_jobs(connection, machine_type,
                      JobDeleter(delete))
        elif runs:
            walk_jobs(connection, machine_type,
                      RunPrinter())
        else:
            walk_jobs(connection, machine_type,
                      JobPrinter(show_desc=show_desc, full=full))
    except KeyboardInterrupt:
        log.info("Interrupted.")
    finally:
        connection.close()
