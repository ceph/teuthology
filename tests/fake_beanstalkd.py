import io

import beanstalkc
import yaml


class FakeBeanstalkd(beanstalkc.Connection):
    """
    A beanstalkc.Connection to an in-memory server, which supports only the
    commands needed to inspect and delete jobs. Reserving jobs is an error.
    """
    def __init__(self):
        self.jobs = dict()
        self.next_id = 1
        self.tube = 'default'
        self.commands = []
        # Called with each command before it is processed
        self.on_command = None
        super().__init__(parse_yaml=yaml.safe_load)

    def add_job(self, name, priority=100, tube='trial', state='ready'):
        job_id = self.next_id
        self.next_id += 1
        self.jobs[job_id] = dict(
            tube=tube, state=state, pri=priority,
            body=yaml.safe_dump(
                dict(name=name, priority=priority, description='desc')),
        )
        return job_id

    # -- socket interface used by beanstalkc --

    def connect(self):
        self._socket = self
        self._socket_file = self
        self._replies = io.BytesIO()

    def close(self):
        pass

    def readline(self):
        return self._replies.readline()

    def read(self, size):
        return self._replies.read(size)

    def sendall(self, data):
        # Every reply to the previous call must have been consumed
        assert self._replies.read() == b''
        lines = data.decode().split('\r\n')[:-1]
        replies = []
        while lines:
            command, *args = lines.pop(0).split()
            self.commands.append(command)
            if self.on_command:
                self.on_command(command, args)
            if command == 'put':
                lines.pop(0)
                args = []
            handler = getattr(self, 'do_' + command.replace('-', '_'))
            replies.append(handler(*args) + '\r\n')
        self._replies = io.BytesIO(''.join(replies).encode())

    # -- server side --

    @staticmethod
    def _ok(data):
        body = yaml.safe_dump(data)
        return f'OK {len(body)}\r\n{body}'

    def do_reserve(self, *args):
        raise AssertionError('jobs must not be reserved')

    do_reserve_with_timeout = do_reserve

    def do_use(self, tube):
        self.tube = tube
        return f'USING {tube}'

    def do_watch(self, tube):
        return 'WATCHING 1'

    def do_ignore(self, tube):
        return 'WATCHING 1'

    def do_put(self):
        return 'INSERTED %d' % self.add_job('put', tube=self.tube)

    def do_delete(self, job_id):
        job = self.jobs.get(int(job_id))
        if job is None or job['state'] == 'reserved':
            return 'NOT_FOUND'
        del self.jobs[int(job_id)]
        return 'DELETED'

    def do_peek(self, job_id):
        job = self.jobs.get(int(job_id))
        if job is None:
            return 'NOT_FOUND'
        return f"FOUND {job_id} {len(job['body'])}\r\n{job['body']}"

    def do_stats_job(self, job_id):
        job = self.jobs.get(int(job_id))
        if job is None:
            return 'NOT_FOUND'
        return self._ok(dict(
            id=int(job_id), tube=job['tube'], state=job['state'],
            pri=job['pri']))

    def do_stats_tube(self, tube):
        ready = [job for job in self.jobs.values()
                 if job['tube'] == tube and job['state'] == 'ready']
        return self._ok({'current-jobs-ready': len(ready)})
