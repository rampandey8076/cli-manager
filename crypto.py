"""Cryptographic & TOFU identity helpers for TermChat."""
import base64
import functools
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


PROTOCOL = 3                    # bumped when the wire format or key derivation changes
SCRYPT_N = 2**17


@functools.lru_cache(maxsize=8)
def _master_key(password: str, salt: str) -> bytes:
    return Scrypt(salt=f"termchat-team-v3:{salt}".encode(), length=32,
                  n=SCRYPT_N, r=8, p=1).derive(password.encode())


def _subkey(master: bytes, label: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=label).derive(master)


def derive_keys(password: str, salt: str = "") -> tuple[bytes | None, str]:
    """Team password -> (group encryption key, auth token). The two cannot be derived from each other."""
    if not password:
        return None, ""
    master = _master_key(password, salt or "")
    return _subkey(master, b"termchat-enc-v3"), _subkey(master, b"termchat-auth-v3").hex()


def group_key(password: str, salt: str = "") -> bytes | None:
    return derive_keys(password, salt)[0]


def auth_tag(password: str, salt: str = "") -> str:
    return derive_keys(password, salt)[1]


def password_verifier(tag: str) -> str:
    """What the server stores: a hash of the auth token, so a copied database cannot be replayed."""
    return "v3:" + hashlib.sha256(b"termchat-verifier-v3" + tag.encode()).hexdigest() if tag else ""


def valid_pub(pub) -> bool:
    """True only for a base64 string holding exactly 32 bytes (an X25519 public key)."""
    if not isinstance(pub, str):
        return False
    try:
        raw = base64.b64decode(pub, validate=True)
        X25519PublicKey.from_public_bytes(raw)
    except ValueError:
        return False
    return len(raw) == 32


# ---- associated data: ties each ciphertext to its sender, destination and message id
def new_cid() -> str:
    return os.urandom(16).hex()


def norm_room(room) -> str:
    return str(room or "general").strip().lower()[:24] or "general"


def _aad(kind: str, sender: str, scope: str, cid: str) -> bytes:
    return json.dumps(["tc3", kind, str(sender).lower(), scope, str(cid)], separators=(",", ":")).encode()


def chat_aad(sender: str, room, cid: str) -> bytes:
    return _aad("chat", sender, "room:" + norm_room(room), cid)


def dm_aad(sender: str, to: str, cid: str) -> bytes:
    return _aad("dm", sender, "to:" + str(to).lower(), cid)


def file_aad(sender: str, cid: str, to: str | None = None, room=None, voice: bool = False) -> bytes:
    scope = "to:" + to.lower() if to else ("room:" + norm_room(room) if voice else "all")
    return _aad("voice" if voice else "file", sender, scope, cid)


def make_dh_proof(priv: X25519PrivateKey, srv_pub_b64: str, nonce: str, name: str) -> str:
    shared = priv.exchange(X25519PublicKey.from_public_bytes(b64d(srv_pub_b64)))
    return hashlib.sha256(shared + nonce.encode() + name.encode()).hexdigest()


def seal_bytes(key: bytes, data: bytes, aad: bytes) -> str:
    nonce = os.urandom(12)
    return b64e(nonce + ChaCha20Poly1305(key).encrypt(nonce, data, aad))


def unseal_bytes(key: bytes, token: str, aad: bytes) -> bytes:
    raw = b64d(token)
    return ChaCha20Poly1305(key).decrypt(raw[:12], raw[12:], aad)


def seal(key: bytes, plaintext: str, aad: bytes) -> str:
    return seal_bytes(key, plaintext.encode(), aad)


def unseal(key: bytes, token: str, aad: bytes) -> str:
    return unseal_bytes(key, token, aad).decode()


def chat_packet(key: bytes, sender: str, room, text: str) -> dict:
    room, cid = norm_room(room), new_cid()
    return {"type": "chat", "room": room, "cid": cid, "ct": seal(key, text, chat_aad(sender, room, cid))}


def open_chat(key: bytes, d: dict) -> str:
    return unseal(key, d["ct"], chat_aad(d.get("name", ""), d.get("room"), d.get("cid", "")))


def dm_packet(key: bytes, sender: str, to: str, text: str) -> dict:
    cid = new_cid()
    return {"type": "private", "to": to, "cid": cid, "ct": seal(key, text, dm_aad(sender, to, cid))}


def open_dm(key: bytes, d: dict) -> str:
    return unseal(key, d["ct"], dm_aad(d.get("frm", ""), d.get("to", ""), d.get("cid", "")))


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
