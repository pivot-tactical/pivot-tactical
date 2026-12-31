"""REST endpoints (spec §6.1; auth per product direction).

Trainee endpoints are open (callsign only). Instructor/admin endpoints require a
valid instructor bearer token (:func:`pivot.api.deps.require_instructor`).
"""

import asyncio
import logging
import shutil
import tarfile
import tempfile
import uuid
import zipfile
from pathlib import Path

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.concurrency import run_in_threadpool

from pivot import exporting
from pivot.api.deps import _extract_token, get_auth, get_manager, require_instructor
from pivot.api.schemas import (
    ApplyUpdateRequest,
    LoginRequest,
    LoginResponse,
    ModeRequest,
    PasswordChangeRequest,
    RadioResponse,
    RestartRequest,
    RollbackRequest,
    ScenarioRequest,
    SessionResponse,
    StartSessionRequest,
    TranscriptionEditRequest,
    TuneRequest,
)
from pivot.audio.recording import UnsafeRecordingPath, recording_path
from pivot.audio.render import AarCryptoView, PlaybackMode, render_event_wav_bytes
from pivot.core.bands import snap_frequency
from pivot.core.crypto import RadioMode
from pivot.core.radios import RadioBusyError
from pivot.db import repository as repo
from pivot.db.config_store import ConfigStore
from pivot.runtime.lifecycle import restart_mode
from pivot.runtime.reveal import open_in_file_manager
from pivot.updates import github
from pivot.updates.manager import Release, UpdateManager
from pivot.updates.service import release_to_dict
from pivot.version import SemVer, version_info

router = APIRouter(prefix="/api")
# Named for this module, not "pivot.updates": that name belongs to
# pivot.updates.service, and sharing it meant REST warnings were logged under
# the updater's name *and* that both modules mutated one logger object — which
# made tests patching this logger see the update daemon's warnings too.
log = logging.getLogger("pivot.api.rest")

# Upload cap for an offline import. Releases are about 150 MB.
MAX_IMPORT_BYTES = 512 * 1024**2

# Config keys the instructor may change from the Settings page.
_SETTABLE_KEYS = {
    "whisper_model",
    "whisper_compute_type",
    "whisper_language",
    "transcription_confidence_threshold",
    "transcription_skip_under_seconds",
    "whisper_initial_prompt",
    "whisper_custom_vocabulary",
    "display_timezone",
    "crypto_enabled",
    "crypto_delay_ms",
    "crypto_tone_preset",
    "tuning_step_hz",
    "default_frequency_hz",
    "update_channel",
    "update_check_on_startup",
    "auto_update",
    "github_repo",
    "github_token",
    "log_level",
}


# --- auth / login ---------------------------------------------------------- #


