from concurrent.futures import ThreadPoolExecutor
import json
import unittest
from Agent_Mobile.agent import Agent
from Agent_Mobile.demo import Demo


class AgentInterface(unittest.TestCase):
    def setUp(self):
        self.api = Agent(Demo(), aliases={"笔记": "demo.notes"})
        self.addCleanup(self.api.close)

    def start(self):
        p = self.api.run(app="笔记")
        self.assertEqual(p["status"], "done")
        return p["view"]

    def test_find(self):
        for word, action in [
            ("向下滑动", "scroll"),
            ("输入文字", "fill"),
            ("返回上一页", "back"),
        ]:
            self.assertEqual(self.api.find(query=word)["items"][0]["op"], action)

    def test_invalid_before_launch(self):
        r = self.api.run(
            app="笔记",
            steps=[
                dict(op="tap", text="新建笔记", when="笔记列表"),
                dict(op="fill", value="PRIVATE"),
            ],
        )
        self.assertEqual((r["code"], r["stopped_at"]), ("INVALID_PLAN", 2))
        self.assertNotIn("PRIVATE", str(r))
        self.assertIsNone(self.api.e.link)

    def test_new_app_needs_context(self):
        p = self.api.run(app="笔记", steps=[dict(op="tap", text="新建笔记")])
        self.assertEqual(p["code"], "WHEN_REQUIRED")
        self.assertFalse(self.api.e.link.inputs)

    def test_repair(self):
        r = self.api.run(
            app="笔记",
            steps=[
                dict(op="tap", text="新建笔记", when="笔记列表"),
                dict(op="tap", text="保存"),
            ],
        )
        self.assertEqual(r["code"], "TARGET_NOT_FOUND")
        self.assertEqual(r["completed"], 1)
        self.assertEqual(r["candidates"][0]["text"], "保存草稿")
        self.assertEqual(
            self.api.run(
                view=r["view"], steps=[{"op": "tap", "ref": r["candidates"][0]["ref"]}]
            )["status"],
            "done",
        )
        self.assertEqual(self.api.e.link.inputs, ["tap", "tap"])

    def test_old_ref_and_status(self):
        v = self.start()
        self.assertEqual(self.api.inspect("query", view=v, query="笔记")["view"], v)
        fresh = self.api.inspect("refresh")["view"]
        self.assertEqual(self.api.inspect("status")["view"], fresh)
        self.assertEqual(
            self.api.run(view=v, steps=[dict(op="tap", ref=2)])["code"], "STALE_VIEW"
        )
        self.assertFalse(self.api.e.link.inputs)

    def test_duplicate(self):
        v = self.start()
        self.api.e.link.duplicate = True
        r = self.api.run(view=v, steps=[dict(op="tap", text="新建笔记")])
        self.assertEqual((r["code"], len(r["candidates"])), ("AMBIGUOUS", 2))
        self.assertFalse(self.api.e.link.inputs)

    def test_replay_and_conflict(self):
        v = self.start()
        args = dict(
            view=v, request_id="job-17", steps=[dict(op="tap", text="新建笔记")]
        )
        with ThreadPoolExecutor(2) as pool:
            r = list(pool.map(lambda _: self.api.run(**args), range(2)))
        self.assertEqual(self.api.e.link.inputs, ["tap"])
        self.assertEqual(sum(bool(i.get("replayed")) for i in r), 1)
        self.assertEqual(
            self.api.run(**{**args, "steps": [{"op": "back"}]})["code"], "ID_CONFLICT"
        )

    def test_consumed(self):
        v = self.start()
        with ThreadPoolExecutor(2) as pool:
            results = list(
                pool.map(
                    lambda _: self.api.run(view=v, steps=[dict(op="tap", ref=2)]),
                    range(2),
                )
            )
        self.assertEqual(sum(r["status"] == "done" for r in results), 1)
        self.assertEqual(self.api.e.link.inputs, ["tap"])

    def test_uncertain(self):
        v = self.start()
        self.api.e.link.disappear = True
        args = dict(view=v, request_id="job-81", steps=[dict(op="tap", ref=2)])
        self.assertEqual(self.api.run(**args)["status"], "uncertain")
        self.assertIsNone(self.api.e.link)
        self.assertTrue(self.api.run(**args)["replayed"])

    def test_no_editor_echo(self):
        body = "only-for-explicit-read"
        r = self.api.run(
            app="笔记",
            request_id="job-19",
            steps=[
                dict(op="tap", text="新建笔记", when="笔记列表"),
                dict(op="fill", resource="demo.notes:id/body", value=body),
            ],
        )
        self.assertEqual(r["status"], "done")
        self.assertNotIn(body, json.dumps(r))
        self.assertNotIn(body, str(self.api.receipts))
        self.assertEqual(
            self.api.run(
                view=r["view"], steps=[dict(op="read", resource="demo.notes:id/body")]
            )["read"][0]["text"],
            body,
        )
