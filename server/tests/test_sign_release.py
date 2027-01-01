"""Tests for the release signing tool (spec §3.7.5)."""

import importlib.util
import pathlib

import pytest

from pivot.updates import signing


@pytest.fixture(scope="module")
def sr():
    path = pathlib.Path(__file__).resolve().parents[2] / "packaging" / "sign_release.py"
    spec = importlib.util.spec_from_file_location("sign_release", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def asset(tmp_path):
    f = tmp_path / "PIVOT-Tactical-win64.zip"
    f.write_bytes(b"\x00\x01bundle\xff")
    return f


def _sign_env(monkeypatch, private="", embedded=""):
    monkeypatch.setenv("PIVOT_MLDSA_PRIVATE_KEY", private)
    monkeypatch.setattr(signing, "_EMBEDDED_MLDSA_PUBLIC_KEY", embedded)


def test_sign_writes_one_file_and_the_app_accepts_it(sr, asset, monkeypatch):
    priv, pub = sr.generate_keypair()
    _sign_env(monkeypatch, priv, embedded=pub)

    assert sr.main(["sign", "--file", str(asset)]) == 0

    sig = asset.with_name(asset.name + ".mldsa.sig")
    assert sorted(asset.parent.iterdir()) == [asset, sig]
    assert signing.verify_file(asset, sig.read_text(), pub)


def test_sign_refuses_a_key_the_app_would_reject(sr, asset, monkeypatch):
    _, embedded = sr.generate_keypair()
    other, _ = sr.generate_keypair()
    _sign_env(monkeypatch, other, embedded=embedded)
    with pytest.raises(SystemExit, match="doesn't match"):
        sr.main(["sign", "--file", str(asset)])
    assert list(asset.parent.iterdir()) == [asset]


def test_sign_needs_a_key(sr, asset, monkeypatch):
    _sign_env(monkeypatch)
    with pytest.raises(SystemExit, match="is not set"):
        sr.main(["sign", "--file", str(asset)])


def test_keygen_prints_a_matching_pair(sr, capsys):
    assert sr.main(["keygen"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert sr.public_key_for(lines[1]) == lines[-1]
