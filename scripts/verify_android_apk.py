#!/usr/bin/env python3
"""Fail-closed validation for a production Android APK before release acceptance."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

PACKAGE_ID = "com.institutionalea.monitor"


def verify_apk(apk: Path, version: str, aapt: str, apksigner: str, runner=subprocess.run) -> dict:
    if not apk.is_file() or apk.stat().st_size == 0:
        raise ValueError(f"APK is missing or empty: {apk}")
    badging = runner([aapt, "dump", "badging", str(apk)], check=True, capture_output=True, text=True).stdout
    match = re.search(r"^package: name='([^']+)' versionCode='([^']+)' versionName='([^']+)'", badging, re.MULTILINE)
    if not match:
        raise ValueError("Could not read application ID/version metadata from APK")
    app_id, code, name = match.groups()
    major, minor, patch = (int(part) for part in version.split("."))
    expected_code = major * 1_000_000 + minor * 1_000 + patch
    if app_id != PACKAGE_ID:
        raise ValueError(f"APK package ID {app_id} does not match {PACKAGE_ID}")
    if name != version or int(code) != expected_code:
        raise ValueError(f"APK version mismatch: found {name} ({code}); expected {version} ({expected_code})")
    signature = runner([apksigner, "verify", "--verbose", "--print-certs", str(apk)], check=True, capture_output=True, text=True).stdout
    if "Verifies" not in signature:
        raise ValueError("APK signature verification did not report success")
    if re.search(r"CN\s*=\s*Android Debug", signature, re.IGNORECASE):
        raise ValueError("APK is signed with the Android debug certificate")
    return {
        "packageId": app_id,
        "versionName": name,
        "versionCode": int(code),
        "sha256": hashlib.sha256(apk.read_bytes()).hexdigest(),
    }


def find_tool(name: str, sdk: Path) -> str:
    found = shutil.which(name)
    if found:
        return found
    candidates = sorted((sdk / "build-tools").glob(f"*/{name}"), reverse=True)
    if not candidates:
        raise FileNotFoundError(f"Could not find Android SDK tool {name} in PATH or {sdk / 'build-tools'}")
    return str(candidates[0])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--sdk", type=Path, default=Path(__import__("os").environ.get("ANDROID_HOME", __import__("os").environ.get("ANDROID_SDK_ROOT", ""))))
    args = parser.parse_args()
    try:
        if not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", args.version):
            raise ValueError("Version must be stable numeric MAJOR.MINOR.PATCH")
        result = verify_apk(args.apk, args.version, find_tool("aapt", args.sdk), find_tool("apksigner", args.sdk))
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as exc:
        print(f"Android APK verification failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
