#!/usr/bin/env python3
"""Bump the canonical release version once and propagate build metadata."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def version_code(version: str) -> int:
    major, minor, patch = map(int, version.split("."))
    if major > 99 or minor > 999 or patch > 999:
        raise ValueError("Android versionCode supports major <= 99 and minor/patch <= 999")
    return major * 1_000_000 + minor * 1_000 + patch


def sync(version: str | None, check: bool = False) -> None:
    canonical = load(ROOT / "release-version.json")["version"]
    target = version or canonical
    if not VERSION_RE.fullmatch(target):
        raise ValueError("Version must be stable semver MAJOR.MINOR.PATCH")
    if check and target != canonical:
        raise ValueError(f"release-version.json={canonical}, requested={target}")
    paths = ["package.json", "companion/package.json", "apps/mobile/package.json", "apps/web/package.json", "packages/update-contract/package.json"]
    for rel in paths:
        path = ROOT / rel
        data = load(path)
        data["version"] = target
        if not check:
            write(path, data)
        elif data.get("version") != target:
            raise ValueError(f"Version mismatch in {rel}")
    app_path = ROOT / "apps/mobile/app.json"
    app = load(app_path)["expo"]
    expected = {
        "version": target,
        "ios.buildNumber": target,
        "android.versionCode": version_code(target),
    }
    actual = {"version": app.get("version"), "ios.buildNumber": app.get("ios", {}).get("buildNumber"),
              "android.versionCode": app.get("android", {}).get("versionCode")}
    if check and actual != expected:
        raise ValueError(f"Version mismatch in apps/mobile/app.json: {actual}")
    if not check:
        app["version"] = target
        app.setdefault("ios", {})["buildNumber"] = target
        app.setdefault("android", {})["versionCode"] = version_code(target)
        write(app_path, {"expo": app})
    tauri_path = ROOT / "companion/src-tauri/tauri.conf.json"
    tauri = load(tauri_path)
    if check and tauri.get("version") != target:
        raise ValueError("Version mismatch in companion/src-tauri/tauri.conf.json")
    if not check:
        tauri["version"] = target
        write(tauri_path, tauri)
    mobile_version_path = ROOT / "apps/mobile/src/version.ts"
    mobile_version_text = f'/** Generated from release-version.json via scripts/sync_release_version.py. */\nexport const MOBILE_APP_VERSION = "{target}" as const;\n'
    if check and mobile_version_path.read_text(encoding="utf-8") != mobile_version_text:
        raise ValueError("Version mismatch in apps/mobile/src/version.ts")
    if not check:
        mobile_version_path.write_text(mobile_version_text, encoding="utf-8")
    lock_path = ROOT / "package-lock.json"
    lock = load(lock_path)
    expected_lock_versions = {"": target, **{
        ("" if rel == "package.json" else str(Path(rel).parent).replace("\\", "/")): target
        for rel in paths
    }}
    if check:
        if lock.get("version") != target:
            raise ValueError("Version mismatch in package-lock.json top-level version")
        for key, expected_version in expected_lock_versions.items():
            if lock.get("packages", {}).get(key, {}).get("version") != expected_version:
                raise ValueError(f"Version mismatch in package-lock.json workspace '{key or 'root'}'")
        gradle_path = ROOT / "apps/mobile/android/app/build.gradle"
        manifest_path = ROOT / "apps/mobile/android/app/src/main/AndroidManifest.xml"
        if gradle_path.exists() and manifest_path.exists():
            gradle = gradle_path.read_text(encoding="utf-8")
            if not re.search(rf"versionCode\s+{version_code(target)}\b", gradle) or not re.search(
                rf'versionName\s+[\"\']{re.escape(target)}[\"\']', gradle
            ):
                raise ValueError("Version mismatch in generated apps/mobile/android/app/build.gradle")
            manifest = manifest_path.read_text(encoding="utf-8")
            if not re.search(r'android:usesCleartextTraffic\s*=\s*[\"\']false[\"\']', manifest, re.IGNORECASE):
                raise ValueError("Generated production Android manifest must keep cleartext HTTP disabled")
    if check:
        print("Release version synchronized: " + target)
    else:
        write(ROOT / "release-version.json", {"version": target})
        lock["version"] = target
        lock["packages"][""]["version"] = target
        for rel in paths:
            key = "" if rel == "package.json" else str(Path(rel).parent).replace("\\", "/")
            if key in lock.get("packages", {}):
                lock["packages"][key]["version"] = target
        write(lock_path, lock)
        print("Updated all release manifests to " + target)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 2 and sys.argv[1] == "--check":
            sync(None, check=True)
        elif len(sys.argv) == 2:
            sync(sys.argv[1])
        else:
            raise ValueError("Usage: python scripts/sync_release_version.py MAJOR.MINOR.PATCH | --check")
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
