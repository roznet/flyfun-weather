"""Capture the Play Store phone screenshots from the showcase fixtures.

The Android twin of `scripts/ios_screenshots.py`: the same two showcase flights
(`app/fixtures/showcase/showcase.json` and `showcase-live.json`, written by
`scripts/export_showcase_fixture_ios.py`), the mock app, no server. Builds and
installs the debug app and its test APK, runs `ShowcaseScreenshotJourney` with
the status bar in System UI demo mode (09:41, full battery and signal), and
writes

    build/playstore-screenshots/phone/NN-<screen>.png

replacing every PNG there, which `scripts/play.py listing --images` uploads
(it replaces the store's set whole). Generated, so not in git (like iOS's
`build/appstore-screenshots/`): the code and fixtures that make them are. The App Store set's six screens:
01-briefing 03-cross-section 05-skewt 08-flights 09-live 10-cells-map. Uses the running emulator, else boots `--avd` headless
(and shuts it down after).

Usage:
    python3 scripts/capture/android_store.py
    python3 scripts/capture/android_store.py --out /tmp/play-shots --no-build
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import android  # noqa: E402
import common  # noqa: E402

JOURNEY = f"{android.PACKAGE}.journeys.ShowcaseScreenshotJourney"
LISTING = common.ROOT / "build/playstore-screenshots/phone"
# The App Store set's six, same names (the owner's pick, 2026-12-01).
EXPECTED = ["01-briefing", "03-cross-section", "05-skewt", "08-flights", "09-live", "10-cells-map"]


def run_journey() -> tuple[bool, str]:
    r = subprocess.run([android.adb_path(), "shell", "am", "instrument", "-w", "-r", "-e", "class", JOURNEY,
                        "-e", "flyfunStoreScreenshots", "1", android.RUNNER],
                       capture_output=True, text=True, timeout=900)
    out = r.stdout + r.stderr
    return "OK (1 test)" in out, out


def pull(dest: Path) -> list[Path]:
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "shots.tar"
        with open(archive, "wb") as f:
            subprocess.run([android.adb_path(), "exec-out", "run-as", android.PACKAGE, "tar", "cf", "-",
                            "-C", "files", "store-screenshots"], stdout=f, check=True)
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="data")
        shots = {p.stem: p for p in (Path(tmp) / "store-screenshots").glob("*.png")}
        missing = [s for s in EXPECTED if s not in shots]
        if missing:
            sys.exit(f"error: the journey did not capture {missing}; {dest} left as it was")
        dest.mkdir(parents=True, exist_ok=True)
        for old in dest.glob("*.png"):
            old.unlink()
        written = []
        for screen in EXPECTED:
            out = dest / f"{screen}.png"
            shutil.copy(shots[screen], out)
            written.append(out)
        return written


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=LISTING, help=f"output folder (default {LISTING})")
    ap.add_argument("--avd", default=android.DEFAULT_AVD)
    ap.add_argument("--no-build", action="store_true", help="skip the gradle build + install")
    args = ap.parse_args()

    # Only ever the emulator: a phone on adb (Wi-Fi debugging) must not get the debug build, and
    # `installDebug` installs on every device unless ANDROID_SERIAL names one. Set before booting so
    # the boot's own adb calls are not ambiguous either.
    serial = android.running_emulator()
    if not serial:
        avds = subprocess.run([str(android.sdk() / "emulator/emulator"), "-list-avds"],
                              capture_output=True, text=True).stdout.split()
        if args.avd not in avds:
            sys.exit(f"error: no AVD named {args.avd!r} here (have: {', '.join(avds) or 'none'}); pass --avd")
    os.environ["ANDROID_SERIAL"] = serial or "emulator-5554"
    booted = None if serial else android.boot(args.avd)
    try:
        if not args.no_build:
            print("building and installing the debug app + journeys…", flush=True)
            android.build_and_install()
        elif not android.installed():
            sys.exit(f"error: {android.PACKAGE} or its test APK is not installed; run without --no-build")
        android.adb("shell", "pm", "grant", android.PACKAGE, "android.permission.POST_NOTIFICATIONS", check=False)
        android.adb("shell", "cmd", "uimode", "night", "no", check=False)
        android.demo_status_bar(True)
        ok, log = run_journey()
        if not ok:
            print(log[-3000:], file=sys.stderr)
            return 1
        shots = pull(args.out)
    finally:
        android.demo_status_bar(False)
        if booted:
            android.adb("emu", "kill", check=False)
            booted.wait(timeout=60)
    for p in shots:
        print(p.relative_to(common.ROOT) if p.is_relative_to(common.ROOT) else p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
