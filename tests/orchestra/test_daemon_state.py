import logging

from unittest.mock import Mock

from teuthology.orchestra.daemon.state import DaemonState


class TestSignal(object):
    def make_daemon(self):
        daemon = DaemonState(Mock(), 'ceph.osd', '1')
        daemon.proc = Mock()
        return daemon

    def test_sent(self, caplog):
        daemon = self.make_daemon()
        with caplog.at_level(logging.INFO):
            daemon.signal(1)
        daemon.proc.stdin.write.assert_called_once_with(b'\x01')
        assert 'Sent signal 1' in caplog.text

    def test_closed_socket(self, caplog):
        daemon = self.make_daemon()
        daemon.proc.stdin.write.side_effect = OSError('Socket is closed')
        with caplog.at_level(logging.INFO):
            daemon.signal(1)
        [record] = caplog.records
        assert record.levelno == logging.ERROR
        assert 'Socket is closed' in record.getMessage()
        assert record.exc_info is None
        assert 'Sent signal' not in caplog.text
