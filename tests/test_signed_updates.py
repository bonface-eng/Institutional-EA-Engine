"""Tests for signed, metadata-only release updates."""
import base64
import json
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from companion.service.updates import ReleaseUpdateChecker, _canonical_json, _version_newer


def _signed_manifest(private_key):
    manifest = {
        "version": "1.4.0",
        "min_supported_version": "1.3.8",
        "released_at": "2026-11-30T00:00:00Z",
        "channel": "stable",
        "release_notes": "Update improvements",
        "critical": False,
        "platforms": {
            "windows": {"download_url": "https://github.com/gackstone/Institutional-EA/releases/download/v1.4.0/Setup.exe", "sha256": "a" * 64, "size_bytes": 100},
            "android": {"download_url": "https://github.com/gackstone/Institutional-EA/releases/download/v1.4.0/App.apk", "sha256": "b" * 64, "size_bytes": 200},
        },
        "signature_algorithm": "Ed25519",
    }
    manifest["signature"] = base64.b64encode(private_key.sign(_canonical_json(manifest))).decode("ascii")
    return manifest


def _public_key(private_key):
    raw = private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def test_signed_manifest_is_verified_and_selected_for_each_platform():
    key = Ed25519PrivateKey.generate()
    manifest = _signed_manifest(key)
    checker = ReleaseUpdateChecker("1.3.8", _public_key(key))
    checker._verify_manifest(manifest)
    checker._manifest = manifest
    for platform in ("windows", "android"):
        payload = checker.payload(platform)
        assert payload["manifest_verified"] is True
        assert payload["update_available"] is True
        assert payload["platform"] == platform
        assert payload["sha256"] in {"a" * 64, "b" * 64}


def test_tampered_or_unsigned_manifest_is_rejected_and_prereleases_compare_correctly():
    key = Ed25519PrivateKey.generate()
    checker = ReleaseUpdateChecker("1.3.8", _public_key(key))
    with pytest.raises(ValueError, match="signature"):
        checker._verify_manifest(_signed_manifest(key) | {"release_notes": "tampered"})
    with pytest.raises(ValueError, match="signature"):
        checker._verify_manifest({"version": "1.4.0"})
    assert _version_newer("1.3.8", "1.3.8-rc.12")
    assert _version_newer("1.3.8-rc.12", "1.3.8-rc.2")
    assert not _version_newer("1.3.8-rc.2", "1.3.8-rc.12")


def test_offline_check_keeps_last_verified_manifest_from_cache(tmp_path):
    key = Ed25519PrivateKey.generate()
    cache = tmp_path / "state" / "latest-verified-update.json"
    checker = ReleaseUpdateChecker("1.3.8", _public_key(key), cache_path=cache)
    manifest = _signed_manifest(key)

    class Response:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def geturl(self): return "https://github.com/gackstone/Institutional-EA/releases/latest/download/latest.json"
        def read(self, _size): return json.dumps(manifest).encode("utf-8")

    with patch("companion.service.updates.urllib.request.urlopen", return_value=Response()):
        assert checker.check_now() is True
    assert cache.exists()
    restarted = ReleaseUpdateChecker("1.3.8", _public_key(key), cache_path=cache)
    with patch("companion.service.updates.urllib.request.urlopen", side_effect=OSError("offline")):
        assert restarted.check_now() is False
    assert restarted.payload("android")["update_available"] is True
