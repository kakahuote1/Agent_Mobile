"""Build a disposable local UI fixture. No permissions or network. No install."""

import os
import argparse
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
from zipfile import ZipFile

parser = argparse.ArgumentParser()
parser.add_argument(
    "--peer", action="store_true", help="Build the second app used for handoffs"
)
peer = parser.parse_args().peer
src = Path(__file__).resolve().parent
tmp = src.parents[1] / "tmp"
tmp.mkdir(exist_ok=True)
sdk = Path(os.environ["ANDROID_HOME"])
tools = sdk / "build-tools/36.0.0"
platform = sdk / "platforms/android-36/android.jar"
compiler = Path(shutil.which("javac")).resolve()
java = compiler.with_name("java" + compiler.suffix)
exe = ".exe" if os.name == "nt" else ""
with tempfile.TemporaryDirectory(dir=tmp) as work:
    directory = Path(work)
    for filename in ("Bench.java", "AndroidManifest.xml"):
        content = (src / filename).read_text(encoding="utf8")
        if peer:
            content = (
                content.replace("local.agent_mobile.bench", "local.agent_mobile.peer")
                .replace("测试笔记", "伙伴笔记")
                .replace("Agent_Mobile Test", "Agent_Mobile Peer")
            )
        (directory / filename).write_text(content, encoding="utf8")

    def call(*args, extra=None):
        subprocess.run(
            args,
            cwd=work,
            env={**os.environ, **(extra or {})},
            timeout=42,
            check=True,
            stdin=subprocess.DEVNULL,
        )

    call(
        compiler,
        "-J-Xmx80m",
        "--release",
        "8",
        "-encoding",
        "UTF-8",
        "-cp",
        platform,
        "-d",
        directory,
        directory / "Bench.java",
    )
    call(
        java,
        "-Xmx128m",
        "-cp",
        tools / "lib/d8.jar",
        "com.android.tools.r8.D8",
        "--lib",
        platform,
        "--min-api",
        "26",
        "--output",
        directory,
        *directory.rglob("*.class"),
    )
    call(
        tools / ("aapt" + exe),
        "package",
        "-f",
        "-M",
        directory / "AndroidManifest.xml",
        "-I",
        platform,
        "-F",
        "base.apk",
    )
    with ZipFile(directory / "base.apk", "a") as z:
        z.write(directory / "classes.dex", "classes.dex")
    call(tools / ("zipalign" + exe), "-f", "4", "base.apk", "aligned.apk")
    ephemeral = {"BENCH_PASS": secrets.token_hex(18)}
    call(
        compiler.with_name("keytool" + exe),
        "-J-Xmx64m",
        "-genkeypair",
        "-keystore",
        "test.p12",
        "-storepass:env",
        "BENCH_PASS",
        "-alias",
        "temp",
        "-keyalg",
        "RSA",
        "-keysize",
        "2048",
        "-dname",
        "CN=Disposable UI Fixture",
        "-validity",
        "3",
        extra=ephemeral,
    )
    call(
        java,
        "-Xmx64m",
        "-jar",
        tools / "lib/apksigner.jar",
        "sign",
        "--ks",
        "test.p12",
        "--ks-pass",
        "env:BENCH_PASS",
        "--out",
        "bench.apk",
        "aligned.apk",
        extra=ephemeral,
    )
    call(java, "-Xmx64m", "-jar", tools / "lib/apksigner.jar", "verify", "bench.apk")
    output = tmp / ("peer.apk" if peer else "bench.apk")
    (directory / "bench.apk").replace(output)
print("Built", output.name, "for a fresh test emulator.")
