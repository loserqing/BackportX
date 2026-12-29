"""Executable Java 17 checks for object values and mutually referencing overloads."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from backportx.verify import jdk

OLD = """package samples;
import java.util.*;
public class Ledger {
    public record Row(int units, String label) {}
    public static final class Amount {
        public final long units;
        public Amount(long units) { this.units=units; }
    }
    public static final class Opaque {
        private final int id;
        public Opaque(int id) { this.id=id; }
        public int id() {return id;}
    }
    public final int[] stored={7,4};
    public int size(){return stored.length;}
}
"""
ADDED = """
    public Optional<List<Row>> rows(String key) {return rows(key,1);}
    public Optional<List<Row>> rows(String key,int count) {
        if (count < 1) return rows(key);
        return Optional.of(List.of(new Row(count,key)));
    }
    public Map<String, Amount> balances() {return Map.of("one",new Amount(9));}
    public int[] snapshot() {return stored;}
"""
TEST = """package samples;
import static org.junit.jupiter.api.Assertions.*;
import org.junit.jupiter.api.Test;
class LedgerTest {
    @Test void delegated(){
        var ledger=new Ledger();
        var row=ledger.rows("office").orElseThrow().get(0);
        assertEquals(1,row.units());
    }
    @Test void mapping(){
        var entry=new Ledger().balances().get("one");
        assertEquals(9L,entry.units);
    }
    @Test void copied(){
        Ledger ledger=new Ledger();
        assertArrayEquals(new int[]{7,4},ledger.snapshot());
        assertEquals(7,ledger.stored[0]);
    }
}
"""
LEGACY = """package samples;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
class LegacyTest { @Test void legacy(){assertEquals(2,new Ledger().size());} }
"""
NEG = """package samples;
import static org.junit.jupiter.api.Assertions.*;
import org.junit.jupiter.api.Test;
class LedgerTest {
    @Test void nonNull(){assertNotNull(new Ledger().balances());}
    @Test void identity(){
        Ledger ledger=new Ledger();
        assertSame(ledger.stored,ledger.snapshot());
    }
    @Test void inaccessible(){assertEquals(9,new Ledger().opaque().id());}
}
"""
UNOBSERVED = """
    public Map<String,Amount> balances(){return Map.of("one",new Amount(9));}
    public int[] snapshot(){return stored;}
    public Opaque opaque(){return new Opaque(9);}
"""


def fixture(folder, jar):
    for tree in ("before", "target", "after"):
        src = folder / tree / "samples"
        src.mkdir(parents=True)
        (src / "Ledger.java").write_text(OLD)
    subprocess.run(
        [
            jdk() / "javac",
            "-proc:none",
            "-parameters",
            "--release",
            "17",
            "-d",
            folder / "old",
            folder / "target/samples/Ledger.java",
        ],
        check=True,
    )
    (folder / "LegacyTest.java").write_text(LEGACY)
    (folder / "config.json").write_text(
        json.dumps(
            dict(
                classpath=["old", str(jar)],
                focus=["LedgerTest.java"],
                legacy=["LegacyTest.java"],
                release=17,
            )
        )
    )
    for tag, methods, test in [("checked", ADDED, TEST), ("rejected", UNOBSERVED, NEG)]:
        (folder / "after/samples/Ledger.java").write_text(
            OLD.rstrip()[:-1] + methods + "}\n"
        )
        (folder / "LedgerTest.java").write_text(test)
        args = [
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
            tag,
        ]
        proc = subprocess.run(
            args, cwd=folder, capture_output=True, text=True, timeout=180
        )
        result = json.loads((folder / tag / "report.json").read_bytes())
        print(tag, proc.returncode, result["status"], proc.stderr[:250], flush=True)
        proof = result["checks"]["new_api"]
        probes = proof["probes"]
        print(json.dumps(proof, indent=2), flush=True)
        assert result["focus"]["counts"] == {"PASS": 3}
        assert (folder / "target/samples/Ledger.java").read_text() == OLD
        assert (folder / "LedgerTest.java").read_text() == test
        if tag == "checked":
            assert (
                result["accepted"]
                and proc.returncode == 0
                and len(proof["witnessed"]) == 4
            )
            inner = probes["samples.Ledger#rows(String,int)"]
            assert (
                inner["linkage"] == "isolated-omission"
                and inner["omission"]["kind"] == "compiled-method"
            )
            assert all(
                z["control_stable"] and z["copy_stable"] for z in probes.values()
            )
        else:
            assert (
                proc.returncode == 3
                and result["status"] == "API_UNVERIFIED"
                and len(proof["unverified"]) == 3
            )
            assert not probes["samples.Ledger#snapshot()"]["copy_stable"]
            assert not probes["samples.Ledger#opaque()"]["control_observed"]
            assert not probes["samples.Ledger#balances()"]["assertions"]


if __name__ == "__main__":
    jar = Path(sys.argv[1]).resolve(strict=True)
    if len(sys.argv) > 2:
        path = Path(sys.argv[2]).resolve()
        path.mkdir()
        fixture(path, jar)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            fixture(Path(tmp), jar)