@router.post("/login", response_model=LoginResponse)
def login(
    req: LoginRequest,
    request: Request,
    response: Response,
    manager=Depends(get_manager),
    auth=Depends(get_auth),
) -> LoginResponse:
    """Trainee login (callsign) or instructor login (password → bearer token)."""
    if req.role == "instructor":
        client_ip = request.client.host if request.client else "unknown"
        if auth.is_rate_limited(client_ip):
            raise HTTPException(
                status_code=429, detail="too many failed login attempts; please try again later"
            )
        if not req.password or not auth.verify(req.password):
            auth.record_failed_attempt(client_ip)
            raise HTTPException(status_code=401, detail="invalid instructor password")
        auth.record_successful_login(client_ip)
        token = auth.issue_token()
        response.set_cookie(
            key="pivot_token", value=token, httponly=True, secure=True, samesite="lax"
        )
        return LoginResponse(
            role="instructor",
            token=None,
            must_change_password=auth.is_default(),
        )

    name = (req.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="callsign required")
    trainee_id = req.trainee_id or str(uuid.uuid4())
    try:
        info = manager.login(name, trainee_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    manager.note_unattached_login(trainee_id, info["epoch"])
    return LoginResponse(role="trainee", **info)


@router.post("/auth/refresh", dependencies=[Depends(require_instructor)])
def refresh_token(response: Response, auth=Depends(get_auth)) -> dict:
    """Slide the instructor session: issue a fresh token for a still-valid one.

    The browser calls this on load (to confirm a stored token still works after a
    refresh or a server restart, and restore the console without re-login) and
    periodically while the console is open (so a long scenario never expires
    mid-exercise). A failure (401) means the token is gone — show the login.
    """
    token = auth.issue_token()
    response.set_cookie(key="pivot_token", value=token, httponly=True, secure=True, samesite="lax")
    return {"token": None, "must_change_password": auth.is_default()}


@router.post("/logout")
def logout(request: Request, response: Response, auth=Depends(get_auth)) -> dict:
    """Revoke the caller's instructor token, if any."""

    auth.revoke(_extract_token(request, request.headers.get("authorization")))
    response.delete_cookie(key="pivot_token", httponly=True, secure=True, samesite="lax")
    return {"ok": True}


# --- trainee radio --------------------------------------------------------- #


@router.post("/radio/tune", response_model=RadioResponse)
def tune(req: TuneRequest, manager=Depends(get_manager)) -> RadioResponse:
    _reject_instructor_radio(manager, req.radio_id)
    try:
        return RadioResponse(**manager.tune(req.radio_id, req.frequency))
    except RadioBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown radio") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/radio/mode", response_model=RadioResponse)
def set_mode(req: ModeRequest, manager=Depends(get_manager)) -> RadioResponse:
    _reject_instructor_radio(manager, req.radio_id)
    try:
        return RadioResponse(**manager.set_mode(req.radio_id, req.mode))
    except RadioBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown radio") from exc


@router.get("/band-profile")
def band_profile(manager=Depends(get_manager)) -> dict:
    return manager.band_profile_snapshot()


# --- AAR / sessions (instructor only) -------------------------------------- #


@router.get(
    "/sessions", response_model=list[SessionResponse], dependencies=[Depends(require_instructor)]
)
def list_sessions(manager=Depends(get_manager)) -> list[SessionResponse]:
    with manager.db.session() as s:
        out = []
        for row, count in repo.list_sessions_with_event_count(s):
            out.append(
                SessionResponse(
                    id=row.id,
                    name=row.name,
                    started_at=row.started_at,
                    ended_at=row.ended_at,
                    event_count=count,
                )
            )
    return out


@router.get("/sessions/{session_id}/events", dependencies=[Depends(require_instructor)])
def session_events(session_id: str, manager=Depends(get_manager)) -> list[dict]:
    with manager.db.session() as s:
        return [e.to_dict() for e in repo.list_events(s, session_id)]


@router.delete("/sessions/{session_id}", dependencies=[Depends(require_instructor)])
def delete_session(session_id: str, manager=Depends(get_manager)) -> dict:
    with manager.db.session() as s:
        ok = repo.delete_session(s, session_id)
    if not ok:
        raise HTTPException(status_code=404, detail="session not found")
    return {"deleted": session_id}


@router.get("/events/recent", dependencies=[Depends(require_instructor)])
def recent_events(
    limit: int = Query(200, ge=1, le=1000), manager=Depends(get_manager)
) -> list[dict]:
    """Newest-first events across all sessions (§3.5.3).

    The instructor console seeds its running log from this on load, so the
    history — clips and transcripts included — survives a refresh, a server
    restart and an update (the WS ``event_logged`` feed only carries new ones).
    """
    with manager.db.session() as s:
        return [e.to_dict() for e in repo.list_recent_events(s, limit)]


