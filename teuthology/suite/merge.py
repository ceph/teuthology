import collections
import copy
import logging
import lupa.lua54 as lupa
import os
from types import MappingProxyType
import yaml

from teuthology.config import JobConfig
from teuthology.suite.build_matrix import combine_path
from teuthology.suite.util import strip_fragment_path
from teuthology.misc import deep_merge

log = logging.getLogger(__name__)

TEUTHOLOGY_TEMPLATE = MappingProxyType({
  "teuthology": {
    "fragments_dropped": [],
    "meta": {},
    "postmerge": [],
    "requires": [],
    "unsupported": [],
    "unsupported_yet": [],
  }
})

# the keys of the "teuthology" section that hold lists of feature names
FEATURE_KEYS = ("requires", "unsupported", "unsupported_yet")

L = lupa.LuaRuntime()
FRAGMENT_MERGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fragment-merge.lua")
with open(FRAGMENT_MERGE, encoding="utf-8") as f:
    L.execute(f.read())

def check_feature_lists(path, yaml_fragment_obj):
    """
    Verify that the feature lists of a fragment (see FEATURE_KEYS) are lists
    of strings.

    :raises ValueError: naming the fragment and the offending key
    """
    section = yaml_fragment_obj.get('teuthology')
    if not isinstance(section, dict):
        return
    for key in FEATURE_KEYS:
        if key not in section:
            continue
        value = section[key]
        if not isinstance(value, list) or \
           not all(isinstance(x, str) for x in value):
            raise ValueError(
                f"{path}: teuthology.{key} must be a list of strings, "
                f"got: {value!r}")


def unsupported_features(yaml_complete_obj, include_unsupported_yet=False):
    """
    Find the features a job requires that its environment does not support.

    :returns: a (level, features) tuple. level is "unsupported",
              "unsupported_yet", or None if the job is to be kept. features
              is the sorted list of the features that caused the drop.
    """
    section = yaml_complete_obj.get('teuthology', {})
    requires = set(section.get('requires', []))
    missing = requires & set(section.get('unsupported', []))
    if missing:
        return "unsupported", sorted(missing)
    if not include_unsupported_yet:
        missing = requires & set(section.get('unsupported_yet', []))
        if missing:
            return "unsupported_yet", sorted(missing)
    return None, []


