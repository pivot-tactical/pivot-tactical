"""Pydantic request/response models for the REST + WS API (spec §6)."""

import urllib.parse  # Used in ApplyUpdateRequest.validate_github_url

from pydantic import BaseModel, Field, field_validator

from pivot.core.crypto import RadioMode


def _reject_path_separators(v: str | None) -> str | None:
    """Reject a filename-like value (release tag, asset name) containing a path."""
    if not v:
        return v
    if "/" in v or "\\" in v or ".." in v:
        raise ValueError("must be a valid filename without path separators")
    return v


class LoginRequest(BaseModel):
    # Trainees send a callsign; instructors send role="instructor" + password.
    name: str | None = Field(default=None, max_length=32)
    role: str = "trainee"  # "trainee" | "instructor"
    password: str | None = None
    trainee_id: str | None = None  # browser-generated UUID; created if absent


class LoginResponse(BaseModel):
    role: str
    token: str | None = None  # instructor bearer token
    must_change_password: bool = False  # true while the default password is in use
    # Trainee radio fields (absent for instructors):
    trainee_id: str | None = None
    radio_id: str | None = None
    name: str | None = None  # callsign, and the label of the terminal's radio
    frequency: str | None = None
    frequency_hz: float | None = None
    mode: str | None = None


class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=4, max_length=128)


class TuneRequest(BaseModel):
    radio_id: str
    frequency: str  # human frequency, e.g. "14.250 MHz" or "145.5"


class ModeRequest(BaseModel):
    radio_id: str
    mode: RadioMode


class RadioResponse(BaseModel):
    radio_id: str
    name: str
    is_instructor: bool
    frequency: str
    frequency_hz: float
    band_region: str
    mode: str
    status: str
    rx_noise: bool = True


class SessionResponse(BaseModel):
    id: str
    name: str
    started_at: str
    ended_at: str | None = None
    event_count: int | None = None


class StartSessionRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)


class ApplyUpdateRequest(BaseModel):
    """Instructor-initiated update apply (§3.7.5)."""

    tag: str
    asset_url: str
    sha256_url: str = ""
    sig_url: str = ""
    asset_name: str

    @field_validator("tag", "asset_name")
    @classmethod
    def validate_filename(cls, v: str) -> str:
        return _reject_path_separators(v)

    @field_validator("asset_url", "sha256_url", "sig_url")
    @classmethod
    def validate_github_url(cls, v: str) -> str:
        if not v:
            return v
        parsed = urllib.parse.urlparse(v)
        if parsed.scheme != "https":
            raise ValueError("must be an https URL")
        hostname = parsed.hostname or ""
        allowed = ("github.com", "api.github.com", "objects.githubusercontent.com")
        if hostname not in allowed:
            raise ValueError("URL must point to GitHub")
        if parsed.netloc != hostname:
            raise ValueError("URL contains invalid components (e.g. credentials, ports)")
        return v


class RollbackRequest(BaseModel):
    """Instructor-initiated rollback to a retained version (§3.7.7).

    ``tag`` selects which retained version; omitted rolls back to the most
    recent one.
    """

    tag: str | None = None

    @field_validator("tag")
    @classmethod
    def validate_filename(cls, v: str | None) -> str | None:
        return _reject_path_separators(v)


class RestartRequest(BaseModel):
    """Instructor-initiated server restart (§3.7.5).

    ``force`` overrides the guard that refuses to restart while a training
    session is live (so a staged update is not applied out from under trainees).
    """

    force: bool = False


class NetScenarioRequest(BaseModel):
    """Per-net override set from an instructor radio panel (§3.1.5). Only the
    fields present change; an override back at defaults is cleared.
    ``interference`` is 0 at the channel's natural baseline, positive to
    degrade the net, negative to clean it up below baseline."""

    frequency_hz: float
    interference: float | None = Field(default=None, ge=-1.0, le=1.0)
    jammed: bool | None = None


class TranscriptionEditRequest(BaseModel):
    """Instructor's manual transcript correction for one event (§3.5.3).

    ``text`` is the corrected transcript; an empty string clears it. Radio
    transmissions are short, so a generous cap guards against pathological input
    without getting in the way.
    """

    text: str = Field(max_length=4096)


class ScenarioRequest(BaseModel):
    """Instructor scenario controls (§3.1.5). All fields optional; set what you
    want to change in one call."""

    crypto_enabled: bool | None = None
    jamming_on: list[list[float]] | None = None  # [[low_hz, high_hz], ...]
    noise_burst: list[float] | None = None  # [low_hz, high_hz]
    net_scenario: NetScenarioRequest | None = None  # per-net interference/jam
    curve: list[dict] | None = None  # noise-vs-frequency anchors
    display_timezone: str | None = None
    kick_trainee_id: str | None = None
