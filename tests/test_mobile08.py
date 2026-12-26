"""Phone replay fixtures. No adb commands and no real location data."""

import io
import unittest
from unittest.mock import Mock, patch
from PIL import Image

from Agent_Mobile.agent import Agent
from Agent_Mobile.common import Halt
from Agent_Mobile.demo import Demo, DemoScreen
from Agent_Mobile.device import Adb
from Agent_Mobile.fleet import Fleet
from Agent_Mobile.targets import parse_listing
from Agent_Mobile.views import resolve
from Agent_Mobile.steps import Step


def node(path, text="", bounds=(10, 10, 100, 80), **kw):
    return dict(
        key=path + "-a", path=path, text=text, role="View", bounds=list(bounds), **kw
    )


def icon():
    return [
        node("r.1", desc="公交地铁", click=True, long=True),
        node("r.1.2.0", "公交地铁", (20, 40, 90, 75)),
    ]


class Selection(unittest.TestCase):
    def test_one_icon_with_caption(self):
        page = {"nodes": icon()}
        cmd = Agent(Demo()).e._command(
            Step(op="tap", text="公交地铁", when="公交地铁"),
            page | dict(width=200, height=200, rotation=0),
        )
        self.assertEqual(cmd["key"], "r.1-a")
        self.assertEqual(cmd["anchor"], cmd["key"])

    def test_never_collapse_distinct_buttons(self):
        for change in (
            {"path": "r.10.0"},
            {"click": True},
            {"bounds": [0, 0, 30, 30]},
            {"enabled": False},
            {"scroll": True},
            {"edit": True},
            {"long": True},
        ):
            nodes = icon()
            nodes[1].update(change)
            with self.subTest(change=change), self.assertRaises(Halt):
                resolve(Step(op="tap", text="公交地铁"), {"nodes": nodes}, {})
        for extra in [node("r.1.2", click=True), node("r.2", "公交地铁", click=True)]:
            with self.assertRaises(Halt):
                resolve(
                    Step(op="tap", text="公交地铁"), {"nodes": [*icon(), extra]}, {}
                )

    def test_editor_echo_cannot_be_tapped_as_a_result(self):
        field = node("r.0", "地铁图", edit=True, focus=True, click=True)
        result = node("r.1", "地铁图", (10, 100, 100, 180))
        step = Step(op="tap", text="地铁图", when="地铁图")
        self.assertIs(
            resolve(step, {"nodes": [field, result]}, {}, after_fill=True)[0], result
        )
        with self.assertRaises(Halt):
            resolve(step, {"nodes": [field, result]}, {})
        with self.assertRaises(Halt):
            resolve(
                step, {"nodes": [field, dict(result, click=True)]}, {}, after_fill=True
            )
        with self.assertRaises(Halt):
            resolve(
                step,
                {"nodes": [field, result, dict(result, path="r.2")]},
                {},
                after_fill=True,
            )
        with self.assertRaises(Halt):
            resolve(Step(op="read", text="地铁图"), {"nodes": [field, result]}, {})


