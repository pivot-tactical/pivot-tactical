"""FastAPI application factory (spec §2.3, §6).

Builds the ASGI app, initialises the SQLite database and the live
:class:`~pivot.runtime.manager.SessionManager`, mounts the REST + WebSocket
routers, and serves the built React frontend so trainees reach the UI at
``http://[server-ip]:8080`` (spec §2.1).
"""

import importlib.util
import os
import sys
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from pivot.api import rest, ws
from pivot.auth import AuthService
from pivot.config import Settings
from pivot.config import settings as default_settings
from pivot.db.database import init_database
from pivot.runtime.manager import SessionManager
from pivot.version import version_info


def _maybe_start_transcription(manager: SessionManager, cfg: Settings):
    """Start the async transcription worker if faster-whisper is installed.

    Returns the worker (already started and wired to the manager) or None. The
    worker broadcasts ``transcription_updated`` via ``manager.notify_transcription``
    so the instructor's live log fills in transcripts as they complete (§3.5.2).
    """
    if importlib.util.find_spec("faster_whisper") is None:
        return None
    from pivot.transcription.worker import TranscriptionWorker

    worker = TranscriptionWorker(manager.db, cfg)
    worker.on_complete = manager.notify_transcription
    manager.transcription_worker = worker
    worker.start()
    return worker


def _start_update_service(manager: SessionManager, cfg: Settings):
    """Create, wire and start the background update service (§3.7).

    Reads config live each cycle, gates auto-update on session state, and pushes
    status changes to the instructor console over the live feed.
    """
    from pivot.updates import github
    from pivot.updates.service import UpdateService

    def config_provider() -> dict:
        return manager.get_config()

    # Late-bind the fetch through the module so test monkeypatches and any
    # future hot-swap of the network layer are honoured at call time.
    def fetch_releases(repo: str, token: str | None = None) -> list[dict]:
        return github.fetch_releases(repo, token)

    service = UpdateService(
        version=version_info.version,
        versions_dir=cfg.versions_dir,
        config_provider=config_provider,
        session_active=lambda: manager.session_active,
        releases_provider=fetch_releases,
        updater_kind=lambda: "staged",
        on_change=lambda snap: manager.broadcast("update_status", snap),
    )
    manager.update_service = service
    service.start()
    return service


def _setup_app_state(app: FastAPI, cfg: Settings, manager: SessionManager | None = None) -> None:
    """Initialize app state variables, database, auth, and reconcile orphan transcriptions."""
    import asyncio

    if manager is not None:
        app.state.db = manager.db
        app.state.manager = manager
    else:
        db = init_database(cfg)
        app.state.db = db
        app.state.manager = SessionManager(db, cfg)
    app.state.settings = cfg
    # Record the running loop so cross-thread broadcasts marshal correctly.
    app.state.manager.loop = asyncio.get_running_loop()
    app.state.audio_router = None  # set by the audio plane when available

    # Instructor authentication: seed the default password on first run.
    app.state.auth = AuthService(app.state.manager.db)
    app.state.auth.ensure_default()

    # Reconcile any events stuck on "transcribing…" with no recording on
    # disk (e.g. logged before audio capture) so they show a terminal state.
    from pivot.db import repository as repo

    with app.state.manager.db.session() as s:
        repo.reconcile_orphan_transcriptions(s, cfg.recordings_dir)


def _start_noise_broadcaster(manager: SessionManager, cfg: Settings):
    """Start continuous ambient band noise worker if enabled."""
    if not getattr(cfg, "ambient_noise", True):
        return None
    from pivot.audio.noise_stream import NoiseBroadcaster

    noise = NoiseBroadcaster(manager)
    noise.start()
    return noise


def frontend_dist_dir() -> Path | None:
    """Locate the built frontend (``vite build`` output), if present.

    Checks an explicit override, the PyInstaller bundle location, and the repo
    layout. Returns None during pure-backend development (API still works).
    """
    candidates = []
    env = os.environ.get("PIVOT_FRONTEND_DIST")
    if env:
        candidates.append(Path(env))
    # PyInstaller bundle: --add-data places the build at the bundle root
    # (sys._MEIPASS) under 'frontend_dist'. Covers both --onedir and --onefile.
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "frontend_dist")
    candidates.append(Path(__file__).resolve().parent.parent / "frontend_dist")
    # Repo layout: server/pivot/api/app.py -> repo/frontend/dist
    candidates.append(Path(__file__).resolve().parents[3] / "frontend" / "dist")
    for c in candidates:
        if c and c.is_dir() and (c / "index.html").exists():
            return c
    return None


