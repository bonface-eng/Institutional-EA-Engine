import sys
import tempfile
import unittest
import json
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import sync_release_version
from verify_android_apk import verify_apk


class AndroidReleaseTests(unittest.TestCase):
    def test_release_version_sources_are_synchronized(self):
        sync_release_version.sync(None, check=True)

    def test_landing_page_android_download_stays_disabled_until_checksum_is_set(self):
        source = (ROOT / "apps/web/src/pages/LandingPage.tsx").read_text(encoding="utf-8")
        self.assertRegex(source, r"ANDROID_APK_AVAILABLE\s*=\s*false")
        self.assertRegex(source, r'ANDROID_APK_SHA256\s*=\s*""')

    def test_production_apk_profile_is_signed_release_apk_with_local_versioning(self):
        profile = json.loads((ROOT / "apps/mobile/eas.json").read_text(encoding="utf-8"))["build"]["production-apk"]
        self.assertEqual(profile["credentialsSource"], "remote")
        self.assertFalse(profile["autoIncrement"])
        self.assertFalse(profile["developmentClient"])
        self.assertEqual(profile["distribution"], "internal")
        self.assertEqual(profile["android"]["buildType"], "apk")

    def test_apk_metadata_signature_and_digest_are_verified(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            apk = Path(temp_dir) / "app.apk"
            apk.write_bytes(b"mock-apk-content")
            def runner(args, **kwargs):
                if args[1:3] == ["dump", "badging"]:
                    return Mock(stdout="package: name='com.institutionalea.monitor' versionCode='1003009' versionName='1.3.9'\\n")
                return Mock(stdout="Verifies\\nSigner #1 certificate DN: CN=Production, O=Example\\n")

            result = verify_apk(apk, "1.3.9", "aapt", "apksigner", runner=runner)
            self.assertEqual(result["packageId"], "com.institutionalea.monitor")
            self.assertEqual(result["versionName"], "1.3.9")
            self.assertEqual(result["versionCode"], 1003009)
            self.assertEqual(len(result["sha256"]), 64)

    def test_apk_rejects_wrong_embedded_version(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            apk = Path(temp_dir) / "app.apk"
            apk.write_bytes(b"mock-apk-content")
            runner = Mock(return_value=Mock(stdout="package: name='com.institutionalea.monitor' versionCode='1003008' versionName='1.3.8'\\n"))
            with self.assertRaisesRegex(ValueError, "version mismatch"):
                verify_apk(apk, "1.3.9", "aapt", "apksigner", runner=runner)

    def test_apk_rejects_debug_signature(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            apk = Path(temp_dir) / "app.apk"
            apk.write_bytes(b"mock-apk-content")
            def runner(args, **kwargs):
                stdout = "package: name='com.institutionalea.monitor' versionCode='1003009' versionName='1.3.9'\\n" if args[1:3] == ["dump", "badging"] else "Verifies\\nSigner #1 certificate DN: CN=Android Debug, O=Android\\n"
                return Mock(stdout=stdout)
            with self.assertRaisesRegex(ValueError, "debug certificate"):
                verify_apk(apk, "1.3.9", "aapt", "apksigner", runner=runner)


if __name__ == "__main__":
    unittest.main()
