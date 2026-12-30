"""Tests for the REST + WebSocket API (spec §6)."""

from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from fastapi.testclient import TestClient

from pivot.api.app import _maybe_start_transcription, create_app
from pivot.api.deps import get_manager, require_instructor
from pivot.auth import DEFAULT_INSTRUCTOR_PASSWORD
from pivot.core.radios import RadioBusyError
from pivot.db import repository as repo
from pivot.db.config_store import ConfigStore
from pivot.version import SemVer, version_info


@pytest.fixture
def client(settings):
    """Client with instructor auth bypassed (admin routes reachable)."""
    app = create_app(settings)
    app.dependency_overrides[require_instructor] = lambda: None
    with TestClient(app) as c:
        yield c


@pytest.fixture
def raw_client(settings):
    """Client with auth enforced, for testing the auth boundary itself."""
    app = create_app(settings)
    with TestClient(app) as c:
        yield c


def test_spa_path_traversal(client, tmp_path, monkeypatch):
    """Ensure the SPA fallback route resists path traversal attacks."""
    from pivot.api import app

    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "assets").mkdir()
    (dist / "index.html").write_text("index")
    (dist / "app.js").write_text("js")

    # Create a file outside the dist dir to try and access
    secret_dir = tmp_path / "secret"
    secret_dir.mkdir()
    (secret_dir / "passwd").write_text("secret_content")

    monkeypatch.setattr(app, "frontend_dist_dir", lambda: dist)

    from fastapi.testclient import TestClient

    from pivot.api.app import create_app

    test_app = create_app()
    test_client = TestClient(test_app)

    # Normal access works
    assert test_client.get("/app.js").text == "js"

    # Path traversal fails and falls back to index.html
    # Traverse up and try to read secret/passwd
    assert test_client.get("/../secret/passwd").text == "index"
    assert test_client.get("/%2e%2e/secret/passwd").text == "index"


def test_status_endpoint(client):
    r = client.get("/api/status")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "PIVOT"
    assert "version" in body


def test_login_and_tune_and_mode(client):
    r = client.post("/api/login", json={"name": "ALPHA"})
    assert r.status_code == 200
    login = r.json()
    rid = login["radio_id"]

    r = client.post("/api/radio/tune", json={"radio_id": rid, "frequency": "14.250 MHz"})
    assert r.status_code == 200
    assert r.json()["band_region"] == "HF"

    r = client.post("/api/radio/mode", json={"radio_id": rid, "mode": "Cypher"})
    assert r.status_code == 200
    assert r.json()["mode"] == "Cypher"


def test_set_mode_busy_409(client):
    r = client.post("/api/login", json={"name": "ALPHA"})
    assert r.status_code == 200
    rid = r.json()["radio_id"]

    manager = client.app.state.manager
    with patch.object(manager, "set_mode", side_effect=RadioBusyError("busy")):
        r = client.post("/api/radio/mode", json={"radio_id": rid, "mode": "Cypher"})
        assert r.status_code == 409
        assert "busy" in r.json()["detail"]


def test_tune_unknown_radio_404(client):
    r = client.post("/api/radio/tune", json={"radio_id": "nope", "frequency": "14.0"})
    assert r.status_code == 404


def test_tune_busy_radio_409(client, monkeypatch):
    mock_manager = MagicMock()
    mock_manager.tune.side_effect = RadioBusyError("cannot retune while transmitting")
    # Make sure we don't trip _reject_instructor_radio which raises 403
    mock_manager.registry.get.return_value = MagicMock(is_instructor=False)
    monkeypatch.setitem(client.app.dependency_overrides, get_manager, lambda: mock_manager)

    r = client.post("/api/radio/tune", json={"radio_id": "radio1", "frequency": "14.0"})
    assert r.status_code == 409
    assert r.json() == {"detail": "cannot retune while transmitting"}


def test_band_profile_endpoint(client):
    r = client.get("/api/band-profile")
    assert r.status_code == 200
    assert "curve" in r.json() and "net_scenarios" in r.json()


def test_admin_terminals_and_session(client):
    assert client.post("/api/admin/session/start", json={"name": "EX"}).status_code == 200
    r = client.get("/api/admin/terminals")
    assert r.status_code == 200
    assert r.json()["session_active"] is True
    # The running scenario's name is exposed so the console can restore the box
    # after a refresh / restart (a resumed session has no broadcast to carry it).
    assert r.json()["session_name"] == "EX"


def test_admin_scenario(client):
    r = client.post("/api/admin/scenario", json={"jamming_on": [[14_200_000, 14_300_000]]})
    assert r.status_code == 200
    assert r.json()["jamming"] == [[14_200_000, 14_300_000]]


def test_admin_scenario_per_net(client):
    """Per-net interference/jam set from an instructor radio panel (§3.1.5)."""
    r = client.post(
        "/api/admin/scenario",
        json={
            "net_scenario": {"frequency_hz": 14_250_000, "interference": 0.5, "jammed": True},
        },
    )
    assert r.status_code == 200
    assert r.json()["net_scenarios"] == [
        {"freq_hz": 14_250_000.0, "interference": 0.5, "jammed": True}
    ]
    # The override is visible to trainee clients via the public band profile.
    assert client.get("/api/band-profile").json()["net_scenarios"][0]["jammed"] is True
    # Returning the net to defaults clears the override.
    r = client.post(
        "/api/admin/scenario",
        json={
            "net_scenario": {"frequency_hz": 14_250_000, "interference": 0.0, "jammed": False},
        },
    )
    assert r.json()["net_scenarios"] == []
    # Negative offsets (channel cleanup below baseline) are valid overrides.
    r = client.post(
        "/api/admin/scenario",
        json={
            "net_scenario": {"frequency_hz": 14_250_000, "interference": -0.6},
        },
    )
    assert r.json()["net_scenarios"] == [
        {"freq_hz": 14_250_000.0, "interference": -0.6, "jammed": False}
    ]


def test_admin_scenario_per_net_rejects_bad_level(client):
    r = client.post(
        "/api/admin/scenario",
        json={
            "net_scenario": {"frequency_hz": 14_250_000, "interference": 1.5},
        },
    )
    assert r.status_code == 422


def test_admin_requires_instructor_token(raw_client):
    # Without a valid instructor token, admin endpoints reject the caller.
    assert raw_client.get("/api/admin/terminals").status_code == 401
    assert raw_client.get("/api/admin/instructor-radios").status_code == 401


