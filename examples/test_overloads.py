"""Exercise real Java overloads, bytecode, indirect checks and a discarded result."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from backportx.verify import jdk

OLD = """package sample;
public class Measure {
    private boolean state;
    public boolean state() {return state;}
    public int score() {return 10;}
}
"""
NEW = (
    OLD.rstrip()[:-1]
    + """
    public int score(int n){return n + 1;}
    public long score(long n){return n * 2;}
    public String score(String s){return s.trim();}
    public int score(int... values){return values.length;}
    public void score(boolean b){state=b;}
}
"""
)
HEAD = """package sample;
import static org.junit.jupiter.api.Assertions.*;
import org.junit.jupiter.api.Test;
"""
LEGACY = (
    HEAD
    + """class LegacyTest {
    @Test void keep(){assertEquals(10,new Measure().score());}
}
"""
)
FOCUS = (
    HEAD
    + """class MeasureTest {
    private void expect(int value){assertEquals(21,value);}
    private static class Result {
        final String s;
        Result(String s){this.s=s;}
        void matches(String expected){assertEquals(expected,s);}
    }
    @Test void pair(){
        Measure m=new Measure();
        int value=m.score(20);
        expect(value);
        long result=m.score(20L);
        assertTrue(result>39 && result<41);
    }
    @Test void chain(){
        new Result(new Measure().score("  ABC ")).matches("ABC");
    }
    @Test void varargs(){
        int count=new Measure().score(5,6,7);
        assertEquals(30,count*10);
    }
    @Test void sideEffect(){
        Measure m=new Measure();
        m.score(true);
        assertTrue(m.state());
    }
}
"""
)


def fixture(folder, jar):
    for tree, src in [("before", OLD), ("target", OLD), ("after", NEW)]:
        d = folder / tree / "sample"
        d.mkdir(parents=True)
        (d / "Measure.java").write_text(src)
    subprocess.run(
        [
            jdk() / "javac",
            "-proc:none",
            "--release",
            "8",
            "-d",
            folder / "old",
            folder / "target/sample/Measure.java",
        ],
        check=True,
    )
    (folder / "LegacyTest.java").write_text(LEGACY)
    (folder / "config.json").write_text(
        json.dumps(
            dict(
                classpath=["old", str(jar)],
                focus=["MeasureTest.java"],
                legacy=["LegacyTest.java"],
                release=8,
            )
        )
    )
    for case, focus in [
        ("verified", FOCUS),
        (
            "discarded",
            FOCUS.replace(
                "assertTrue(result>39 && result<41);", "assertEquals(10,m.score());"
            ),
        ),
    ]:
        (folder / "MeasureTest.java").write_text(focus)
        command = [
            sys.executable,
            "-m",
            "backportx",
            "port",
            "--before",
            "before",
            "--after",
            "after",
            "--target",
            "target",
            "--verify",
            "config.json",
            "--trust-tests",
            "--out",
            case,
        ]
        proc = subprocess.run(command, cwd=folder, capture_output=True, text=True)
        print(case, proc.returncode, proc.stderr[:400], flush=True)
        result = json.loads((folder / case / "report.json").read_bytes())
        proof = result["checks"]["new_api"]
        print(result["status"], json.dumps(proof, indent=2), flush=True)
        assert len(proof["descriptors"]) == 5
        assert proof["probes"]["sample.Measure#score(long)"]["verified"] == (
            ["sample.MeasureTest#pair()"] if case == "verified" else []
        )
        if case == "verified":
            assert (
                result["accepted"]
                and proc.returncode == 0
                and result["status"] == "API_EVIDENCE"
            )
            assert (
                proof["probes"]["sample.Measure#score(long)"]["linkage"]
                == "isolated-omission"
            )
        else:
            assert (
                not result["accepted"]
                and proc.returncode == 3
                and result["status"] == "API_UNVERIFIED"
            )
            assert proof["unverified"] == ["sample.Measure#score(long)"]
        assert (folder / "target/sample/Measure.java").read_text() == OLD
        assert (folder / "MeasureTest.java").read_text() == focus
        assert (folder / case / "candidate/src/sample/Measure.java").read_text().count(
            "public long score(long n){return n * 2;}"
        ) == 1


if __name__ == "__main__":
    jar = Path(sys.argv[1]).resolve(strict=True)
    if len(sys.argv) > 2:
        path = Path(sys.argv[2]).resolve()
        path.mkdir()
        fixture(path, jar)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            fixture(Path(tmp), jar)
