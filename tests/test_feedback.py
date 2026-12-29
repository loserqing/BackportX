"""Only a repeatable, localized old/new conflict permits a second proposal."""

import unittest
from unittest.mock import Mock
from backportx.feedback import conflict, partition, propose, calls, retry
from backportx.model import Snapshot, txt, changed, name, walk


def sample():
    outcome = dict(status="COMPLETE", counts={"PASS": 1})
    stable = dict(status="COMPARED", counts={"UNCHANGED": 1}, differences={})
    scopes = dict(
        control=stable,
        legacy=stable,
        focus=dict(
            status="COMPARED",
            counts={"MAIN_TARGET_RECOVERY": 1},
            differences={"new-case": {"target": True, "stages": [{"outcome": "PASS"}]}},
        ),
    )
    witness = dict(
        status="REQUIRED", member="check", cases=["new-case"], runs_per_variant=2
    )
    providers = [dict(member="helper", companions=[dict(member="check")])]
    row = dict(
        status="REVIEW",
        counts={"DEPENDENCY_REGRESSION": 1},
        coverage=dict(methods={"check": "EXECUTED"}),
        guard_probe=dict(member="check", deltas={"private-case": ["PASS", "FAIL"]}),
        differences={"private-case": {"status": "DEPENDENCY_REGRESSION"}},
    )
    audit = dict(
        status="REGRESSION",
        environment={"status": "REBUILT"},
        dependencies_only=True,
        suites=scopes,
        regression=dict(providers=row),
        regressions={"providers": ["private-case"]},
    )
    return dict(
        history=dict(guard_probe=witness, providers=providers),
        intent=dict(results=dict(full=outcome, repeat=outcome)),
        historical_audit=audit,
        contract={"existing": ["main"]},
    )


def programs():
    template = """class Buffer {
    void insert(byte[] a, byte[] b) {
      %s
    }
    boolean bad(byte[] a){return a == null;}
    void join(byte[] a, byte[] b){
      if (a == null || b == null || a.length != b.length) throw new IllegalArgumentException();
      if (bad(a)) throw new IllegalArgumentException();
      insert(a,b);
    }
    }"""

    def unit(check):
        return Snapshot({"Buffer.java": template % check})

    base = unit("if (b == null) throw new IllegalStateException();")
    draft = unit("if (bad(a)) throw new IllegalArgumentException();")
    keys = tuple(
        next(k for k, m in draft.members.items() if name(m.node) == n)
        for n in ("insert", "bad", "join")
    )
    return base, draft, keys


