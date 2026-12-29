from pathlib import Path
import tempfile
import unittest
from collections import Counter
from backportx.verify import judge, save


class Contracts(unittest.TestCase):
    def check_case(
        self, before="FAIL", after="PASS", legacy="PASS", api="OK", rename=False
    ):
        def result(s):
            return dict(status="COMPLETE", counts=dict(Counter(s.values())))

        with tempfile.TemporaryDirectory() as tmp:
            w = Path(tmp)
            d = w / "build"
            d.mkdir()
            old = {"focus": {"case": before}, "legacy": {"old": "PASS"}}
            new = {
                "focus": {"other" if rename else "case": after},
                "legacy": {"old": legacy},
            }
            for label in old:
                save(w / (label + ".json"), old[label])
                save(d / (label + ".json"), new[label])
                save(
                    d / (label + "-errors.json"),
                    {k: {"message": "mismatch"} for k in new[label]},
                )
            return judge(
                w,
                d,
                {k: result(v) for k, v in old.items()},
                result(new["legacy"]),
                result(new["focus"]),
                api,
            )

    def test_evidence(self):
        self.assertEqual(self.check_case()["status"], "FIX_EVIDENCE")

    def test_no_delta(self):
        self.assertEqual(self.check_case("PASS")["status"], "NO_DELTA")

    def test_runtime(self):
        self.assertEqual(self.check_case("ERROR")["status"], "RUNTIME_DELTA")

    def test_drift(self):
        self.assertEqual(self.check_case(rename=True)["status"], "FOCUS_NOT_COMPARABLE")

    def test_regression(self):
        r = self.check_case(legacy="FAIL")
        self.assertEqual(r["status"], "LEGACY_CONFLICT")
        self.assertIn("old", r["checks"]["legacy"]["conflicts"])

    def test_abi(self):
        self.assertEqual(self.check_case(api="CHANGED")["status"], "API_REVIEW")

    def test_skipped(self):
        self.assertNotEqual(self.check_case(after="SKIP")["status"], "FIX_EVIDENCE")
