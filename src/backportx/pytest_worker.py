"""One isolated pytest process, launched by python_verify with -I -B."""

import hashlib
import json
import unittest
from contextlib import ExitStack, contextmanager
from unittest.mock import patch
import sys
import types
from pathlib import Path

import coverage
import pytest


def assertion_site(exc, item):
    """Only accept test assertions and direct stdlib TestCase assertion calls."""
    if exc.type is not AssertionError:
        return None
    frames = list(exc.traceback)
    library = Path(unittest.case.__file__).resolve()
    helpers = []
    while frames and Path(frames[-1].path).resolve() == library:
        helpers.append(frames.pop().name)
    if helpers and not (helpers[-1].startswith("assert") or helpers[-1] == "fail"):
        return None
    if frames and Path(frames[-1].path).resolve() == item.path.resolve():
        return frames[-1].lineno + 1
    return None


class Evidence:
    def __init__(self, cov):
        self.cov = cov
        self.collected = []
        self.phases = {}
        self.invalid = []
        self.assertions = {}
        self.children = {}
        self.active = None

    def pytest_collection_finish(self, session):
        self.collected = [item.nodeid for item in session.items]

    def pytest_deselected(self, items):
        self.invalid.extend(item.nodeid for item in items)

    def pytest_collectreport(self, report):
        if report.failed or report.skipped:
            self.invalid.append(report.nodeid)

    def track(self, item, method):
        @contextmanager
        def context(*args, **kwargs):
            # Keep repeated parameter sets distinct. Never reuse the parent's
            # coverage for a subtest, even when the parent passes.
            parent = self.active or item.nodeid
            children = self.children.setdefault(item.nodeid, {})
            try:
                params = json.dumps([args, kwargs], sort_keys=True, allow_nan=False)
            except (TypeError, ValueError):
                self.invalid.append(item.nodeid)
                params = ""
            key = hashlib.sha256(params.encode()).hexdigest()
            child = f"{parent}::subtest[{len(children)}:{key}]"
            previous = self.active
            self.active = child
            self.cov.switch_context(child)
            try:
                with method(*args, **kwargs):
                    yield
            finally:
                if child not in children:
                    self.invalid.append(child)
                self.active = previous
                self.cov.switch_context(parent)

        return context

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_call(self, item):
        self.cov.switch_context(item.nodeid)
        try:
            with ExitStack() as stack:
                instance = getattr(item, "instance", None)
                if isinstance(instance, unittest.TestCase):
                    stack.enter_context(
                        patch.object(
                            instance, "subTest", self.track(item, instance.subTest)
                        )
                    )
                for fixture in getattr(item, "funcargs", {}).values():
                    if isinstance(fixture, getattr(pytest, "Subtests", ())):
                        stack.enter_context(
                            patch.object(
                                fixture, "test", self.track(item, fixture.test)
                            )
                        )
                return (yield)
        finally:
            self.cov.switch_context("")

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = yield
        node = self.active or item.nodeid
        phases = self.phases.setdefault(item.nodeid, {})
        if (
            (not self.active and call.when in phases)
            or hasattr(report, "wasxfail")
            or item.get_closest_marker("xfail")
        ):
            self.invalid.append(item.nodeid)
        result = report.outcome.upper()
        if call.when == "call" and report.failed and call.excinfo is not None:
            exc = call.excinfo
            line = assertion_site(exc, item)
            if line is not None:
                result = f"ASSERT:{line}"
                self.assertions[node] = str(exc.value)
        if self.active:
            children = self.children[item.nodeid]
            if node in children or call.when != "call" or report.skipped:
                self.invalid.append(node)
            children[node] = result
        else:
            phases[call.when] = result
        return report


def executable_lines(code):
    # A multiline expression may start on a non-executable line (PEP 626).
    # Retain the physical instruction lines, including untaken branches.
    lines = {n for start, end, n in code.co_lines() if n and start < end}
    for value in code.co_consts:
        if isinstance(value, types.CodeType):
            lines.update(executable_lines(value))
    return lines


def main():
    root = Path.cwd().resolve()
    src = root / "src"
    cov = coverage.Coverage(config_file=False, data_file=None, include=[str(src / "*")])
    cov.clear_exclude()
    plugin = Evidence(cov)
    sys.path.insert(0, str(src))
    groups = sys.argv[1:]
    cov.start()
    try:
        code = pytest.main(
            [
                "-q",
                "--tb=short",
                "--import-mode=importlib",
                "-p",
                "no:cacheprovider",
                "-c",
                "pytest.ini",
                *groups,
            ],
            plugins=[plugin],
        )
    finally:
        cov.stop()
    results = {group: {} for group in groups}
    for node, phases in plugin.phases.items():
        group = node.split("/", 1)[0]
        if (
            set(phases) != {"setup", "call", "teardown"}
            or phases["setup"] != "PASSED"
            or phases["teardown"] != "PASSED"
            or group not in results
        ):
            plugin.invalid.append(node)
            continue
        for key, outcome in [
            (node, phases["call"]),
            *plugin.children.get(node, {}).items(),
        ]:
            if key in results[group]:
                plugin.invalid.append(key)
            results[group][key] = "PASS" if outcome == "PASSED" else outcome

    data = cov.get_data()
    hits = {
        c
        for path in data.measured_files()
        if Path(path).is_relative_to(src)
        for contexts in data.contexts_by_lineno(path).values()
        for c in contexts
        if c
    }
    lines = {}
    for name in json.loads(Path("changed.json").read_text()):
        path = src / name
        executed = data.contexts_by_lineno(str(path))
        module_code = compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
        lines[name] = {
            str(n): sorted(c for c in executed.get(n, ()) if c)
            for n in executable_lines(module_code).union(executed)
        }
    if len(set(plugin.collected)) != len(plugin.collected) or set(plugin.phases) != set(
        plugin.collected
    ):
        plugin.invalid.append("unstable collection")
    Path("observed.json").write_text(
        json.dumps(
            {
                "results": results,
                "assertions": plugin.assertions,
                "lines": lines,
                "hits": sorted(hits),
                "invalid": plugin.invalid,
                "exit": int(code),
            }
        )
    )
    return int(code)


if __name__ == "__main__":
    sys.exit(main())