class FeedbackTests(unittest.TestCase):
    def test_both_directions_required(self):
        self.assertEqual(conflict(sample()), ("check", "helper", "main"))
        for branch in (
            "environment",
            "repeat",
            "recovery",
            "drift",
            "scope",
            "coverage",
            "accepted",
            "signal",
        ):
            report = sample()
            a = report["historical_audit"]
            row = a["regression"]["providers"]
            if branch == "environment":
                a["environment"]["status"] = "UNAVAILABLE"
            if branch == "repeat":
                report["intent"]["results"].pop("repeat")
            if branch == "drift":
                a["suites"]["legacy"]["counts"] = {"IDENTITY_DRIFT": 1}
            if branch == "coverage":
                row["coverage"]["methods"]["check"] = "NOT_EXECUTED"
            if branch == "scope":
                a["regressions"]["focus"] = ["another-case"]
            if branch == "recovery":
                row["guard_probe"]["deltas"]["private-case"] = ["FAIL", "PASS"]
            if branch == "accepted":
                report["accepted"] = True
            if branch == "signal":
                report["history"]["guard_probe"]["runs_per_variant"] = 1
            self.assertIsNone(conflict(report), branch)

    def test_no_signal_no_call(self):
        client = Mock()
        trace = {}
        self.assertIsNone(
            retry(client, {}, None, None, None, None, None, None, None, trace)
        )
        client.request.assert_not_called()
        self.assertEqual(trace["feedback"]["calls"], 0)

    def test_no_test_data_and_stop(self):
        client = Mock()
        client.request.return_value = {"action": "stop"}
        record = {}
        report = sample()
        report["history"]["guard_probe"]["log"] = "secret data"
        with self.assertRaisesRegex(ValueError, "abstained"):
            propose(client, report, *programs(), record)
        self.assertEqual(record["status"], "ABSTAINED")
        payload = str(client.request.call_args.args)
        for text in ("new-case", "private-case", "secret data"):
            self.assertNotIn(text, payload)

    def test_no_other_fields(self):
        client = Mock()
        client.request.return_value = {
            "action": "partition",
            "condition": "a == null",
            "other": "x",
        }
        with self.assertRaisesRegex(ValueError, "invalid selector"):
            propose(client, sample(), *programs(), {})

    def test_both_guards_preserved(self):
        old, new, keys = programs()
        expr = "a != null && b != null && a.length == b.length"
        result, node = partition(old, new, keys, expr)
        self.assertEqual(txt(node), "(" + expr + ")")
        self.assertEqual(changed(new, result), {keys[0]: "modified"})
        self.assertIn(
            "if (bad(a)) throw new IllegalArgumentException();",
            result.sources["Buffer.java"],
        )
        self.assertIn(
            "if (b == null) throw new IllegalStateException();",
            result.sources["Buffer.java"],
        )

    def test_untrusted_selectors(self):
        for expr in (
            "true",
            "a.length == 42",
            "a = b",
            "a /* ok */ == null",
            "b == null) {} else {",
            "bad(a)",
            "a.clone() == b",
            "a.length++ == b.length",
            "a[0] == b[0]",
            "z == null",
            "",
        ):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                partition(*programs(), expr)

    def test_missing_binding(self):
        _, new, keys = programs()
        m = new.members[keys[0]]
        call = next(n for n in walk(m.body) if n.type == "method_invocation")
        with self.assertRaisesRegex(ValueError, "unbound"):
            calls(m, dict(calls={}), call)

    def test_source_only_json_contract(self):
        client = Mock()
        client.request.return_value = {"action": "select", "id": "option1"}
        self.assertEqual(
            propose(client, sample(), *programs(), {}),
            "!(a == null || b == null || a.length != b.length)",
        )
        self.assertIn("json", client.request.call_args.args[0].lower())

    def test_coverage_cannot_be_traded_for_green_results(self):
        import copy
        from pathlib import Path
        from backportx.feedback import compare

        previous = sample()
        previous["historical_audit"]["regression"]["providers"].update(
            tests={"A": ["B.java"]}, instances=2
        )
        for missing in (
            dict(instances=1),
            dict(tests={}),
            dict(coverage=dict(methods={"check": "NOT_EXECUTED"})),
        ):
            current = copy.deepcopy(previous)
            current["historical_audit"]["regression"]["providers"].update(
                status="MATCH", **missing
            )
            self.assertFalse(
                any(compare(previous, current, Path("old"), Path("new")).values())
            )

    def test_real_selector_both_paths(self):
        import tempfile
        from pathlib import Path
        from backportx.verify import jdk, command

        old, new, keys = programs()
        condition = "a != null && b != null && a.length == b.length"
        updated, _ = partition(old, new, keys, condition)
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            java = folder / "Buffer.java"
            java.write_text(
                updated.sources["Buffer.java"]
                + """
            class Probe {
              public static void main(String[] args) {
                Buffer b=new Buffer();
                b.join(new byte[1],new byte[1]);
                try { b.insert(null,null); throw new AssertionError(); }
                catch(IllegalStateException expected) { }
              }
            }
            """
            )
            self.assertEqual(
                command(folder, "compile", [jdk() / "javac", "-proc:none", java])[0], 0
            )
            self.assertEqual(
                command(folder, "exercise", [jdk() / "java", "-cp", folder, "Probe"])[
                    0
                ],
                0,
            )

    def test_ordered_aliases_and_varargs(self):
        from backportx.domains import choices

        def options(middle):
            unit = Snapshot(
                {
                    "Data.java": """class Data {
                void check(int[] x,int... y) {}
                void helper() {}
                void store(int[] x,int[] y) {
                    if (x == null || y == null) throw new IllegalArgumentException();
                    %s
                    helper();
                }
            }"""
                    % middle
                }
            )
            byname = {name(m.node): m for m in unit.members.values()}
            return choices(byname["store"], byname["check"], byname["helper"])

        prefix = "!(x == null || y == null)"
        self.assertEqual(
            options(
                "int size=x.length; if (size != y.length) throw new IllegalStateException();"
            ),
            [prefix, prefix + " && !((x.length) != y.length)"],
        )
        for s in ("x = y;", "for(;;) break;", "if (flag) throw new Error();", "run();"):
            with self.subTest(source=s), self.assertRaises(ValueError):
                options(s)

    def test_cannot_submit_new_condition(self):
        for response in (
            {"action": "select", "id": "option30"},
            {"action": "partition", "condition": "a != null"},
            {"action": "select", "id": "option1", "body": "other"},
        ):
            with (
                self.subTest(answer=response),
                self.assertRaisesRegex(ValueError, "invalid selector"),
            ):
                client = Mock()
                client.request.return_value = response
                propose(client, sample(), *programs(), {})


class LocalFeedbackTests(unittest.TestCase):
    def test_caller_prefix(self):
        from backportx.feedback import local_condition

        base, draft, keys = programs()
        rec = {}
        expr = local_condition(base, draft, keys, rec)
        self.assertEqual(rec["policy"], "longest_rejection_prefix")
        self.assertIn("a.length != b.length", expr)
        self.assertNotIn("bad(", expr)

    def test_normal_exit_is_not_a_rejection(self):
        from backportx.feedback import local_condition

        base, draft, keys = programs()
        draft = Snapshot(
            {
                "Buffer.java": draft.sources["Buffer.java"].replace(
                    "throw new IllegalArgumentException();", "return;"
                )
            }
        )
        with self.assertRaisesRegex(ValueError, "no rejection prefix"):
            local_condition(base, draft, keys, {})

    def test_no_observed_regression_no_offline_retry(self):
        trace = {}
        self.assertIsNone(
            retry(None, {}, None, None, None, None, None, None, None, trace)
        )
        self.assertEqual(trace["feedback"], {"status": "NOT_ROUTED", "calls": 0})