def test_instructor_login_and_authenticated_admin(raw_client):
    # Wrong password is rejected.
    bad = raw_client.post("/api/login", json={"role": "instructor", "password": "nope"})
    assert bad.status_code == 401

    # Default password logs in and returns a bearer token + change-me flag.
    r = raw_client.post(
        "/api/login", json={"role": "instructor", "password": DEFAULT_INSTRUCTOR_PASSWORD}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["role"] == "instructor"
    assert body["must_change_password"] is True
    token = raw_client.cookies.get("pivot_token")

    # The token authorises admin endpoints.
    headers = {"Authorization": f"Bearer {token}"}
    assert raw_client.get("/api/admin/terminals", headers=headers).status_code == 200


def test_auth_refresh_slides_the_session(raw_client):
    raw_client.post(
        "/api/login", json={"role": "instructor", "password": DEFAULT_INSTRUCTOR_PASSWORD}
    )
    token = raw_client.cookies.get("pivot_token")
    headers = {"Authorization": f"Bearer {token}"}

    # A valid token can be refreshed for a fresh one that also authorises admin.
    refreshed = raw_client.post("/api/auth/refresh", headers=headers)
    assert refreshed.status_code == 200
    new_token = raw_client.cookies.get("pivot_token")
    assert new_token and new_token != token
    assert (
        raw_client.get(
            "/api/admin/terminals", headers={"Authorization": f"Bearer {new_token}"}
        ).status_code
        == 200
    )

    # Without a token it is rejected — the browser then shows the login.
    raw_client.cookies.clear()
    assert raw_client.post("/api/auth/refresh").status_code == 401
    assert (
        raw_client.post("/api/auth/refresh", headers={"Authorization": "Bearer bogus"}).status_code
        == 401
    )


def test_restart_unavailable_in_dev_run_mode(client):
    # No server host wired app.state.request_restart (TestClient) -> 503.
    r = client.post("/api/admin/restart", json={})
    assert r.status_code == 503


def test_restart_refused_during_session(client):
    client.app.state.manager.start_session("EX")
    r = client.post("/api/admin/restart", json={"force": False})
    assert r.status_code == 409


def test_restart_forced_during_session_when_wired(client):
    called: list[bool] = []
    client.app.state.request_restart = lambda: called.append(True)
    client.app.state.manager.start_session("EX")
    r = client.post("/api/admin/restart", json={"force": True})
    assert r.status_code == 200
    assert r.json()["restarting"] is True


def test_restart_ok_when_wired(client):
    client.app.state.request_restart = lambda: None
    r = client.post("/api/admin/restart", json={})
    assert r.status_code == 200
    body = r.json()
    assert body["restarting"] is True
    assert "mode" in body


def test_admin_restart_staged_version_and_background_task(client, settings):
    import json

    staged_dir = settings.versions_dir / "app-2.0.0"
    (staged_dir / "_internal").mkdir(parents=True)
    pending_file = settings.versions_dir / "pending_update.json"
    pending_file.write_text(json.dumps({"target": "2.0.0", "staging": str(staged_dir)}))

    called: list[bool] = []
    client.app.state.request_restart = lambda: called.append(True)

    r = client.post("/api/admin/restart", json={})
    assert r.status_code == 200
    body = r.json()
    assert body["restarting"] is True
    assert body["staged"] == "2.0.0"
    assert "mode" in body

    assert called == [True]


def test_admin_restart_unauthenticated(raw_client):
    r = raw_client.post("/api/admin/restart")
    assert r.status_code == 401


def test_admin_restart_omitted_request_body(client):
    client.app.state.request_restart = lambda: None
    r = client.post("/api/admin/restart")
    assert r.status_code == 200
    body = r.json()
    assert body["restarting"] is True


def test_rollback_without_retained_version_is_409(client):
    r = client.post("/api/admin/updates/rollback", json={})
    assert r.status_code == 409


def test_rollback_stages_retained_version(client, settings):
    # Seed a retained version in the side-by-side versions dir, then roll back.
    good = settings.versions_dir / "app-1.1.0"
    (good / "_internal").mkdir(parents=True)
    (good / "PIVOT-Tactical").write_text("retained 1.1.0")

    r = client.post("/api/admin/updates/rollback", json={})
    assert r.status_code == 200
    body = r.json()
    assert body["rollback"] is True
    assert body["tag"] == "1.1.0"
    assert body["restart_required"] is True


def test_rollback_syncs_update_service_cache(client, settings):
    """Rolling back stages a retained version out-of-band; the background
    service's cached status (what the console streams over the WebSocket) must
    reflect it immediately, so the pane can't keep showing a version that was
    auto-staged before (§3.7.4)."""
    good = settings.versions_dir / "app-1.1.0"
    (good / "_internal").mkdir(parents=True)
    (good / "PIVOT-Tactical").write_text("retained 1.1.0")

    r = client.post("/api/admin/updates/rollback", json={})
    assert r.status_code == 200

    service = client.app.state.update_service
    assert service is not None
    assert service.snapshot()["staged_tag"] == "1.1.0"


def test_rollback_with_explicit_tag(client, settings):
    v1 = settings.versions_dir / "app-1.0.0"
    (v1 / "_internal").mkdir(parents=True)
    (v1 / "PIVOT-Tactical").write_text("retained 1.0.0")

    v2 = settings.versions_dir / "app-1.1.0"
    (v2 / "_internal").mkdir(parents=True)
    (v2 / "PIVOT-Tactical").write_text("retained 1.1.0")

    r = client.post("/api/admin/updates/rollback", json={"tag": "1.0.0"})
    assert r.status_code == 200
    body = r.json()
    assert body["rollback"] is True
    assert body["tag"] == "1.0.0"


def test_rollback_invalid_tag_404(client, settings):
    v1 = settings.versions_dir / "app-1.0.0"
    (v1 / "_internal").mkdir(parents=True)

    r = client.post("/api/admin/updates/rollback", json={"tag": "9.9.9"})
    assert r.status_code == 404


def test_rollback_unauthenticated(raw_client):
    r = raw_client.post("/api/admin/updates/rollback", json={})
    assert r.status_code == 401


def test_rollback_omitted_request_body(client, settings):
    good = settings.versions_dir / "app-1.1.0"
    (good / "_internal").mkdir(parents=True)
    (good / "PIVOT-Tactical").write_text("retained 1.1.0")

    r = client.post("/api/admin/updates/rollback")
    assert r.status_code == 200
    body = r.json()
    assert body["rollback"] is True
    assert body["tag"] == "1.1.0"


def test_rollback_without_update_service(client, settings, monkeypatch):
    good = settings.versions_dir / "app-1.1.0"
    (good / "_internal").mkdir(parents=True)
    (good / "PIVOT-Tactical").write_text("retained 1.1.0")

    manager = client.app.state.manager
    if getattr(manager, "update_service", None) is not None:
        manager.update_service.stop()
    monkeypatch.setattr(manager, "update_service", None, raising=False)

    r = client.post("/api/admin/updates/rollback", json={})
    assert r.status_code == 200
    body = r.json()
    assert body["rollback"] is True
    assert body["tag"] == "1.1.0"


def test_admin_retained_versions_endpoint_and_unauthenticated(client, raw_client):
    """GET /api/admin/updates/retained requires instructor auth and returns retained details + version."""
    assert raw_client.get("/api/admin/updates/retained").status_code == 401

    resp = client.get("/api/admin/updates/retained")
    assert resp.status_code == 200
    body = resp.json()
    assert "retained" in body
    assert isinstance(body["retained"], list)
    assert body["current_version"] == version_info.version


def test_retained_versions_list_and_delete(client, settings):
    # Two versions kept on disk; the pane lists them with sizes and can delete.
    v1 = settings.versions_dir / "app-1.1.0"
    v1.mkdir(parents=True)
    (v1 / "app.bin").write_bytes(b"a" * 1000)
    v2 = settings.versions_dir / "app-1.0.0"
    v2.mkdir(parents=True)
    (v2 / "app.bin").write_bytes(b"b" * 10)

    listing = client.get("/api/admin/updates/retained")
    assert listing.status_code == 200
    tags = [d["tag"] for d in listing.json()["retained"]]
    assert tags == ["1.1.0", "1.0.0"]
    assert {d["tag"]: d["bytes"] for d in listing.json()["retained"]}["1.1.0"] == 1000

    gone = client.delete("/api/admin/updates/retained/1.0.0")
    assert gone.status_code == 200
    assert [d["tag"] for d in gone.json()["retained"]] == ["1.1.0"]
    assert not v2.exists()

    # Deleting something that isn't there is a 404, not a silent success.
    assert client.delete("/api/admin/updates/retained/9.9.9").status_code == 404


def test_admin_apply_update_success(client, monkeypatch):
    """Applying an update downloads, stages, and notifies update service."""
    from pivot.api import rest

    monkeypatch.setattr(rest.UpdateManager, "staged_tag", lambda self: None)
    monkeypatch.setattr(
        rest.UpdateManager,
        "download_and_stage",
        lambda self, release, token=None, progress_cb=None: "/tmp/versions/app-1.2.0",
    )

    payload = {
        "tag": "1.2.0",
        "asset_url": "https://github.com/pivot-tactical/pivot-tactical/releases/download/v1.2.0/pivot.zip",
        "sha256_url": "https://github.com/pivot-tactical/pivot-tactical/releases/download/v1.2.0/pivot.zip.sha256",
        "sig_url": "https://github.com/pivot-tactical/pivot-tactical/releases/download/v1.2.0/pivot.zip.sig",
        "asset_name": "pivot.zip",
    }
    r = client.post("/api/admin/updates/apply", json=payload)
    assert r.status_code == 200
    body = r.json()
    assert body["staged"] is True
    assert body["tag"] == "1.2.0"
    assert body["staging"] == "/tmp/versions/app-1.2.0"
    assert body["restart_required"] is True

    service = client.app.state.update_service
    assert service is not None
    assert service.snapshot()["staged_tag"] == "1.2.0"


def test_admin_apply_update_already_staged(client, monkeypatch):
    """Applying an already-staged release skips download and returns early."""
    from pivot.api import rest

    monkeypatch.setattr(rest.UpdateManager, "staged_tag", lambda self: "1.2.0")

    payload = {
        "tag": "1.2.0",
        "asset_url": "https://github.com/pivot-tactical/pivot-tactical/releases/download/v1.2.0/pivot.zip",
        "asset_name": "pivot.zip",
    }
    r = client.post("/api/admin/updates/apply", json=payload)
    assert r.status_code == 200
    body = r.json()
    assert body["staged"] is True
    assert body["tag"] == "1.2.0"
    assert body["already_staged"] is True
    assert body["restart_required"] is True

    service = client.app.state.update_service
    assert service is not None
    assert service.snapshot()["staged_tag"] == "1.2.0"


def test_admin_apply_update_download_error(client, monkeypatch):
    """Download failures in admin_apply_update raise 500 status."""
    from pivot.api import rest

    monkeypatch.setattr(rest.UpdateManager, "staged_tag", lambda self: None)

    def mock_download_fail(self, release, token=None, progress_cb=None):
        raise RuntimeError("Download failed: Network error")

    monkeypatch.setattr(rest.UpdateManager, "download_and_stage", mock_download_fail)

    payload = {
        "tag": "1.2.0",
        "asset_url": "https://github.com/pivot-tactical/pivot-tactical/releases/download/v1.2.0/pivot.zip",
        "asset_name": "pivot.zip",
    }
    r = client.post("/api/admin/updates/apply", json=payload)
    assert r.status_code == 500
    assert "Download failed: Network error" in r.json()["detail"]


def test_admin_apply_update_invalid_url(client):
    """Non-GitHub/non-HTTPS asset URLs are rejected with 422 validation error."""
    payload = {
        "tag": "1.2.0",
        "asset_url": "http://malicious.com/pivot.zip",
        "asset_name": "pivot.zip",
    }
    r = client.post("/api/admin/updates/apply", json=payload)
    assert r.status_code == 422


def test_instructor_login_rate_limiting(raw_client):
    for _ in range(5):
        r = raw_client.post("/api/login", json={"role": "instructor", "password": "wrong"})
        assert r.status_code == 401

    r = raw_client.post("/api/login", json={"role": "instructor", "password": "wrong"})
    assert r.status_code == 429
    assert "too many failed login attempts" in r.json()["detail"].lower()


def test_instructor_login_rate_limiting_with_x_forwarded_for(settings):
    # TestClient's peer address is "testclient", so trust it as the proxy here.
    app = create_app(settings.model_copy(update={"trusted_proxies": "testclient"}))
    with TestClient(app) as c:
        _assert_forwarded_ips_limited_separately(c)


def test_untrusted_peer_cannot_spoof_x_forwarded_for(raw_client):
    # By default only loopback proxies are trusted, so a forwarded header from
    # any other peer is ignored and both "clients" share one rate-limit bucket.
    for _ in range(5):
        raw_client.post(
            "/api/login",
            json={"role": "instructor", "password": "wrong"},
            headers={"X-Forwarded-For": "203.0.113.195"},
        )
    r = raw_client.post(
        "/api/login",
        json={"role": "instructor", "password": "wrong"},
        headers={"X-Forwarded-For": "203.0.113.196"},
    )
    assert r.status_code == 429


def test_tls_mode_ignores_x_forwarded_for_even_from_trusted_proxy(settings):
    # In TLS mode every client reaches uvicorn through the loopback redirector,
    # so a "trusted" loopback peer is really any LAN client: its forwarded header
    # must not pick the rate-limit bucket.
    app = create_app(
        settings.model_copy(update={"trusted_proxies": "testclient"}), force_https=True
    )
    with TestClient(app, base_url="https://testserver") as c:
        for i in range(5):
            c.post(
                "/api/login",
                json={"role": "instructor", "password": "wrong"},
                headers={"X-Forwarded-For": f"203.0.113.{i}"},
            )
        r = c.post(
            "/api/login",
            json={"role": "instructor", "password": "wrong"},
            headers={"X-Forwarded-For": "203.0.113.99"},
        )
    assert r.status_code == 429


def _assert_forwarded_ips_limited_separately(raw_client):
    headers_client1 = {"X-Forwarded-For": "203.0.113.195"}
    headers_client2 = {"X-Forwarded-For": "203.0.113.196"}

    # Fail 5 times for client 1
    for _ in range(5):
        r = raw_client.post(
            "/api/login", json={"role": "instructor", "password": "wrong"}, headers=headers_client1
        )
        assert r.status_code == 401

    # 6th attempt for client 1 is rate limited
    r = raw_client.post(
        "/api/login", json={"role": "instructor", "password": "wrong"}, headers=headers_client1
    )
    assert r.status_code == 429

    # Client 2 is on a different forwarded IP and should NOT be rate limited
    r = raw_client.post(
        "/api/login", json={"role": "instructor", "password": "wrong"}, headers=headers_client2
    )
    assert r.status_code == 401


def test_change_password_and_relogin(raw_client):
    raw_client.post(
        "/api/login", json={"role": "instructor", "password": DEFAULT_INSTRUCTOR_PASSWORD}
    )
    token = raw_client.cookies.get("pivot_token")
    headers = {"Authorization": f"Bearer {token}"}

    # Change the password; the old token is invalidated.
    r = raw_client.post(
        "/api/admin/password",
        json={"current_password": DEFAULT_INSTRUCTOR_PASSWORD, "new_password": "range-safety"},
        headers=headers,
    )
    assert r.status_code == 200
    assert raw_client.get("/api/admin/terminals", headers=headers).status_code == 401

    # New password works and no longer flags must_change_password.
    r = raw_client.post("/api/login", json={"role": "instructor", "password": "range-safety"})
    assert r.status_code == 200 and r.json()["must_change_password"] is False


def test_trainee_cannot_operate_instructor_radio(client):
    # Create an instructor radio, then attempt to tune it via the open trainee
    # endpoint — rejected regardless of auth (the guard is in the endpoint).
    radio = client.post("/api/admin/instructor-radios", json={"frequency": "30.000 MHz"}).json()
    r = client.post(
        "/api/radio/tune", json={"radio_id": radio["radio_id"], "frequency": "31.0 MHz"}
    )
    assert r.status_code == 403


def test_sessions_events_and_export(client, settings):
    # Drive the manager directly to create a session + event, then hit REST.
    manager = client.app.state.manager
    manager.start_session("EX-EXPORT")
    manager.login("ALPHA", "t-1")
    manager.login("BRAVO", "t-2")
    manager.tune("t-1", "14.250 MHz")
    manager.tune("t-2", "14.250 MHz")
    manager.ptt_start("t-1")
    t = np.sin(2 * np.pi * 440 * np.arange(8000) / 16000).astype(np.float32)
    event = manager.ptt_end("t-1", audio=t)
    session_id = manager.current_session_id

    r = client.get("/api/sessions")
    assert r.status_code == 200 and any(s["id"] == session_id for s in r.json())

    r = client.get(f"/api/sessions/{session_id}/events")
    assert r.status_code == 200 and len(r.json()) == 1

    # Clean audio stream.
    r = client.get(f"/api/events/{event['event_id']}/audio?mode=clean")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.content[:4] == b"RIFF"

    # Dirty re-render stream.
    r = client.get(f"/api/events/{event['event_id']}/audio?mode=dirty&view=cypher")
    assert r.status_code == 200 and r.content[:4] == b"RIFF"

    # ZIP export contains logs.
    r = client.post(f"/api/sessions/{session_id}/export?fmt=zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert r.content[:2] == b"PK"

    # CSV export.
    r = client.post(f"/api/sessions/{session_id}/export?fmt=csv")
    assert r.status_code == 200 and "trainee_name" in r.text

    # Text export.
    r = client.post(f"/api/sessions/{session_id}/export?fmt=text")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert "ALPHA" in r.text

    # Invalid format.
    r = client.post(f"/api/sessions/{session_id}/export?fmt=pdf")
    assert r.status_code == 422


def test_delete_session_success(client, settings):
    manager = client.app.state.manager
    manager.start_session("DELETE-ME")
    session_id = manager.current_session_id

    # Verify session exists
    r = client.get("/api/sessions")
    assert any(s["id"] == session_id for s in r.json())

    # Delete session
    r = client.delete(f"/api/sessions/{session_id}")
    assert r.status_code == 200
    assert r.json() == {"deleted": session_id}

    # Verify session is deleted
    r = client.get("/api/sessions")
    assert not any(s["id"] == session_id for s in r.json())


def test_delete_session_not_found(client, settings):
    r = client.delete("/api/sessions/non-existent-id")
    assert r.status_code == 404
    assert r.json() == {"detail": "session not found"}


def test_edit_transcription_over_rest(client, settings):
    """POST /events/{id}/transcription corrects the text, preserves the machine
    transcription for diffing, and flags the row (§3.5.3)."""
    manager = client.app.state.manager
    manager.start_session("EX-EDIT")
    manager.login("ALPHA", "t-1")
    manager.tune("t-1", "14.250 MHz")
    manager.ptt_start("t-1")
    t = np.sin(2 * np.pi * 440 * np.arange(8000) / 16000).astype(np.float32)
    event = manager.ptt_end("t-1", audio=t)
    eid = event["event_id"]

    # Seed a (low-confidence) machine transcription, then correct it.
    with manager.db.session() as s:
        from pivot.db.models import TranscriptionStatus

        repo.set_transcription(
            s, eid, text_value="SITREP FOLOWS", confidence=0.4, status=TranscriptionStatus.DONE
        )

    r = client.post(f"/api/events/{eid}/transcription", json={"text": "SITREP FOLLOWS OVER"})
    assert r.status_code == 200
    body = r.json()
    assert body["transcription"] == "SITREP FOLLOWS OVER"
    assert body["transcription_original"] == "SITREP FOLOWS"
    assert body["transcription_edited"] is True

    # The correction is reflected in the log seed the console reads on load.
    r = client.get("/api/events/recent")
    row = next(e for e in r.json() if e["event_id"] == eid)
    assert row["transcription"] == "SITREP FOLLOWS OVER"
    assert row["transcription_edited"] is True


def test_edit_transcription_unknown_event_404(client):
    r = client.post("/api/events/does-not-exist/transcription", json={"text": "x"})
    assert r.status_code == 404


def test_recent_events_survive_restart(client, settings):
    """The console seeds its log from /api/events/recent, which reads the DB —
    recordings and transcripts must survive a server restart or update."""
    manager = client.app.state.manager
    manager.start_session("EX-PERSIST")
    manager.login("ALPHA", "t-1")
    manager.tune("t-1", "14.250 MHz")
    manager.ptt_start("t-1")
    t = np.sin(2 * np.pi * 440 * np.arange(8000) / 16000).astype(np.float32)
    event = manager.ptt_end("t-1", audio=t)
    manager.end_session()

    r = client.get("/api/events/recent")
    assert r.status_code == 200
    assert [e["event_id"] for e in r.json()] == [event["event_id"]]

    # "Restart": a fresh app over the same data dir still lists the event —
    # even though its session has ended — and still streams its clip.
    app2 = create_app(settings)
    app2.dependency_overrides[require_instructor] = lambda: None
    with TestClient(app2) as client2:
        r = client2.get("/api/events/recent")
        assert r.status_code == 200
        assert [e["event_id"] for e in r.json()] == [event["event_id"]]

        r = client2.get(f"/api/events/{event['event_id']}/audio?mode=clean")
        assert r.status_code == 200 and r.content[:4] == b"RIFF"


def test_websocket_login_tune_and_ptt(client):
    client.post("/api/admin/session/start", json={"name": "WS-EX"})
    with client.websocket_connect("/ws?name=CHARLIE&trainee_id=ws-1") as wsconn:
        welcome = wsconn.receive_json()
        assert welcome["type"] == "welcome"
        profile = wsconn.receive_json()
        assert profile["type"] == "band_profile_update"

        wsconn.send_json({"type": "tune", "payload": {"frequency": "30.100 MHz"}})
        # Drain until we see the 'tuned' ack (terminal_update broadcasts interleave).
        ack = _recv_until(wsconn, "tuned")
        assert ack["payload"]["band_region"] == "VHF"

        wsconn.send_json({"type": "mode_change", "payload": {"mode": "Cypher"}})
        ack = _recv_until(wsconn, "mode_changed")
        assert ack["payload"]["mode"] == "Cypher"

        wsconn.send_json({"type": "heartbeat", "payload": {}})
        assert _recv_until(wsconn, "heartbeat")["type"] == "heartbeat"


def test_websocket_plain_ptt_creates_event(client):
    client.post("/api/admin/session/start", json={"name": "WS-PTT"})
    manager = client.app.state.manager
    # A listener so the TX is 'Heard'.
    manager.login("LISTENER", "listener-1")
    manager.tune("listener-1", "145.500 MHz")

    with client.websocket_connect("/ws?name=DELTA&trainee_id=ws-2") as wsconn:
        wsconn.receive_json()  # welcome
        wsconn.receive_json()  # band profile
        wsconn.send_json(
            {"type": "ptt_start", "payload": {"frequency": "145.500 MHz", "tx_mode": "Plain"}}
        )
        started = _recv_until(wsconn, "ptt_started")
        assert started["payload"]["sync_applies"] is False
        wsconn.send_json({"type": "ptt_end", "payload": {}})
        ended = _recv_until(wsconn, "ptt_ended")
        assert ended["payload"]["audibility"] == "Heard"


# Derived from the running version rather than hard-coded: to count as available
# updates these must stay *above* whatever ``__version__`` currently is. Pinning
# them to literals silently breaks the moment a release bumps past them - which
# is exactly what happened when 1.1.2 shipped and the version moved to 1.1.3.
_CUR = SemVer.parse(version_info.version)
_PATCH_TAG = f"{_CUR.major}.{_CUR.minor}.{_CUR.patch + 1}"
_RC_TAG = f"{_CUR.major}.{_CUR.minor + 1}.0-rc.1"
# Below the current version, so it must never be offered as an update.
_OLD_TAG = "0.9.0"

_FAKE_RELEASES = [
    {
        "tag_name": _PATCH_TAG,
        "name": _PATCH_TAG,
        "prerelease": False,
        "assets": [
            {
                "name": f"PIVOT-Tactical-v{_PATCH_TAG}-win64.zip",
                "browser_download_url": "http://x/w",
            }
        ],
    },
    {
        "tag_name": _RC_TAG,
        "name": "rc",
        "prerelease": True,
        "assets": [
            {
                "name": f"PIVOT-Tactical-v{_RC_TAG}-win64.zip",
                "browser_download_url": "http://x/r",
            }
        ],
    },
    {"tag_name": _OLD_TAG, "name": "old", "prerelease": False, "assets": []},
]


def test_update_check_respects_channel(client, monkeypatch):
    monkeypatch.setattr("pivot.updates.github.fetch_releases", lambda *a, **k: _FAKE_RELEASES)
    with client.app.state.manager.db.session() as s:
        ConfigStore(s).set("github_repo", "pivot-tactical/pivot-tactical")

    # /refresh forces a synchronous re-check; the background service caches it so
    # the (non-blocking) /check then returns the same result.
    # Stable channel: prerelease excluded, only the next patch is an available update.
    r = client.post("/api/admin/updates/refresh").json()
    assert r["reachable"] is True and r["current_version"] == version_info.version
    assert [a["tag"] for a in r["available"]] == [_PATCH_TAG]
    cached = client.get("/api/admin/updates/check").json()
    assert [a["tag"] for a in cached["available"]] == [_PATCH_TAG]

    # Include prereleases: the rc shows up too (newest first).
    with client.app.state.manager.db.session() as s:
        ConfigStore(s).set("update_channel", "include_prereleases")
    r = client.post("/api/admin/updates/refresh").json()
    assert [a["tag"] for a in r["available"]] == [_RC_TAG, _PATCH_TAG]


def test_update_check_graceful_when_unreachable(client, monkeypatch):
    def boom(*a, **k):
        raise OSError("no network")

    monkeypatch.setattr("pivot.updates.github.fetch_releases", boom)
    r = client.post("/api/admin/updates/refresh").json()
    assert r["reachable"] is False and r["available"] == []


def test_admin_refresh_updates_with_service(client, monkeypatch):
    """POST /admin/updates/refresh clears cache and delegates to update_service when present."""
    mock_service = MagicMock()
    mock_service.refresh.return_value = {
        "status": "ok",
        "auto_state": "applied",
        "reachable": True,
    }
    manager = client.app.state.manager
    monkeypatch.setattr(manager, "update_service", mock_service)

    mock_fetch = MagicMock()
    mock_fetch.cache_clear = MagicMock()
    monkeypatch.setattr("pivot.updates.github.fetch_releases", mock_fetch)

    res = client.post("/api/admin/updates/refresh")
    assert res.status_code == 200
    mock_fetch.cache_clear.assert_called_once()
    mock_service.refresh.assert_called_once()
    data = res.json()
    assert data["status"] == "ok"
    assert "staged_tag" in data


def test_admin_refresh_updates_fallback(client, monkeypatch):
    """POST /admin/updates/refresh falls back to live check when no update_service exists."""
    manager = client.app.state.manager
    if getattr(manager, "update_service", None) is not None:
        manager.update_service.stop()
    monkeypatch.setattr(manager, "update_service", None, raising=False)

    mock_fetch = MagicMock(return_value=_FAKE_RELEASES)
    mock_fetch.cache_clear = MagicMock()
    monkeypatch.setattr("pivot.updates.github.fetch_releases", mock_fetch)

    res = client.post("/api/admin/updates/refresh")
    assert res.status_code == 200
    mock_fetch.cache_clear.assert_called_once()
    mock_fetch.assert_called_with("pivot-tactical/pivot-tactical", None)
    data = res.json()
    assert data["reachable"] is True
    assert len(data["releases"]) > 0
def test_admin_check_updates_with_service_applied(client, settings):
    from pivot.updates.manager import UpdateManager

    mock_service = MagicMock()
    mock_service.snapshot.return_value = {
        "reachable": True,
        "available": [],
        "auto_state": "applied",
        "auto_message": "Update applied",
    }
    mgr = client.app.state.manager
    mgr.update_service = mock_service

    update_mgr = UpdateManager(version_info.version, versions_dir=settings.versions_dir)
    pending_dir = settings.versions_dir / "app-2.0.0"
    pending_dir.mkdir(parents=True, exist_ok=True)
    update_mgr.write_pending_marker(update_mgr.pending_marker_path, "2.0.0", pending_dir)

    resp = client.get("/api/admin/updates/check")
    assert resp.status_code == 200
    data = resp.json()
    assert data["staged_tag"] == "2.0.0"
    assert data["auto_staged"] == "2.0.0"
    assert data["reachable"] is True


def test_admin_check_updates_with_service_error(client):
    mock_service = MagicMock()
    mock_service.snapshot.return_value = {
        "reachable": False,
        "available": [],
        "auto_state": "error",
        "auto_message": "Network timeout",
    }
    mgr = client.app.state.manager
    mgr.update_service = mock_service

    resp = client.get("/api/admin/updates/check")
    assert resp.status_code == 200
    data = resp.json()
    assert data["auto_update_error"] == "Network timeout"
    assert data["reachable"] is False


def test_admin_check_updates_unauthenticated(raw_client):
    resp = raw_client.get("/api/admin/updates/check")
    assert resp.status_code == 401


def test_default_frequency_setting_snaps_to_tuning_grid(client):
    """An off-grid default start frequency is snapped to a tunable one when
    saved, so operators can't persist a value the radios can't use."""
    r = client.post("/api/admin/settings", json={"default_frequency_hz": 7_003_040.0}).json()
    # 7.00304 MHz -> nearest 100 Hz = 7.003 MHz.
    assert r["applied"]["default_frequency_hz"] == 7_003_000.0

    cfg = client.get("/api/admin/config").json()
    assert cfg["default_frequency_hz"] == 7_003_000.0


def test_admin_update_settings_live_updates_and_filtering(client):
    """POST /api/admin/settings applies whitelisted settings, filters unknown keys,
    and updates live manager timezone, crypto enable, and crypto delay."""
    payload = {
        "whisper_language": "fr",
        "display_timezone": "UTC",
        "crypto_enabled": True,
        "crypto_delay_ms": 250,
        "invalid_unknown_key": "should_be_ignored",
    }
    r = client.post("/api/admin/settings", json=payload)
    assert r.status_code == 200
    res = r.json()
    assert "invalid_unknown_key" not in res["applied"]
    assert res["applied"]["whisper_language"] == "fr"
    assert res["applied"]["display_timezone"] == "UTC"
    assert res["applied"]["crypto_enabled"] is True
    assert res["applied"]["crypto_delay_ms"] == 250

    manager = client.app.state.manager
    assert manager.get_config()["display_timezone"] == "UTC"
    assert manager.band_profile.crypto_enabled is True
    assert manager.band_profile.crypto_delay_ms == 250


def test_event_audio_404_when_no_recording(client):
    # An event logged without captured audio (no voice transport) has no WAV on
    # disk; playback must 404 gracefully, not 500.
    manager = client.app.state.manager
    manager.start_session("EX")
    manager.login("ALPHA", "t-1")
    manager.login("BRAVO", "t-2")
    manager.tune("t-1", "14.250 MHz")
    manager.tune("t-2", "14.250 MHz")
    manager.ptt_start("t-1")
    event = manager.ptt_end("t-1")  # no audio argument -> no recording file
    r = client.get(f"/api/events/{event['event_id']}/audio?mode=clean")
    assert r.status_code == 404


def test_instructor_websocket_controls_radio(client):
    # WS uses the real AuthService token (the require_instructor override only
    # affects REST). Issue a token and add an instructor radio to drive.
    token = client.app.state.auth.issue_token()
    radio = client.post("/api/admin/instructor-radios", json={"frequency": "40.000 MHz"}).json()

    with client.websocket_connect("/ws", cookies={"pivot_token": token}) as wsconn:
        welcome = wsconn.receive_json()
        assert welcome["type"] == "welcome" and welcome["payload"]["role"] == "instructor"

        wsconn.send_json(
            {
                "type": "instr_tune",
                "payload": {"radio_id": radio["radio_id"], "frequency": "41.000 MHz"},
            }
        )
        ack = _recv_until(wsconn, "tuned")
        assert "41.000" in ack["payload"]["frequency"]


def test_instructor_websocket_rejects_unauthenticated_control(client):
    # No token -> trainee session; instr_* messages are unknown to it.
    with client.websocket_connect("/ws?name=NOPE&trainee_id=x") as wsconn:
        wsconn.receive_json()  # welcome (trainee)
        wsconn.receive_json()  # band profile
        wsconn.send_json({"type": "instr_tune", "payload": {"radio_id": "instr-1"}})
        assert _recv_until(wsconn, "error")["payload"]["detail"].startswith("unknown")


def test_rx_noise_toggle_over_rest_and_ws(client):
    """The per-radio receive-noise toggle (§3.1.5) flips over REST and over the
    instructor socket, and the instructor_radios push carries the state."""
    token = client.app.state.auth.issue_token()
    radio = client.post("/api/admin/instructor-radios", json={"frequency": "40.000 MHz"}).json()
    rid = radio["radio_id"]
    assert radio["rx_noise"] is True

    r = client.post(f"/api/admin/instructor-radios/{rid}/rx-noise", json={"enabled": False})
    assert r.status_code == 200 and r.json()["rx_noise"] is False
    assert client.get("/api/admin/instructor-radios").json()[0]["rx_noise"] is False
    # Unknown radios 404 (and trainee radios are never instructor radios).
    assert (
        client.post(
            "/api/admin/instructor-radios/instr-999/rx-noise", json={"enabled": True}
        ).status_code
        == 404
    )

    with client.websocket_connect("/ws", cookies={"pivot_token": token}) as wsconn:
        snapshot = _recv_until(wsconn, "instructor_radios")
        assert snapshot["payload"][0]["rx_noise"] is False
        wsconn.send_json({"type": "instr_rx_noise", "payload": {"radio_id": rid, "enabled": True}})
        update = _recv_until(wsconn, "instructor_radios")
        assert update["payload"][0]["rx_noise"] is True


def test_admin_mode_instructor_radio(client):
    """Setting mode on an instructor radio over REST, handling 404 for unknown radios and 409 when busy."""
    radio = client.post("/api/admin/instructor-radios", json={"frequency": "40.000 MHz"}).json()
    rid = radio["radio_id"]
    assert radio["mode"] == "Plain"

    r = client.post(f"/api/admin/instructor-radios/{rid}/mode", json={"mode": "Cypher"})
    assert r.status_code == 200
    assert r.json()["mode"] == "Cypher"
    assert client.get("/api/admin/instructor-radios").json()[0]["mode"] == "Cypher"

    # Unknown radio -> 404
    r_404 = client.post("/api/admin/instructor-radios/instr-999/mode", json={"mode": "Plain"})
    assert r_404.status_code == 404
    assert r_404.json()["detail"] == "unknown radio"

    # Busy radio -> 409
    manager = client.app.state.manager
    with patch.object(manager, "set_mode", side_effect=RadioBusyError("radio is busy")):
        r_409 = client.post(f"/api/admin/instructor-radios/{rid}/mode", json={"mode": "Plain"})
        assert r_409.status_code == 409
        assert "radio is busy" in r_409.json()["detail"]
def test_admin_tune_instructor_radio_rest(client):
    """Test POST /api/admin/instructor-radios/{radio_id}/tune REST endpoint happy path, 404, and 409."""
    from unittest.mock import patch
    from pivot.core.radios import RadioBusyError

    radio = client.post("/api/admin/instructor-radios", json={"frequency": "40.000 MHz"}).json()
    rid = radio["radio_id"]

    # Happy path
    resp = client.post(f"/api/admin/instructor-radios/{rid}/tune", json={"frequency": "50.000 MHz"})
    assert resp.status_code == 200
    assert "50.000" in resp.json()["frequency"]

    # 404 Unknown radio
    resp = client.post(
        "/api/admin/instructor-radios/non-existent-id/tune", json={"frequency": "50.000 MHz"}
    )
    assert resp.status_code == 404
    assert resp.json()["detail"] == "unknown radio"

    # 409 RadioBusyError
    with patch.object(client.app.state.manager, "tune", side_effect=RadioBusyError("radio is busy")):
        resp = client.post(f"/api/admin/instructor-radios/{rid}/tune", json={"frequency": "50.000 MHz"})
        assert resp.status_code == 409
        assert resp.json()["detail"] == "radio is busy"


def test_websocket_audio_frame_is_recorded(client):
    # A binary PCM frame sent while keyed is tapped for the recording, so the
    # event ends with non-zero duration and a WAV on disk.
    from pivot.audio.pcm import float32_to_pcm16

    client.post("/api/admin/session/start", json={"name": "AUDIO"})
    with client.websocket_connect("/ws?name=TX&trainee_id=tx-audio") as wsconn:
        wsconn.receive_json()  # welcome
        wsconn.receive_json()  # band profile
        wsconn.send_json(
            {"type": "ptt_start", "payload": {"frequency": "145.500 MHz", "tx_mode": "Plain"}}
        )
        _recv_until(wsconn, "ptt_started")
        frame = float32_to_pcm16(
            (0.2 * np.sin(2 * np.pi * 440 * np.arange(1600) / 16000)).astype(np.float32)
        )
        wsconn.send_bytes(frame)
        wsconn.send_json({"type": "ptt_end", "payload": {}})
        ended = _recv_until(wsconn, "ptt_ended")
        assert ended["payload"]["duration_ms"] > 0


def test_instructor_audio_frames_are_tagged_with_radio_id(client):
    # An instructor's radios share one socket, so each rendered frame is prefixed
    # with its source radio_id ([1-byte len][id][PCM…]) — the browser uses the
    # tag to apply that radio's headset volume to the mixed playback stream.
    from pivot.audio.pcm import float32_to_pcm16

    token = client.app.state.auth.issue_token()
    radio = client.post("/api/admin/instructor-radios", json={"frequency": "40.000 MHz"}).json()
    rid = radio["radio_id"]
    client.post("/api/admin/session/start", json={"name": "TAG"})

    with client.websocket_connect("/ws", cookies={"pivot_token": token}) as instr:
        for _ in range(4):  # welcome, band profile, instructor_radios, terminal_update
            instr.receive_json()
        # A trainee on the instructor radio's net transmits; the instructor (a
        # listener on that net) receives the rendered, tagged frame.
        with client.websocket_connect("/ws?name=TX&trainee_id=tag-tx") as tx:
            tx.receive_json()  # welcome
            tx.receive_json()  # band profile
            tx.send_json({"type": "tune", "payload": {"frequency": "40.000 MHz"}})
            _recv_until(tx, "tuned")
            tx.send_json(
                {"type": "ptt_start", "payload": {"frequency": "40.000 MHz", "tx_mode": "Plain"}}
            )
            _recv_until(tx, "ptt_started")
            tx.send_bytes(
                float32_to_pcm16(
                    (0.2 * np.sin(2 * np.pi * 440 * np.arange(1600) / 16000)).astype(np.float32)
                )
            )

            data = _recv_bytes(instr)
            length = data[0]
            assert data[1 : 1 + length].decode("ascii") == rid
            assert (len(data) - 1 - length) % 2 == 0  # remaining bytes are PCM16
            tx.send_json({"type": "ptt_end", "payload": {}})


def test_instructor_keys_multiple_radios_at_once(client):
    # The instructor can hold several radios keyed and speak once: each binary
    # mic frame is routed to every keyed radio, so each net carries the same
    # source transmission (rendered under its own channel conditions) and each
    # radio logs its own event with its own recording.
    from pivot.audio.pcm import float32_to_pcm16

    token = client.app.state.auth.issue_token()
    r1 = client.post("/api/admin/instructor-radios", json={"frequency": "40.000 MHz"}).json()
    r2 = client.post("/api/admin/instructor-radios", json={"frequency": "7.000 MHz"}).json()
    client.post("/api/admin/session/start", json={"name": "MULTI-KEY"})
    manager = client.app.state.manager
    # A listener on each net so both transmissions classify as 'Heard'.
    manager.login("L-VHF", "listener-vhf")
    manager.tune("listener-vhf", "40.000 MHz")
    manager.login("L-HF", "listener-hf")
    manager.tune("listener-hf", "7.000 MHz")

    with client.websocket_connect("/ws", cookies={"pivot_token": token}) as instr:
        for _ in range(4):  # welcome, band profile, instructor_radios, terminal_update
            instr.receive_json()

        for rid in (r1["radio_id"], r2["radio_id"]):
            instr.send_json(
                {"type": "instr_ptt_start", "payload": {"radio_id": rid, "tx_mode": "Plain"}}
            )
            started = _recv_until(instr, "ptt_started")
            assert started["payload"]["radio_id"] == rid

        # One mic frame while both radios are keyed.
        instr.send_bytes(
            float32_to_pcm16(
                (0.2 * np.sin(2 * np.pi * 440 * np.arange(1600) / 16000)).astype(np.float32)
            )
        )

        for rid in (r1["radio_id"], r2["radio_id"]):
            instr.send_json({"type": "instr_ptt_end", "payload": {"radio_id": rid}})
            ended = _recv_until(instr, "ptt_ended")
            assert ended["payload"]["radio_id"] == rid
            assert ended["payload"]["audibility"] == "Heard"
            assert ended["payload"]["duration_ms"] > 0  # the frame reached both


def test_radio_added_over_rest_is_heard_on_live_instructor_socket(client):
    # The console adds and removes radios over REST while the instructor WS is
    # already connected. The new radio must start receiving on the live socket
    # (no reconnect), and removing the original radio must not silence it.
    from pivot.audio.pcm import float32_to_pcm16

    token = client.app.state.auth.issue_token()
    first = client.post("/api/admin/instructor-radios", json={"frequency": "40.000 MHz"}).json()
    client.post("/api/admin/session/start", json={"name": "REST-ADD"})

    with client.websocket_connect("/ws", cookies={"pivot_token": token}) as instr:
        for _ in range(4):  # welcome, band profile, instructor_radios, terminal_update
            instr.receive_json()

        second = client.post(
            "/api/admin/instructor-radios", json={"frequency": "41.000 MHz"}
        ).json()
        client.delete(f"/api/admin/instructor-radios/{first['radio_id']}")

        with client.websocket_connect("/ws?name=TX&trainee_id=rest-tx") as tx:
            tx.receive_json()  # welcome
            tx.receive_json()  # band profile
            tx.send_json(
                {"type": "ptt_start", "payload": {"frequency": "41.000 MHz", "tx_mode": "Plain"}}
            )
            _recv_until(tx, "ptt_started")
            tx.send_bytes(
                float32_to_pcm16(
                    (0.2 * np.sin(2 * np.pi * 440 * np.arange(1600) / 16000)).astype(np.float32)
                )
            )

            data = _recv_bytes(instr)
            length = data[0]
            assert data[1 : 1 + length].decode("ascii") == second["radio_id"]
            tx.send_json({"type": "ptt_end", "payload": {}})


def _recv_until(wsconn, mtype, limit=20):
    for _ in range(limit):
        msg = wsconn.receive_json()
        if msg["type"] == mtype:
            return msg
    raise AssertionError(f"did not receive {mtype!r} within {limit} messages")


def _recv_bytes(wsconn, limit=50):
    for _ in range(limit):
        msg = wsconn.receive()
        if msg.get("bytes") is not None:
            return msg["bytes"]
    raise AssertionError(f"did not receive a binary frame within {limit} messages")


@pytest.mark.asyncio
async def test_schedule_on_air():
    from unittest.mock import AsyncMock, MagicMock, patch

    from pivot.api.ws import _schedule_on_air

    ws_mock = AsyncMock()
    manager_mock = MagicMock()
    with patch("pivot.api.ws.asyncio.sleep", new_callable=AsyncMock) as sleep_mock:
        await _schedule_on_air(ws_mock, manager_mock, "test-radio", 1500)
        sleep_mock.assert_called_once_with(1.5)
        manager_mock.ptt_sync_complete.assert_called_once_with("test-radio")
        ws_mock.send_json.assert_called_once_with(
            {"type": "secure_tx", "payload": {"radio_id": "test-radio"}}
        )


@patch("importlib.util.find_spec", return_value=MagicMock())
@patch("pivot.transcription.worker.TranscriptionWorker")
def test_maybe_start_transcription_success(MockWorker, _):
    manager = MagicMock()
    cfg = MagicMock()
    worker = _maybe_start_transcription(manager, cfg)
    MockWorker.assert_called_once_with(manager.db, cfg)
    worker.start.assert_called_once()
    assert worker.on_complete == manager.notify_transcription
    assert manager.transcription_worker == worker
    assert worker == MockWorker.return_value


@patch.dict("sys.modules", {"faster_whisper": None})
def test_maybe_start_transcription_no_whisper():
    manager = MagicMock()
    cfg = MagicMock()
    worker = _maybe_start_transcription(manager, cfg)
    assert worker is None


def test_auth_refresh_mocked(settings):
    from unittest.mock import MagicMock

    from fastapi.testclient import TestClient

    from pivot.api.app import create_app
    from pivot.api.deps import get_auth, require_instructor

    app = create_app(settings)

    mock_auth = MagicMock()
    mock_auth.issue_token.return_value = "new_mocked_token"
    mock_auth.is_default.return_value = True

    app.dependency_overrides[require_instructor] = lambda: None
    app.dependency_overrides[get_auth] = lambda: mock_auth

    with TestClient(app) as c:
        response = c.post("/api/auth/refresh")

        assert response.status_code == 200
        assert response.json() == {"token": None, "must_change_password": True}
        assert c.cookies.get("pivot_token") == "new_mocked_token"
        mock_auth.issue_token.assert_called_once()
        mock_auth.is_default.assert_called_once()


def test_session_events_mocked(client, monkeypatch):
    from unittest.mock import MagicMock

    from pivot.api.deps import get_manager

    mock_manager = MagicMock()
    mock_db_session = MagicMock()
    mock_manager.db.session.return_value.__enter__.return_value = mock_db_session

    mock_event = MagicMock()
    mock_event.to_dict.return_value = {"event_id": "test_event"}

    def mock_list_events(s, session_id):
        return [mock_event]

    monkeypatch.setattr("pivot.api.rest.repo.list_events", mock_list_events)
    monkeypatch.setitem(client.app.dependency_overrides, get_manager, lambda: mock_manager)

    r = client.get("/api/sessions/test-session/events")

    assert r.status_code == 200
    assert r.json() == [{"event_id": "test_event"}]


def test_logout_clears_cookie_and_revokes_token(client, monkeypatch):
    from unittest.mock import MagicMock

    from pivot.api.deps import get_auth

    mock_auth = MagicMock()
    monkeypatch.setitem(client.app.dependency_overrides, get_auth, lambda: mock_auth)

    client.cookies.clear()
    client.cookies.set("pivot_token", "test_cookie_token")

    response = client.post("/api/logout")

    assert response.status_code == 200
    assert response.json() == {"ok": True}

    mock_auth.revoke.assert_called_once_with("test_cookie_token")

    set_cookie = response.headers.get("set-cookie")
    assert set_cookie is not None
    assert 'pivot_token=""' in set_cookie
    assert "Max-Age=0" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "Secure" in set_cookie


def test_logout_with_authorization_header(client, monkeypatch):
    from unittest.mock import MagicMock

    from pivot.api.deps import get_auth

    mock_auth = MagicMock()
    monkeypatch.setitem(client.app.dependency_overrides, get_auth, lambda: mock_auth)

    client.cookies.clear()

    response = client.post("/api/logout", headers={"Authorization": "Bearer test_header_token"})

    assert response.status_code == 200
    assert response.json() == {"ok": True}

    mock_auth.revoke.assert_called_once_with("test_header_token")


def test_logout_no_token(client, monkeypatch):
    from unittest.mock import MagicMock

    from pivot.api.deps import get_auth

    mock_auth = MagicMock()
    monkeypatch.setitem(client.app.dependency_overrides, get_auth, lambda: mock_auth)

    client.cookies.clear()

    response = client.post("/api/logout")

    assert response.status_code == 200
    assert response.json() == {"ok": True}

    mock_auth.revoke.assert_called_once_with(None)


def test_export_session(client, monkeypatch):
    from pivot.api.deps import get_manager

    mock_manager = MagicMock()
    monkeypatch.setitem(client.app.dependency_overrides, get_manager, lambda: mock_manager)

    def mock_export_text(db, session_id):
        return b"text_content"

    def mock_export_csv(db, session_id):
        return b"csv_content"

    def mock_export_zip(db, settings, session_id):
        return b"zip_content"

    monkeypatch.setattr("pivot.api.rest.exporting.export_text", mock_export_text)
    monkeypatch.setattr("pivot.api.rest.exporting.export_csv", mock_export_csv)
    monkeypatch.setattr("pivot.api.rest.exporting.export_zip", mock_export_zip)

    r = client.post("/api/sessions/session123/export?fmt=text")
    assert r.status_code == 200
    assert r.content == b"text_content"
    assert r.headers["content-type"] == "text/plain; charset=utf-8"
    assert "session123.txt" in r.headers["content-disposition"]

    r = client.post("/api/sessions/session123/export?fmt=csv")
    assert r.status_code == 200
    assert r.content == b"csv_content"
    assert r.headers["content-type"] == "text/csv; charset=utf-8"
    assert "session123.csv" in r.headers["content-disposition"]

    r = client.post("/api/sessions/session123/export?fmt=zip")
    assert r.status_code == 200
    assert r.content == b"zip_content"
    assert r.headers["content-type"] == "application/zip"
    assert "session123.zip" in r.headers["content-disposition"]

    r = client.post("/api/sessions/session123/export")  # Default is zip
    assert r.status_code == 200
    assert r.content == b"zip_content"

    r = client.post("/api/sessions/session123/export?fmt=invalid")
    assert r.status_code == 422


def test_export_session_auth(raw_client):
    r = raw_client.post("/api/sessions/session123/export")
    assert r.status_code == 401


def test_instructor_logout(raw_client):
    from pivot.auth import DEFAULT_INSTRUCTOR_PASSWORD

    # 1. Login
    r = raw_client.post(
        "/api/login", json={"role": "instructor", "password": DEFAULT_INSTRUCTOR_PASSWORD}
    )
    assert r.status_code == 200
    token = raw_client.cookies.get("pivot_token")
    assert token is not None

    headers = {"Authorization": f"Bearer {token}"}

    # Verify we have access
    assert raw_client.get("/api/admin/terminals", headers=headers).status_code == 200

    # 2. Logout
    r = raw_client.post("/api/logout", headers=headers)
    assert r.status_code == 200
    assert r.json() == {"ok": True}

    # 3. Verify token cookie is cleared from the client session
    assert not raw_client.cookies.get("pivot_token")

    # 4. Verify the revoked token can no longer access admin endpoints
    assert raw_client.get("/api/admin/terminals", headers=headers).status_code == 401

    # 5. Verify the token can't be refreshed either
    assert raw_client.post("/api/auth/refresh", headers=headers).status_code == 401


def test_admin_start_session_mocked(client, monkeypatch):
    from pivot.api.deps import get_manager

    mock_manager = MagicMock()
    mock_manager.start_session.return_value = {"session_id": 123, "name": "MockSession"}

    monkeypatch.setitem(client.app.dependency_overrides, get_manager, lambda: mock_manager)

    response = client.post("/api/admin/session/start", json={"name": "MockSession"})

    assert response.status_code == 200
    assert response.json() == {"session_id": 123, "name": "MockSession"}
    mock_manager.start_session.assert_called_once_with("MockSession")


def test_recordings_location_returns_absolute_path(client, settings):
    """The location endpoint reports the recordings dir and creates it."""
    resp = client.get("/api/admin/recordings/location")
    assert resp.status_code == 200
    body = resp.json()
    expected = settings.recordings_dir.resolve()
    assert body["path"] == str(expected)
    assert body["exists"] is True
    assert expected.is_dir()  # endpoint ensures the folder exists


def test_recordings_open_success(client, settings):
    """A successful launch reports opened=True with the resolved path."""
    with patch("pivot.api.rest.open_in_file_manager") as opener:
        resp = client.post("/api/admin/recordings/open")
    assert resp.status_code == 200
    body = resp.json()
    assert body["opened"] is True
    assert body["path"] == str(settings.recordings_dir.resolve())
    opener.assert_called_once()


def test_recordings_open_headless_falls_back(client, settings):
    """When the host can't open a file manager, the path is still returned."""
    with (
        patch(
            "pivot.api.rest.open_in_file_manager",
            side_effect=RuntimeError("no display"),
        ),
        patch("pivot.api.rest.log.warning") as log_warning,
    ):
        resp = client.post("/api/admin/recordings/open")
    assert resp.status_code == 200
    body = resp.json()
    assert body["opened"] is False
    assert body["path"] == str(settings.recordings_dir.resolve())
    assert "no display" in body["detail"]
    log_warning.assert_called_once()
    assert "could not open recordings folder" in log_warning.call_args[0][0]


def test_recordings_endpoints_require_instructor(raw_client):
    """Both recordings endpoints are gated behind the instructor token."""
    assert raw_client.get("/api/admin/recordings/location").status_code == 401
    assert raw_client.post("/api/admin/recordings/open").status_code == 401


def test_recordings_open_error_path(client, settings):
    """The fallback logic correctly returns the detail when an error occurs."""
    with patch(
        "pivot.api.rest.open_in_file_manager",
        side_effect=Exception("launch failure"),
    ):
        resp = client.post("/api/admin/recordings/open")
    assert resp.status_code == 200
    body = resp.json()
    assert body["opened"] is False
    assert body["path"] == str(settings.recordings_dir.resolve())
    assert "launch failure" in body["detail"]


def test_event_audio_422_on_render_failure(client, monkeypatch):
    import numpy as np

    manager = client.app.state.manager
    manager.start_session("EX")
    manager.login("ALPHA", "t-1")
    manager.tune("t-1", "14.250 MHz")
    manager.ptt_start("t-1")
    # provide dummy audio to ensure a recording file is created
    event = manager.ptt_end("t-1", audio=np.zeros(1024, dtype=np.float32))

    from unittest.mock import MagicMock

    # Using monkeypatch to cleanly override the function for this test only
    monkeypatch.setattr(
        "pivot.api.rest.render_event_wav_bytes",
        MagicMock(side_effect=Exception("mocked render error")),
    )

    r = client.get(f"/api/events/{event['event_id']}/audio?mode=clean")
    assert r.status_code == 422
    assert "mocked render error" in r.text


def test_trainee_websocket_adds_drives_and_removes_extra_radios(client):
    """A trainee runs several radios on one socket (§3.2.2): each is added by
    slot, tuned and keyed by radio_id, and heard by the rest of its net."""
    client.post("/api/admin/session/start", json={"name": "MULTI-RADIO"})
    manager = client.app.state.manager
    # A listener on the second radio's net so its transmission classifies Heard.
    manager.login("LISTENER", "listener-1")
    manager.tune("listener-1", "145.500 MHz")

    with client.websocket_connect("/ws?name=ECHO&trainee_id=multi-1") as wsconn:
        wsconn.receive_json()  # welcome
        wsconn.receive_json()  # band profile

        wsconn.send_json({"type": "add_radio", "payload": {"slot": 2}})
        added = _recv_until(wsconn, "radio_added")["payload"]
        rid = added["radio_id"]
        assert rid == "multi-1#2"
        assert added["name"] == "ECHO/R2"

        # Tuning the added radio leaves the terminal's own radio alone.
        wsconn.send_json({"type": "tune", "payload": {"radio_id": rid, "frequency": "145.500 MHz"}})
        assert "145.500" in _recv_until(wsconn, "tuned")["payload"]["frequency"]
        assert manager.registry.get("multi-1").frequency_hz == 7_000_000.0

        # …and keying it keys only it.
        wsconn.send_json({"type": "ptt_start", "payload": {"radio_id": rid, "tx_mode": "Plain"}})
        assert _recv_until(wsconn, "ptt_started")["payload"]["radio_id"] == rid
        assert not manager.registry.get("multi-1").transmitting
        wsconn.send_json({"type": "ptt_end", "payload": {"radio_id": rid}})
        ended = _recv_until(wsconn, "ptt_ended")["payload"]
        assert ended["radio_id"] == rid
        assert ended["audibility"] == "Heard"
        assert ended["trainee_name"] == "ECHO/R2"

        wsconn.send_json({"type": "remove_radio", "payload": {"radio_id": rid}})
        assert _recv_until(wsconn, "radio_removed")["payload"]["radio_id"] == rid
        assert manager.registry.get(rid) is None


def test_trainee_control_messages_default_to_the_terminals_own_radio(client):
    """Messages without a radio_id still drive the radio the trainee logged in
    with, and a terminal can only drive radios it owns."""
    manager = client.app.state.manager
    manager.login("OTHER", "other-1")

    with client.websocket_connect("/ws?name=FOX&trainee_id=own-1") as wsconn:
        wsconn.receive_json()  # welcome
        wsconn.receive_json()  # band profile

        wsconn.send_json({"type": "tune", "payload": {"frequency": "30.100 MHz"}})
        ack = _recv_until(wsconn, "tuned")["payload"]
        assert ack["radio_id"] == "own-1" and ack["band_region"] == "VHF"

        # Another terminal's radio is not addressable from this socket.
        wsconn.send_json(
            {"type": "tune", "payload": {"radio_id": "other-1", "frequency": "40.000 MHz"}}
        )
        assert "not this terminal's radio" in _recv_until(wsconn, "error")["payload"]["detail"]
        assert manager.registry.get("other-1").frequency_hz == 7_000_000.0


def test_trainee_audio_frames_are_tagged_with_radio_id(client):
    """A terminal's radios share one playback stream, so each rendered frame is
    prefixed with the radio that received it ([1-byte len][id][PCM…])."""
    from pivot.audio.pcm import float32_to_pcm16

    client.post("/api/admin/session/start", json={"name": "TRAINEE-TAG"})

    with client.websocket_connect("/ws?name=RX&trainee_id=rx-tag") as rx:
        rx.receive_json()  # welcome
        rx.receive_json()  # band profile
        rx.send_json({"type": "add_radio", "payload": {"slot": 2, "frequency": "40.000 MHz"}})
        rid = _recv_until(rx, "radio_added")["payload"]["radio_id"]

        with client.websocket_connect("/ws?name=TX&trainee_id=tag-tx2") as tx:
            tx.receive_json()  # welcome
            tx.receive_json()  # band profile
            tx.send_json(
                {"type": "ptt_start", "payload": {"frequency": "40.000 MHz", "tx_mode": "Plain"}}
            )
            _recv_until(tx, "ptt_started")
            tx.send_bytes(
                float32_to_pcm16(
                    (0.2 * np.sin(2 * np.pi * 440 * np.arange(1600) / 16000)).astype(np.float32)
                )
            )

            data = _recv_bytes(rx)
            length = data[0]
            # The added radio is the one on that net, so it is the tagged source.
            assert data[1 : 1 + length].decode("ascii") == rid
            assert (len(data) - 1 - length) % 2 == 0  # remaining bytes are PCM16
            tx.send_json({"type": "ptt_end", "payload": {}})


def test_trainee_extra_radios_go_when_the_terminal_disconnects(client):
    manager = client.app.state.manager
    with client.websocket_connect("/ws?name=GOLF&trainee_id=gone-1") as wsconn:
        wsconn.receive_json()  # welcome
        wsconn.receive_json()  # band profile
        wsconn.send_json({"type": "add_radio", "payload": {"slot": 2}})
        rid = _recv_until(wsconn, "radio_added")["payload"]["radio_id"]
        assert manager.registry.get(rid) is not None

    assert manager.registry.get(rid) is None
    assert manager.registry.get("gone-1") is None


def test_trainee_hears_both_of_its_radios_at_once(client):
    """The point of the extra radios: a trainee monitors two nets at the same
    time, and the frames arrive tagged so each is heard on its own radio (and
    can be muted independently by the radio view's Focus control)."""
    from pivot.audio.pcm import float32_to_pcm16

    client.post("/api/admin/session/start", json={"name": "TWO-NETS"})
    voice = float32_to_pcm16(
        (0.2 * np.sin(2 * np.pi * 440 * np.arange(1600) / 16000)).astype(np.float32)
    )

    with client.websocket_connect("/ws?name=ECHO&trainee_id=two-nets") as rx:
        rx.receive_json()  # welcome
        rx.receive_json()  # band profile
        rx.send_json({"type": "tune", "payload": {"frequency": "7.000 MHz"}})
        _recv_until(rx, "tuned")
        rx.send_json({"type": "add_radio", "payload": {"slot": 2, "frequency": "145.500 MHz"}})
        second = _recv_until(rx, "radio_added")["payload"]["radio_id"]

        for tid, freq in (("hf-tx", "7.000 MHz"), ("vhf-tx", "145.500 MHz")):
            with client.websocket_connect(f"/ws?name={tid}&trainee_id={tid}") as tx:
                tx.receive_json()  # welcome
                tx.receive_json()  # band profile
                tx.send_json({"type": "ptt_start", "payload": {"frequency": freq}})
                _recv_until(tx, "ptt_started")
                tx.send_bytes(voice)
                tx.send_json({"type": "ptt_end", "payload": {}})
                _recv_until(tx, "ptt_ended")

        tags = set()
        for _ in range(60):
            msg = rx.receive()
            if msg.get("bytes") is None:
                continue
            data = msg["bytes"]
            tags.add(data[1 : 1 + data[0]].decode("ascii"))
            if {"two-nets", second} <= tags:
                break
        assert {"two-nets", second} <= tags, f"only heard {tags}"


def test_admin_rx_noise_instructor_radio_success(client):
    radio = client.post("/api/admin/instructor-radios", json={"frequency": "40.000 MHz"}).json()
    rid = radio["radio_id"]

    r = client.post(f"/api/admin/instructor-radios/{rid}/rx-noise", json={"enabled": False})
    assert r.status_code == 200
    assert r.json()["rx_noise"] is False

    r = client.post(f"/api/admin/instructor-radios/{rid}/rx-noise", json={"enabled": True})
    assert r.status_code == 200
    assert r.json()["rx_noise"] is True


def test_admin_rx_noise_instructor_radio_404(client):
    r = client.post("/api/admin/instructor-radios/non-existent-id/rx-noise", json={"enabled": False})
    assert r.status_code == 404
    assert r.json() == {"detail": "unknown radio"}


def test_admin_rx_noise_instructor_radio_unauthorized(raw_client):
    r = raw_client.post(
        "/api/admin/instructor-radios/some-id/rx-noise", json={"enabled": False}
    )
    assert r.status_code == 401
def test_admin_config_endpoint(client):
    r = client.get("/api/admin/config")
    assert r.status_code == 200
    cfg = r.json()
    assert isinstance(cfg, dict)
    expected_cfg = client.app.state.manager.get_config()
    assert cfg == expected_cfg


def test_admin_config_mocked(client, monkeypatch):
    mock_config = {"whisper_model": "tiny", "crypto_enabled": True}
    monkeypatch.setattr(client.app.state.manager, "get_config", lambda: mock_config)

    r = client.get("/api/admin/config")
    assert r.status_code == 200
    assert r.json() == mock_config


def test_admin_config_requires_instructor(raw_client):
    r = raw_client.get("/api/admin/config")
    assert r.status_code == 401


def test_admin_config_masks_github_token(client):
    """The stored GitHub token is never sent to the browser; the update code
    still reads the real value internally."""
    manager = client.app.state.manager
    with manager.db.session() as s:
        ConfigStore(s).set("github_token", "ghp_realsecretvalue")

    cfg = client.get("/api/admin/config").json()
    assert cfg["github_token"] == "********"
    assert "ghp_realsecretvalue" not in client.get("/api/admin/config").text
    assert manager.get_config()["github_token"] == "ghp_realsecretvalue"


def test_admin_config_leaves_unset_github_token_empty(client):
    assert client.get("/api/admin/config").json().get("github_token", "") == ""


def test_admin_settings_ignores_masked_github_token(client):
    """Posting the masked value back (a round-tripped config) keeps the real
    token; posting a new value replaces it."""
    manager = client.app.state.manager
    with manager.db.session() as s:
        ConfigStore(s).set("github_token", "ghp_realsecretvalue")

    r = client.post("/api/admin/settings", json={"github_token": "********"})
    assert r.status_code == 200
    assert "github_token" not in r.json()["applied"]
    assert manager.get_config()["github_token"] == "ghp_realsecretvalue"

    client.post("/api/admin/settings", json={"github_token": "ghp_newvalue"})
    assert manager.get_config()["github_token"] == "ghp_newvalue"
def test_admin_remove_instructor_radio_success_and_404(client):
    # Create an instructor radio via POST
    radio = client.post("/api/admin/instructor-radios", json={"frequency": "30.000 MHz"}).json()
    rid = radio["radio_id"]

    # Delete the instructor radio via DELETE
    r = client.delete(f"/api/admin/instructor-radios/{rid}")
    assert r.status_code == 200
    assert r.json() == {"removed": rid}

    # Verify it is no longer in the list
    radios = client.get("/api/admin/instructor-radios").json()
    assert not any(item["radio_id"] == rid for item in radios)

    # Deleting a non-existent instructor radio returns 404
    r404 = client.delete("/api/admin/instructor-radios/non-existent-radio-id")
    assert r404.status_code == 404
    assert r404.json() == {"detail": "instructor radio not found"}


def test_admin_remove_instructor_radio_unauthenticated(raw_client):
    r = raw_client.delete("/api/admin/instructor-radios/some-id")
    assert r.status_code == 401
def test_admin_list_instructor_radios(client):
    # Initial listing returns a list of instructor radios.
    initial_resp = client.get("/api/admin/instructor-radios")
    assert initial_resp.status_code == 200
    initial_radios = initial_resp.json()
    assert isinstance(initial_radios, list)

    # Add an instructor radio.
    created = client.post(
        "/api/admin/instructor-radios",
        json={"label": "Command", "frequency": "30.000 MHz"},
    ).json()
    rid = created["radio_id"]

    # Listing instructor radios should now include the new radio.
    updated_resp = client.get("/api/admin/instructor-radios")
    assert updated_resp.status_code == 200
    updated_radios = updated_resp.json()
    assert len(updated_radios) == len(initial_radios) + 1
    found = next((r for r in updated_radios if r["radio_id"] == rid), None)
    assert found is not None
    assert "Command" in found["name"]

    # Remove the radio.
    del_resp = client.delete(f"/api/admin/instructor-radios/{rid}")
    assert del_resp.status_code == 200

    # Listing again should no longer include the removed radio.
    final_resp = client.get("/api/admin/instructor-radios")
    assert final_resp.status_code == 200
    final_radios = final_resp.json()
    assert len(final_radios) == len(initial_radios)
    assert not any(r["radio_id"] == rid for r in final_radios)
def test_admin_add_instructor_radio(client, raw_client):
    # Test unauthorized access
    unauth_resp = raw_client.post("/api/admin/instructor-radios", json={"label": "Test Radio"})
    assert unauth_resp.status_code == 401

    # Test adding an instructor radio with custom label and frequency
    resp = client.post(
        "/api/admin/instructor-radios",
        json={"label": "Command Net", "frequency": "50.000 MHz"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["name"] == "INSTRUCTOR (Command Net)"
    assert data["frequency_hz"] == 50000000.0

    # Test adding an instructor radio with default / empty payload
    default_resp = client.post("/api/admin/instructor-radios", json={})
    assert default_resp.status_code == 200
    default_data = default_resp.json()
    assert "radio_id" in default_data


def test_frontend_dist_dir_missing(monkeypatch, tmp_path):
    """frontend_dist_dir returns None when no directory with index.html exists."""
    import sys
    from pivot.api.app import frontend_dist_dir

    monkeypatch.delenv("PIVOT_FRONTEND_DIST", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)

    # Point candidate paths away from any existing directories containing index.html
    fake_app_file = tmp_path / "server" / "pivot" / "api" / "app.py"
    fake_app_file.parent.mkdir(parents=True, exist_ok=True)
    fake_app_file.write_text("# fake app.py")

    import pivot.api.app as app_mod

    monkeypatch.setattr(app_mod, "__file__", str(fake_app_file))

    assert frontend_dist_dir() is None


def test_frontend_dist_dir_from_env(monkeypatch, tmp_path):
    """frontend_dist_dir respects PIVOT_FRONTEND_DIST env var when index.html exists."""
    from pivot.api.app import frontend_dist_dir

    dist_dir = tmp_path / "custom_dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<html></html>")

    monkeypatch.setenv("PIVOT_FRONTEND_DIST", str(dist_dir))

    assert frontend_dist_dir() == dist_dir


def test_frontend_dist_dir_from_meipass(monkeypatch, tmp_path):
    """frontend_dist_dir checks sys._MEIPASS / frontend_dist when index.html exists."""
    import sys
    from pivot.api.app import frontend_dist_dir

    monkeypatch.delenv("PIVOT_FRONTEND_DIST", raising=False)

    meipass_dir = tmp_path / "meipass"
    dist_dir = meipass_dir / "frontend_dist"
    dist_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html></html>")

    monkeypatch.setattr(sys, "_MEIPASS", str(meipass_dir), raising=False)

    assert frontend_dist_dir() == dist_dir


def _import(c, data, sig, name="PIVOT-Tactical.zip"):
    return c.put(
        "/api/admin/updates/import",
        params={"name": name},
        content=data,
        headers={"X-Pivot-Signature": sig},
    )


def test_import_update_stages_and_cleans_up(client, tmp_path, monkeypatch):
    from tests.test_updates import _package, _sign

    pkg = _package(tmp_path / "p.zip", version="0.0.1")
    r = _import(client, pkg.read_bytes(), _sign(monkeypatch, pkg))
    assert r.status_code == 200, r.text
    assert r.json() == {"staged": True, "tag": "v0.0.1", "older": True, "restart_required": True}
    assert client.app.state.update_service.snapshot()["staged_tag"] == "v0.0.1"
    staging = client.app.state.settings.versions_dir / "_staging"
    assert list(staging.iterdir()) == []


def test_import_update_rejections(client, tmp_path, monkeypatch):
    from pivot.api import rest
    from tests.test_updates import _package, _sign

    pkg = _package(tmp_path / "p.zip", version="9.9.9")
    sig = _sign(monkeypatch, pkg)
    data = pkg.read_bytes()
    assert _import(client, data, sig, name="notes.txt").status_code == 400
    assert _import(client, data + b"x", sig).status_code == 400
    monkeypatch.setattr(rest, "MAX_IMPORT_BYTES", 10)
    assert _import(client, data, sig).status_code == 413
    staging = client.app.state.settings.versions_dir / "_staging"
    assert list(staging.iterdir()) == []


def test_import_update_requires_login_before_reading_the_body(raw_client):
    read = []

    def body():
        read.append(1)
        yield b"x" * 1024

    assert _import(raw_client, body(), "sig").status_code == 401
    assert not (raw_client.app.state.settings.versions_dir / "_staging").exists()
