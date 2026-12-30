"""Ubuntu/Wine MT5 runtime regression tests."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion.service.mt5.sync_service import MT5SyncService


class _Repo:
    def record_connection_event(self, *_args, **_kwargs):
        pass

    def resolve_component_errors(self, *_args, **_kwargs):
        pass

    def record_error(self, *_args, **_kwargs):
        pass


class _Events:
    def log(self, *_args, **_kwargs):
        pass


class _Bridge:
    def __init__(self):
        self.connect_calls = 0

    def is_connected(self):
        return False

    def connect(self):
        self.connect_calls += 1
        return True

    def get_account(self):
        return SimpleNamespace(account_number=123456, trade_mode="DEMO")

    def disconnect(self):
        pass


def test_linux_runtime_uses_configured_wine_terminal_path(tmp_path: Path, monkeypatch):
    terminal = tmp_path / "terminal64.exe"
    terminal.write_bytes(b"wine-test-terminal")
    prefix = tmp_path / "wine-prefix"
    prefix.mkdir()
    monkeypatch.setenv("MT5_EXECUTABLE_PATH", str(terminal))
    monkeypatch.setenv("WINEPREFIX", str(prefix))

    service = MT5SyncService(_Repo(), _Events())
    with patch.object(service, "_get_mt5", return_value=None):
        result = service.detect_terminal()

    assert result["installed"] is True
    assert str(terminal) in result["installed_paths"]
    assert result["runtime"] == "wine"
    assert result["wine_prefix_configured"] is True


def test_linux_process_detection_recognizes_wine_terminal(tmp_path: Path, monkeypatch):
    proc_root = tmp_path / "proc"
    cmdline = proc_root / "2468" / "cmdline"
    cmdline.parent.mkdir(parents=True)
    cmdline.write_bytes(b"/usr/bin/wine\x00/var/lib/institutional-ea/demo/terminal/terminal64.exe\x00")
    real_scandir = os.scandir
    monkeypatch.setattr(os, "scandir", lambda _path: real_scandir(proc_root))
    monkeypatch.delenv("MT5_EXECUTABLE_PATH", raising=False)

    service = MT5SyncService(_Repo(), _Events())
    with patch.object(service, "_get_mt5", return_value=None):
        result = service.detect_terminal()

    assert result["running"] is True


def test_linux_connect_attempts_account_isolated_bridge_without_native_mt5(monkeypatch):
    bridge = _Bridge()
    monkeypatch.delenv("IEA_BRIDGE_ONLY", raising=False)
    with patch("companion.service.mt5.sync_service.BridgeClient", return_value=bridge):
        service = MT5SyncService(_Repo(), _Events())
        with patch.object(service, "_get_mt5", return_value=None):
            assert service.connect() is True

    assert bridge.connect_calls == 1
    assert service.connection_status == "CONNECTED"