def config_merge(configs, suite_name=None, include_unsupported_yet=False,
                 **kwargs):
    """
    This procedure selects and merges YAML fragments for each job in the
    configs array generated for the matrix of jobs.

    The primary task here is to run premerge and postmerge scripts specified
    with the YAML fragments as part of filtering out jobs or individual YAML
    fragments. This is done with Lua scripting (via "lupa", a "lunatic"
    derivative).

    A premerge script looks like:

    <foo.yaml>
    teuthology:
      premerge: |
                if yaml.os_type == 'ubuntu' then reject() end
    </foo.yaml>

    This script runs prior to a YAML fragment merging into the complete YAML
    specification for a job.  The script has access to the complete YAML
    description generated so far as part of merging earlier fragments
    (remember: fragments are ordered lexicographically). In the above case, the
    os_type is checked with the foo.yaml fragment dropped if the job is
    configured to run on Ubuntu (note: this does not account for a jobs'
    default os_type which is not yet known).

    The postmerge scripts look like:

    <bar.yaml>
    teuthology:
      postmerge:
        - if yaml.os_type == "ubuntu" then reject() end
    </bar.yaml>

    This script is the same but has a different effect: if, after combining all
    the YAML fragments for a job, the os_type is "ubuntu", then the entire job
    is dropped (filtered out / rejected). postmerge scripts are also specified
    as a list of strings in the teuthology.postmerge array. All of these
    strings are concatenated and then executed as a single script. So,
    postmerge scripts from multiple fragments are all combined. You may use
    this to define variables, functions, or anything else you need.

    Scripts have access to the entire yaml object and may do any desired advanced
    checks. It is also possible to programatically change the YAML definition:

    <foo.yaml>
    teuthology:
      postmerge:
        - |
          local attr = py_attrgetter
          local tasks = py_list()
          for i = 1, 3 do
            local task = py_dict(
              exec = py_dict(py_list(
                py_tuple("mon.a", py_list(
                  "echo "..i
                )
              ))
            )
            attr(tasks).append(task)
          end
          deep_merge(yaml.tasks, tasks)
    </foo.yaml>

    This will be as if the yaml file contained:

    <foo.yaml>
    tasks:
      exec:
        mon.a:
          - echo 1
      exec:
        mon.a:
          - echo 2
      exec:
        mon.a:
          - echo 3
    </foo.yaml>

    Which will be merged normally (via deep_merge) after the script is run.

    Scripts are well sandboxed with access to a small selection of the Lua
    builtin libraries. There is also access to some python/lupa specific
    functions which are prefixed with "py_". No I/O or other system functions
    permitted.

    The teuthology-suite filtering options are now implemented via builtin
    postmerge scripts. Logically, if a filter matches then reject will drop
    the entire job (config) from the list.

    Jobs may also be dropped with no script, by naming features:

    <test.yaml>
    teuthology:
      requires: [msgr-v1]
    </test.yaml>

    <environment.yaml>
    teuthology:
      unsupported: [msgr-v1]
      unsupported_yet: [injectfull]
    </environment.yaml>

    The three lists accumulate over the fragments of a job. A job that passed
    its postmerge script is dropped if it requires a feature that is listed
    as unsupported. It is also dropped if it requires a feature listed as
    unsupported_yet, unless include_unsupported_yet is set.
    """
    seed = kwargs.setdefault('seed', 1)
    base_config = kwargs.setdefault('base_config', JobConfig())
    if not isinstance(seed, int):
        log.debug("no valid seed input: using 1")
        seed = 1
    log.debug("configuring Lua randomseed to %d", seed)
    L.execute(f'local math = require"math"; math.randomseed({seed});')
    new_script = L.eval('new_script')
    yaml_cache = {}
    # level -> feature -> number of jobs dropped
    dropped = {
        "unsupported": collections.Counter(),
        "unsupported_yet": collections.Counter(),
    }
    dropped_jobs = collections.Counter()
    for desc, paths in configs:
        log.debug("merging config %s", desc)

        if suite_name is not None:
            desc = combine_path(suite_name, desc)

        yaml_complete_obj = copy.deepcopy(base_config.to_dict())
        deep_merge(yaml_complete_obj, dict(TEUTHOLOGY_TEMPLATE))
        for path in paths:
            if path not in yaml_cache:
                with open(path, encoding="utf-8") as f:
                    txt = f.read()
                    obj = yaml.safe_load(txt)
                    if isinstance(obj, dict):
                        check_feature_lists(path, obj)
                    yaml_cache[path] = (txt, obj)

            yaml_fragment_txt, yaml_fragment_obj = yaml_cache[path]
            if yaml_fragment_obj is None:
                continue
            yaml_fragment_obj = copy.deepcopy(yaml_fragment_obj)
            premerge = yaml_fragment_obj.get('teuthology', {}).pop('premerge', '')
            if premerge:
                log.debug("premerge script running:\n%s", premerge)
                env, script = new_script(premerge, log, deep_merge, yaml.safe_load)
                env['base_frag_paths'] = [strip_fragment_path(x) for x in paths]
                env['description'] = desc
                env['frag_paths'] = paths
                env['suite_name'] = suite_name
                env['yaml'] = yaml_complete_obj
                env['yaml_fragment'] = yaml_fragment_obj
                for k,v in kwargs.items():
                    env[k] = v
                if not script():
                    log.debug("skipping merge of fragment %s due to premerge filter", path)
                    yaml_complete_obj['teuthology']['fragments_dropped'].append(path)
                    continue
            deep_merge(yaml_complete_obj, yaml_fragment_obj)

        postmerge = yaml_complete_obj.get('teuthology', {}).get('postmerge', [])
        postmerge = "\n".join(postmerge)
        log.debug("postmerge script running:\n%s", postmerge)
        env, script = new_script(postmerge, log, deep_merge, yaml.safe_load)
        env['base_frag_paths'] = [strip_fragment_path(x) for x in paths]
        env['description'] = desc
        env['frag_paths'] = paths
        env['suite_name'] = suite_name
        env['yaml'] = yaml_complete_obj
        for k,v in kwargs.items():
            env[k] = v
        if os_type := base_config.get('os_type'):
            env['os_type'] = os_type
        if os_version := base_config.get('os_version'):
            env['os_version'] = os_version
        if not script():
            log.debug("skipping config %s due to postmerge filter", desc)
            continue
        level, features = unsupported_features(
            yaml_complete_obj, include_unsupported_yet)
        if level:
            log.debug("skipping config %s: it requires %s, listed as %s",
                      desc, features, level)
            dropped[level].update(features)
            dropped_jobs[level] += 1
            continue
        yield desc, paths, yaml_complete_obj
    for level, counter in dropped.items():
        if counter:
            per_feature = ", ".join(
                f"{feature} ({n})" for feature, n in sorted(counter.items()))
            log.info("dropped %d jobs that require features listed as %s: %s",
                     dropped_jobs[level], level, per_feature)
