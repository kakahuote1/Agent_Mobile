"""Mixed routing on scripted ADB inventories. No devices or vendor tools required."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import time
import unittest

from Agent_Mobile.common import Halt
from Agent_Mobile.device import Adb, inventory
from Agent_Mobile.fleet import configured
from Agent_Mobile.targets import endpoint, parse_listing, DeviceProfile
from Agent_Mobile.mumu import MuMu

LAB = """List of devices attached
emulator-5554 device product:sdk model:Emu transport_id:1
USB123 device usb:1-2 model:Tablet transport_id:2
192.0.2.8:41233 device model:Phone transport_id:3
adb-XYZ-t._adb-tls-connect._tcp device transport_id:4
127.0.0.1:16384 device model:Other transport_id:5
USB999 unauthorized transport_id:6
broken offline transport_id:7
"""
DUMP = """brand=Example
model=Tablet
release=14
sdk=34
abi=arm64-v8a
qemu=
hardware_qemu=
characteristics=tablet
base=1
runner=1
boot_id=12345678-1234-1234-1234-123456789abc
Physical size: 1600x2560
Override size: 1280x1920
Physical density: 360
Override density: 320
"""


def options(*targets, **kw):
    return SimpleNamespace(
        target=list(targets),
        phone=None,
        emulator=None,
        demo=False,
        allow_app=["demo.notes"],
        exchange_app=[],
        exchange_dir=None,
        clipboard_app=[],
        dom_app=[],
        route=[],
        ld_instance=[],
        **kw,
    )


class TargetTests(unittest.TestCase):
    def fleet(self, *targets, **kw):
        f = configured(Adb(adb="fake"), options(*targets, **kw), {})
        self.addCleanup(f.close)
        return f

    def test_discovery_states(self):
        devices = parse_listing(LAB)
        self.assertEqual(devices["USB123"].connection, "usb")
        self.assertEqual(devices["127.0.0.1:16384"].connection, "loopback")
        self.assertEqual(devices["USB999"].state, "unauthorized")
        self.assertFalse(devices["broken"].ready)
        self.assertFalse(
            parse_listing(LAB + "USB123 offline transport_id:45\n")["USB123"].ready
        )
        self.assertNotIn(
            "USB123", inventory(LAB + "extra device transport_id:2\n", "USB123")
        )

    def test_endpoint_rules(self):
        for target in [
            "usb:USB123",
            "wifi:192.0.2.8:5555",
            "wifi:[2001:db8::4]:4321",
            "wifi:adb-XYZ-t._adb-tls-connect._tcp",
            "adb:vm.example:5566",
            "adb:lab.5",
            "emulator-5554",
            "127.0.0.1:16384",
        ]:
            self.assertTrue(endpoint(target).serial)
        for bad in [
            "usb:127.0.0.1:16384",
            "wifi:no-port",
            "wifi:a:0",
            "wifi:a:99999",
            "adb:--foo",
            "usb:emulator-5554",
            "wifi:a:1&exit",
            "192.0.2.8:5555",
            "phone:USB123",
            "usb:adb-XYZ-t._adb-tls-connect._tcp",
            "usb:ABC DEF",
        ]:
            with self.subTest(bad=bad), self.assertRaises(Halt):
                endpoint(bad)

    def test_mixed_targets(self):
        f = self.fleet(
            "pad=usb:USB123",
            "emu=emulator-5554",
            "wifi=wifi:192.0.2.8:41233",
            target_minutes=["pad=120"],
        )
        self.assertEqual(f.run(app="demo.notes")["code"], "SELECT_DEVICE")
        with patch.object(Adb, "run", return_value=LAB.encode()) as run:
            self.assertEqual(len(f.find(kind="device")["items"]), 3)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(f.agents["pad"].backend.devices(), {"USB123": "2"})
            self.assertEqual(
                f.agents["wifi"].backend.devices(), {"192.0.2.8:41233": "3"}
            )
            self.assertGreater(f.agents["pad"].backend.expires - time.monotonic(), 7100)
            f.agents["wifi"].backend.expires = 0
            self.assertEqual(f.run(device="wifi", app="demo.notes")["code"], "EXPIRED")
            self.assertEqual(f.agents["emu"].backend.devices(), {"emulator-5554": "1"})
            self.assertEqual(
                f.run(device="pad", view="emu:abc", steps=[{"op": "back"}])["code"],
                "DEVICE_MISMATCH",
            )

    def test_duplicate_and_bad_grants(self):
        for targets in [
            ("a=usb:USB123", "b=adb:USB123"),
            ("a=usb:USB123", "A=emulator-5554"),
        ]:
            with self.assertRaises(Halt):
                self.fleet(*targets)
        for value in ("x=2", "pad=0", "pad=1441", "pad=bad"):
            with self.assertRaises(Halt):
                self.fleet("pad=usb:USB123", target_minutes=[value])

    def test_network_change_blocked(self):
        f = self.fleet("lab=wifi:192.0.2.8:41233")
        d = f.agents["lab"].backend
        d.run = Mock(return_value=LAB.encode())
        self.assertEqual(d.target("192.0.2.8:41233"), "3")
        d.run.return_value = LAB.replace("transport_id:3", "transport_id:33").encode()
        with self.assertRaises(Halt):
            d.target("192.0.2.8:41233")
        with self.assertRaises(Halt):
            d.target("USB123")

    def test_auto_snapshots_only_online_and_never_defaults(self):
        with patch.object(
            Adb, "run", return_value=b"USB123 device usb:4-2 transport_id:5\n"
        ) as run:
            f = self.fleet(auto=True)
            self.assertEqual(list(f.agents), ["d1"])
            self.assertEqual(f.run(app="demo.notes")["code"], "SELECT_DEVICE")
            run.return_value = LAB.encode()
            self.assertFalse(f.agents["d1"].backend.devices())
            self.assertEqual(len(f.agents), 1)

    def test_discovery_no_device_io(self):
        f = self.fleet("lab=emulator-5554")
        with patch.object(Adb, "run", return_value=LAB.encode()) as adb:
            items = f.find(kind="discover")["items"]
            adb.assert_called_once_with("devices", "-l")
        self.assertEqual(len(items), 7)
        self.assertEqual([i["device"] for i in items if i.get("device")], ["lab"])
        self.assertNotIn("USB123", f.agents)

    def test_profile_pinned(self):
        f = self.fleet("pad=usb:USB123")
        d = f.agents["pad"].backend
        d.run = Mock(side_effect=[LAB.encode(), DUMP.encode(), LAB.encode()])
        profile = f.find(kind="profile", device="pad")
        self.assertEqual(profile["form_factor"], "tablet")
        self.assertEqual(profile["size"], [1280, 1920])
        self.assertEqual(profile["density"], 320)
        self.assertEqual(profile["sdk"], 34)
        self.assertNotIn("12345678", str(profile))
        self.assertEqual(d.run.call_args_list[1].args[:3], ("-t", "2", "shell"))

    def test_profile_change_discards_result(self):
        f = self.fleet("pad=usb:USB123")
        d = f.agents["pad"].backend
        d.run = Mock(
            side_effect=[
                LAB.encode(),
                DUMP.encode(),
                LAB.replace("transport_id:2", "transport_id:27").encode(),
            ]
        )
        profile = f.find(kind="profile", device="pad")
        self.assertNotIn("brand", profile)
        self.assertEqual(profile["code"], "DEVICE_CHANGED")

    def test_profile_unknown(self):
        p = DeviceProfile.parse("not available").public()
        self.assertEqual(p["form_factor"], "unknown")
        self.assertEqual(p["bridge"], "unknown")
        self.assertEqual(
            DeviceProfile.parse("sdk=22\nrunner=1").public()["bridge"], "unsupported"
        )
        self.assertEqual(
            DeviceProfile.parse("sdk=32\nrunner=0").public()["bridge"], "unsupported"
        )

    def test_mumu_identity(self):
        m = MuMu(Path("MuMuManager.exe"), 4, "Lab", "127.0.0.1:16448")
        m.command = Mock()
        self.assertEqual(m.stop(None)["code"], "NOT_OWNED")
        m.command.assert_not_called()
        m.command.return_value = '{"index":"4","name":"Lab","created_timestamp":10,"is_process_started":true,"is_android_started":true,"headless_pid":222,"pid":123,"adb_host_ip":"127.0.0.1","adb_port":16432,"error_code":0}'
        with self.assertRaises(Halt):
            m.state()
        m.command.return_value = m.command.return_value.replace("16432", "16448")
        self.assertTrue(m.state().ready)
        m.command.return_value = m.command.return_value.replace('"Lab"', '"Renamed"')
        with self.assertRaises(Halt):
            m.state()

    def test_mixed_data_path(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from Agent_Mobile.demo import DemoScreen

        f = self.fleet(
            "pad=usb:USB123", "emu=emulator-5554", "wifi=wifi:192.0.2.8:41233"
        )
        barrier = Barrier(3, timeout=5)

        def attach(adb, serial, tid, package, launch):
            barrier.wait()
            screen = DemoScreen(package)
            screen.serial = serial
            screen.tid = tid
            return screen

        with (
            patch.object(Adb, "run", return_value=LAB.encode()),
            patch("Agent_Mobile.device.Bridge", side_effect=attach),
            ThreadPoolExecutor(3) as pool,
        ):

            def start(key):
                return f.run(device=key, app="demo.notes", request_id="common")["view"]

            views = dict(zip(f.agents, pool.map(start, f.agents)))
            self.assertEqual([a.e.link.tid for a in f.agents.values()], ["2", "1", "3"])
            for key, view in views.items():
                self.assertTrue(view.startswith(key + ":"))
                self.assertEqual(f.inspect(view=view)["view"], view)
            self.assertEqual(
                f.run(device="wifi", view=views["pad"], steps=[dict(op="tap", ref=2)])[
                    "code"
                ],
                "DEVICE_MISMATCH",
            )
            r = f.run(view=views["pad"], steps=[dict(op="tap", ref=2)])
            self.assertEqual(r["status"], "done")
            self.assertEqual(
                f.run(view=views["pad"], steps=[dict(op="tap", ref=2)])["code"],
                "STALE_VIEW",
            )
            self.assertEqual(f.agents["emu"].e.link.inputs, [])
            self.assertEqual(f.agents["wifi"].e.link.inputs, [])
            f.agents["pad"].backend.expires = 0
            self.assertEqual(
                f.run(view=r["view"], steps=[dict(op="back")])["code"], "EXPIRED"
            )
            self.assertFalse(f.agents["pad"].e.link)
            self.assertEqual(f.inspect(view=views["wifi"])["view"], views["wifi"])

    def test_duplicate_device_across_transports(self):
        from Agent_Mobile.lease import Lease
        from Agent_Mobile.device import Bridge

        p = DeviceProfile.parse(DUMP)
        d = Adb(adb="fake", binding=endpoint("usb:USB123"))
        d.profile = Mock(return_value=p)
        lock = Lease("boot-" + p.boot)
        try:
            with patch.object(Bridge, "_launch") as launch, self.assertRaises(Halt):
                Bridge(d, "USB123", "2", "demo.notes", True)
            launch.assert_not_called()
        finally:
            lock.close()
        d.profile.return_value = DeviceProfile.parse("sdk=22\nrunner=1")
        with (
            patch.object(Bridge, "_launch") as launch,
            self.assertRaisesRegex(Halt, "23"),
        ):
            Bridge(d, "USB123", "2", "demo.notes", True)
        launch.assert_not_called()
        Lease("USB123").close()

    def test_demo_and_default_selection(self):
        from Agent_Mobile.demo import Demo

        opt = options()
        opt.demo = True
        f = configured(Demo(), opt, {})
        self.addCleanup(f.close)
        with patch.object(Adb, "run", side_effect=AssertionError):
            self.assertEqual(f.find(kind="discover")["items"], [])
            self.assertEqual(f.find(kind="profile")["mode"], "demo")
        d = Adb(adb="fake")
        d.run = Mock(return_value=LAB.encode())
        self.assertEqual(d.devices(), {"emulator-5554": "1"})
        with self.assertRaises(Halt):
            d.target("127.0.0.1:16384")
        with self.assertRaises(Halt):
            self.fleet("x=usb:USB123", auto=True)

    def test_mumu_lifecycle(self):
        import json
        from unittest.mock import call

        m = MuMu(Path("MuMuManager.exe"), 4, "Lab", "127.0.0.1:16448")
        stopped = dict(
            index="4",
            name="Lab",
            created_timestamp=20,
            is_process_started=False,
            is_android_started=False,
            error_code=0,
        )
        active = dict(
            stopped,
            is_process_started=True,
            is_android_started=True,
            headless_pid=222,
            pid=123,
            adb_host_ip="127.0.0.1",
            adb_port=16448,
        )
        changed = dict(active, pid=987)
        replies = iter([stopped, active, active, active, changed, active, stopped])
        m.command = Mock(
            side_effect=lambda *args: json.dumps(next(replies))
            if args[0] == "info"
            else ""
        )
        d = Adb(pin=m.serial, adb="fake")
        ready = parse_listing(m.serial + " device transport_id:9")
        d.listing = Mock(side_effect=[{}, {}, ready, ready, {}])
        d.run = Mock(
            side_effect=[
                b"ok",
                b"1",
                b"mCurrentFocus=Window{0 u0 app.home/.Home}",
                b"1",
                b"mCurrentFocus=Window{0 u0 app.home/.Home}",
            ]
        )
        with patch("Agent_Mobile.mumu.time.sleep"):
            self.assertTrue(m.start(d)["started"])
            self.assertEqual(
                d.run.call_args_list[0], call("connect", m.serial, timeout=8)
            )
            self.assertEqual(m.stop(d)["code"], "INSTANCE_CHANGED")
            self.assertNotIn(
                call("control", "-v", "4", "shutdown"), m.command.call_args_list
            )
            self.assertTrue(m.stop(d)["stopped"])
            self.assertIsNone(m.owned)
            self.assertEqual(m.stop(d)["code"], "NOT_OWNED")

    def test_mixed_listing_scaling(self):
        count = 128
        rows = "".join(f"FAKE{i} device transport_id:{i + 1}\n" for i in range(count))
        with patch.object(Adb, "run", return_value=rows.encode()) as adb:
            f = self.fleet(auto=True)
            adb.assert_called_once()
            adb.reset_mock()
            self.assertEqual(len(f.find(kind="device")["items"]), count)
            adb.assert_called_once_with("devices", "-l")
            adb.return_value = (
                b"FAKE0 unauthorized transport_id:1\nNEW device transport_id:130\n"
            )
            items = f.find(kind="device")["items"]
            self.assertEqual(items[0]["state"], "unauthorized")
            self.assertEqual(items[1]["state"], "absent")
            self.assertEqual(len(items), count)

    def test_launch_race(self):
        f = self.fleet("lab=emulator-5554")
        rows = LAB.replace("transport_id:1", "transport_id:82")
        with (
            patch.object(Adb, "run", side_effect=[LAB.encode(), rows.encode()]),
            patch("Agent_Mobile.device.Bridge") as bridge,
        ):
            f.run(app="demo.notes")
            bridge.assert_not_called()

    def test_first_observation_pins_phone(self):
        f = self.fleet("lab=usb:USB123")
        with patch.object(Adb, "run", return_value=LAB.encode()) as adb:
            self.assertEqual(f.find(kind="device")["items"][0]["state"], "ready")
            adb.return_value = LAB.replace("transport_id:2", "transport_id:29").encode()
            self.assertEqual(f.find(kind="device")["items"][0]["state"], "changed")
            self.assertFalse(f.agents["lab"].backend.devices())

    def test_target_app_permissions(self):
        args = options(
            "work=usb:USB123", "lab=emulator-5554", target_app=["work=demo.notes"]
        )
        args.allow_app = ["demo.notes", "demo.other"]
        args.route = ["demo.notes=demo.other"]
        args.dom_app = ["demo.other"]
        args.clipboard_app = ["demo.other"]
        f = configured(Adb(adb="fake"), args, {"other": "demo.other"})
        self.addCleanup(f.close)
        self.assertFalse(f.agents["work"].access.routes)
        self.assertFalse(f.agents["work"].access.clip_apps)
        self.assertFalse(f.agents["work"].dom_apps)
        self.assertNotIn("other", f.agents["work"].aliases)
        self.assertIn("other", f.agents["lab"].aliases)
        with (
            patch.object(Adb, "run", return_value=LAB.encode()),
            patch("Agent_Mobile.device.Bridge") as bridge,
        ):
            self.assertEqual(
                f.run(device="work", app="demo.other")["status"], "stopped"
            )
            bridge.assert_not_called()
        for grant in ["missing=demo.notes", "work=demo.extra", "work="]:
            args.target_app = [grant]
            with self.assertRaises(Halt):
                configured(Adb(adb="fake"), args, {})

    def test_profile_reports_evidence(self):
        phone = DeviceProfile.parse(
            "Physical size: 1080x2340\nPhysical density: 480\nqemu=1\n"
        ).public()
        self.assertEqual(phone["short_edge_dp"], 360)
        self.assertEqual(phone["virtualization"], "emulator")
        self.assertEqual(phone["virtualization_evidence"], "qemu")
        self.assertEqual(phone["form_factor"], "unknown")
        self.assertEqual(DeviceProfile.parse(DUMP).public()["short_edge_dp"], 640)
        f = self.fleet("lab=emulator-5554")
        d = f.agents["lab"].backend
        d.run = Mock(side_effect=[LAB.encode(), DUMP.encode(), LAB.encode()])
        from Agent_Mobile.fleet import LD

        ld = LD(Path("ldconsole.exe"), 0, "App", "emulator-5554")
        ld.owned = ["12", "13"]
        ld.state = Mock(return_value=["0", "App", "0", "0", "1", "12", "13"])
        f.managed["lab"] = ld
        profile = f.find(kind="profile")
        self.assertEqual(profile["virtualization_evidence"], "ldplayer")
        self.assertEqual(profile["virtualization"], "emulator")

    def test_non_unique_or_failed_auto(self):
        for rows in [
            b"",
            b"lab offline transport_id:1",
            b"lab device transport_id:4\nlab device transport_id:5",
        ]:
            with patch.object(Adb, "run", return_value=rows), self.assertRaises(Halt):
                self.fleet(auto=True)

    def test_mumu_cold_boot_and_disabled_adb(self):
        from Agent_Mobile.mumu import State, ManagerBusy

        m = MuMu(Path("MuMuManager.exe"), 4, "Lab", "127.0.0.1:16448")
        inactive = State(1, (0, 0), False, False)
        active = State(1, (22, 23), True, True)
        m.state = Mock(side_effect=[inactive, ManagerBusy(), active])
        m.command = Mock()
        d = Adb(pin=m.serial, adb="fake")
        d.listing = Mock(return_value={})
        d.run = Mock(return_value=b"cannot connect to 127.0.0.1:16448")
        with patch("Agent_Mobile.mumu.time.sleep"):
            self.assertEqual(m.start(d)["code"], "ADB_CONNECT_FAILED")
        self.assertEqual(m.owned, active.identity)
        m.command.assert_called_once_with("control", "-v", "4", "launch")
        d.run.assert_called_once_with("connect", m.serial, timeout=8)

    def test_mumu_cli_error_even_if_process_succeeds(self):
        m = MuMu(Path("MuMuManager.exe"), 4, "Lab", "127.0.0.1:16448")
        with patch("Agent_Mobile.mumu.subprocess.run") as cmd:
            cmd.return_value.stdout = b'{"errcode":1,"errmsg":"failed"}'
            with self.assertRaises(Halt):
                m.command("control", "-v", "4", "launch")
            cmd.assert_called_once()

    def test_mumu_shutdown_rechecks_without_resending(self):
        from Agent_Mobile.mumu import State

        m = MuMu(Path("MuMuManager.exe"), 4, "Lab", "127.0.0.1:16448")
        active = State(8, (33, 34), True, True)
        m.owned = active.identity
        m.state = Mock(
            side_effect=[
                active,
                Halt("partial manager result"),
                State(8, (0, 0), False, False),
            ]
        )
        m.command = Mock(side_effect=Halt("incomplete shutdown response"))
        d = Adb(pin=m.serial, adb="fake")
        d.listing = Mock(return_value={})
        with patch("Agent_Mobile.mumu.time.sleep"):
            self.assertTrue(m.stop(d)["stopped"])
        m.command.assert_called_once_with("control", "-v", "4", "shutdown")
        self.assertIsNone(m.owned)

    def test_mumu_releases_own_offline_transport_only(self):
        from Agent_Mobile.mumu import State

        for tid in ("7", "9"):
            m = MuMu(Path("MuMuManager.exe"), 4, "Lab", "127.0.0.1:16448")
            active = State(8, (33, 34), True, True)
            m.owned = active.identity
            m.transport = "7"
            off = State(8, (0, 0), False, False)
            m.state = Mock(side_effect=[active, off, off])
            m.command = Mock()
            d = Adb(pin=m.serial, adb="fake")
            d.listing = Mock(
                side_effect=[
                    parse_listing(m.serial + " offline transport_id:" + tid),
                    {},
                ]
            )
            d.run = Mock()
            with patch("Agent_Mobile.mumu.time.sleep"):
                self.assertTrue(m.stop(d)["stopped"])
            if tid == "7":
                d.run.assert_called_once_with("disconnect", m.serial)
            else:
                d.run.assert_not_called()
