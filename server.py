"""TermChat server (Team RAEV). Run: python server.py [port]

A blind relay: it only ever sees ciphertext. It remembers (in termchat_data.json):
  - the public key of every user who has joined
  - the last 50 group messages (+ their reactions)
  - private messages waiting for users who are offline
All of it stays encrypted. The connection itself is protected with TLS
(a self-signed certificate is created on first run; clients pin its fingerprint).
"""
import asyncio
import base64
from contextlib import AsyncExitStack
import hashlib
import hmac
import inspect
import json
import os
import re
import ssl
import sys
import time
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from pathlib import Path

if __name__ == "__main__":
    try:
        from invite import ensure_venv
    except ImportError:
        ensure_venv = None
    if ensure_venv:
        ensure_venv(__file__, required=("websockets", "cryptography"))

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.x509.oid import NameOID
from websockets.asyncio.server import serve, broadcast
from websockets.exceptions import ConnectionClosed

from crypto import PROTOCOL, auth_tag, password_verifier, valid_pub
from db import ServerDB

_DATA_DIR = Path(__file__).resolve().parent
if "site-packages" in _DATA_DIR.parts:      # installed with pip/pipx: keep data outside the package
    _DATA_DIR = Path.home() / ".termchat"
    _DATA_DIR.mkdir(parents=True, exist_ok=True)
DATA_FILE = Path(os.environ.get("TERMCHAT_DATA", _DATA_DIR / "termchat_data.json"))
_DB: ServerDB | None = None


def get_db() -> ServerDB:
    global _DB
    db_path = DATA_FILE.with_suffix(".db")
    if _DB is None or _DB.db_path != db_path:
        _DB = ServerDB(db_path)
    return _DB
CLIENTS = {}      # websocket -> {"name": str, "pub": str}   (online users)
KEYS = {}         # name -> public key                        (everyone who ever joined)
HISTORY = []      # last group messages (JSON strings)
INBOX = {}        # name -> [JSON strings] waiting for an offline user
def _default_salt() -> str:
    env_salt = os.environ.get("TERMCHAT_ROOM_SALT", "").strip()
    if env_salt:
        return env_salt
    return os.urandom(16).hex()          # random per server; persisted in the database


def _default_pw_tag(salt: str) -> str:
    pw = os.environ.get("TERMCHAT_TEAM_PASSWORD", "")
    return password_verifier(auth_tag(pw, salt)) if pw else ""


REACTIONS = {}    # str(mid) -> {emoji: [names]}   (only for messages still in HISTORY)
PINS = set()      # pinned message IDs
BANNED = set()
APPROVED = {u.strip().lower() for u in os.environ.get("TERMCHAT_ALLOWED_USERS", "").split(",") if u.strip()}
_SALT = _default_salt()
STATE = {"next": 1, "pw_tag": _default_pw_tag(_SALT), "salt": _SALT,
         "locked": os.environ.get("TERMCHAT_INVITE_ONLY") == "1"}
BANNED_KEYS = {}  # banned name -> public key it used
PUBLIC_URL = {"url": None}
ADMIN_KEY = os.environ.get("TERMCHAT_ADMIN_KEY", "")
ACCESS_TOKEN = os.environ.get("TERMCHAT_ACCESS_TOKEN", "")
_SAVE_TASK: asyncio.Task | None = None
MAX_LEN = 24000
MAX_FILE = 4_000_000
MAX_HISTORY = 200
MAX_INBOX = 200


def pack(**kw):
    return json.dumps(kw)


def new_mid():
    mid = STATE["next"]
    STATE["next"] += 1
    return mid


def history_mids():
    out = set()
    for m in HISTORY:
        try:
            out.add(json.loads(m)["mid"])
        except (KeyError, ValueError):
            pass
    return out


def prune_reactions():
    keep = {str(m) for m in history_mids()}
    for k in [k for k in REACTIONS if k not in keep]:
        del REACTIONS[k]