@router.get("/events/{event_id}/audio", dependencies=[Depends(require_instructor)])
def event_audio(
    event_id: str,
    mode: PlaybackMode = Query(PlaybackMode.CLEAN),
    view: AarCryptoView = Query(AarCryptoView.PLAIN),
    manager=Depends(get_manager),
) -> Response:
    """Stream clean or DSP-re-rendered audio for an event (§3.6.3, §4.5).

    Instructor-only: students operate their radio and do not browse recordings.
    """
    with manager.db.session() as s:
        row = repo.get_event(s, event_id)
        if row is None:
            raise HTTPException(status_code=404, detail="event not found")
        # `audio_path` round-trips through the database, so it is re-checked
        # here rather than trusted (§3.5.3).
        try:
            wav_path = recording_path(manager.settings.recordings_dir, row.audio_path)
        except UnsafeRecordingPath as exc:
            raise HTTPException(status_code=400, detail="Invalid audio path") from exc

        # No WAV on disk means no audio was captured for this transmission (the
        # voice transport is not yet wired — see ROADMAP). Return a clean 404
        # rather than letting soundfile raise a 500.
        if not wav_path.exists():
            raise HTTPException(
                status_code=404, detail="no recording was captured for this transmission"
            )
        try:
            wav = render_event_wav_bytes(row, manager.settings.recordings_dir, mode, view)
        except Exception as exc:  # decode/render failure must not 500
            raise HTTPException(
                status_code=422, detail=f"could not render recording: {exc}"
            ) from exc
    # Never cache: the same event/mode URL is re-rendered on demand, and a build
    # that changes the DSP (e.g. how jamming masks) must not have an old render
    # served from the browser cache for a URL it saw on a previous version.
    return Response(content=wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.post("/events/{event_id}/transcription", dependencies=[Depends(require_instructor)])
def edit_event_transcription(
    event_id: str, req: TranscriptionEditRequest, manager=Depends(get_manager)
) -> dict:
    """Manually correct an event's transcript (spec §3.5.3).

    Instructor-only. The machine transcription is preserved so the console can
    highlight exactly what the instructor changed, and the correction is
    broadcast live to every open console. Restoring the text to the machine
    transcription clears the manual-edit marker.
    """
    updated = manager.edit_transcription(event_id, req.text)
    if updated is None:
        raise HTTPException(status_code=404, detail="event not found")
    return updated


@router.post("/sessions/{session_id}/export", dependencies=[Depends(require_instructor)])
def export_session(
    session_id: str,
    fmt: str = Query("zip", pattern="^(zip|text|csv)$"),
    manager=Depends(get_manager),
) -> Response:
    """Export a session as ZIP (logs + WAVs), plain text, or CSV (§3.6.4)."""
    if fmt == "text":
        body = exporting.export_text(manager.db, session_id)
        return Response(
            content=body, media_type="text/plain", headers=_attachment(f"{session_id}.txt")
        )
    if fmt == "csv":
        body = exporting.export_csv(manager.db, session_id)
        return Response(
            content=body, media_type="text/csv", headers=_attachment(f"{session_id}.csv")
        )
    blob = exporting.export_zip(manager.db, manager.settings, session_id)
    return Response(
        content=blob, media_type="application/zip", headers=_attachment(f"{session_id}.zip")
    )


@router.get("/admin/recordings/location", dependencies=[Depends(require_instructor)])
def admin_recordings_location(manager=Depends(get_manager)) -> dict:
    """Absolute path of the recordings folder so the instructor knows exactly
    where the WAVs live (they are named for humans — see audio/recording.py)."""
    recordings_dir = manager.settings.recordings_dir
    recordings_dir.mkdir(parents=True, exist_ok=True)
    path = recordings_dir.resolve()
    return {"path": str(path), "exists": path.exists()}


@router.post("/admin/recordings/open", dependencies=[Depends(require_instructor)])
def admin_recordings_open(manager=Depends(get_manager)) -> dict:
    """Open the recordings folder in the server host's file manager.

    PIVOT is a local instructor-station app, so this launches on the machine
    running the server. Best-effort: a headless host has nothing to open, so we
    return ``opened: false`` with the path and the console shows it instead.
    """
    recordings_dir = manager.settings.recordings_dir
    recordings_dir.mkdir(parents=True, exist_ok=True)
    path = recordings_dir.resolve()
    try:
        open_in_file_manager(path)
        return {"opened": True, "path": str(path)}
    except Exception as exc:  # no display / no file manager / launch failure
        log.warning("could not open recordings folder %s: %s", path, exc)
        return {"opened": False, "path": str(path), "detail": str(exc)}


# --- instructor / admin (instructor token required) ------------------------ #


@router.get("/admin/terminals", dependencies=[Depends(require_instructor)])
def admin_terminals(manager=Depends(get_manager)) -> dict:
    return {
        "session_active": manager.session_active,
        "session_id": manager.current_session_id,
        "session_name": manager.current_session_name,
        "terminals": manager.monitor_snapshot(),
    }


@router.post("/admin/session/start", dependencies=[Depends(require_instructor)])
def admin_start_session(req: StartSessionRequest, manager=Depends(get_manager)) -> dict:
    return manager.start_session(req.name)


@router.post("/admin/session/end", dependencies=[Depends(require_instructor)])
def admin_end_session(manager=Depends(get_manager)) -> dict:
    return manager.end_session() or {"ended": None}


@router.post("/admin/scenario", dependencies=[Depends(require_instructor)])
def admin_scenario(req: ScenarioRequest, manager=Depends(get_manager)) -> dict:
    """Apply one or more scenario changes (§3.1.5)."""
    if req.crypto_enabled is not None:
        manager.set_crypto_enabled(req.crypto_enabled)
    if req.jamming_on is not None:
        manager.set_jamming([(lo, hi) for lo, hi in req.jamming_on])
    if req.noise_burst is not None and len(req.noise_burst) == 2:
        manager.inject_noise_burst(req.noise_burst[0], req.noise_burst[1])
    if req.net_scenario is not None:
        manager.set_net_scenario(
            req.net_scenario.frequency_hz,
            interference=req.net_scenario.interference,
            jammed=req.net_scenario.jammed,
        )
    if req.curve is not None:
        manager.update_curve(req.curve)
    if req.display_timezone is not None:
        manager.set_display_timezone(req.display_timezone)
    if req.kick_trainee_id is not None:
        manager.kick(req.kick_trainee_id)
    return manager.band_profile_snapshot()


@router.get("/admin/instructor-radios", dependencies=[Depends(require_instructor)])
def admin_list_instructor_radios(manager=Depends(get_manager)) -> list[dict]:
    return manager.instructor_radios()


@router.post("/admin/instructor-radios", dependencies=[Depends(require_instructor)])
def admin_add_instructor_radio(
    label: str | None = Body(default=None),
    frequency: str | None = Body(default=None),
    manager=Depends(get_manager),
) -> dict:
    return manager.add_instructor_radio(label, frequency)


@router.delete("/admin/instructor-radios/{radio_id}", dependencies=[Depends(require_instructor)])
def admin_remove_instructor_radio(radio_id: str, manager=Depends(get_manager)) -> dict:
    ok = manager.remove_instructor_radio(radio_id)
    if not ok:
        raise HTTPException(status_code=404, detail="instructor radio not found")
    return {"removed": radio_id}


@router.post("/admin/instructor-radios/{radio_id}/tune", dependencies=[Depends(require_instructor)])
def admin_tune_instructor_radio(
    radio_id: str, frequency: str = Body(..., embed=True), manager=Depends(get_manager)
) -> dict:
    try:
        return manager.tune(radio_id, frequency)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown radio") from exc
    except RadioBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/admin/instructor-radios/{radio_id}/rx-noise", dependencies=[Depends(require_instructor)]
)
def admin_rx_noise_instructor_radio(
    radio_id: str, enabled: bool = Body(..., embed=True), manager=Depends(get_manager)
) -> dict:
    """Toggle channel noise on this instructor radio's receive only (§3.1.5)."""
    try:
        return manager.set_rx_noise(radio_id, enabled)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown radio") from exc


