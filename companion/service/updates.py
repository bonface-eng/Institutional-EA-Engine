"""Signed, metadata-only release update checks. This module never downloads artifacts."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from pathlib import Path
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from companion.service.version import APP_VERSION

MANIFEST_URL = os.environ.get(
    "IEA_UPDATE_MANIFEST_URL",
    "https://github.com/gackstone/Institutional-EA/releases/latest/download/latest.json",
)
ALLOWED_HOSTS = {"github.com", "arcadefx.live"}
CHECK_INTERVAL_SECONDS = 6 * 60 * 60


def _semver(value: str) -> tuple[int, int, int, tuple[str, ...]]:
    import re
    match = re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?", value)
    if not match:
        raise ValueError("invalid semantic version")
    prerelease = tuple((match.group(4) or "").split(".")) if match.group(4) else ()
    return int(match.group(1)), int(match.group(2)), int(match.group(3)), prerelease


def _compare_prerelease(left: tuple[str, ...], right: tuple[str, ...]) -> int:
    if not left or not right:
        return (not left) - (not right)
    for a, b in zip(left, right):
        if a == b:
            continue
        an, bn = a.isdigit(), b.isdigit()
        if an and bn:
            return (int(a) > int(b)) - (int(a) < int(b))
        if an != bn:
            return -1 if an else 1
        return (a > b) - (a < b)
    return (len(left) > len(right)) - (len(left) < len(right))


def _version_newer(candidate: str, current: str) -> bool:
    a, b = _semver(candidate), _semver(current)
    if a[:3] != b[:3]:
        return a[:3] > b[:3]
    return _compare_prerelease(a[3], b[3]) > 0


def _allowed_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlparse(value)
    return parsed.scheme == "https" and parsed.hostname in ALLOWED_HOSTS and not parsed.username and not parsed.password


def _canonical_json(value: Dict[str, Any]) -> bytes:
    unsigned = {key: item for key, item in value.items() if key != "signature"}
    return json.dumps(unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class ReleaseUpdateChecker:
    def __init__(self, current_version: str = APP_VERSION, public_key: Optional[str] = None, logger=None, cache_path: Optional[Path] = None):
        self.current_version = current_version
        self.public_key = public_key if public_key is not None else os.environ.get("IEA_UPDATE_MANIFEST_PUBLIC_KEY", "")
        self.manifest_url = MANIFEST_URL
        self.cache_path = cache_path
        self.logger = logger or logging.getLogger(__name__)
        self._lock = threading.RLock()
        self._manifest: Optional[Dict[str, Any]] = None
        self._checked_at: Optional[str] = None
        self._last_error: Optional[str] = None
        self._last_warning = ""
        self._thread: Optional[threading.Thread] = None
        self._load_cached_manifest()

    def _load_cached_manifest(self) -> None:
        if not self.cache_path or not self.public_key:
            return
        try:
            manifest = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self._verify_manifest(manifest)
            self._manifest = manifest
        except Exception:
            # A missing, stale, or modified cache is ignored; only verified metadata survives restart.
            return

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="release-update-checker", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while True:
            self.check_now()
            time.sleep(CHECK_INTERVAL_SECONDS)

    def check_now(self) -> bool:
        if not self.public_key:
            return False
        reason = "update manifest unavailable"
        for attempt in range(3):
            try:
                if not _allowed_url(self.manifest_url):
                    raise ValueError("manifest URL is not HTTPS or allowlisted")
                request = urllib.request.Request(self.manifest_url, headers={"Accept": "application/json"}, method="GET")
                with urllib.request.urlopen(request, timeout=8) as response:
                    if not _allowed_url(response.geturl()):
                        raise ValueError("manifest redirect left the HTTPS allowlist")
                    raw = response.read(256 * 1024 + 1)
                if len(raw) > 256 * 1024:
                    raise ValueError("manifest exceeds 256 KB")
                manifest = json.loads(raw.decode("utf-8"))
                self._verify_manifest(manifest)
                with self._lock:
                    self._manifest = manifest
                    self._checked_at = datetime.now(timezone.utc).isoformat()
                    self._last_error = None
                if self.cache_path:
                    try:
                        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                        temporary = self.cache_path.with_suffix(self.cache_path.suffix + ".tmp")
                        temporary.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
                        temporary.replace(self.cache_path)
                    except OSError:
                        pass
                return True
            except Exception as exc:
                reason = str(exc)[:180]
                if attempt < 2:
                    time.sleep(0.5 * (2 ** attempt))
        with self._lock:
            self._checked_at = datetime.now(timezone.utc).isoformat()
            self._last_error = reason
            if reason != self._last_warning:
                self.logger.warning("Signed update manifest check failed: %s", reason)
                self._last_warning = reason
        return False

    def _verify_manifest(self, manifest: Any) -> None:
        if not isinstance(manifest, dict) or manifest.get("signature_algorithm") != "Ed25519":
            raise ValueError("manifest missing Ed25519 signature")
        import re
        for field in ("version", "min_supported_version"):
            if not isinstance(manifest.get(field), str):
                raise ValueError("manifest has invalid version fields")
            _semver(manifest[field])
        if manifest.get("channel") not in ("stable", "prerelease") or not isinstance(manifest.get("critical"), bool):
            raise ValueError("manifest metadata is malformed")
        if not isinstance(manifest.get("released_at"), str) or not isinstance(manifest.get("release_notes"), str):
            raise ValueError("manifest metadata is malformed")
        platforms = manifest.get("platforms")
        if not isinstance(platforms, dict) or not platforms:
            raise ValueError("manifest has no platform assets")
        for item in platforms.values():
            if not isinstance(item, dict) or not _allowed_url(item.get("download_url")):
                raise ValueError("manifest contains a non-allowlisted download URL")
            if not re.fullmatch(r"[a-fA-F0-9]{64}", str(item.get("sha256", ""))):
                raise ValueError("manifest contains an invalid SHA-256")
            if not isinstance(item.get("size_bytes"), int) or item["size_bytes"] <= 0:
                raise ValueError("manifest contains an invalid artifact size")
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            key = Ed25519PublicKey.from_public_bytes(base64.b64decode(self.public_key, validate=True))
            key.verify(base64.b64decode(manifest.get("signature", ""), validate=True), _canonical_json(manifest))
        except Exception as exc:
            raise ValueError("manifest signature verification failed") from exc

    def payload(self, platform: str = "windows", include_prerelease: bool = False) -> Dict[str, Any]:
        with self._lock:
            manifest = self._manifest
            checked_at = self._checked_at
            error = self._last_error
        result: Dict[str, Any] = {
            "current_version": self.current_version,
            "latest_version": manifest.get("version") if manifest else None,
            "update_available": False,
            "manifest_verified": manifest is not None,
            "checked_at": checked_at,
            "error": error,
        }
        if not manifest or (manifest["channel"] == "prerelease" and not include_prerelease):
            return result
        try:
            newer = _version_newer(manifest["version"], self.current_version)
            mandatory = _version_newer(manifest["min_supported_version"], self.current_version)
        except ValueError:
            return result
        platform_release = manifest.get("platforms", {}).get(platform)
        if newer and platform_release:
            result.update({
                "update_available": True,
                "mandatory": mandatory,
                "critical": bool(manifest["critical"]),
                "min_supported_version": manifest["min_supported_version"],
                "released_at": manifest["released_at"],
                "channel": manifest["channel"],
                "release_notes": manifest["release_notes"],
                "platform": platform,
                "manifest": manifest,
                **platform_release,
            })
        return result