def load():
    try:
        d = get_db().load_all(legacy_json=DATA_FILE)
        KEYS.update({n: k for n, k in d.get("keys", {}).items() if valid_pub(k)})
        HISTORY.extend(d.get("history", []))
        INBOX.update(d.get("inbox", {}))
        REACTIONS.update(d.get("reactions", {}))
        STATE["next"] = int(d.get("next", 1))
        BANNED_KEYS.update(d.get("banned_keys", {}))
        stored = str(d.get("pw_tag", ""))
        legacy = bool(stored) and not stored.startswith("v3:")
        env_pw = os.environ.get("TERMCHAT_TEAM_PASSWORD", "")
        reset = os.environ.get("TERMCHAT_RESET_PASSWORD") == "1"
        if d.get("salt") and not legacy:
            STATE["salt"] = str(d["salt"])          # legacy salts were predictable, so they are replaced
        if env_pw:
            STATE["pw_tag"] = _default_pw_tag(STATE["salt"])
        else:
            STATE["pw_tag"] = "" if reset else stored
            if legacy and not reset:
                print("Stored password verifier uses the old format. Set TERMCHAT_TEAM_PASSWORD, "
                      "or TERMCHAT_RESET_PASSWORD=1 once. Joins are refused until then.")
        if d.get("locked"):
            STATE["locked"] = True
        BANNED.update(str(u).lower() for u in d.get("banned", []))
        APPROVED.update(str(u).lower() for u in d.get("approved", []))
    except Exception as e:
        print(f"Could not read database ({e}); starting fresh.")


def save_now():
    try:
        get_db().save_all(
            KEYS, HISTORY, INBOX, REACTIONS, STATE["next"], STATE["pw_tag"], STATE["salt"],
            locked=bool(STATE.get("locked")), banned=sorted(BANNED), approved=sorted(APPROVED),
            banned_keys=dict(BANNED_KEYS),
        )
    except OSError as e:
        print(f"Warning: could not save data ({e}).")


def save():
    """Debounced non-blocking SQLite save on the asyncio event loop."""
    global _SAVE_TASK
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        save_now()
        return
    if _SAVE_TASK is not None and not _SAVE_TASK.done():
        return

    async def _flush():
        await asyncio.sleep(0.25)
        await asyncio.to_thread(save_now)

    _SAVE_TASK = loop.create_task(_flush())


CLOUD_ENV_KEYS = ("RENDER", "RAILWAY_ENVIRONMENT", "FLY_APP_NAME", "KOYEB_APP_NAME")


def is_cloud_env():
    return any(os.environ.get(k) for k in CLOUD_ENV_KEYS)


def make_ssl():
    """Self-signed TLS certificate (created once). Returns (context, sha256 fingerprint) or (None, None)."""
    if os.environ.get("TERMCHAT_NO_TLS") == "1" or is_cloud_env():
        return None, None
    cert_p = DATA_FILE.with_name("termchat_cert.pem")
    key_p = DATA_FILE.with_name("termchat_key.pem")
    if not (cert_p.exists() and key_p.exists()):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "termchat")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=3650))
                .sign(key, hashes.SHA256()))
        cert_p.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        fd = os.open(key_p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert_p, key_p)
    der = x509.load_pem_x509_certificate(cert_p.read_bytes()).public_bytes(serialization.Encoding.DER)
    return ctx, hashlib.sha256(der).hexdigest()


def set_public_url(url: str | None):
    PUBLIC_URL["url"] = url
    if CLIENTS:
        broadcast(CLIENTS.keys(), pack(type="server_info", public_url=url))


def _parse_mid(data):
    try:
        return int(data.get("mid", 0))
    except (TypeError, ValueError):
        return 0


def users_msg():
    return pack(type="users", users=sorted(c["name"] for c in CLIENTS.values() if not c.get("notify_only")), keys=dict(KEYS))


def find_user(name):
    for w, c in CLIENTS.items():
        if c["name"] == name:
            return w
    return None


def _safe_json(raw: str) -> dict:
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _verify_dh_proof(srv_priv: X25519PrivateKey, nonce: str, name: str, pub_b64: str, proof: str) -> bool:
    try:
        cli_pub = X25519PublicKey.from_public_bytes(base64.b64decode(pub_b64))
        shared = srv_priv.exchange(cli_pub)
        expected = hashlib.sha256(shared + nonce.encode() + name.encode()).hexdigest()
        return hmac.compare_digest(expected, proof)
    except Exception:
        return False


def _password_ok(auth: str) -> bool:
    stored = STATE["pw_tag"]
    if not stored:
        return True
    return hmac.compare_digest(password_verifier(auth).encode(), stored.encode())


_CID = re.compile(r"[0-9a-f]{32}")


def _valid_cid(cid) -> bool:
    return isinstance(cid, str) and bool(_CID.fullmatch(cid))