@router.post("/admin/instructor-radios/{radio_id}/mode", dependencies=[Depends(require_instructor)])
def admin_mode_instructor_radio(
    radio_id: str, mode: RadioMode = Body(..., embed=True), manager=Depends(get_manager)
) -> dict:
    try:
        return manager.set_mode(radio_id, mode)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown radio") from exc
    except RadioBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# Config keys whose stored value is a credential: never sent back to the browser.
# A set value is reported as REDACTED_PLACEHOLDER; an unset one stays "" so the UI can still
# tell the two apart. Posting REDACTED_PLACEHOLDER back means "leave it unchanged".
_SECRET_KEYS = {"github_token"}
REDACTED_PLACEHOLDER = "********"


@router.get("/admin/config", dependencies=[Depends(require_instructor)])
def admin_config(manager=Depends(get_manager)) -> dict:
    cfg = dict(manager.get_config())
    for key in _SECRET_KEYS:
        if cfg.get(key):
            cfg[key] = REDACTED_PLACEHOLDER
    return cfg


@router.post("/admin/settings", dependencies=[Depends(require_instructor)])
def admin_update_settings(updates: dict = Body(...), manager=Depends(get_manager)) -> dict:
    """Persist instructor-tunable settings (whitelisted keys). Timezone, crypto
    enable and crypto delay are applied live."""
    applied: dict = {}
    with manager.db.session() as s:
        cfg = ConfigStore(s)
        for key, value in updates.items():
            if key not in _SETTABLE_KEYS:
                continue
            if key in _SECRET_KEYS and value == REDACTED_PLACEHOLDER:
                continue  # the masked value read back from /admin/config: keep the stored one
            # The start frequency must be one the radios can actually tune to,
            # so snap it to the tuning grid before persisting.
            stored = snap_frequency(float(value)) if key == "default_frequency_hz" else value
            cfg.set(key, stored)
            applied[key] = stored
    if "display_timezone" in applied:
        manager.set_display_timezone(applied["display_timezone"])
    if "crypto_enabled" in applied:
        manager.set_crypto_enabled(bool(applied["crypto_enabled"]))
    if "crypto_delay_ms" in applied:
        manager.band_profile.crypto_delay_ms = int(applied["crypto_delay_ms"])
    return {"applied": applied}


