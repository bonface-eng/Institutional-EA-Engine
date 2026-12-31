"""Account-scoped bridge port regression tests."""

from unittest.mock import patch

from companion.service.mt5.sync_service import MT5SyncService


class _Repo:
    def record_connection_event(self, *_args, **_kwargs):
        pass


class _Events:
    def log(self, *_args, **_kwargs):
        pass


def test_sync_health_checks_configured_account_ports():
    service = MT5SyncService(_Repo(), _Events(), bridge_port=6201, bridge_ipc_port=6202)
    probed = []

    class _Socket:
        def settimeout(self, _timeout):
            pass

        def connect_ex(self, address):
            probed.append(address[1])
            return 0

        def close(self):
            pass

    with patch("companion.service.mt5.sync_service.socket.socket", return_value=_Socket()):
        status = service.check_zmq_bridge()

    assert probed == [6201, 6202]
    assert status["ea_port"] == 6201
    assert status["ipc_port"] == 6202
    assert status["port_5555"] is True
    assert status["port_5556"] is True
