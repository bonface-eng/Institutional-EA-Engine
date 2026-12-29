from pathlib import Path

import pytest

from src.core.config import AppConfig
from src.core.contracts import AccountProfile


CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        ("DEMO", AccountProfile.DEMO),
        ("LIVE", AccountProfile.LIVE),
        ("PROP", AccountProfile.PROP),
        ("CENT", AccountProfile.LIVE),
        ("RETAIL", AccountProfile.RETAIL),
    ],
)
def test_account_profile_environment_selects_correct_risk_profile(monkeypatch, profile, expected):
    monkeypatch.setenv("IEA_ACCOUNT_PROFILE", profile)
    cfg = AppConfig.load_from_dir(CONFIG_DIR)
    assert cfg.account_profile == expected
