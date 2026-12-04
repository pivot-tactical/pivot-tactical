"""Shared pytest fixtures."""

from pathlib import Path

import pytest

from pivot.config import Settings
from pivot.db.database import Database


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # Ambient noise off by default in tests: the broadcaster would otherwise
    # interleave binary noise frames with the JSON the WebSocket tests read. The
    # idle-noise policy itself is covered directly in test_idle_noise.py.
    return Settings(
        data_dir=tmp_path / "data",
        versions_dir=tmp_path / "versions",  # keep rollback/retain tests off cwd
        ambient_noise=False,
    )


@pytest.fixture
def database(settings: Settings) -> Database:
    settings.ensure_dirs()
    db = Database(settings.db_path)
    db.initialise()
    return db


@pytest.fixture(autouse=True)
def _no_real_transcription_worker(monkeypatch):
    """Never start the real Whisper worker from create_app() in tests.

    CI installs only the base deps, so there faster-whisper is absent and the
    worker never starts. On a machine with the `transcription` extra it would
    start, load a Whisper model, and transcribe test audio in the background,
    overwriting transcriptions that tests seed (test_edit_transcription_over_rest
    failed that way). The worker itself is covered by tests that build it
    directly; _maybe_start_transcription is tested by calling it directly.
    """
    monkeypatch.setattr("pivot.api.app._maybe_start_transcription", lambda *a, **k: None)
