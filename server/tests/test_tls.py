"""Self-signed TLS for the secure context requirement (mic capture over the LAN)."""

from __future__ import annotations

import ipaddress
import os
import socket
import ssl
import stat
import threading
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import mldsa, rsa

from pivot.runtime import tls
from pivot.runtime.tls import ensure_certs


def _saved_ips(cert_path) -> set:
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return set(san.get_values_for_type(x509.IPAddress))


def test_ensure_cert_generates_and_covers_the_lan_ip(tmp_path):
    pairs = ensure_certs(tmp_path / "tls", "192.168.1.50")
    assert pairs
    for cert_path, key_path in pairs:
        assert cert_path.exists() and key_path.exists()

        ips = _saved_ips(cert_path)
        assert ipaddress.ip_address("192.168.1.50") in ips
        assert ipaddress.ip_address("127.0.0.1") in ips


def test_ensure_cert_reuses_existing_cert_for_same_ip(tmp_path):
    tls_dir = tmp_path / "tls"
    first = ensure_certs(tls_dir, "192.168.1.50")
    before = [cert.read_bytes() for cert, _ in first]
    second = ensure_certs(tls_dir, "192.168.1.50")

    assert first == second
    assert before == [cert.read_bytes() for cert, _ in second]  # not regenerated


def test_ensure_cert_regenerates_when_the_lan_ip_changes(tmp_path):
    tls_dir = tmp_path / "tls"
    first = ensure_certs(tls_dir, "192.168.1.50")
    before = [cert.read_bytes() for cert, _ in first]

    second = ensure_certs(tls_dir, "10.0.0.7")

    for old, (cert, _) in zip(before, second, strict=True):
        assert old != cert.read_bytes()  # a fresh cert was minted for the new address
        ips = _saved_ips(cert)
        assert ipaddress.ip_address("10.0.0.7") in ips
        assert ipaddress.ip_address("192.168.1.50") not in ips


def test_ensure_cert_returns_nothing_when_dir_cannot_be_created(tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory")  # mkdir(tls_dir) must fail under this

    assert ensure_certs(blocker / "tls", "192.168.1.50") == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")
def test_private_key_is_never_readable_by_other_users(tmp_path, monkeypatch):
    # With the follow-up chmod disabled, the mode is the one the key was created with.
    monkeypatch.setattr(Path, "chmod", lambda *a, **k: None)
    old_umask = os.umask(0o022)
    try:
        pairs = ensure_certs(tmp_path / "tls", None)
    finally:
        os.umask(old_umask)
    assert {stat.S_IMODE(key.stat().st_mode) for _, key in pairs} == {0o600}


def _key(cert_path):
    return x509.load_pem_x509_certificate(cert_path.read_bytes()).public_key()


def test_the_rsa_certificate_comes_first_and_an_old_2048_bit_one_is_replaced(tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(tls, "_RSA_BITS", 2048)
        assert _key(ensure_certs(tmp_path, None)[0][0]).key_size == 2048

    key = _key(ensure_certs(tmp_path, None)[0][0])
    assert isinstance(key, rsa.RSAPublicKey)
    assert key.key_size == 3072


def test_only_rsa_is_served_when_openssl_cannot_do_mldsa(tmp_path, monkeypatch):
    monkeypatch.setattr(ssl, "OPENSSL_VERSION_INFO", (3, 0, 0, 13, 0))
    assert [cert.name for cert, _ in ensure_certs(tmp_path, None)] == ["cert.pem"]


def _served_key(pairs, max_version):
    """The public key a server holding ``pairs`` presents to a client."""
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.minimum_version = ssl.TLSVersion.TLSv1_2
    for pair in pairs:
        server.load_cert_chain(*pair)
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.minimum_version = ssl.TLSVersion.TLSv1_2
    client.check_hostname = False
    client.verify_mode = ssl.CERT_NONE
    client.maximum_version = max_version
    a, b = socket.socketpair()

    def serve():
        with server.wrap_socket(a, server_side=True) as conn:
            conn.recv(1)

    thread = threading.Thread(target=serve)
    thread.start()
    with client.wrap_socket(b) as conn:
        der = conn.getpeercert(binary_form=True)
        conn.send(b"x")
    thread.join(5)
    return x509.load_der_x509_certificate(der).public_key()


@pytest.mark.skipif(ssl.OPENSSL_VERSION_INFO < (3, 5), reason="needs OpenSSL 3.5")
def test_each_client_gets_the_strongest_certificate_it_supports(tmp_path):
    pairs = ensure_certs(tmp_path, None)
    assert len(pairs) == 2
    assert isinstance(_served_key(pairs, ssl.TLSVersion.TLSv1_3), mldsa.MLDSA65PublicKey)
    assert isinstance(_served_key(pairs, ssl.TLSVersion.TLSv1_2), rsa.RSAPublicKey)
