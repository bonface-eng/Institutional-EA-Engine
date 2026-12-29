from pathlib import Path

import pytest

from src.core.config import AppConfig
from src.core.contracts import AccountProfile, ExecutionMode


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

@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("DEMO", ExecutionMode.DEMO),
        ("REAL", ExecutionMode.REAL),
        ("LIVE", ExecutionMode.REAL),
        ("PROP", ExecutionMode.PROP),
        ("RETAIL", ExecutionMode.RETAIL),
    ],
)
def test_execution_mode_environment_is_normalized(mode, expected, monkeypatch):
    monkeypatch.setenv("EXECUTION_MODE", mode)
    if mode == "DEMO":
        monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
        monkeypatch.setenv("IEA_ACCOUNT_PROFILE", "DEMO")
    else:
        monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
        monkeypatch.setenv("IEA_ACCOUNT_PROFILE", "PROP" if mode == "PROP" else ("RETAIL" if mode == "RETAIL" else "LIVE"))
    cfg = AppConfig.load_from_dir(CONFIG_DIR)
    assert cfg.execution_mode == expected
