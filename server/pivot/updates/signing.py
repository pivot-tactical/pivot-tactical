"""Signature verification for downloaded updates (§3.7.5).

Authenticity for the in-app updater: the release workflow signs every published
asset and publishes the signature beside it. Before staging any download, the app
verifies that signature against the *public* key embedded here — so a tampered or
unofficial build is rejected even if its SHA-256 sidecar matches.

Two schemes, told apart by the length of the public key:

* **ML-DSA-65** (FIPS 204, post-quantum), in ``<asset>.mldsa.sig``. Once
  ``_EMBEDDED_MLDSA_PUBLIC_KEY`` is set this is the only scheme accepted.
* **Ed25519**, in ``<asset>.sig``. NIST deprecated it in December 2026 and
  disallows new signatures after 2027. It is used only while the ML-DSA key is
  empty; releases keep carrying it so installs from before the switch can update.

Mint the ML-DSA key with ``python packaging/sign_appcast.py keygen`` (see
RELEASING.md). ``PIVOT_MLDSA_PUBLIC_KEY`` and ``PIVOT_EDDSA_PUBLIC_KEY`` override
the embedded keys at runtime (handy for staging feeds). With no key at all,
verification is disabled — the app then trusts the SHA-256 check alone.
"""

from __future__ import annotations

import base64
import os

# Base64 of the raw 1952-byte ML-DSA-65 public key. Empty until the project key
# is minted; setting it switches the updater to ML-DSA only.
_EMBEDDED_MLDSA_PUBLIC_KEY = ""

# Base64 of the raw 32-byte Ed25519 public key (the scheme being retired).
_EMBEDDED_PUBLIC_KEY = "i6e2oZpNHyoI5v7mAUA36tYBku354FlLjXZt5Hbyvoc="

_ED25519_KEY_BYTES = 32
_MLDSA65_KEY_BYTES = 1952


def _mldsa_public_key() -> str:
    return os.environ.get("PIVOT_MLDSA_PUBLIC_KEY", "").strip() or _EMBEDDED_MLDSA_PUBLIC_KEY


def public_key() -> str:
    """The active public key: ML-DSA when there is one, else Ed25519.

    For each scheme the env override wins over the embedded constant.
    """
    return (
        _mldsa_public_key()
        or os.environ.get("PIVOT_EDDSA_PUBLIC_KEY", "").strip()
        or _EMBEDDED_PUBLIC_KEY
    )


def signature_suffix() -> str:
    """What the active scheme's signature file adds to the asset name."""
    return ".mldsa.sig" if _mldsa_public_key() else ".sig"


def is_configured() -> bool:
    """True when a verification key is available (signature checking is wired)."""
    return bool(public_key())


def verify_bytes(data: bytes, signature_b64: str, public_b64: str | None = None) -> bool:
    """Verify a base64 signature of ``data`` against the public key.

    The key alone decides the scheme, so a signature can't choose a weaker one.
    """
    pub = (public_b64 or public_key()).strip()
    if not pub or not signature_b64:
        return False
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PublicKey

        raw = base64.b64decode(pub)
        key: Ed25519PublicKey | MLDSA65PublicKey
        if len(raw) == _MLDSA65_KEY_BYTES:
            key = MLDSA65PublicKey.from_public_bytes(raw)
        elif len(raw) == _ED25519_KEY_BYTES:
            key = Ed25519PublicKey.from_public_bytes(raw)
        else:
            return False
        key.verify(base64.b64decode(signature_b64), data)
        return True
    except Exception:  # any failure (bad sig, bad key, missing dep) -> untrusted
        return False


def verify_file(path, signature_b64: str, public_b64: str | None = None) -> bool:
    """Verify the signature of a file's bytes (the downloaded archive)."""
    from pathlib import Path

    return verify_bytes(Path(path).read_bytes(), signature_b64, public_b64)
