"""Tests for the signing functionality in pivot.updates.signing."""

import base64
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

from pivot.updates.signing import (
    _EMBEDDED_MLDSA_PUBLIC_KEY,
    is_configured,
    public_key,
    verify_bytes,
    verify_file,
)


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def test_verify_file_delegates(tmp_path, monkeypatch):
    """verify_file should read the file and pass its contents to verify_bytes."""
    test_file = tmp_path / "test_update.zip"
    test_file.write_bytes(b"file_content")

    # Mock verify_bytes to simply check its arguments
    def mock_verify_bytes(data, signature_b64, public_b64=None):
        assert data == b"file_content"
        assert signature_b64 == "test_sig"
        assert public_b64 == "test_pub"
        return True

    monkeypatch.setattr("pivot.updates.signing.verify_bytes", mock_verify_bytes)

    assert verify_file(test_file, "test_sig", "test_pub") is True


def test_verify_file_propagates_false(tmp_path, monkeypatch):
    """verify_file should return False if verify_bytes returns False."""
    test_file = tmp_path / "test_update.zip"
    test_file.write_bytes(b"bad_content")

    def mock_verify_bytes(data, signature_b64, public_b64=None):
        return False

    monkeypatch.setattr("pivot.updates.signing.verify_bytes", mock_verify_bytes)

    assert verify_file(test_file, "bad_sig") is False


def test_public_key_default(monkeypatch):
    """If no environment variable is set, it should return the embedded key."""
    monkeypatch.delenv("PIVOT_MLDSA_PUBLIC_KEY", raising=False)
    assert public_key() == _EMBEDDED_MLDSA_PUBLIC_KEY


def test_public_key_env_override(monkeypatch):
    """If the environment variable is set, it should be used (and stripped)."""
    monkeypatch.setenv("PIVOT_MLDSA_PUBLIC_KEY", "  custom_env_key  ")
    assert public_key() == "custom_env_key"


def test_public_key_empty_env(monkeypatch):
    """If the environment variable is empty or only whitespace, it should fall back to the embedded key."""
    monkeypatch.setenv("PIVOT_MLDSA_PUBLIC_KEY", "   ")
    assert public_key() == _EMBEDDED_MLDSA_PUBLIC_KEY


def test_verify_bytes_empty_signature():
    """An empty signature string should immediately return False."""
    assert verify_bytes(b"data", "") is False


def test_verify_bytes_exception(monkeypatch):
    """An exception during verification (e.g., missing dep) returns False."""
    import builtins

    real_import = builtins.__import__

    def mock_import(name, *args, **kwargs):
        if name == "cryptography.hazmat.primitives.asymmetric.mldsa":
            raise ImportError("Mock missing dependency")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", mock_import)

    # Ensure the inputs bypass the initial empty-check so it reaches the try block
    assert verify_bytes(b"data", "sig_b64", "pub_b64") is False


def test_verify_bytes_empty_public_key():
    """A whitespace-only public key string should evaluate to empty after strip and return False."""
    assert verify_bytes(b"data", "some_signature", "   ") is False


def test_is_configured_true():
    """is_configured should be True when public_key returns a truthy value."""
    with patch("pivot.updates.signing.public_key", return_value="some_key"):
        assert is_configured() is True


def test_is_configured_false():
    """is_configured should be False when public_key returns an empty string."""
    with patch("pivot.updates.signing.public_key", return_value=""):
        assert is_configured() is False


def test_verify_bytes_valid():
    private_key = MLDSA65PrivateKey.generate()
    public_key = private_key.public_key()
    data = b"hello world"
    sig = private_key.sign(data)

    sig_b64 = base64.b64encode(sig).decode("utf-8")
    pub_b64 = base64.b64encode(public_key.public_bytes_raw()).decode("utf-8")

    assert verify_bytes(data, sig_b64, pub_b64) is True