@asynccontextmanager
async def _app_lifespan(app: FastAPI, cfg: Settings, manager: SessionManager | None = None):
    _setup_app_state(app, cfg, manager)

    # Async transcription worker — only started if faster-whisper is present
    # (the live event log still works without it; transcripts stay pending).
    worker = _maybe_start_transcription(app.state.manager, cfg)
    app.state.transcription_worker = worker

    # Background update service: always-on async checks + session-gated
    # auto-update (§3.7). Broadcasts status changes to the instructor UI.
    update_service = _start_update_service(app.state.manager, cfg)
    app.state.update_service = update_service

    # Continuous ambient band noise ("hash") on tuned channels (§3.2.2):
    # a real-time task streams the per-frequency noise floor to idle
    # listeners so an open channel hisses until someone keys up. Optional
    # (PIVOT_AMBIENT_NOISE=0 for a silent-when-idle net).
    noise = _start_noise_broadcaster(app.state.manager, cfg)
    app.state.noise_broadcaster = noise
    try:
        yield
    finally:
        if worker is not None:
            worker.stop()
        if update_service is not None:
            update_service.stop()
        if noise is not None:
            await noise.stop()


def _create_app_lifespan(
    cfg: Settings, manager: SessionManager | None = None
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    import functools

    return functools.partial(_app_lifespan, cfg=cfg, manager=manager)  # type: ignore


def create_app(
    settings: Settings | None = None,
    manager: SessionManager | None = None,
    force_https: bool = False,
) -> FastAPI:
    """Build the app. A shared ``manager`` may be supplied (e.g. by the CLI
    entry point) so the caller and the server operate on the same live state."""
    cfg = settings or default_settings

    app = FastAPI(
        title="PIVOT — Procedural Interactive Voice Operations Trainer",
        version=version_info.version,
        lifespan=_create_app_lifespan(cfg, manager),
    )

    if force_https:
        from fastapi.middleware.httpsredirect import HTTPSRedirectMiddleware

        app.add_middleware(HTTPSRedirectMiddleware)

    # LAN-only deployment: same-origin frontend, but allow LAN origins for dev.
    # To restrict CORS safely, allow localhost and common private IP ranges.
    # We dynamically allow the origin if it matches the server's own address
    # or typical local/LAN addresses, rather than a global wildcard.
    # PIVOT is a self-hosted LAN tool, so we allow local origins.

    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from pivot.api.ws import _ALLOW_ORIGIN_REGEX_STR, _ALLOW_ORIGINS

    # Restrict CORS origins strictly to local development addresses and RFC1918 private LAN ranges
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_ALLOW_ORIGINS,
        allow_origin_regex=_ALLOW_ORIGIN_REGEX_STR,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )
    # Safely update client IP from X-Forwarded-For when behind local reverse proxies/load balancers.
    # Not in TLS mode (force_https): there the server listens on loopback behind
    # the plain TCP redirector (runtime/redirect.py), so *every* LAN client
    # arrives from 127.0.0.1 and its own X-Forwarded-For would be trusted —
    # letting any client pick its rate-limit key and brute-force the login.
    trusted_hosts = (
        [] if force_https else [p.strip() for p in cfg.trusted_proxies.split(",") if p.strip()]
    )
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=trusted_hosts)

    app.include_router(rest.router)
    app.include_router(ws.router)

    _mount_frontend(app)
    return app


def _mount_frontend(app: FastAPI) -> None:
    dist = frontend_dist_dir()
    if dist is None:
        return

    # Serve hashed assets, with an index.html fallback for SPA client routes.
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/")
    def _index() -> FileResponse:
        return FileResponse(dist / "index.html")

    @app.get("/{path:path}")
    def _spa(path: str) -> FileResponse:
        target = (dist / path).resolve()
        if not target.is_relative_to(dist.resolve()):
            return FileResponse(dist / "index.html")
        if target.is_file():
            return FileResponse(target)
        return FileResponse(dist / "index.html")
