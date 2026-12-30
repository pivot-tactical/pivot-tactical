"""Tests for semantic-version ordering (§3.7.3) and time handling (§3.8)."""

from datetime import UTC, datetime

from pivot.core.timebase import (
    format_clock,
    parse_iso_utc,
    resolve_timezone,
    to_iso_utc,
    utc_now,
)
from pivot.version import SemVer


def test_semver_ordering():
    assert SemVer.parse("1.0.0") < SemVer.parse("1.0.1")
    assert SemVer.parse("1.0.0") < SemVer.parse("1.1.0")
    assert SemVer.parse("1.9.0") < SemVer.parse("2.0.0")
    assert SemVer.parse("v1.2.3") == SemVer.parse("1.2.3")


def test_prerelease_dev_versions_order_correctly():
    """Auto-incrementing prerelease builds (1.0.0-dev.N) must order numerically
    and sit below the eventual stable release (§3.7.3)."""
    assert SemVer.parse("1.0.0-dev.41") < SemVer.parse("1.0.0-dev.42")
    assert SemVer.parse("1.0.0-dev.42") < SemVer.parse("1.0.0")
    # Numeric, not lexical: dev.2 < dev.10.
    assert SemVer.parse("1.0.0-dev.2") < SemVer.parse("1.0.0-dev.10")


