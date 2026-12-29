from companion.service.mt5.ea_deployer import validate_ea_deployment_account


def _account(**overrides):
    account = {
        "account_number": 12345678,
        "broker_server": "Broker-Live-01",
        "trade_mode": "REAL",
        "profile": "LIVE",
        "is_cent_account": False,
        "denomination_factor": 1.0,
    }
    account.update(overrides)
    return account


def _env(profile, **overrides):
    env = {
        "IEA_ACCOUNT_PROFILE": profile,
        "IEA_ACCOUNT_LOGIN": "12345678",
        "IEA_BROKER_SERVER": "Broker-Live-01",
        "LIVE_TRADING_ENABLED": "true",
    }
    env.update(overrides)
    return env


def test_live_profile_requires_real_account_and_exact_identity():
    ok, _, profile = validate_ea_deployment_account(_account(), _env("LIVE"))
    assert ok is True
    assert profile == "LIVE"

    wrong_login = _env("LIVE", IEA_ACCOUNT_LOGIN="87654321")
    ok, message, _ = validate_ea_deployment_account(_account(), wrong_login)
    assert ok is False
    assert "login/server" in message

    demo_account = _account(trade_mode="DEMO")
    ok, message, _ = validate_ea_deployment_account(demo_account, _env("LIVE"))
    assert ok is False
    assert "REAL account" in message


def test_prop_profile_requires_live_authorization_and_firm_ruleset():
    account = _account(trade_mode="CONTEST", profile="PROP")
    ok, _, profile = validate_ea_deployment_account(account, _env("PROP", IEA_PROP_FIRM_RULESET="PROP_GENERIC"))
    assert ok is True
    assert profile == "PROP"

    ok, message, _ = validate_ea_deployment_account(account, _env("PROP", IEA_PROP_FIRM_RULESET=""))
    assert ok is False
    assert "IEA_PROP_FIRM_RULESET" in message

    ok, message, _ = validate_ea_deployment_account(account, _env("PROP", LIVE_TRADING_ENABLED="false", IEA_PROP_FIRM_RULESET="PROP_GENERIC"))
    assert ok is False
    assert "LIVE_TRADING_ENABLED" in message


def test_cent_profile_requires_real_cent_account_and_explicit_factor():
    account = _account(is_cent_account=True, denomination_factor=100.0, profile="LIVE")
    ok, _, profile = validate_ea_deployment_account(account, _env("CENT", IEA_CENT_DISPLAY_FACTOR="100"))
    assert ok is True
    assert profile == "CENT"

    ok, message, _ = validate_ea_deployment_account(_account(), _env("CENT", IEA_CENT_DISPLAY_FACTOR="100"))
    assert ok is False
    assert "cent denomination" in message

    ok, message, _ = validate_ea_deployment_account(account, _env("CENT", IEA_CENT_DISPLAY_FACTOR="1"))
    assert ok is False
    assert "IEA_CENT_DISPLAY_FACTOR > 1" in message


def test_demo_profile_is_still_safe_default():
    account = _account(trade_mode="DEMO", profile="DEMO")
    env = _env("DEMO", LIVE_TRADING_ENABLED="false")
    ok, _, profile = validate_ea_deployment_account(account, env)
    assert ok is True
    assert profile == "DEMO"

    ok, message, _ = validate_ea_deployment_account(account, _env("DEMO"))
    assert ok is False
    assert "LIVE_TRADING_ENABLED=false" in message