class Capture(unittest.TestCase):
    def setUp(self):
        self.a = Agent(Demo())
        self.view = self.a.run(app="demo.notes")["view"]
        self.screen = self.a.e.link
        self.addCleanup(self.a.close)
        im = io.BytesIO()
        Image.new("RGB", (1080, 2160), "white").save(im, "PNG")
        self.png = im.getvalue()

    def test_delayed_search_result_ignores_only_our_own_echo(self):
        sent = []
        count = 0

        def dispatch(q):
            nonlocal count
            if q["op"] == "observe":
                count += 1
                page = self.screen._screen()
                page["nodes"] = [
                    node(
                        "r.0",
                        "地铁图" if sent else "",
                        edit=True,
                        focus=True,
                        click=True,
                    )
                ]
                if count >= 3:
                    page["nodes"].append(node("r.1", "地铁图", (10, 100, 100, 180)))
                return page
            sent.append(q["key"])
            return {"sent": True, "verified": True}

        self.screen.request = dispatch
        fresh = self.a.inspect(mode="refresh")
        count = 0
        r = self.a.run(
            view=fresh["view"],
            steps=[
                {
                    "op": "fill",
                    "ref": 1,
                    "value": "地铁图",
                    "until": "地铁图",
                    "settle_ms": 0,
                },
                {"op": "tap", "text": "地铁图", "when": "地铁图", "settle_ms": 0},
            ],
        )
        self.assertEqual(r["confirmed"], 2, r)
        self.assertEqual(sent, ["r.0-a", "r.1-a"])

    def test_one_change_recaptures_without_input(self):
        def capture():
            self.screen.saved = "x"
            return self.png

        self.screen.screenshot = Mock(side_effect=capture)
        meta, image = self.a.inspect(mode="screenshot", view=self.view)
        self.assertEqual(self.screen.screenshot.call_count, 2)
        self.assertTrue(image)
        self.assertTrue(self.a._valid(meta["view"]))
        self.assertFalse(self.screen.inputs)

    def test_dynamic_screen_returns_tree_only(self):
        def capture():
            self.screen.revision += 1
            return self.png

        self.screen.screenshot = Mock(side_effect=capture)
        out = self.a.inspect(mode="screenshot", view=self.view)
        self.assertEqual(out["code"], "CAPTURE_CHANGED")
        self.assertEqual(self.screen.screenshot.call_count, 2)
        self.assertFalse(self.a.e.visual)
        self.assertNotIn("image", out)
        self.assertTrue(self.a._valid(out["view"]))
        self.assertEqual(self.a.run(view=self.view)["code"], "STALE_VIEW")

    def test_change_of_orientation_never_retries(self):
        def capture():
            self.screen.rotation = 1
            return self.png

        self.screen.screenshot = Mock(side_effect=capture)
        out = self.a.inspect(mode="screenshot", view=self.view)
        self.assertEqual(self.screen.screenshot.call_count, 1)
        self.assertNotIn("image", out)
        self.assertFalse(self.a.e.visual)

    def test_unverified_webview_tap_is_not_success_evidence(self):
        old = self.screen._screen
        self.screen._screen = lambda: dict(old(), webview=True)
        self.screen.request = Mock(
            side_effect=lambda q: self.screen._screen()
            if q["op"] == "observe"
            else {"sent": True}
        )
        out = self.a.run(
            view=self.view, steps=[{"op": "tap", "text": "新建笔记", "settle_ms": 0}]
        )
        self.assertEqual(out["confirmed"], 1)
        self.assertEqual(out["effect"], "no_tree_change")
        self.assertEqual(out["next"], "screenshot")
        self.assertEqual(
            sum(c.args[0]["op"] == "tap" for c in self.screen.request.call_args_list), 1
        )

    def test_scaled_crop_point_and_stale_rejection(self):
        self.screen.screenshot = lambda: self.png
        meta, _ = self.a.inspect(
            mode="screenshot",
            view=self.view,
            region=[100, 200, 900, 1800],
            max_edge=400,
        )
        original = self.screen.request
        self.screen.request = Mock(wraps=original)
        result = self.a.run(
            view=meta["view"],
            steps=[{"op": "point", "image_xy": [50, 100], "settle_ms": 0}],
        )
        self.assertEqual(result["confirmed"], 1)
        inp = next(
            c.args[0]
            for c in self.screen.request.call_args_list
            if c.args[0]["op"] == "point"
        )
        self.assertEqual((inp["x"], inp["y"]), (302, 602))
        bad = self.a.run(
            view=result["view"], steps=[{"op": "point", "image_xy": [2, 3]}]
        )
        self.assertEqual(bad["input"], "not_sent")
        self.assertEqual(self.screen.inputs, ["point"])

    def test_image_coordinates_fail_closed(self):
        self.screen.screenshot = lambda: self.png
        for case in ("outside", "changed", "expired"):
            fresh = self.a.inspect(mode="refresh")
            meta, _ = self.a.inspect(
                mode="screenshot", view=fresh["view"], max_edge=400
            )
            if case == "changed":
                self.screen.revision += 1
            if case == "expired":
                self.a.e.captured -= 16
            point = [200, 10] if case == "outside" else [20, 20]
            out = self.a.run(
                view=meta["view"],
                steps=[{"op": "point", "image_xy": point, "when": "笔记列表"}],
            )
            self.assertEqual(out["input"], "not_sent")
        self.assertFalse(self.screen.inputs)

    def test_swipe_precheck_and_direction(self):
        agent = self.a
        agent.e.raw.update(revision=42, stamp=220)
        self.screen.inline = True
        action = Step(op="swipe", direction="up", when="笔记列表")
        cmd = agent.e._conditional_action(action)
        self.assertEqual(cmd["requireRevision"], 42)
        self.assertGreater(cmd["y"], cmd["y2"])
        self.assertEqual(cmd["stamp"], 220)
        self.assertIsNone(
            agent.e._conditional_action(Step(op="swipe", direction="down"))
        )
        self.assertIsNone(
            agent.e._conditional_action(
                Step(op="scroll", until="笔记列表", when="笔记列表")
            )
        )
        with self.assertRaises(ValueError):
            Step(op="swipe", direction="up", xy=[10, 20, 30, 40])

    def test_swipe_precheck_avoids_extra_observe(self):
        def run(action):
            agent = Agent(Demo())
            view = agent.run(app="demo.notes")["view"]
            self.addCleanup(agent.close)
            link = agent.e.link
            agent.e.raw.update(revision=2, stamp=4)
            link.inline = True
            link.decode = lambda x: x
            link.request = Mock(return_value={"sent": True, "after": link._screen()})
            out = agent.run(view=view, steps=[action])
            self.assertEqual(out["confirmed"], 1)
            self.assertEqual(link.request.call_count, 1)

        run({"op": "swipe", "direction": "up", "when": "笔记列表"})
        run({"op": "scroll", "when": "笔记列表"})


