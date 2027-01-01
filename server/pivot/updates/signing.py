"""Signature verification for downloaded updates (§3.7.5).

Authenticity for the in-app updater: the release workflow signs every published
asset with **ML-DSA-65** (FIPS 204, post-quantum) and publishes the signature
beside it as ``<asset>.mldsa.sig``. Before staging any download, the app verifies
that signature against the *public* key embedded here — so a tampered or
unofficial build is rejected even if its SHA-256 sidecar matches.

Mint the key with ``python packaging/sign_release.py keygen`` (see RELEASING.md).
``PIVOT_MLDSA_PUBLIC_KEY`` overrides the embedded key at runtime (handy for
staging feeds). With no key at all, verification is disabled — the app then
trusts the SHA-256 check alone.
"""

from __future__ import annotations

import base64
import os

# What the signature file adds to the asset name.
SIGNATURE_SUFFIX = ".mldsa.sig"

# Base64 of the raw 1952-byte ML-DSA-65 public key.
_EMBEDDED_MLDSA_PUBLIC_KEY = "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"


def public_key() -> str:
    """The active public key: the env override, else the embedded one."""
    return os.environ.get("PIVOT_MLDSA_PUBLIC_KEY", "").strip() or _EMBEDDED_MLDSA_PUBLIC_KEY


def is_configured() -> bool:
    """True when a verification key is available (signature checking is wired)."""
    return bool(public_key())


def verify_bytes(data: bytes, signature_b64: str, public_b64: str | None = None) -> bool:
    """Verify a base64 ML-DSA-65 signature of ``data`` against the public key."""
    pub = (public_b64 or public_key()).strip()
    if not pub or not signature_b64:
        return False
    try:
        from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PublicKey

        key = MLDSA65PublicKey.from_public_bytes(base64.b64decode(pub))
        key.verify(base64.b64decode(signature_b64), data)
        return True
    except Exception:  # any failure (bad sig, bad key, missing dep) -> untrusted
        return False


def verify_file(path, signature_b64: str, public_b64: str | None = None) -> bool:
    """Verify the signature of a file's bytes (the downloaded archive)."""
    from pathlib import Path

    return verify_bytes(Path(path).read_bytes(), signature_b64, public_b64)