def _message_payload(kind: str, data: dict) -> tuple[dict, str]:
    """-> (fields to relay, error). With a team password, and always for DMs, only ciphertext passes."""
    encrypted_only = bool(STATE["pw_tag"]) or kind == "private" or bool(data.get("to"))
    if encrypted_only and (data.get("text") or not data.get("ct")):
        return {}, "Unencrypted message rejected."
    payload = {k: str(data[k])[:MAX_LEN] for k in ("text", "ct") if data.get(k)}
    if kind != "edit" and "ct" in payload:
        if not _valid_cid(data.get("cid")):
            return {}, "Message is missing its ID."
        payload["cid"] = data["cid"]
    return payload, ""


async def handler(ws):
    name = None
    try:
        data = _safe_json(await ws.recv())
        # Every connection must start with hello: it is the only source of the proof challenge.
        if data.get("type") != "hello" or data.get("v") != PROTOCOL:
            await ws.send(pack(type="error", code="protocol",
                               text="Incompatible client. Update TermChat to the latest version."))
            return
        srv_priv = X25519PrivateKey.generate()
        srv_pub = base64.b64encode(
            srv_priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        ).decode()
        nonce = os.urandom(16).hex()
        await ws.send(pack(type="challenge", v=PROTOCOL, srv_pub=srv_pub, nonce=nonce, salt=STATE["salt"]))
        data = _safe_json(await ws.recv())
        if data.get("type") == "check_pw":
            ok = _password_ok(str(data.get("auth", ""))[:64])
            await ws.send(pack(type="pw_check", ok=ok, salt=STATE["salt"]))
            return
        if data.get("type") != "join":
            await ws.send(pack(type="error", text="Expected a join request."))
            return
        name = str(data.get("name", "")).strip().lower()[:20]
        pub = data.get("pub")
        auth = str(data.get("auth", ""))[:64]
        since_mid = _parse_mid({"mid": data.get("since_mid", 0)})
        if not name or " " in name or not valid_pub(pub):
            await ws.send(pack(type="error", text="Invalid name (no spaces) or public key."))
            return
        if ACCESS_TOKEN and not hmac.compare_digest(str(data.get("token", "")), ACCESS_TOKEN):
            await ws.send(pack(type="error", text="Invalid server access token."))
            return
        if not _verify_dh_proof(srv_priv, nonce, name, pub, str(data.get("proof", ""))):
            await ws.send(pack(type="error", text="Handshake key verification failed."))
            return
        if not _password_ok(auth):
            await ws.send(pack(type="error", code="bad_password", text="Wrong team password."))
            return
        if name in BANNED or pub in BANNED_KEYS.values():
            await ws.send(pack(type="error", text="This name or device key is banned from this workspace."))
            return
        if name in KEYS and KEYS[name] != pub:
            await ws.send(pack(type="error", text=f"'{name}' belongs to a different key (another laptop or "
                               "a lost key file). Pick another name, or ask the server owner to delete "
                               "termchat_data.json."))
            return
        other_names = [u for u, k in KEYS.items() if k == pub and u != name]
        if other_names:
            await ws.send(pack(type="error", text=f"This device key is already registered as '{other_names[0]}'. "
                               "Switching usernames is disabled."))
            return
        if STATE.get("locked") and name not in KEYS and name not in APPROVED:
            await ws.send(pack(type="error", text=f"Room registration is locked. Ask the host to run /approve {name}."))
            return
        if not STATE["pw_tag"] and auth:          # first accepted member sets the password
            STATE["pw_tag"] = password_verifier(auth)
            save()
        old_ws = find_user(name)
        notify_only = bool(data.get("notify_only"))
        reconnected = False
        if old_ws is not None and not notify_only:
            CLIENTS.pop(old_ws, None)
            reconnected = True
            try:
                await old_ws.close(code=1000, reason="reconnected")
            except Exception:
                pass
        KEYS[name] = pub
        await ws.send(users_msg())      # keys first, so waiting private messages can be decrypted
        if PUBLIC_URL["url"] or True:
            await ws.send(pack(type="server_info", public_url=PUBLIC_URL["url"], next_mid=STATE["next"]))

        if HISTORY:
            valid_since = 0 < since_mid < STATE["next"]
            missed = []
            for m in HISTORY:
                if valid_since:
                    try:
                        if int(json.loads(m).get("mid", 0)) <= since_mid:
                            continue
                    except Exception:
                        pass
                missed.append(m)
            if missed:
                await ws.send(pack(type="system", text="--- recent group messages ---"))
                for m in missed:
                    await ws.send(m)
                react = {k: v for k, v in REACTIONS.items() if v}
                if react:
                    await ws.send(pack(type="reactions", data=react))
                if PINS:
                    await ws.send(pack(type="pins", mids=sorted(PINS)))
                await ws.send(pack(type="system", text="--- end of history ---"))
        pending = INBOX.get(name, []) if not notify_only else []
        if pending:
            await ws.send(pack(type="system", text=f"--- {len(pending)} private message(s) while you were offline ---"))
            for m in pending:
                await ws.send(m)
            INBOX.pop(name, None)
        save()

        CLIENTS[ws] = {"name": name, "pub": pub, "notify_only": notify_only}
        if not reconnected and not notify_only:
            broadcast(CLIENTS.keys(), pack(type="system", text=f"{name} joined"))
        if not notify_only:
            broadcast(CLIENTS.keys(), users_msg())

        async for raw in ws:
            data = json.loads(raw)
            kind = data.get("type")
            payload = {}
            if kind in ("chat", "private", "edit"):
                payload, problem = _message_payload(kind, data)
                if problem:
                    await ws.send(pack(type="error", text=problem))
                    continue
            now = int(time.time())

            if kind == "chat" and payload:                 # everyone
                room = str(data.get("room", "general")).strip().lower()[:24].strip() or "general"
                msg = pack(type="chat", name=name, ts=now, mid=new_mid(), room=room, **payload)
                HISTORY.append(msg)
                del HISTORY[:-MAX_HISTORY]
                prune_reactions()
                save()
                broadcast(CLIENTS.keys(), msg)

            elif kind == "private" and payload:            # one person (online or offline)
                to = str(data.get("to", "")).strip().lower()
                if to not in KEYS:
                    await ws.send(pack(type="error", text=f"Unknown user '{to}'."))
                else:
                    msg = dict(type="private", frm=name, to=to, ts=now, mid=new_mid(), **payload)
                    target = find_user(to)
                    if target:
                        await target.send(pack(**msg))
                        if target is not ws:
                            await ws.send(pack(**msg))
                    else:
                        INBOX.setdefault(to, []).append(pack(**msg))
                        del INBOX[to][:-MAX_INBOX]
                        save()
                        await ws.send(pack(**msg, queued=True))

            elif kind == "file" and data.get("ct") and len(str(data["ct"])) <= MAX_FILE and _valid_cid(data.get("cid")):
                ct = str(data["ct"])
                cid = data["cid"]
                is_voice = bool(data.get("voice"))
                if data.get("to"):
                    to = str(data["to"]).strip().lower()
                    target = find_user(to)
                    if is_voice and to in KEYS:
                        msg = pack(type="file", frm=name, to=to, ts=now, mid=new_mid(), voice=True, ct=ct, cid=cid)
                        if target:
                            await target.send(msg)
                        else:
                            INBOX.setdefault(to, []).append(msg)
                            del INBOX[to][:-MAX_INBOX]
                            save()
                    elif not target:
                        await ws.send(pack(type="error", text=f"'{to}' is offline. Files can only be sent to people who are online."))
                    else:
                        await target.send(pack(type="file", frm=name, to=to, ct=ct, cid=cid))
                else:
                    if is_voice:
                        room = str(data.get("room", "general")).strip().lower()[:24] or "general"
                        msg = pack(type="file", frm=name, ts=now, mid=new_mid(), room=room, voice=True, ct=ct, cid=cid)
                        HISTORY.append(msg)
                        del HISTORY[:-MAX_HISTORY]
                        save()
                        broadcast([w for w in CLIENTS if w is not ws], msg)
                    else:
                        broadcast([w for w in CLIENTS if w is not ws], pack(type="file", frm=name, ct=ct, cid=cid))

            elif kind == "typing":                         # live only, never stored
                broadcast([w for w in CLIENTS if w is not ws], pack(type="typing", name=name))

            elif kind == "react":                          # toggle an emoji on a group or private message
                try:
                    mid = int(data.get("mid", 0))
                except (TypeError, ValueError):
                    mid = 0
                emoji = str(data.get("emoji", "")).strip()[:8]
                if data.get("to"):
                    to = str(data.get("to", "")).strip().lower()
                    if emoji and mid:
                        out = pack(type="dm_react", mid=mid, emoji=emoji, frm=name)
                        target = find_user(to)
                        if target:
                            await target.send(out)
                        if target is not ws:
                            await ws.send(out)
                elif emoji and mid in history_mids():
                    who = REACTIONS.setdefault(str(mid), {}).setdefault(emoji, [])
                    if name in who:
                        who.remove(name)
                    else:
                        who.append(name)
                    if not who:
                        del REACTIONS[str(mid)][emoji]
                    save()
                    broadcast(CLIENTS.keys(), pack(type="reactions", data={str(mid): REACTIONS.get(str(mid), {})}))

            elif kind == "seen":                           # read receipt for a private message
                target = find_user(str(data.get("to", "")).strip().lower())
                if target:
                    try:
                        await target.send(pack(type="seen", mid=int(data.get("mid", 0)), frm=name))
                    except (TypeError, ValueError):
                        pass

            elif kind == "edit" and payload:               # edit own group or private message
                mid = _parse_mid(data)
                if data.get("to"):
                    to = str(data.get("to", "")).strip().lower()
                    if mid and to in KEYS:
                        if to in INBOX:
                            for idx, raw_m in enumerate(INBOX[to]):
                                try:
                                    m = json.loads(raw_m)
                                except ValueError:
                                    continue
                                if m.get("mid") == mid and m.get("frm") == name and not m.get("deleted"):
                                    m.pop("text", None); m.pop("ct", None)
                                    m.update(payload, edited=True)
                                    INBOX[to][idx] = pack(**m)
                                    save()
                                    break
                        out = pack(type="edit", mid=mid, frm=name, to=to, edited=True, **payload)
                        target = find_user(to)
                        if target:
                            await target.send(out)
                        if target is not ws:
                            await ws.send(out)
                elif mid:
                    for idx, raw_m in enumerate(HISTORY):
                        try:
                            m = json.loads(raw_m)
                        except ValueError:
                            continue
                        if m.get("mid") == mid and m.get("name") == name and not m.get("deleted"):
                            m.pop("text", None); m.pop("ct", None)
                            m.update(payload, edited=True)
                            HISTORY[idx] = pack(**m)
                            save()
                            broadcast(CLIENTS.keys(), pack(type="edit", mid=mid, edited=True, **payload))
                            break

            elif kind == "delete":                         # delete own message for everyone
                mid = _parse_mid(data)
                if data.get("to"):
                    to = str(data.get("to", "")).strip().lower()
                    if mid and to in KEYS:
                        if to in INBOX:
                            INBOX[to] = [
                                rm for rm in INBOX[to]
                                if not (_safe_json(rm).get("mid") == mid and _safe_json(rm).get("frm") == name)
                            ]
                            if not INBOX[to]:
                                INBOX.pop(to, None)
                            save()
                        out = pack(type="delete", mid=mid, frm=name, to=to, by=name)
                        target = find_user(to)
                        if target:
                            await target.send(out)
                        if target is not ws:
                            await ws.send(out)
                elif mid:
                    for idx, raw_m in enumerate(HISTORY):
                        try:
                            m = json.loads(raw_m)
                        except ValueError:
                            continue
                        if m.get("mid") == mid and m.get("name") == name:
                            m.pop("text", None); m.pop("ct", None)
                            m["deleted"] = True
                            HISTORY[idx] = pack(**m)
                            REACTIONS.pop(str(mid), None)
                            save()
                            broadcast(CLIENTS.keys(), pack(type="delete", mid=mid, by=name))
                            break

            elif kind == "users":
                await ws.send(users_msg())

            elif kind == "pin":
                mid = _parse_mid(data)
                if mid and mid in history_mids():
                    if mid in PINS:
                        PINS.discard(mid)
                        pinned = False
                    else:
                        PINS.add(mid)
                        pinned = True
                    broadcast(CLIENTS.keys(), pack(type="pin", mid=mid, by=name, pinned=pinned))

            elif kind in ("admin_lock", "admin_approve", "admin_kick", "admin_ban"):
                if not ADMIN_KEY or not hmac.compare_digest(str(data.get("admin_key", "")), ADMIN_KEY):
                    await ws.send(pack(type="error", text="Invalid or missing host admin key (TERMCHAT_ADMIN_KEY)."))
                    continue
                target_u = str(data.get("name", "")).strip().lower()[:20]
                if kind == "admin_lock":
                    STATE["locked"] = bool(data.get("locked", True))
                    save()
                    state_lbl = "LOCKED (invite-only)" if STATE["locked"] else "UNLOCKED"
                    broadcast(CLIENTS.keys(), pack(type="system", text=f"Host set registration: {state_lbl}"))
                elif kind == "admin_approve" and target_u:
                    BANNED.discard(target_u)
                    BANNED_KEYS.pop(target_u, None)
                    APPROVED.add(target_u)
                    save()
                    await ws.send(pack(type="system", text=f"Approved '{target_u}' to join."))
                elif kind == "admin_kick" and target_u:
                    tws = find_user(target_u)
                    if tws:
                        await tws.send(pack(type="error", text="You were kicked by the host."))
                        CLIENTS.pop(tws, None)
                        try:
                            await tws.close(code=1000, reason="kicked")
                        except Exception:
                            pass
                        broadcast(CLIENTS.keys(), pack(type="system", text=f"{target_u} was kicked by host"))
                        broadcast(CLIENTS.keys(), users_msg())
                elif kind == "admin_ban" and target_u:
                    BANNED.add(target_u)
                    APPROVED.discard(target_u)
                    banned_key = KEYS.pop(target_u, None)
                    if banned_key:
                        BANNED_KEYS[target_u] = banned_key
                    INBOX.pop(target_u, None)
                    tws = find_user(target_u)
                    if tws:
                        await tws.send(pack(type="error", text="You were banned by the host."))
                        CLIENTS.pop(tws, None)
                        try:
                            await tws.close(code=1000, reason="banned")
                        except Exception:
                            pass
                    save()
                    broadcast(CLIENTS.keys(), pack(type="system", text=f"{target_u} was banned by host"))
                    await ws.send(pack(type="system", text="A ban blocks that name and device key only. They still "
                                       "know the team password: lock the room and change the password."))
                    broadcast(CLIENTS.keys(), users_msg())

            elif kind == "remove_offline":                 # host-only: remove offline user(s) from saved roster
                if not ADMIN_KEY or not hmac.compare_digest(str(data.get("admin_key", "")), ADMIN_KEY):
                    await ws.send(pack(type="error", text="Only the server host can remove offline users from the roster."))
                    continue
                changed = False
                if data.get("all"):
                    for u in [k for k in list(KEYS) if not find_user(k)]:
                        KEYS.pop(u, None)
                        INBOX.pop(u, None)
                        changed = True
                else:
                    target = str(data.get("name", "")).strip().lower()
                    if target in KEYS and not find_user(target):
                        KEYS.pop(target, None)
                        INBOX.pop(target, None)
                        changed = True
                if changed:
                    save()
                    broadcast(CLIENTS.keys(), users_msg())
    except (ConnectionClosed, json.JSONDecodeError):
        pass
    finally:
        if ws in CLIENTS:
            info = CLIENTS.pop(ws)
            if not info.get("notify_only"):
                name = info["name"]
                broadcast(CLIENTS.keys(), pack(type="system", text=f"{name} left"))
                broadcast(CLIENTS.keys(), users_msg())


