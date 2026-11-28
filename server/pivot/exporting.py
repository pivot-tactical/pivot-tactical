"""Session export: plain text, CSV, and full ZIP (spec §3.6.4).

* **Text** — a timestamped transcript, one line per event.
* **CSV** — every event field.
* **ZIP** — the text + CSV logs plus all WAV recordings for the session.

Timestamps are presented in the configured display timezone (§3.8) while the
stored values remain UTC.
"""

import csv
import io
import zipfile
from pathlib import Path, PureWindowsPath

from pivot.audio.recording import UnsafeRecordingPath, recording_path, session_dir_name
from pivot.core.timebase import format_clock, parse_iso_utc
from pivot.db.config_store import ConfigStore
from pivot.db.database import Database
from pivot.db.repository import get_session, list_events

_CSV_FIELDS = [
    "event_id",
    "session_id",
    "trainee_name",
    "frequency",
    "band_region",
    "tx_mode",
    "audibility",
    "sync_status",
    "timestamp_start",
    "duration_ms",
    "audio_path",
    "transcription",
    "transcription_confidence",
    "transcription_status",
    "transcription_edited",
    "transcription_original",
]


def _events_and_tz(db: Database, session_id: str):
    with db.session() as s:
        tz = ConfigStore(s).display_timezone()
        session = get_session(s, session_id)
        events = [e.to_dict() for e in list_events(s, session_id)]
        name = session.name if session else session_id
        started_at = session.started_at if session else ""
    return name, events, tz, started_at


def export_text(
    db: Database,
    session_id: str,
    name: str | None = None,
    events: list | None = None,
    tz: str | None = None,
) -> str:
    if events is None or name is None or tz is None:
        name, events, tz, _ = _events_and_tz(db, session_id)

    lines = [f"PIVOT session transcript — {name}", f"Display timezone: {tz}", ""]
    for e in events:
        try:
            clock = format_clock(parse_iso_utc(e["timestamp_start"]), tz)
        except (ValueError, TypeError):
            clock = "00:00:00"
        mode = "CYPHER" if e["tx_mode"] == "Cypher" else "PLAIN"
        text = e["transcription"] or "(no transcription)"
        # Flag hand-corrected transcripts so a reviewer knows the line was edited
        # away from the machine transcription (§3.5.3).
        edited = " [edited]" if e.get("transcription_edited") else ""
        lines.append(
            f"[{clock}] {e['trainee_name']} {e['frequency']} ({e['band_region']}, {mode}, "
            f"{e['audibility']}): {text}{edited}"
        )
    return "\n".join(lines) + "\n"


# Leading characters a spreadsheet (Excel, LibreOffice, Sheets) treats as the
# start of a formula when it opens a CSV.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value):
    """Neutralise spreadsheet formula injection in a CSV cell.

    Trainee callsigns (unauthenticated input) and transcripts end up in this
    export, which the instructor opens in a spreadsheet; a callsign such as
    ``=HYPERLINK(...)`` would otherwise run as a formula there. Prefixing a
    single quote makes the cell plain text. Non-strings are left untouched.
    """
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def export_csv(db: Database, session_id: str, events: list | None = None) -> str:
    if events is None:
        _, events, _, _ = _events_and_tz(db, session_id)

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for e in events:
        writer.writerow({k: _csv_safe(v) for k, v in e.items()})
    return buf.getvalue()


def export_zip(db: Database, settings, session_id: str) -> bytes:
    """Full session ZIP: logs + every WAV recording (§3.6.4, acceptance #21)."""
    name, events, tz, started_at = _events_and_tz(db, session_id)
    text = export_text(db, session_id, name=name, events=events, tz=tz)
    csv_data = export_csv(db, session_id, events=events)

    # Name the archive's top folder for humans (same convention as the on-disk
    # recording folders) so an unzipped export is browsable without the app.
    root = session_dir_name(name, started_at)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{root}/transcript.txt", text)
        zf.writestr(f"{root}/events.csv", csv_data)
        base_dir = Path(settings.recordings_dir).resolve()
        for e in events:
            if not e.get("audio_path"):
                continue
            try:
                wav_path = recording_path(base_dir, e["audio_path"])
            except UnsafeRecordingPath:
                continue
            if wav_path.is_file():
                filename = PureWindowsPath(wav_path.name).name
                zf.write(wav_path, arcname=f"{root}/recordings/{filename}")
    return buf.getvalue()