def test_gen_buildinfo_render_embeds_optional_version():
    import importlib.util
    import pathlib

    path = pathlib.Path(__file__).resolve().parents[2] / "packaging" / "gen_buildinfo.py"
    spec = importlib.util.spec_from_file_location("gen_buildinfo", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    base = mod.render("abc1234", "2026-06-05")
    assert 'GIT_SHA = "abc1234"' in base and "VERSION" not in base

    pre = mod.render("abc1234", "2026-06-05", "1.0.0-dev.42")
    assert 'VERSION = "1.0.0-dev.42"' in pre


def test_bundle_manifest_is_what_offline_import_reads(tmp_path, monkeypatch):
    import importlib.util
    import pathlib

    from pivot.updates import manager

    path = pathlib.Path(__file__).resolve().parents[2] / "packaging" / "gen_buildinfo.py"
    spec = importlib.util.spec_from_file_location("gen_buildinfo", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    monkeypatch.setattr(manager, "default_asset_pattern", lambda: "linux-x86_64")
    monkeypatch.setattr(mod.sys, "platform", "linux")
    mod.write_bundle_manifest(tmp_path, "1.0.0-dev.42")
    assert manager._read_bundle_version(tmp_path) == SemVer.parse("1.0.0-dev.42")


def test_prerelease_sorts_below_release():
    # A pre-release precedes its release (SemVer §11, used by update ordering).
    assert SemVer.parse("1.0.0-rc.1") < SemVer.parse("1.0.0")
    assert SemVer.parse("1.0.0-alpha") < SemVer.parse("1.0.0-beta")
    assert SemVer.parse("1.0.0-alpha.1") < SemVer.parse("1.0.0-alpha.2")


def test_build_metadata_ignored_for_precedence():
    assert not (SemVer.parse("1.0.0+abc") < SemVer.parse("1.0.0+def"))
    assert not (SemVer.parse("1.0.0+def") < SemVer.parse("1.0.0+abc"))


def test_try_parse_returns_none_on_garbage():
    assert SemVer.try_parse("not-a-version") is None
    assert SemVer.try_parse("1.2.3") is not None


def test_utc_roundtrip():
    dt = datetime(2026, 6, 5, 12, 30, 15, tzinfo=UTC)
    assert parse_iso_utc(to_iso_utc(dt)) == dt


def test_naive_datetime_treated_as_utc():
    naive = datetime(2026, 6, 5, 12, 0, 0)
    iso = to_iso_utc(naive)
    assert iso.endswith("+00:00")


def test_clock_formats_in_zone():
    dt = datetime(2026, 6, 5, 12, 0, 0, tzinfo=UTC)
    assert format_clock(dt, "UTC") == "12:00:00"
    # New York is UTC-4 in June (DST).
    assert format_clock(dt, "America/New_York") == "08:00:00"


def test_unknown_timezone_falls_back_to_utc():
    tz = resolve_timezone("Not/AZone")
    assert tz.key == "UTC"


def test_resolve_timezone_value_error_fallback():
    # Empty string triggers ValueError in ZoneInfo
    assert resolve_timezone("").key == "UTC"
    # Absolute path triggers ValueError in ZoneInfo
    assert resolve_timezone("/etc/localtime").key == "UTC"


def test_resolve_timezone_edge_cases_fallback():
    # None triggers TypeError in ZoneInfo
    assert resolve_timezone(None).key == "UTC"
    # Whitespace-only strings trigger ZoneInfoNotFoundError in ZoneInfo
    assert resolve_timezone("   ").key == "UTC"
    assert resolve_timezone("\t\n").key == "UTC"


def test_resolve_timezone_key_error_fallback():
    from unittest.mock import patch
    from zoneinfo import ZoneInfo

    original_zoneinfo = ZoneInfo

    def mock_zoneinfo(name):
        if name == "Some/Zone":
            raise KeyError("Simulated KeyError")
        return original_zoneinfo(name)

    with patch("pivot.core.timebase.ZoneInfo", side_effect=mock_zoneinfo):
        assert resolve_timezone("Some/Zone").key == "UTC"


def test_get_version_info_without_buildinfo(monkeypatch):
    from pivot.version import __version__, get_version_info

    monkeypatch.setattr("pivot.version._read_buildinfo", lambda: None)
    monkeypatch.setattr("pivot.version._discover_git_sha", lambda: "abcdef1")
    info = get_version_info()
    assert info.version == __version__
    assert info.git_sha == "abcdef1"
    assert info.build_date == "dev"


def test_get_version_info_with_buildinfo_no_override(monkeypatch):
    from pivot.version import __version__, get_version_info

    monkeypatch.setattr("pivot.version._read_buildinfo", lambda: ("1234567", "2026-01-01", None))
    info = get_version_info()
    assert info.version == __version__
    assert info.git_sha == "1234567"
    assert info.build_date == "2026-01-01"


def test_get_version_info_with_buildinfo_override(monkeypatch):
    from pivot.version import get_version_info

    monkeypatch.setattr(
        "pivot.version._read_buildinfo", lambda: ("1234567", "2026-01-01", "1.0.0-dev.42")
    )
    info = get_version_info()
    assert info.version == "1.0.0-dev.42"
    assert info.git_sha == "1234567"
    assert info.build_date == "2026-01-01"


def test_pivot_package_root_version_exports():
    import pivot

    assert hasattr(pivot, "__version__")
    assert hasattr(pivot, "version_info")
    assert pivot.__version__ == pivot.version_info.version


def test_resolve_timezone_utc_fallback_exceptions():
    from unittest.mock import patch
    from zoneinfo import ZoneInfoNotFoundError

    with patch("pivot.core.timebase.ZoneInfo", side_effect=ZoneInfoNotFoundError("Missing")):
        assert resolve_timezone("Invalid/Zone") is UTC

    with patch("pivot.core.timebase.ZoneInfo", side_effect=ValueError("Invalid")):
        assert resolve_timezone("Invalid/Zone") is UTC

    with patch("pivot.core.timebase.ZoneInfo", side_effect=KeyError("Missing")):
        assert resolve_timezone("Invalid/Zone") is UTC

    with patch("pivot.core.timebase.ZoneInfo", side_effect=TypeError("Invalid type")):
        assert resolve_timezone("Invalid/Zone") is UTC


def test_utc_now():
    now = utc_now()
    assert now.tzinfo == UTC


def test_parse_iso_utc_naive_string():
    dt = parse_iso_utc("2026-06-05T12:00:00")
    assert dt.tzinfo == UTC
    assert dt == datetime(2026, 6, 5, 12, 0, 0, tzinfo=UTC)


def test_format_clock_naive_datetime():
    dt = datetime(2026, 6, 5, 12, 0, 0)
    assert format_clock(dt, "UTC") == "12:00:00"