@router.post("/admin/password", dependencies=[Depends(require_instructor)])
def admin_change_password(req: PasswordChangeRequest, auth=Depends(get_auth)) -> dict:
    """Change the instructor password (invalidates all instructor sessions)."""
    if not auth.verify(req.current_password):
        raise HTTPException(status_code=403, detail="current password incorrect")
    auth.set_password(req.new_password)
    return {"changed": True}


@router.get("/admin/updates/check", dependencies=[Depends(require_instructor)])
def admin_check_updates(manager=Depends(get_manager)) -> dict:
    """Return the latest known update status (§3.7).

    The background update service polls GitHub out-of-band on an interval and
    caches the result, so this endpoint just returns that cache — the instructor
    UI never blocks on the network. Use ``POST /admin/updates/refresh`` to force
    an immediate re-check. Falls back to a one-shot live check when no service is
    running (e.g. unit tests or a pure-backend dev process).
    """
    service = getattr(manager, "update_service", None)
    if service is not None:
        return _shape_update_status(service.snapshot(), manager)
    return _live_update_check(manager)


@router.post("/admin/updates/refresh", dependencies=[Depends(require_instructor)])
def admin_refresh_updates(manager=Depends(get_manager)) -> dict:
    """Force an immediate, synchronous re-check (the "Check now" button, §3.7.3).

    Touches the internet and degrades gracefully (``reachable: false``) so
    air-gapped sites can ignore it and use offline import instead (§3.7.1).
    """

    # "Check now" must reach the network, not return a stale TTL-cached result:
    # forcing a fresh fetch is the whole point of this endpoint (the background
    # poll is the one that benefits from the cache). Invalidate before delegating
    # so the fetch below — via the service or the live fallback — actually runs.
    # ``getattr`` keeps this safe when ``fetch_releases`` is monkeypatched/hot-
    # swapped with a plain callable that has no cache (see app.py late-binding).
    getattr(github.fetch_releases, "cache_clear", lambda: None)()

    service = getattr(manager, "update_service", None)
    if service is not None:
        return _shape_update_status(service.refresh(), manager)
    return _live_update_check(manager)


