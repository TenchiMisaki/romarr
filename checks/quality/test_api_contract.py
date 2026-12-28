"""Generated, read-only API cases against an isolated loopback instance."""
from http.server import ThreadingHTTPServer
from threading import Thread

import pytest
import schemathesis
from hypothesis import HealthCheck, given, settings, strategies as st

from romarr.app import ROMarr, make_handler
from romarr.openapi import spec

PATHS = ("/api/v1/game", "/api/v1/queue")
SCHEMA = schemathesis.openapi.from_dict(spec())


@pytest.fixture
def contract_server(tmp_path, monkeypatch):
    monkeypatch.setattr("romarr.scheduler.Scheduler.start", lambda self: None)
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                      "ROMARR_API_KEY": "test-contract-key",
                      "LIBRARY_PATH": str(tmp_path / "roms")})
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        service.close()


@pytest.mark.parametrize("path", PATHS)
@settings(max_examples=12, deadline=None,
          suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(data=st.data())
def test_generated_read_only_contract(contract_server, path, data):
    case = data.draw(SCHEMA[path]["GET"].as_strategy())
    assert case.method == "GET" and case.path == path
    case.call_and_validate(base_url=contract_server,
                           headers={"X-Api-Key": "test-contract-key"})
