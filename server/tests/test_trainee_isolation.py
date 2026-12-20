"""Trainee sockets must not see instructor-only data or alias others' radios."""

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pivot.api.app import create_app
from pivot.api.deps import require_instructor
from pivot.api.ws import _INSTRUCTOR_ONLY_BROADCASTS, _trainee_may_receive


@pytest.fixture
def client(settings):
    app = create_app(settings)
    app.dependency_overrides[require_instructor] = lambda: None
    with TestClient(app) as c:
        yield c


def _drain_until(wsconn, mtype, limit=50):
    seen = []
    for _ in range(limit):
        msg = wsconn.receive_json()
        seen.append(msg["type"])
        if msg["type"] == mtype:
            return seen
    raise AssertionError(f"did not receive {mtype!r}; saw {seen}")


def test_trainee_filter_drops_instructor_only_types():
    for mtype in _INSTRUCTOR_ONLY_BROADCASTS:
        assert not _trainee_may_receive({"type": mtype, "payload": {}})
    for mtype in ("timezone_update", "band_profile_update", "session_started", "tuned"):
        assert _trainee_may_receive({"type": mtype, "payload": {}})


def test_trainee_socket_does_not_receive_instructor_broadcasts(client):
    manager = client.app.state.manager
    with client.websocket_connect("/ws?name=ALPHA&trainee_id=iso-1") as wsconn:
        assert wsconn.receive_json()["type"] == "welcome"
        # Another terminal joining fires a terminal_update (whose radio ids are
        # trainee ids); an instructor radio change fires instructor_radios.
        manager.login("BRAVO", "iso-2")
        manager.add_instructor_radio("Net", "30.000 MHz")
        manager.broadcast("event_logged", {"transcription": "secret"})
        manager.broadcast("transcription_updated", {"transcription": "secret"})
        manager.broadcast("update_status", {"state": "idle"})
        # A kick names the kicked terminal's trainee id.
        manager.kick("iso-2")
        # A trainee-visible marker, broadcast last, ends the drain.
        manager.set_display_timezone("UTC")
        seen = _drain_until(wsconn, "timezone_update")
    assert not set(seen) & _INSTRUCTOR_ONLY_BROADCASTS, seen
    assert "kicked" not in seen, seen


@pytest.mark.parametrize("bad_id", ["INSTRUCTOR", "instr-1", "victim#2"])
def test_rest_login_rejects_aliasing_trainee_id(client, bad_id):
    client.post("/api/admin/instructor-radios", json={"label": "Net"})
    r = client.post("/api/login", json={"name": "EVE", "trainee_id": bad_id})
    assert r.status_code == 400


@pytest.mark.parametrize("bad_id", ["\u00e9", "a" * 65, "tab\there"])
def test_rest_login_rejects_untaggable_trainee_id(client, bad_id):
    r = client.post("/api/login", json={"name": "EVE", "trainee_id": bad_id})
    assert r.status_code == 400
    assert bad_id not in client.app.state.manager.terminals


@pytest.mark.parametrize("bad_id", ["%C3%A9", "a" * 300])
def test_ws_untaggable_trainee_id_leaves_no_ghost_terminal(client, bad_id):
    # An id that cannot tag audio frames (non-ASCII, or too long for the
    # 1-byte length prefix) is refused at login, before anything is
    # registered, rather than failing after the terminal and its broadcast
    # queue exist and leaking both.
    manager = client.app.state.manager
    subscribers = len(manager._subscribers)
    with client.websocket_connect(f"/ws?name=EVE&trainee_id={bad_id}") as wsconn:
        assert wsconn.receive_json()["type"] == "error"
        with pytest.raises(WebSocketDisconnect):
            wsconn.receive_json()
    assert manager.terminals == {}
    assert len(manager._subscribers) == subscribers


def test_login_cannot_take_over_another_terminals_slot_radio(client):
    manager = client.app.state.manager
    manager.login("VICTIM", "victim")
    manager.add_trainee_radio("victim", slot=2)
    with pytest.raises(ValueError):
        manager.login("EVE", "victim#2")
    assert manager.registry.get("victim#2").owner == "victim"


def test_ws_instructor_owner_id_cannot_remove_instructor_radios(client):
    manager = client.app.state.manager
    radio = manager.add_instructor_radio("Net", "30.000 MHz")
    before = manager.instructor_radios()
    with client.websocket_connect("/ws?name=EVE&trainee_id=INSTRUCTOR") as wsconn:
        msg = wsconn.receive_json()
        assert msg["type"] == "error"
        with pytest.raises(WebSocketDisconnect):
            wsconn.receive_json()
    # Disconnecting must not have dropped the instructor's live radios.
    assert manager.registry.get(radio["radio_id"]) is not None
    assert manager.instructor_radios() == before


def test_ordinary_trainee_login_still_works(client):
    r = client.post(
        "/api/login",
        json={"name": "CHARLIE", "trainee_id": "3f2c9b1e-8d4a-4c55-9e7a-0b1d2c3e4f50"},
    )
    assert r.status_code == 200
    # Reconnecting with the same id is allowed (the terminal owns its radio).
    r = client.post(
        "/api/login",
        json={"name": "CHARLIE", "trainee_id": "3f2c9b1e-8d4a-4c55-9e7a-0b1d2c3e4f50"},
    )
    assert r.status_code == 200


def test_stalled_subscriber_queue_is_bounded(settings, database):
    """A socket that never reads must not grow its broadcast queue without limit."""
    from pivot.runtime.manager import SUBSCRIBER_QUEUE_MAX, SessionManager

    manager = SessionManager(database, settings)
    stalled = manager.subscribe()
    for i in range(SUBSCRIBER_QUEUE_MAX + 50):
        manager.broadcast("terminal_update", {"n": i})
    assert stalled.qsize() == SUBSCRIBER_QUEUE_MAX
    # A subscriber that keeps up still receives every new broadcast.
    live = manager.subscribe()
    manager.broadcast("terminal_update", {"n": "next"})
    assert live.get_nowait()["payload"] == {"n": "next"}