def _shape_update_status(snap: dict, manager) -> dict:
    """Add backward-compatible derived fields the UI reads (auto_staged/error).

    The service snapshot models auto-update outcome as ``auto_state`` /
    ``auto_message``; the existing console also understands ``auto_staged`` and
    ``auto_update_error``, so surface both for a clean transition.

    ``staged_tag`` — the version actually pending a restart — is re-read fresh
    from the pending marker here rather than trusted from the cached snapshot:
    an instructor may have staged a specific version manually since the
    service's last poll, and the pane must show *that* version, not a stale
    guess (and never the newest release when something else was chosen).
    """

    out = dict(snap)
    mgr = UpdateManager(version_info.version, manager.settings.versions_dir)
    out["staged_tag"] = mgr.staged_tag()
    if snap.get("auto_state") == "applied" and out["staged_tag"]:
        out["auto_staged"] = out["staged_tag"]
    elif snap.get("auto_state") == "error":
        out["auto_update_error"] = snap.get("auto_message", "Auto-update failed.")
    return out


def _live_update_check(manager) -> dict:
    """One-shot live check used when the background service isn't running."""

    cfg = manager.get_config()
    repo = str(cfg.get("github_repo") or "")
    token = str(cfg.get("github_token") or "") or None
    channel = str(cfg.get("update_channel", "stable"))
    include_pre = channel == "include_prereleases"

    # One verified download + staged swap on every platform and channel.
    updater = "staged"

    mgr = UpdateManager(
        version_info.version, manager.settings.versions_dir, include_prereleases=include_pre
    )
    result = {
        "current_version": version_info.version,
        "channel": channel,
        "auto_update": bool(cfg.get("auto_update", False)),
        "updater": updater,
        "reachable": True,
        "error": None,
        "releases": [],
        "available": [],
        "retained": mgr.retained_versions(),
        "previous": mgr.previous_version(),
        "staged_tag": mgr.staged_tag(),
    }
    try:
        raw = github.fetch_releases(repo, token)
    except Exception as exc:  # network/HTTP/JSON — stay graceful for air-gapped
        log.warning("update check for %r failed: %s", repo, exc)
        result["reachable"] = False
        result["error"] = str(exc)
        return result

    cur = SemVer.parse(version_info.version)
    available = mgr.available_updates(raw)
    result["releases"] = [release_to_dict(r, cur) for r in mgr.list_releases(raw)]
    result["available"] = [release_to_dict(r, cur) for r in available]

    if bool(cfg.get("auto_update", False)):
        _process_auto_update(mgr, available, token, result)

    return result


def _process_auto_update(mgr, available: list, token: str | None, result: dict) -> None:
    """Download and stage the newest available release on the channel,
    but never over an update that is already staged. A pending version
    wins until a restart applies it."""
    if not available or mgr.staged_tag():
        return

    newest = available[0]
    if not newest.asset_url:
        return

    try:
        mgr.download_and_stage(newest, token)
        result["auto_staged"] = newest.tag
        result["staged_tag"] = newest.tag
    except Exception as exc:
        result["auto_update_error"] = str(exc)


def _handle_already_staged(req_tag: str, service) -> dict:
    if service is not None:
        service.note_staged(req_tag)
    return {
        "staged": True,
        "tag": req_tag,
        "already_staged": True,
        "restart_required": True,
    }


def _download_and_stage(mgr, release, token: str | None, service, req_tag: str) -> str:
    def _progress(received: int, total: int | None) -> None:
        if service is not None:
            service.note_download_progress(req_tag, received, total)

    try:
        staging_dir = mgr.download_and_stage(release, token, progress_cb=_progress)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if service is not None:
        service.note_staged(req_tag)

    return str(staging_dir)