def test_verify_bytes_invalid():
    private_key = MLDSA65PrivateKey.generate()
    public_key = private_key.public_key()
    data = b"hello world"
    sig = private_key.sign(data)

    # modify data
    sig_b64 = base64.b64encode(sig).decode("utf-8")
    pub_b64 = base64.b64encode(public_key.public_bytes_raw()).decode("utf-8")

    assert verify_bytes(b"hello world modified", sig_b64, pub_b64) is False


def test_verify_bytes_missing_crypto():
    import sys

    private_key = MLDSA65PrivateKey.generate()
    public_key = private_key.public_key()
    data = b"hello world"
    sig = private_key.sign(data)

    sig_b64 = base64.b64encode(sig).decode("utf-8")
    pub_b64 = base64.b64encode(public_key.public_bytes_raw()).decode("utf-8")

    original_module = sys.modules.get("cryptography.hazmat.primitives.asymmetric.mldsa")
    sys.modules["cryptography.hazmat.primitives.asymmetric.mldsa"] = None
    try:
        assert verify_bytes(data, sig_b64, pub_b64) is False
    finally:
        if original_module is not None:
            sys.modules["cryptography.hazmat.primitives.asymmetric.mldsa"] = original_module
        else:
            del sys.modules["cryptography.hazmat.primitives.asymmetric.mldsa"]


def test_verify_bytes_invalid_base64():
    private_key = MLDSA65PrivateKey.generate()
    public_key = private_key.public_key()
    data = b"hello world"
    pub_b64 = base64.b64encode(public_key.public_bytes_raw()).decode("utf-8")

    assert verify_bytes(data, "not-base-64!", pub_b64) is False


def test_verify_bytes_invalid_key_length():
    private_key = MLDSA65PrivateKey.generate()
    data = b"hello world"
    sig = private_key.sign(data)
    sig_b64 = base64.b64encode(sig).decode("utf-8")

    assert verify_bytes(data, sig_b64, base64.b64encode(b"too_short").decode("utf-8")) is False


def test_verify_file_real(tmp_path):
    private_key = MLDSA65PrivateKey.generate()
    public_key = private_key.public_key()
    data = b"file contents"
    sig = private_key.sign(data)

    sig_b64 = base64.b64encode(sig).decode("utf-8")
    pub_b64 = base64.b64encode(public_key.public_bytes_raw()).decode("utf-8")

    f = tmp_path / "update.zip"
    f.write_bytes(data)

    assert verify_file(f, sig_b64, pub_b64) is True


def test_verify_file_real_invalid(tmp_path):
    private_key = MLDSA65PrivateKey.generate()
    public_key = private_key.public_key()
    data = b"file contents"
    sig = private_key.sign(data)

    sig_b64 = base64.b64encode(sig).decode("utf-8")
    pub_b64 = base64.b64encode(public_key.public_bytes_raw()).decode("utf-8")

    f = tmp_path / "update.zip"
    f.write_bytes(b"tampered contents")

    assert verify_file(f, sig_b64, pub_b64) is False


def test_another_key_or_an_ed25519_signature_is_rejected(monkeypatch):
    """Ed25519 signed releases up to v1.1.5; it must not be accepted any more."""
    key, other, old = (
        MLDSA65PrivateKey.generate(),
        MLDSA65PrivateKey.generate(),
        Ed25519PrivateKey.generate(),
    )
    monkeypatch.setenv("PIVOT_MLDSA_PUBLIC_KEY", _b64(key.public_key().public_bytes_raw()))

    assert verify_bytes(b"data", _b64(key.sign(b"data"))) is True
    assert verify_bytes(b"data", _b64(other.sign(b"data"))) is False
    old_sig, old_pub = _b64(old.sign(b"data")), _b64(old.public_key().public_bytes_raw())
    assert verify_bytes(b"data", old_sig) is False
    assert verify_bytes(b"data", old_sig, old_pub) is False


def test_embedded_mldsa_key_is_empty_or_well_formed():
    """Catches a bad paste: a malformed key would make every update fail."""
    if _EMBEDDED_MLDSA_PUBLIC_KEY:
        assert len(base64.b64decode(_EMBEDDED_MLDSA_PUBLIC_KEY, validate=True)) == 1952
