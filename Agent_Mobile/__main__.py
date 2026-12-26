import argparse
from .server import create
from .common import Halt
from .device import Adb, APP
from .demo import Demo


def main():
    parser = argparse.ArgumentParser(description="Agent_Mobile local MCP over stdio")
    parser.add_argument("--profile", choices=["agent", "classic"], default="agent")
    parser.add_argument("--alias", action="append", default=[], metavar="NAME=PACKAGE")
    parser.add_argument(
        "--target",
        action="append",
        default=[],
        metavar="NAME=ENDPOINT",
        help="emulator-N, 127.0.0.1:PORT, usb:SERIAL, wifi:HOST:PORT, wifi:MDNS or adb:SERIAL",
    )
    parser.add_argument(
        "--target-minutes", action="append", default=[], metavar="NAME=MINUTES"
    )
    parser.add_argument(
        "--target-app",
        action="append",
        default=[],
        metavar="NAME=PACKAGE",
        help="Restrict a named target to a subset of --allow-app (repeatable)",
    )
    parser.add_argument("--mumu-manager", metavar="MUMUMANAGER_EXE")
    parser.add_argument(
        "--mumu-instance", action="append", default=[], metavar="NAME=INDEX:TITLE"
    )
    parser.add_argument("--ldconsole", metavar="LDPLAYER_CONSOLE")
    parser.add_argument(
        "--ld-instance", action="append", default=[], metavar="NAME=INDEX:TITLE"
    )
    parser.add_argument(
        "--route", action="append", default=[], metavar="FROM_PACKAGE=TO_PACKAGE"
    )
    parser.add_argument(
        "--clipboard-app", action="append", default=[], metavar="PACKAGE"
    )
    parser.add_argument(
        "--exchange-app", action="append", default=[], metavar="PACKAGE"
    )
    parser.add_argument("--exchange-dir", metavar="DIRECTORY")
    parser.add_argument(
        "--dom-app",
        action="append",
        default=[],
        help="Accept app-provided, marked DOM metadata from this allowed debug app",
    )
    parser.add_argument(
        "--usb-attach",
        action="store_true",
        help="Allow selecting one USB transport and its exact foreground package from discover",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--auto",
        action="store_true",
        help="Authorize a fixed snapshot of all ready ADB targets at startup, including phones",
    )
    mode.add_argument(
        "--demo", action="store_true", help="Use the in-process note app, never ADB"
    )
    mode.add_argument(
        "--phone", metavar="USB_SERIAL", help="Only this physical phone, no emulators"
    )
    mode.add_argument(
        "--emulator",
        metavar="SERIAL",
        help="Pin one emulator serial or loopback endpoint",
    )
    parser.add_argument(
        "--allow-app",
        action="append",
        default=[],
        help="Limit to this package (repeatable)",
    )
    parser.add_argument(
        "--minutes",
        type=int,
        default=15,
        help="USB, wireless and generic ADB access window, 1-1440 minutes",
    )
    args = parser.parse_args()
    try:
        backend = (
            Demo()
            if args.demo
            else Adb(
                args.phone, args.minutes, pin=args.emulator, packages=args.allow_app
            )
        )
    except Halt as exc:
        parser.error(str(exc))
    aliases = {}
    for item in args.alias:
        key, _, pkg = item.partition("=")
        if (
            key == "@foreground"
            or not key.strip()
            or key in aliases
            or not APP.fullmatch(pkg)
            or (APP.fullmatch(key) and key != pkg)
            or (args.allow_app and pkg not in args.allow_app)
        ):
            parser.error("Invalid, ambiguous or disallowed --alias")
        aliases[key] = pkg
    if args.profile == "classic":
        if any(
            [
                args.usb_attach,
                args.target,
                args.auto,
                args.target_minutes,
                args.target_app,
                args.mumu_instance,
                args.mumu_manager,
                args.route,
                args.clipboard_app,
                args.exchange_dir,
                args.ld_instance,
                args.dom_app,
                args.alias,
                args.exchange_app,
                args.ldconsole,
            ]
        ):
            parser.error("Extended routing requires --profile agent")
        mcp = create(backend)
    else:
        from .interface import create_agent

        if not set(args.dom_app).issubset(args.allow_app):
            parser.error("Use --allow-app for every --dom-app")
        from .fleet import configured

        try:
            mcp = create_agent(configured(backend, args, aliases))
        except (Halt, OSError) as exc:
            parser.error(str(exc))
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