@router.post("/admin/updates/apply", dependencies=[Depends(require_instructor)])
def admin_apply_update(req: ApplyUpdateRequest, manager=Depends(get_manager)) -> dict:
    """Apply an update (spec §3.7.5).

    One path on every platform and channel: download the chosen release's
    archive, verify it (SHA-256 integrity + signature authenticity against the
    embedded public key), and stage it. The swap is applied on the next restart
    — use ``/admin/restart`` to do that from the browser. This uniformity is what
    lets stable and prerelease behave identically and channel switches take
    effect on the fly.
    """

    cfg = manager.get_config()
    token = str(cfg.get("github_token") or "") or None
    # The background service owns the cached status the console polls/streams.
    # Staging here happens out-of-band, so we tell the service what we did — both
    # the live download progress and the resulting staged version — otherwise its
    # cache would keep advertising the previously-staged one (§3.7.4).
    service = getattr(manager, "update_service", None)

    mgr = UpdateManager(version_info.version, manager.settings.versions_dir)
    # Already staged this exact release — skip the redundant download + extract
    # and just tell the client to restart (§3.7.5).
    if mgr.staged_tag() == req.tag:
        return _handle_already_staged(req.tag, service)

    release = Release(
        tag=req.tag,
        asset_url=req.asset_url,
        asset_name=req.asset_name,
        sha256_url=req.sha256_url,
        sig_url=req.sig_url,
    )

    staging_dir = _download_and_stage(mgr, release, token, service, req.tag)

    return {
        "staged": True,
        "tag": req.tag,
        "staging": staging_dir,
        "restart_required": True,
    }


@router.put("/admin/updates/import", dependencies=[Depends(require_instructor)])
async def admin_import_update(
    request: Request,
    name: str,
    x_pivot_signature: str = Header(max_length=8192),
    manager=Depends(get_manager),
) -> dict:
    """Stage a release archive uploaded from the browser (offline import, §3.7.6).

    The body is the raw archive, streamed to disk, and the header carries the
    contents of its signature file. It is not a multipart form because FastAPI
    parses those before running dependencies, which would let a caller who isn't
    logged in fill the disk.
    """
    ext = next((e for e in (".zip", ".tar.gz") if name.lower().endswith(e)), None)
    if ext is None:
        raise HTTPException(status_code=400, detail="Choose the release's .zip or .tar.gz file.")

    mgr = UpdateManager(version_info.version, manager.settings.versions_dir)
    mgr.layout.staging.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="import-", dir=mgr.layout.staging))
    try:
        package = work / f"package{ext}"
        received = 0
        with package.open("wb") as fh:
            async for chunk in request.stream():
                received += len(chunk)
                if received > MAX_IMPORT_BYTES:
                    raise HTTPException(status_code=413, detail="The package is too large.")
                await run_in_threadpool(fh.write, chunk)
        try:
            tag = await run_in_threadpool(mgr.import_package, package, x_pivot_signature)
        except (ValueError, OSError, tarfile.TarError, zipfile.BadZipFile) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await run_in_threadpool(shutil.rmtree, work, ignore_errors=True)

    service = getattr(manager, "update_service", None)
    if service is not None:
        service.note_staged(tag)
    older = SemVer.parse(tag) < SemVer.parse(version_info.version)
    return {"staged": True, "tag": tag, "older": older, "restart_required": True}


@router.post("/admin/updates/rollback", dependencies=[Depends(require_instructor)])
def admin_rollback(req: RollbackRequest | None = None, manager=Depends(get_manager)) -> dict:
    """Roll back to a retained version (instant, offline downgrade, §3.7.7).

    Recovery for a bad update without re-downloading: the chosen retained version
    (default: the most recent) is staged and applied on the next restart. This is
    the in-app counterpart to the ``--rollback`` recovery flag. A downgrade may
    cross a DB schema migration; the UI warns before calling this.
    """

    req = req or RollbackRequest()
    mgr = UpdateManager(version_info.version, manager.settings.versions_dir)
    target = req.tag or mgr.previous_version()
    if target is None:
        raise HTTPException(status_code=409, detail="No retained version to roll back to.")
    try:
        mgr.stage_rollback(target)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    # Keep the background service's cached status in step with this out-of-band
    # stage, so the console immediately reports the rollback target as the version
    # awaiting restart rather than a stale one (§3.7.4, §3.7.7).
    service = getattr(manager, "update_service", None)
    if service is not None:
        service.note_staged(target)
    return {"staged": True, "tag": target, "rollback": True, "restart_required": True}


