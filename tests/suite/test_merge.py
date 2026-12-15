import logging
import pytest
from textwrap import dedent

from mock import patch, MagicMock

from teuthology.suite import build_matrix
from teuthology.suite.merge import config_merge
from tests.fake_fs import make_fake_fstools

log = logging.getLogger(__name__)

class TestMerge:
    patchpoints = [
        'os.path.exists',
        'os.listdir',
        'os.path.isfile',
        'os.path.isdir',
        'builtins.open',
    ]

    def setup_method(self):
        self.mocks = dict()
        self.patchers = dict()
        for ppoint in self.__class__.patchpoints:
            self.mocks[ppoint] = MagicMock()
            self.patchers[ppoint] = patch(ppoint, self.mocks[ppoint])

    def start_patchers(self, fake_fs):
        fake_fns = make_fake_fstools(fake_fs)
        # N.B.: relies on fake_fns being in same order as patchpoints
        for ppoint, fn in zip(self.__class__.patchpoints, fake_fns):
            self.mocks[ppoint].side_effect = fn
            self.patchers[ppoint].start()

    def stop_patchers(self):
        for patcher in self.patchers.values():
            patcher.stop()

    def teardown_method(self):
        self.patchers.clear()
        self.mocks.clear()

    def test_premerge(self):
        fake_fs = {
            'd0_0': {
                '%': None,
                'd1_0': {
                  'a.yaml': dedent("""
                  teuthology:
                    premerge: reject()
                  foo: bar
                  """),
                },
                'c.yaml': dedent("""
                top: pot
                """),
            },
        }
        self.start_patchers(fake_fs)
        try:
            result = build_matrix.build_matrix('d0_0')
            assert 1 == len(result)
            configs = list(config_merge(result))
            assert 1 == len(configs)
            desc, frags, yaml = configs[0]
            assert "top" in yaml
            assert "foo" not in yaml
        finally:
            self.stop_patchers()

    def test_postmerge(self):
        fake_fs = {
            'd0_0': {
                '%': None,
                'd1_0': {
                  'a.yaml': dedent("""
                  teuthology:
                    postmerge:
                      - reject()
                  foo: bar
                  """),
                  'b.yaml': dedent("""
                  baz: zab
                  """),
                },
                'c.yaml': dedent("""
                top: pot
                """),
            },
        }
        self.start_patchers(fake_fs)
        try:
            result = build_matrix.build_matrix('d0_0')
            assert 2 == len(result)
            configs = list(config_merge(result))
            assert 1 == len(configs)
            desc, frags, yaml = configs[0]
            assert "top" in yaml
            assert "baz" in yaml
            assert "foo" not in yaml
        finally:
            self.stop_patchers()

    def test_postmerge_concat(self):
        fake_fs = {
            'd0_0': {
                '%': None,
                'd1_0': {
                  'a.yaml': dedent("""
                  teuthology:
                    postmerge:
                      - local a = 1
                  foo: bar
                  """),
                  'b.yaml': dedent("""
                  teuthology:
                    postmerge:
                      - local a = 2
                  baz: zab
                  """),
                },
                'z.yaml': dedent("""
                 teuthology:
                   postmerge:
                     - if a == 1 then reject() end
                 top: pot
                 """),
            },
        }
        self.start_patchers(fake_fs)
        try:
            result = build_matrix.build_matrix('d0_0')
            assert 2 == len(result)
            configs = list(config_merge(result))
            assert 1 == len(configs)
            desc, frags, yaml = configs[0]
            assert "top" in yaml
            assert "baz" in yaml
            assert "foo" not in yaml
        finally:
            self.stop_patchers()


    def test_yaml_mutation(self):
        fake_fs = {
            'd0_0': {
                '%': None,
                'c.yaml': dedent("""
                teuthology:
                  postmerge:
                    - |
                      yaml["test"] = py_dict()
                top: pot
                """),
            },
        }
        self.start_patchers(fake_fs)
        try:
            result = build_matrix.build_matrix('d0_0')
            assert 1 == len(result)
            configs = list(config_merge(result))
            assert 1 == len(configs)
            desc, frags, yaml = configs[0]
            assert "test" in yaml
            assert {} == yaml["test"]
        finally:
            self.stop_patchers()

    def test_sandbox(self):
        fake_fs = {
            'd0_0': {
                '%': None,
                'c.yaml': dedent("""
                teuthology:
                  postmerge:
                    - |
                      log.debug(_ENV)
                      log.debug("_ENV contains:")
                      for k,v in pairs(_ENV) do
                        log.debug("_ENV['%s'] = %s", tostring(k), tostring(v))
                      end
                      local check = {
                        "assert",
                        "error",
                        "ipairs",
                        "next",
                        "pairs",
                        "tonumber",
                        "tostring",
                        "py_attrgetter",
                        "py_dict",
                        "py_list",
                        "py_tuple",
                        "py_enumerate",
                        "py_iterex",
                        "py_itemgetter",
                        "math",
                        "reject",
                        "accept",
                        "deep_merge",
                        "log",
                        "reject",
                        "yaml_load",
                      }
                      for _,v in ipairs(check) do
                        log.debug("checking %s", tostring(v))
                        assert(_ENV[v])
                      end
                      local block = {
                        "coroutine",
                        "debug",
                        "io",
                        "os",
                        "package",
                      }
                      for _,v in ipairs(block) do
                        log.debug("checking %s", tostring(v))
                        assert(_ENV[v] == nil)
                      end
                top: pot
                """),
            },
        }
        self.start_patchers(fake_fs)
        try:
            result = build_matrix.build_matrix('d0_0')
            assert 1 == len(result)
            configs = list(config_merge(result))
            assert 1 == len(configs)
        finally:
            self.stop_patchers()

    # The fragments of the feature tests: two tests ('needs_x' requires a
    # feature, 'plain' does not) times two environments ('env_a' lacks
    # features, 'env_b' does not).
    def feature_fs(self, env_a, needs_x="teuthology:\n  requires: [x]\n"):
        return {
            'd0_0': {
                '%': None,
                'env': {
                    'env_a.yaml': dedent(env_a),
                    'env_b.yaml': "env: b\n",
                },
                'test': {
                    'needs_x.yaml': dedent(needs_x),
                    'plain.yaml': "plain: true\n",
                },
            },
        }

    def merged_descs(self, fake_fs, **kwargs):
        self.start_patchers(fake_fs)
        try:
            result = build_matrix.build_matrix('d0_0')
            return sorted(c[0] for c in config_merge(result, **kwargs))
        finally:
            self.stop_patchers()

    ALL_FOUR = [
        '{env/env_a test/needs_x}',
        '{env/env_a test/plain}',
        '{env/env_b test/needs_x}',
        '{env/env_b test/plain}',
    ]
    NO_X_ON_A = [d for d in ALL_FOUR if d != '{env/env_a test/needs_x}']

    def test_requires_unsupported(self):
        fake_fs = self.feature_fs("""
            teuthology:
              unsupported: [w, x]
            """)
        assert self.merged_descs(fake_fs) == self.NO_X_ON_A

    def test_requires_not_listed(self):
        fake_fs = self.feature_fs("""
            teuthology:
              unsupported: [w]
              unsupported_yet: [y]
            """)
        assert self.merged_descs(fake_fs) == self.ALL_FOUR

    def test_requires_accumulates(self):
        # 'x' is required by one fragment and 'y' by another; only 'y' is
        # unsupported
        fake_fs = self.feature_fs("""
            teuthology:
              unsupported: [y]
            """)
        fake_fs['d0_0']['more.yaml'] = "teuthology:\n  requires: [y]\n"
        assert self.merged_descs(fake_fs) == [
            '{env/env_b more test/needs_x}',
            '{env/env_b more test/plain}',
        ]

    def test_requires_premerge_dropped(self):
        # a fragment dropped by its premerge script adds no features
        fake_fs = self.feature_fs("""
            teuthology:
              premerge: reject()
              unsupported: [x]
            """)
        assert self.merged_descs(fake_fs) == self.ALL_FOUR

    def test_requires_after_postmerge(self):
        # the check sees the lists as the postmerge script left them
        fake_fs = self.feature_fs("""
            teuthology:
              unsupported: [x]
              postmerge:
                - py_attrgetter(yaml.teuthology.unsupported).clear()
            """)
        assert self.merged_descs(fake_fs) == self.ALL_FOUR

    def test_unsupported_yet(self):
        fake_fs = self.feature_fs("""
            teuthology:
              unsupported_yet: [x]
            """)
        assert self.merged_descs(fake_fs) == self.NO_X_ON_A
        assert self.merged_descs(
            fake_fs, include_unsupported_yet=True) == self.ALL_FOUR

    def test_include_unsupported_yet_keeps_unsupported(self):
        fake_fs = self.feature_fs("""
            teuthology:
              unsupported: [x]
            """)
        assert self.merged_descs(
            fake_fs, include_unsupported_yet=True) == self.NO_X_ON_A

    def test_unsupported_at_both_levels(self):
        fake_fs = self.feature_fs("""
            teuthology:
              unsupported: [x]
              unsupported_yet: [x]
            """)
        assert self.merged_descs(
            fake_fs, include_unsupported_yet=True) == self.NO_X_ON_A

    def test_unsupported_summary(self, caplog):
        fake_fs = self.feature_fs(
            """
            teuthology:
              unsupported: [x]
              unsupported_yet: [y]
            """,
            needs_x="teuthology:\n  requires: [x, y]\n")
        fake_fs['d0_0']['test']['needs_y.yaml'] = \
            "teuthology:\n  requires: [y]\n"
        with caplog.at_level(logging.INFO, logger='teuthology.suite.merge'):
            descs = self.merged_descs(fake_fs)
        assert '{env/env_a test/plain}' in descs
        assert 4 == len(descs)
        assert ("dropped 1 jobs that require features listed as "
                "unsupported: x (1)") in caplog.text
        assert ("dropped 1 jobs that require features listed as "
                "unsupported_yet: y (1)") in caplog.text

    @pytest.mark.parametrize("key", ["requires", "unsupported",
                                     "unsupported_yet"])
    @pytest.mark.parametrize("value", ["x", "[x, 1]", "{x: y}"])
    def test_feature_list_malformed(self, key, value):
        fake_fs = self.feature_fs(f"teuthology:\n  {key}: {value}\n")
        with pytest.raises(ValueError, match=f"env_a.yaml: teuthology.{key}"):
            self.merged_descs(fake_fs)
