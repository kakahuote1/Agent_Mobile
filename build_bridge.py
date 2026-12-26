"""Offline build using an installed JDK and Android SDK. No Gradle or downloads."""

from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent


def latest(paths):
    found = [p for p in paths if p.is_file() and "rc" not in p.parent.name]
    if not found:
        raise SystemExit(
            "Android SDK needs platforms/android-*/uiautomator.jar and build-tools/*/lib/d8.jar"
        )
    return max(found, key=lambda p: tuple(map(int, re.findall(r"\d+", str(p)))))


def build():
    home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if not home:
        raise SystemExit("Set ANDROID_HOME for this process")
    sdk = Path(home)
    compiler = shutil.which("javac")
    if not compiler:
        raise SystemExit("Install JDK 17 or later")
    javac = Path(compiler).resolve()
    java = javac.with_name("java" + javac.suffix)
    ui = latest(sdk.glob("platforms/android-*/uiautomator.jar"))
    platform = ui.parent / "android.jar"
    junit = ui.parent / "optional/android.test.base.jar"
    d8 = latest(
        p
        for p in sdk.glob("build-tools/*/lib/d8.jar")
        if "rc" not in p.parent.parent.name
    )
    out = ROOT / "Agent_Mobile" / "bridge.jar"
    temp = ROOT / "tmp"
    temp.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=temp) as td:
        scratch = Path(td)
        cp = os.pathsep.join(map(str, [platform, ui, junit]))
        subprocess.run(
            [
                javac,
                "--release",
                "8",
                "-encoding",
                "UTF-8",
                "-cp",
                cp,
                "-d",
                scratch,
                ROOT / "android/AgentMobileBridge.java",
            ],
            check=True,
            timeout=45,
        )
        subprocess.run(
            [
                java,
                "-cp",
                d8,
                "com.android.tools.r8.D8",
                "--min-api",
                "23",
                "--lib",
                platform,
                "--classpath",
                ui,
                "--classpath",
                junit,
                "--output",
                scratch / "bridge.jar",
                *sorted(scratch.glob("*.class")),
            ],
            check=True,
            timeout=60,
        )
        (scratch / "bridge.jar").replace(out)
    print(
        f"Built {out.name} using {ui.parent.name} and build-tools {d8.parent.parent.name}"
    )


if __name__ == "__main__":
    build()
