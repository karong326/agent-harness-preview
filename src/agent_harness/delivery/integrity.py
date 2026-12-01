"""Bind a successful review to the exact declared files it inspected.

These checks detect changes during review and before delivery. They do not
provide an OS file lock or make an arbitrary external writer impossible.
"""
import json
from agent_harness.tasks.contracts import Finding


def output_snapshot(task, workspace):
    result = {}
    from agent_harness.tasks.work_contract import policy_path
    names = {check.path for check in task.checks if check.path}
    names.update(name for name, rule in task.work_contract.get("files", {}).items()
                 if rule.get("mode") == "preserve")
    policy = policy_path(workspace)
    if policy.is_file():
        names.update(json.loads(policy.read_text(encoding="utf-8")).get("preserved", {}))
    for name in sorted(names):
        try:
            path = workspace.path(name)
            result[name] = workspace.describe(path) if path.is_file() else None
        except (OSError, ValueError):
            result[name] = None
    return result


def integrity_finding(expected, actual):
    changed = sorted(name for name in expected.keys() | actual.keys()
                     if expected.get(name) != actual.get(name))
    return Finding(
        check="delivery:unchanged", passed=False,
        evidence=json.dumps({"changed_paths": changed}, ensure_ascii=False),
        feedback="交付文件在验收期间或验收后发生变化，原验收结论不能用于当前文件；请重新核对这些文件。")