def health_check(connection, request):
    if request.headers.get("Upgrade", "").lower() != "websocket":
        return connection.respond(HTTPStatus.OK, "TermChat relay is running. (v2)\n")
    return None


def resolve_port():
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        return int(sys.argv[1])
    return int(os.environ.get("PORT", "8765"))


async def main(port=None, host="0.0.0.0", on_ready=None, tunnel_port=None):
    port = int(port) if port is not None else resolve_port()
    load()
    save_now()          # persist the salt straight away
    ctx, fp = make_ssl()
    print(f"Loaded {len(KEYS)} user(s), {len(HISTORY)} saved message(s) from {DATA_FILE.name}.")
    if ctx:
        print(f"TLS on. Server fingerprint: {' '.join(fp[i:i + 4] for i in range(0, 16, 4)).upper()} ...")
    elif is_cloud_env() or os.environ.get("TERMCHAT_NO_TLS") == "1":
        print("Local TLS off (TLS handled by cloud proxy or public tunnel, or TERMCHAT_NO_TLS=1).")
    else:
        print("TLS is OFF.")
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(
            serve(handler, host, port, ssl=ctx, max_size=6 * 1024 * 1024,
                  ping_interval=15, ping_timeout=15, process_request=health_check)
        )
        if tunnel_port is not None:
            await stack.enter_async_context(
                serve(handler, "127.0.0.1", int(tunnel_port), ssl=None, max_size=6 * 1024 * 1024,
                      ping_interval=15, ping_timeout=15, process_request=health_check)
            )
        print(f"TermChat server running on {host}:{port}. Ctrl+C to stop.")
        if on_ready:
            res = on_ready()
            if inspect.isawaitable(res):
                await res
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nServer stopped.")
