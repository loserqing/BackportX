"""Contract and native adapter checks. Run with python examples/behavior/checks.py."""

import hashlib
import json
import os
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from jsonschema import ValidationError

from backportx.behavior_proposal import plan
from backportx.native_cases import (
    check_cases,
    compare_inventory,
    java_tests,
    python_tests,
    read,
)

HERE = Path(__file__).resolve().parent


class Contracts(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.raw = (HERE / "range.json").read_bytes()
        self.data = json.loads(self.raw)
        self.rule = self.data["clauses"][0]
        self.case = self.rule["cases"][0]

    def binding(self, language="java", **patch):
        spec = json.loads((HERE / (language + ".json")).read_bytes())
        raw = json.dumps(self.data).encode()
        spec["proposal_sha256"] = hashlib.sha256(raw).hexdigest()
        spec.update(patch)
        args = SimpleNamespace(
            language=language,
            behavior=self.out / "in.json",
            binding=self.out / "spec.json",
        )
        args.behavior.write_bytes(raw)
        args.binding.write_text(json.dumps(spec))
        return read(args)

    def proposal(self):
        return plan(json.dumps(self.data).encode())

    def test_shared_plan(self):
        proposal = self.proposal()
        a, b = proposal["obligations"]
        self.assertEqual(
            (a["oracle"], b["oracle"]), ("upstream.after", "target.before")
        )
        self.assertEqual({a["formal"], b["formal"]}, {"UNPROVED"})
        for language in ("java", "python"):
            suites = self.binding(language).render()
            self.assertEqual([len(suites[k]) for k in ("focus", "legacy")], [2, 1])

    def test_exception_and_state_are_not_silently_dropped(self):
        proposal = plan((HERE / "state.json").read_bytes())
        rule = proposal["obligations"][0]
        self.assertEqual(rule["formal"], "NOT_REQUESTED")
        self.assertEqual(
            rule["cases"][0]["expect"], {"raises": "empty-queue", "state": {"size": 0}}
        )
        with self.assertRaises(ValueError):
            self.binding(operation="queue.take")
        for case in self.rule["cases"]:
            case["expect"]["state"] = {"size": 1}
        with self.assertRaises(ValueError):
            self.binding()

    def test_addition_needs_a_different_binding(self):
        self.rule["kind"] = "addition"
        self.assertEqual(self.proposal()["obligations"][0]["oracle"], "upstream.after")
        with self.assertRaises(ValueError):
            self.binding()

    def test_state_projection_is_constant(self):
        self.case["expect"]["state"] = {"size": 1}
        with self.assertRaisesRegex(ValueError, "projection"):
            self.proposal()

    def test_untrusted_fields(self):
        for obj, key, val in [
            (self.data, "accepted", True),
            (self.rule, "oracle", "candidate"),
            (self.rule["inputs"]["end"], "$ref", "other"),
            (self.case, "command", "example"),
        ]:
            with self.subTest(key=key), self.assertRaises(ValidationError):
                obj[key] = val
                self.proposal()
            obj.pop(key)

    def test_outside_domain(self):
        for given in [
            {"end": 3},
            {"end": 3, "start": 5, "extra": 2},
            {"end": 3, "start": 4},
            {"start": 8, "end": False},
        ]:
            self.case["given"] = given
            with self.subTest(given=given), self.assertRaises(ValidationError):
                self.proposal()

    def test_conflicting_expectations(self):
        self.case["expect"]["raises"] = "bad-range"
        with self.assertRaises(ValidationError):
            self.proposal()

    def test_repeated_input(self):
        other = deepcopy(self.case)
        other.update(id="other", expect={"returns": -5})
        self.rule["cases"].append(other)
        with self.assertRaisesRegex(ValueError, "stimulus"):
            self.proposal()

    def test_ambiguous_ids(self):
        self.case["id"] = self.rule["cases"][1]["id"]
        with self.assertRaisesRegex(ValueError, "case id"):
            self.proposal()
        self.data["clauses"][1]["id"] = self.rule["id"]
        self.case["id"] = "ok"
        with self.assertRaisesRegex(ValueError, "clause id"):
            self.proposal()

    def test_ambiguous_json(self):
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            plan(b'{"x":0,"x":1}')
        for value in (0.5, float("inf"), 2**53):
            self.case["expect"]["returns"] = value
            with self.assertRaisesRegex(ValueError, "portable"):
                self.proposal()

    def test_unsupported_results(self):
        for value in [2**31, [], {}]:
            self.case["expect"]["returns"] = value
            with self.assertRaises(ValueError):
                self.binding()

    def test_reviewed_bytes(self):
        with self.assertRaises(ValueError):
            self.binding(proposal_sha256=hashlib.sha256(self.raw + b" ").hexdigest())
        b = self.binding()
        (self.out / "in.json").write_bytes(self.raw + b" ")
        with self.assertRaisesRegex(ValueError, "drift"):
            b.check()

    def test_arguments_and_identifiers(self):
        for changes in [
            {"args": ["end"]},
            {"args": ["end", "start", "start"]},
            {"call": "run();oops"},
            {"call": "foo\n"},
            {"script": "anything"},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.binding(**changes)

    def test_java_host_and_ambiguity(self):
        def files(names, extra):
            paths = []
            for name in names:
                base = self.out / ("new" if extra else "old")
                base.mkdir(exist_ok=True)
                path = base / (name + ".java")
                path.write_text("class " + name + " { void keep() {} " + extra + " }")
                paths.append(path)
            return paths

        old = files(["First", "Other"], "")
        new = files(["First", "Other"], "@Test void changed() {}")
        cfg = {"focus": new, "legacy": old, "control": old}
        with self.assertRaisesRegex(ValueError, "unique"):
            java_tests(self.binding(), cfg, self.out)
        b = self.binding(host="Other")
        original = new[1]
        (self.out / "chosen").mkdir()
        java_tests(b, cfg, self.out / "chosen")
        self.assertNotIn("backportxCase", original.read_text())
        self.assertIn("void keep()", cfg["focus"][1].read_text())
        self.assertEqual(
            b.ids["reversed/reversed-short"]["test"], "Other#backportxCase0()"
        )

    def test_state_and_exact_error(self):
        self.data = json.loads((HERE / "state.json").read_bytes())
        spec = {
            "operation": "queue.take",
            "call": "take",
            "args": [],
            "factory": "queues.Queue",
            "state": {"size": "size"},
            "setup": {"initial.size": {"method": "reset"}},
            "exceptions": {"empty-queue": "ValueError"},
        }
        b = self.binding("python", **spec)
        collection = {"legacy": {}}
        python_tests(b, collection, self.out)
        src = next(iter(collection["legacy"].values()))
        self.assertIn("receiver.reset(0)", src)
        self.assertIn("receiver.size()", src)
        self.assertIn("type(exc) is _error", src)
        # Exercise pytest with real code, then change only the post-state.
        fixture = self.out / "behavior" / "queues.py"
        for after, code in ((0, 0), (1, 1)):
            fixture.write_text(
                "class Queue:\n"
                "    def reset(self, value): self.value = value\n"
                "    def size(self): return self.value\n"
                "    def take(self):\n"
                f"        self.value = {after}\n"
                "        raise ValueError()\n"
            )
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-m", "pytest", "-q"],
                cwd=fixture.parent,
                capture_output=True,
                text=True,
                env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
                check=False,
                timeout=30,
            )
            self.assertEqual(proc.returncode, code, proc.stdout)
        spec["exceptions"] = {"empty-queue": "java.lang.IllegalArgumentException"}
        java = self.binding(**spec).render()["legacy"][0][2]
        self.assertIn("assertThrowsExactly", java)
        self.assertIn("receiver.size()", java)

    def test_missing_witness_blocks(self):
        b = self.binding("python")
        python_tests(b, {"focus": {}, "legacy": {}}, self.out)
        runs = {
            stage: {"focus": {}, "legacy": {}}
            for stage in ("before", "after", "target", "candidate", "rollback")
        }
        with self.assertRaisesRegex(ValueError, "unverified"):
            check_cases(b, {"runs": runs, "precision": {"fixed": []}}, self.out)

    def test_preexisting_test_cannot_disappear(self):
        b = self.binding("python")
        python_tests(b, {"focus": {}, "legacy": {}}, self.out)
        base = {
            "runs": {
                k: {s: {"existing": "PASS"} for s in ("legacy", "focus", "control")}
                for k in ("target", "candidate")
            }
        }
        result = deepcopy(base)
        for run in result["runs"].values():
            for row in b.ids.values():
                run[row["suite"]][row["test"]] = "PASS"
        compare_inventory(b, base, result, self.out)
        del result["runs"]["candidate"]["control"]["existing"]
        with self.assertRaisesRegex(ValueError, "changed original"):
            compare_inventory(b, base, result, self.out)

    def test_proposal_text_stays_data(self):
        text = 'line\n"\\u0022 中文'
        self.case["expect"]["returns"] = text
        java = self.binding().render()["focus"][0][2]
        self.assertNotIn(text, java)
        py = self.binding("python").render()["focus"][0][2]
        self.assertIn(repr(text), py)
        compile(py, "suite.py", "exec")

    def test_generated_evidence_drift(self):
        b = self.binding("python")
        python_tests(b, {"focus": {}, "legacy": {}}, self.out)
        b.check()
        (self.out / "behavior/bindings.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "drift"):
            b.check()

    def test_filename_collision(self):
        with self.assertRaisesRegex(ValueError, "collision"):
            python_tests(
                self.binding("python"),
                {"focus": {"test_backportx_focus.py": "# original"}},
                self.out,
            )


if __name__ == "__main__":
    unittest.main()
