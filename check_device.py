"""Opt-in connection test. No input, app launch, screenshot or screen text in the report."""

import argparse
import json
from statistics import median
from time import monotonic

from Agent_Mobile.common import Halt
from Agent_Mobile.demo import Demo
from Agent_Mobile.device import Adb
from Agent_Mobile.engine import Engine


def check(backend, serial, package, reads=3):
    engine = Engine(backend)
    result = {"mode": backend.mode, "ok": False}
    try:
        start = monotonic()
        page = engine.connect(serial, package, launch=False, detail="none")
        result["connect_ms"] = round(1000 * (monotonic() - start))
        samples = []
        for _ in range(reads):
            start = monotonic()
            page, _ = engine.observe(page["session"], detail="none")
            samples.append(round(1000 * (monotonic() - start)))
        result.update(
            ok=True,
            reader=engine.raw.get("reader", "demo"),
            size=page["size"],
            controls=page["total"],
            truncated=page.get("truncated", False),
            reads=len(samples),
            median_observe_ms=median(samples),
            max_observe_ms=max(samples),
        )
    except Halt as exc:
        result["reason"] = str(exc)
    finally:
        engine.shutdown()
        result["cleanup_pending"] = engine.cleanup
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true")
    mode.add_argument("--phone", metavar="USB_SERIAL")
    mode.add_argument("--emulator", metavar="SERIAL")
    parser.add_argument("--package", help="Package already open in the foreground")
    parser.add_argument("--reads", type=int, choices=range(1, 11), default=3)
    args = parser.parse_args()
    if args.demo:
        if args.package:
            parser.error("--demo uses its own sample application")
        report = check(Demo(), "emulator-5554", "demo.notes", args.reads)
    else:
        if not args.package:
            parser.error("Provide --package for a live connection check")
        try:
            backend = Adb(
                phone=args.phone, minutes=2, pin=args.emulator, packages=[args.package]
            )
        except Halt as exc:
            parser.error(str(exc))
        report = check(backend, args.phone or args.emulator, args.package, args.reads)
    print(json.dumps(report, ensure_ascii=True))
    if not report["ok"] or report["cleanup_pending"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
