#!/usr/bin/env python3
"""Synchronize release metadata and regenerate Android native files before EAS builds."""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import shutil
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import sync_release_version  # noqa: E402


def prepare(version: str) -> None:
    sync_release_version.sync(version)
    mobile = ROOT / "apps/mobile"
    npx = shutil.which("npx.cmd" if os.name == "nt" else "npx") or shutil.which("npx")
    if not npx:
        raise FileNotFoundError("npx is required to regenerate the Expo Android project")
    environment = dict(os.environ)
    environment["CI"] = "1"
    result = subprocess.run(
        [npx, "expo", "prebuild", "--platform", "android"],
        cwd=mobile,
        env=environment,
        capture_output=True,
        text=True,
    )
    if result.stdout:
        print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, file=sys.stderr, end="")
    if result.returncode != 0 or "Finished prebuild" not in result.stdout:
        raise RuntimeError("Expo prebuild did not complete successfully")
    gradle_path = mobile / "android/app/build.gradle"
    app = gradle_path.read_text(encoding="utf-8")
    expected_code = sync_release_version.version_code(version)
    app, code_subs = re.subn(r"(?m)^(\s*versionCode\s+)\d+", rf"\g<1>{expected_code}", app, count=1)
    app, name_subs = re.subn(r'(?m)^(\s*versionName\s+)[\"\'][^\"\']+[\"\']', rf'\g<1>"{version}"', app, count=1)
    if code_subs != 1 or name_subs != 1:
        raise RuntimeError("Could not set version metadata in generated Android Gradle configuration")
    gradle_path.write_text(app, encoding="utf-8")
    manifest_path = mobile / "android/app/src/main/AndroidManifest.xml"
    manifest = manifest_path.read_text(encoding="utf-8")
    if re.search(r'android:usesCleartextTraffic\s*=\s*[\"\']', manifest, re.IGNORECASE):
        manifest = re.sub(r'android:usesCleartextTraffic\s*=\s*[\"\'](?:true|false)[\"\']', 'android:usesCleartextTraffic="false"', manifest, flags=re.IGNORECASE)
    else:
        manifest = re.sub(r"<application\b", '<application android:usesCleartextTraffic="false"', manifest, count=1)
    if not re.search(r'android:usesCleartextTraffic\s*=\s*[\"\']false[\"\']', manifest, re.IGNORECASE):
        raise RuntimeError("Production Android manifest permits cleartext HTTP traffic")
    manifest_path.write_text(manifest, encoding="utf-8")
    print(f"Android release prepared: versionName={version}, versionCode={expected_code}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True, help="Release version in MAJOR.MINOR.PATCH format")
    args = parser.parse_args()
    try:
        prepare(args.version)
    except Exception as exc:
        print(f"Android release preparation failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
