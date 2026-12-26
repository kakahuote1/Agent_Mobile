"""Collection and visible content extraction use controlled pages."""

import unittest
from Agent_Mobile.agent import Agent
from Agent_Mobile.demo import Demo
from Agent_Mobile.content import Accumulator, Collect, dom_rows


def page(*labels, partial=False):
    return {
        "nodes": [
            {"text": s, "key": str(i), "role": "Button"} for i, s in enumerate(labels)
        ],
        "truncated": partial,
    }


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.plan = Collect(
            op="collect",
            when="列表",
            first="row1",
            end="row4",
            query="row",
            identity="text",
            expected=4,
        )

    def test_overlap(self):
        buf = Accumulator(self.plan)
        self.assertFalse(buf.add(page("row1", "row2")))
        self.assertTrue(buf.add(page("row2", "row3", "row4")))
        self.assertTrue(buf.result("end_marker")["complete"])
        self.assertEqual(len(buf.items), 4)

    def test_missing_coverage(self):
        for initial in (page("row1", "row2", partial=True), page("row2"), page("row1")):
            buf = Accumulator(self.plan)
            buf.add(initial)
            buf.add(page("row2", "row3", "row4"))
            self.assertFalse(buf.result("end_marker")["complete"])

    def test_ambiguous_keys_preserved(self):
        buf = Accumulator(self.plan)
        buf.add(page("row1", "row2", "row2"))
        buf.add(page("row2", "row3", "row4"))
        self.assertGreaterEqual(len(buf.items), 5)
        self.assertFalse(buf.result("end_marker")["complete"])

    def test_unmarked_never_complete(self):
        buf = Accumulator(Collect(op="collect", when="列表"))
        buf.add(page("same", "same"))
        self.assertEqual(len(buf.items), 2)
        self.assertFalse(buf.result("unchanged")["complete"])

    def test_filtered_export(self):
        self.assertEqual(
            dom_rows('[{"tag":"H1","text":"Hello","value":"private"}]', "he", 3),
            [{"tag": "H1", "text": "Hello"}],
        )

    def test_no_export_without_opt_in(self):
        a = Agent(Demo())
        self.addCleanup(a.close)
        p = a.run(app="笔记")
        self.assertEqual(a.inspect("dom", view=p["view"])["code"], "DOM_NOT_ENABLED")

    def test_limited_pages(self):
        a = Agent(Demo())
        self.addCleanup(a.close)
        p = a.run(app="笔记")
        r = a.run(
            view=p["view"],
            steps=[{"op": "collect", "when": "笔记列表", "max_pages": 1}],
        )
        self.assertFalse(r["complete"])
        self.assertEqual(r["reason"], "max_pages")
        self.assertEqual(a.e.link.inputs, [])
