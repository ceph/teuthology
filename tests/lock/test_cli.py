from unittest.mock import patch

from scripts.lock import parse_args
from teuthology.lock import cli


ME = 'me@host'
NODE = 'smithi001.front.sepia.ceph.com'


def status(locked=True, locked_by=ME):
    return dict(name=NODE, locked=locked, locked_by=locked_by)


class TestUpdateDescription(object):
    """
    teuthology-lock --update --desc should refuse to touch machines someone
    else has locked, unless --owner names the lock's owner.
    """

    def update(self, node_status, *extra_args):
        args = parse_args(['--update', '--desc', 'new desc', *extra_args,
                           'smithi001'])
        with patch.object(cli.misc, 'get_user', return_value=ME), \
                patch.object(cli.query, 'get_statuses',
                             return_value=[node_status]), \
                patch.object(cli.ops, 'update_lock') as m_update_lock:
            ret = cli.main(args)
        return ret, m_update_lock

    def test_own_machine(self):
        ret, m_update_lock = self.update(status())
        assert ret == 0
        m_update_lock.assert_called_once_with(NODE, 'new desc', None)

    def test_unlocked_machine(self):
        ret, m_update_lock = self.update(status(locked=False, locked_by=None))
        assert ret == 0
        m_update_lock.assert_called_once()

    def test_someone_elses_machine(self):
        ret, m_update_lock = self.update(status(locked_by='other@host'))
        assert ret == 1
        m_update_lock.assert_not_called()

    def test_someone_elses_machine_with_owner(self):
        ret, m_update_lock = self.update(status(locked_by='other@host'),
                                         '--owner', 'other@host')
        assert ret == 0
        m_update_lock.assert_called_once_with(NODE, 'new desc', None)

    def test_own_machine_with_wrong_owner(self):
        ret, m_update_lock = self.update(status(), '--owner', 'other@host')
        assert ret == 1
        m_update_lock.assert_not_called()

    def test_status_only_skips_owner_check(self):
        args = parse_args(['--update', '--status', 'down', 'smithi001'])
        with patch.object(cli.query, 'get_statuses') as m_get_statuses, \
                patch.object(cli.ops, 'update_lock') as m_update_lock:
            assert cli.main(args) == 0
        m_get_statuses.assert_not_called()
        m_update_lock.assert_called_once_with(NODE, None, 'down')