@router.get("/admin/updates/retained", dependencies=[Depends(require_instructor)])
def admin_retained_versions(manager=Depends(get_manager)) -> dict:
    """Versions kept on disk for instant rollback, with their size (§3.7.7).

    Distinct from the older *releases* in the update list: those re-download,
    these are already on disk. Lets the Updates pane show what's stored and how
    much space it uses before deleting it.
    """

    mgr = UpdateManager(version_info.version, manager.settings.versions_dir)
    return {"retained": mgr.retained_details(), "current_version": version_info.version}


@router.delete("/admin/updates/retained/{tag}", dependencies=[Depends(require_instructor)])
def admin_delete_retained(tag: str, manager=Depends(get_manager)) -> dict:
    """Delete a retained version to free disk space (§3.7.7)."""

    mgr = UpdateManager(version_info.version, manager.settings.versions_dir)
    if not mgr.delete_retained(tag):
        raise HTTPException(status_code=404, detail=f"No retained version: {tag}")
    return {"deleted": tag, "retained": mgr.retained_details()}


@router.post("/admin/restart", dependencies=[Depends(require_instructor)])
def admin_restart(
    request: Request,
    background_tasks: BackgroundTasks,
    req: RestartRequest | None = None,
    manager=Depends(get_manager),
) -> dict:
    """Restart the server from the browser (spec §3.7.5).

    Mainly used to apply a staged update without reaching the server console:
    the process stops gracefully and is brought back by its supervisor (systemd)
    or a detached relauncher (packaged exe), which applies any staged update on
    the way back up. Refused while a session is live unless ``force`` is set, so
    trainees are never cut off mid-exercise by accident.
    """


    req = req or RestartRequest()
    if manager.session_active and not req.force:
        raise HTTPException(
            status_code=409,
            detail="A training session is running. End it first, or force the restart.",
        )

    request_restart = getattr(request.app.state, "request_restart", None)
    mode = restart_mode()
    if request_restart is None:
        # No server host wired this up (e.g. dev via TestClient): nothing to do.
        raise HTTPException(
            status_code=503,
            detail="Restart is not available in this run mode.",
        )

    # Stop just after the response is flushed so the browser gets the ack and can
    # switch to its reconnecting state before the socket drops.
    async def _go() -> None:
        await asyncio.sleep(0.4)
        request_restart()

    background_tasks.add_task(_go)


    staged = UpdateManager(version_info.version, manager.settings.versions_dir).staged_tag()
    return {"restarting": True, "mode": mode, "staged": staged}


# --- public status --------------------------------------------------------- #


@router.get("/status")
def status(request: Request, manager=Depends(get_manager)) -> dict:
    """Public health/info endpoint for the login screen and trainee connect."""

    # NOTE (intentional): the display timezone is read from the config store on
    # every call rather than cached on ``SessionManager``. This endpoint is hit
    # once per login screen / connect, not in a hot path, so a single indexed
    # lookup is negligible. A cached copy would have to be kept in step with every
    # writer of ``display_timezone`` (settings update, config import, direct
    # ConfigStore writes) and silently serves a stale zone if one is missed; the
    # database is the single source of truth.
    with manager.db.session() as s:
        tz = ConfigStore(s).display_timezone()
    return {
        "name": "PIVOT",
        "version": version_info.version,
        "git_sha": version_info.git_sha,
        "session_active": manager.session_active,
        "terminals": len(manager.terminals),
        "display_timezone": tz,
    }


# --- helpers --------------------------------------------------------------- #


def _reject_instructor_radio(manager, radio_id: str) -> None:
    """Trainees may only operate their own radio, never an instructor radio."""
    radio = manager.registry.get(radio_id)
    if radio is not None and radio.is_instructor:
        raise HTTPException(status_code=403, detail="instructor radio")


def _attachment(filename: str) -> dict:
    return {"Content-Disposition": f'attachment; filename="{filename}"'}
