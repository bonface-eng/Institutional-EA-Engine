from __future__ import annotations

from argparse import Namespace
from types import SimpleNamespace

import companion.service.main as service_main


def test_read_only_monitoring_starts_sync_thread_and_disables_telegram(monkeypatch, tmp_path):
    started_threads = []
    build_kwargs = {}

    class CapturedThread:
        def __init__(self, *, target, daemon, name):
            self.target = target
            self.daemon = daemon
            self.name = name
            self.started = False
            started_threads.append(self)

        def start(self):
            self.started = True

    class FakeServer:
        def serve_forever(self, poll_interval):
            raise KeyboardInterrupt

        def shutdown(self):
            pass

        def server_close(self):
            pass

    class FakeLogger:
        def info(self, *args, **kwargs):
            pass

        def warning(self, *args, **kwargs):
            pass

    ctx = SimpleNamespace(events=SimpleNamespace(log=lambda *args, **kwargs: None), mt5_sync=object())
    args = Namespace(
        project_root=str(tmp_path),
        data_dir="",
        host="127.0.0.1",
        port=8765,
        token="",
        read_only_monitoring=True,
    )

    def fake_build_control_server(**kwargs):
        build_kwargs.update(kwargs)
        return FakeServer(), ctx

    monkeypatch.setattr(service_main, "parse_args", lambda argv=None: args)
    monkeypatch.setattr(service_main, "_configure_logging", lambda data_dir: FakeLogger())
    monkeypatch.setattr(service_main, "build_control_server", fake_build_control_server)
    monkeypatch.setattr(service_main.threading, "Thread", CapturedThread)
    monkeypatch.setattr(service_main.signal, "signal", lambda *args, **kwargs: None)

    assert service_main.main([]) == 0

    sync_threads = [thread for thread in started_threads if thread.name == "mt5-sync-loop"]
    assert len(sync_threads) == 1
    assert sync_threads[0].started is True
    assert sync_threads[0].daemon is True
    assert build_kwargs["read_only_monitoring"] is True
    assert build_kwargs["enable_telegram_polling"] is False
