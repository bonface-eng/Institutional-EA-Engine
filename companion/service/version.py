"""Runtime version sourced from the release-pinned package metadata."""
import json
import os
from pathlib import Path


def application_version() -> str:
    injected = os.environ.get("IEA_APP_VERSION", "").strip()
    if injected:
        return injected
    package_path = Path(__file__).resolve().parents[1] / "package.json"
    try:
        return str(json.loads(package_path.read_text(encoding="utf-8"))["version"])
    except Exception:
        return "0.0.0"


APP_VERSION = application_version()
