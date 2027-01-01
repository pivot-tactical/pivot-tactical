"""Sign release assets for the in-app updater (spec §3.7).

``sign`` writes ``<asset>.mldsa.sig``, the base64 ML-DSA-65 (FIPS 204) signature
the app checks against its embedded public key before it installs anything.

It runs in the release workflow only: the private key is a repository secret and
never leaves CI, and only the public half ships in the app.

    # one-off, locally: mint a key pair (store the private half as a CI secret)
    python packaging/sign_release.py keygen

    # in CI, for every published asset:
    PIVOT_MLDSA_PRIVATE_KEY=... \
        python packaging/sign_release.py sign --file PIVOT-Tactical-win64.zip
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey


def _load_private(private_b64: str) -> MLDSA65PrivateKey:
    return MLDSA65PrivateKey.from_seed_bytes(base64.b64decode(private_b64))


def generate_keypair() -> tuple[str, str]:
    """Mint an ML-DSA-65 key pair as ``(private_b64, public_b64)``.

    The private half is the 32-byte seed; the public half is the raw 1952 bytes.
    """
    priv = base64.b64encode(MLDSA65PrivateKey.generate().private_bytes_raw()).decode()
    return priv, public_key_for(priv)


def public_key_for(private_b64: str) -> str:
    """Derive the base64 public key from a base64 private seed."""
    return base64.b64encode(_load_private(private_b64).public_key().public_bytes_raw()).decode()


def sign_file(path: Path, private_b64: str) -> str:
    """Return the base64 ML-DSA-65 signature of a file's bytes."""
    return base64.b64encode(_load_private(private_b64).sign(Path(path).read_bytes())).decode()


def _sign_asset(target: Path) -> int:
    from pivot.updates import signing

    private = os.environ.get("PIVOT_MLDSA_PRIVATE_KEY", "").strip()
    if not private:
        sys.exit("PIVOT_MLDSA_PRIVATE_KEY is not set (the base64 ML-DSA-65 private key)")
    if not target.is_file():
        sys.exit(f"file not found: {target}")

    # Installed apps refuse anything the embedded key can't verify, so a release
    # signed with the wrong key must not get out.
    embedded = signing._EMBEDDED_MLDSA_PUBLIC_KEY
    if embedded and public_key_for(private) != embedded:
        sys.exit("PIVOT_MLDSA_PRIVATE_KEY doesn't match the public key in signing.py")

    out = target.with_name(target.name + signing.SIGNATURE_SUFFIX)
    out.write_text(sign_file(target, private))
    print(f"wrote {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sign_release")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("keygen", help="mint a new ML-DSA-65 key pair")
    sg = sub.add_parser("sign", help="write the signature file for an asset")
    sg.add_argument("--file", required=True, type=Path, help="asset to sign")
    args = p.parse_args(argv)

    if args.cmd == "sign":
        return _sign_asset(args.file)

    priv, pub = generate_keypair()
    print("PIVOT_MLDSA_PRIVATE_KEY (store as a CI secret, never commit):")
    print(priv)
    print("\nPublic key (_EMBEDDED_MLDSA_PUBLIC_KEY in server/pivot/updates/signing.py):")
    print(pub)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
