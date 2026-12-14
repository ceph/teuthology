import pytest


def os_version_matches(expected, actual):
    """
    A version without a "." (e.g. "10") is a major-version alias and matches
    any version with that major (e.g. "10.3"). Anything else must match exactly.
    """
    expected, actual = str(expected), str(actual)
    if "." not in expected:
        return actual.split(".")[0] == expected
    return actual == expected


class TestLocking(object):

    def test_correct_os_type(self, ctx, config):
        os_type = ctx.config.get("os_type")
        if os_type is None:
            pytest.skip('os_type was not defined')
        for remote in ctx.cluster.remotes.keys():
            assert remote.os.name == os_type

    def test_correct_os_version(self, ctx, config):
        os_version = ctx.config.get("os_version")
        if os_version is None:
            pytest.skip('os_version was not defined')
        if ctx.config.get("os_type") == "debian":
            pytest.skip('known issue with debian versions; see: issue #10878')
        for remote in ctx.cluster.remotes.keys():
            assert os_version_matches(
                os_version, remote.inventory_info['os_version'])

    def test_correct_machine_type(self, ctx, config):
        machine_type = ctx.machine_type
        for remote in ctx.cluster.remotes.keys():
            assert remote.machine_type in machine_type
