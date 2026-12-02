"""Cryptographic & TOFU identity helpers for TermChat."""
import base64
import hashlib
import json
import os
import re
import ssl
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

IDENTITY_DIR = Path.home() / ".termchat"             # your permanent private key + settings live here
BAD_PASSWORD_EXIT = 42


def b64e(b: bytes) -> str:
    return base64.b64encode(b).decode()


def b64d(s: str) -> bytes:
    return base64.b64decode(s)


def group_key(password: str, salt: bytes | str = b"termchat-team-v1") -> bytes:
    """Team password -> 32-byte key (scrypt) with per-room/server salt support."""
    if isinstance(salt, str):
        salt_bytes = f"termchat-team-v2:{salt}".encode() if salt else b"termchat-team-v1"
    else:
        salt_bytes = salt or b"termchat-team-v1"
    return Scrypt(salt=salt_bytes, length=32, n=2**14, r=8, p=1).derive(password.encode())


def pw_verify_tag(gkey: bytes | None) -> str:
    if not gkey:
        return ""
    return hashlib.sha256(b"termchat-pw-verify-v1" + gkey).hexdigest()[:32]


def make_dh_proof(priv: X25519PrivateKey, srv_pub_b64: str, nonce: str, name: str) -> str:
    shared = priv.exchange(X25519PublicKey.from_public_bytes(b64d(srv_pub_b64)))
    return hashlib.sha256(shared + nonce.encode() + name.encode()).hexdigest()


def seal_bytes(key: bytes, data: bytes) -> str:
    nonce = os.urandom(12)
    return b64e(nonce + ChaCha20Poly1305(key).encrypt(nonce, data, None))


def unseal_bytes(key: bytes, token: str) -> bytes:
    raw = b64d(token)
    return ChaCha20Poly1305(key).decrypt(raw[:12], raw[12:], None)


def seal(key: bytes, plaintext: str) -> str:
    return seal_bytes(key, plaintext.encode())


def unseal(key: bytes, token: str) -> str:
    return unseal_bytes(key, token).decode()


def dm_key(my_private: X25519PrivateKey, peer_pub_b64: str) -> bytes:
    """X25519 key exchange -> shared 32-byte key only the two users can compute."""
    shared = my_private.exchange(X25519PublicKey.from_public_bytes(b64d(peer_pub_b64)))
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"termchat-dm-v1").derive(shared)


def fingerprint(pub_b64: str) -> str:
    h = hashes.Hash(hashes.SHA256())
    h.update(b64d(pub_b64))
    d = h.finalize().hex()[:16]
    return " ".join(d[i:i + 4] for i in range(0, 16, 4))


def load_identity(name: str) -> X25519PrivateKey:
    """Same name -> same key every time, so offline messages can always be decrypted."""
    safe = re.sub(r"[^a-z0-9_-]", "_", name.lower())
    path = IDENTITY_DIR / f"identity_{safe}.key"
    try:
        IDENTITY_DIR.mkdir(parents=True, exist_ok=True)
        if path.exists():
            return X25519PrivateKey.from_private_bytes(b64d(path.read_text().strip()))
        priv = X25519PrivateKey.generate()
        raw = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                 serialization.NoEncryption())
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(b64e(raw))
        return priv
    except OSError:
        return X25519PrivateKey.generate()          # could not save: temporary key


def pin_check(hostport: str, fp: str) -> str:
    """Trust-on-first-use for the server's TLS certificate. -> 'new' | 'ok' | 'changed'."""
    path = IDENTITY_DIR / "known_servers.json"
    try:
        known = json.loads(path.read_text())
    except Exception:
        known = {}
    old = known.get(hostport)
    if old is None:
        known[hostport] = fp
        try:
            IDENTITY_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(known))
        except OSError:
            pass
        return "new"
    return "ok" if old == fp else "changed"


def server_fingerprint(ws) -> str | None:
    tr = getattr(ws, "transport", None)
    obj = tr.get_extra_info("ssl_object") if tr else None
    der = obj.getpeercert(binary_form=True) if obj else None
    return hashlib.sha256(der).hexdigest() if der else None


def make_ca_ssl_context() -> ssl.SSLContext:
    """Create a CA-verified TLS context using certifi when available (fixes macOS Homebrew/Python.org SSL)."""
    if os.environ.get("TERMCHAT_INSECURE_TLS") == "1":
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()