class Phones(unittest.TestCase):
    def setUp(self):
        self.backend = Adb(adb="fake", packages={"demo.notes"})
        self.listing = parse_listing(
            "PHONE device model:TEST transport_id:17\nemulator-5554 device transport_id:4\n"
        )
        listing = patch.object(Adb, "listing", return_value=self.listing)
        self.list = listing.start()
        self.addCleanup(listing.stop)
        self.fleet = Fleet({"default": Agent(self.backend)}, usb_attach=True)
        self.addCleanup(self.fleet.close)

    def key(self):
        devices = self.fleet.find(kind="discover")["items"]
        self.assertNotIn("attach", devices[1])
        return devices[0]["attach"]

    def test_explicit_one_app_only(self):
        key = self.key()
        self.assertEqual(self.backend.devices(), {"emulator-5554": "4"})
        with (
            patch.object(Adb, "foreground", return_value="demo.notes"),
            patch.object(Adb, "connect", return_value=DemoScreen("demo.notes")) as conn,
        ):
            for app in ["@foreground", "evil.pkg"]:
                self.assertEqual(
                    self.fleet.run(device=key, app=app)["status"], "stopped"
                )
            denied = self.fleet.run(
                device=key, app="demo.notes", steps=[{"op": "back"}]
            )
            self.assertEqual(denied["status"], "stopped")
            conn.assert_not_called()
            out = self.fleet.run(device=key, app="demo.notes")
            self.assertEqual(out["status"], "done")
            self.assertTrue(out["view"].startswith(key + ":"))
            self.assertFalse(conn.call_args.args[2])
            self.assertEqual(conn.call_args.kwargs["expected_tid"], "17")
            self.assertEqual(
                self.fleet.inspect(mode="query", view=out["view"])["page"]["app"],
                "demo.notes",
            )
            self.assertEqual(self.fleet.inspect(mode="status")["connected"], False)
            self.assertEqual(
                self.fleet.run(device="default", view=out["view"])["code"],
                "DEVICE_MISMATCH",
            )
            self.assertTrue(
                self.fleet.run(view=out["view"], steps=[{"op": "disconnect"}])["closed"]
            )
            self.assertEqual(
                self.fleet.run(device=key, app="demo.notes")["status"], "stopped"
            )
            conn.assert_called_once()

    def test_foreground_and_transport_bound(self):
        with (
            patch.object(Adb, "connect") as conn,
            patch.object(Adb, "foreground", return_value="another.app"),
        ):
            self.assertEqual(
                self.fleet.run(device=self.key(), app="demo.notes")["status"], "stopped"
            )
            key = self.key()
            self.list.return_value = parse_listing("PHONE device transport_id:99")
            self.assertEqual(
                self.fleet.run(device=key, app="demo.notes")["status"], "stopped"
            )
            conn.assert_not_called()

    def test_lost_session_never_launches_or_replays_input(self):
        key = self.key()
        screen = DemoScreen("demo.notes")
        with (
            patch.object(Adb, "foreground", return_value="demo.notes"),
            patch.object(
                Adb, "connect", side_effect=[screen, DemoScreen("demo.notes")]
            ) as conn,
        ):
            opened = self.fleet.run(device=key, app="demo.notes")
            screen.foreground = "unrelated.app"
            lost = self.fleet.inspect(mode="changes", view=opened["view"])
            self.assertEqual(lost["status"], "needs_user")
            self.assertFalse(screen.inputs)
            conn.assert_called_once()
            self.assertEqual(lost["reconnect"], {"device": key, "app": "demo.notes"})
            self.assertEqual(
                self.fleet.run(device=key, app="other.package")["status"], "stopped"
            )
            restored = self.fleet.run(**lost["reconnect"])
            self.assertNotEqual(opened["view"], restored["view"])
            self.assertTrue(all(not call.args[2] for call in conn.call_args_list))
            self.assertEqual(self.fleet.run(view=opened["view"])["code"], "STALE_VIEW")

    def test_stale_usb_selection_fails_before_foreground_read(self):
        key = self.key()
        self.list.return_value = parse_listing("PHONE device transport_id:73")
        with patch.object(Adb, "run") as shell:
            self.assertEqual(
                self.fleet.run(device=key, app="demo.notes")["code"], "ATTACH_FAILED"
            )
            shell.assert_not_called()

    def test_expired_offer_and_network_do_not_attach(self):
        key = self.key()
        self.fleet.usb.offers[key] = (0, *self.fleet.usb.offers[key][1:])
        self.assertEqual(
            self.fleet.run(device=key, app="demo.notes")["code"],
            "UNKNOWN_USB_SELECTION",
        )
        self.assertEqual(
            self.fleet.find(kind="profile", device=key)["status"], "stopped"
        )
        self.list.return_value = parse_listing(
            "192.0.2.1:5555 device transport_id:1\nUSB unauthorized transport_id:2\n127.0.0.1:5555 device transport_id:3"
        )
        devices = self.fleet.find(kind="discover")["items"]
        self.assertEqual(len(devices), 3)
        self.assertTrue(all("attach" not in d for d in devices))

    def test_default_is_opt_in(self):
        locked = Fleet({"default": Agent(self.backend)})
        self.assertNotIn("attach", locked.find(kind="discover")["items"][0])
        self.assertEqual(
            locked.run(device=self.key(), app="demo.notes")["status"], "stopped"
        )
