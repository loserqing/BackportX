from unittest import TestCase

from backportx.downstream import project
from backportx.model import Snapshot, changed, name, walk


def program(suffix="", *, duplicate=False, side="", consume=True, link=True):
    def function(symbol):
        use = "send(x);" if consume else ""
        return f"Item {symbol}() {{ Item x = read(){suffix}; {use} {side} return x; }}"

    other = function("other") if duplicate else ""
    source = (
        "class Store { Item load() {"
        + ("other();" if duplicate else "")
        + "return data();}"
        + function("data")
        + other
        + "}"
    )
    snapshot = Snapshot({"Store.java": source})
    calls = {}
    for member in snapshot.members.values():
        for n in walk(member.body):
            if n.type == "method_invocation" and link:
                calls[f"Store.java:{n.start_byte}:{n.end_byte}"] = {
                    "declaration": "Store#" + name(n) + "()"
                }
    return snapshot, dict(status="OK", calls=calls)


class DownstreamTests(TestCase):
    def run_transfer(self, suffix=".buffer().limit(7)", link=True, side="", **options):
        old, current = program(link=link, **options)
        donor, upstream = program(suffix, side=side, **options)
        return project(donor, donor, old, old, ["Store#load()"], upstream, current)

    def test_transfer_one_initializer(self):
        updated, key, path = self.run_transfer()
        self.assertEqual(path, ["Store#load()", "Store#data()"])
        self.assertEqual(changed(program()[0], updated), {key: "modified"})
        self.assertIn("read().buffer().limit(7)", updated.sources["Store.java"])

    def test_requires_compiler_edge_and_unique_shared_value(self):
        for kwargs in [dict(link=False), dict(duplicate=True), dict(consume=False)]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.run_transfer(**kwargs)

    def test_no_state_edits_or_dynamic_arguments(self):
        for kwargs in [
            dict(side="flush();"),
            dict(suffix=".resize(f())"),
            dict(suffix=".set(v)"),
        ]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.run_transfer(**kwargs)
