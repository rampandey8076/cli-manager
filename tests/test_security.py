"""Security tests. They drive the real server handler through an in-memory socket (no network needed)."""
import ast
import asyncio
import importlib
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if importlib.util.find_spec("websockets") is None:      # minimal stand-in so these tests still run
    class _Closed(Exception):
        pass

    for _name, _attrs in {
        "websockets": {},
        "websockets.asyncio": {},
        "websockets.asyncio.server": {"serve": None, "broadcast": None},
        "websockets.exceptions": {"ConnectionClosed": _Closed},
    }.items():
        _mod = types.ModuleType(_name)
        _mod.__dict__.update(_attrs)
        sys.modules[_name] = _mod

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

import crypto
from db import ClientDB

PASSWORD = "correct horse"


class FakeSocket:
    def __init__(self):
        self.incoming, self.outgoing = asyncio.Queue(), asyncio.Queue()

    async def recv(self):
        return await self.incoming.get()

    async def send(self, raw):
        self.outgoing.put_nowait(json.loads(raw))

    async def close(self, **_):
        self.incoming.put_nowait(None)

    def __aiter__(self):
        return self

    async def __anext__(self):
        raw = await self.incoming.get()
        if raw is None:
            raise StopAsyncIteration
        return raw

    def push(self, **msg):
        self.incoming.put_nowait(json.dumps(msg))

    async def until(self, *kinds):
        while True:
            msg = await asyncio.wait_for(self.outgoing.get(), 5)
            if msg["type"] in kinds:
                return msg


def keypair():
    priv = X25519PrivateKey.generate()
    raw = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return priv, crypto.b64e(raw)


class ServerSecurityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_env = dict(os.environ)
        os.environ.update(TERMCHAT_DATA=str(Path(self.tmp.name) / "data.json"), TERMCHAT_ADMIN_KEY="host")
        os.environ.pop("TERMCHAT_TEAM_PASSWORD", None)
        import server
        self.server = importlib.reload(server)
        self.server.broadcast = lambda sockets, raw: [w.outgoing.put_nowait(json.loads(raw)) for w in list(sockets)]
        self.tasks, self.sockets = [], []

    async def asyncTearDown(self):
        for ws in self.sockets:
            await ws.close()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.server._SAVE_TASK:
            await asyncio.gather(self.server._SAVE_TASK, return_exceptions=True)
        if self.server._DB:
            self.server._DB.close()
        os.environ.clear()
        os.environ.update(self.old_env)
        self.tmp.cleanup()

    def open(self):
        ws = FakeSocket()
        self.sockets.append(ws)
        self.tasks.append(asyncio.create_task(self.server.handler(ws)))
        return ws

    async def join(self, name, keys=None, password=PASSWORD, **override):
        priv, pub = keys or keypair()
        ws = self.open()
        ws.push(type="hello", v=crypto.PROTOCOL)
        ch = await ws.until("challenge")
        request = dict(type="join", name=name, pub=pub, auth=crypto.auth_tag(password, ch["salt"]),
                       proof=crypto.make_dh_proof(priv, ch["srv_pub"], ch["nonce"], name))
        request.update(override)
        ws.push(**request)
        return ws, await ws.until("users", "error")

    async def test_join_without_hello_is_rejected(self):
        ws = self.open()
        ws.push(type="join", name="alice", pub=keypair()[1], auth="")
        reply = await ws.until("users", "error")
        self.assertEqual(reply["type"], "error")
        self.assertNotIn("alice", self.server.KEYS)

    async def test_stolen_public_key_without_private_key_is_rejected(self):
        alice = keypair()
        await self.join("alice", alice)
        attacker_priv, _ = keypair()
        _, reply = await self.join("alice", (attacker_priv, alice[1]))
        self.assertEqual(reply["type"], "error")

    async def test_missing_proof_and_bad_public_key_are_rejected(self):
        _, reply = await self.join("alice", proof="")
        self.assertEqual(reply["type"], "error")
        _, reply = await self.join("bob", pub="not-a-key")
        self.assertEqual(reply["type"], "error")

    async def test_wrong_password_rejected_and_stored_verifier_cannot_be_replayed(self):
        await self.join("alice")
        _, reply = await self.join("bob", password="guess")
        self.assertEqual(reply.get("code"), "bad_password")
        _, reply = await self.join("carol", auth=self.server.STATE["pw_tag"])
        self.assertEqual(reply["type"], "error")

    async def test_plaintext_rejected_when_password_is_set(self):
        ws, _ = await self.join("alice")
        ws.push(type="chat", room="general", text="in the clear")
        self.assertIn("Unencrypted", (await ws.until("error", "chat"))["text"])
        self.assertEqual(self.server.HISTORY, [])

    async def test_ban_blocks_the_same_key_under_a_new_name(self):
        host, _ = await self.join("host")
        mallory = keypair()
        await self.join("mallory", mallory)
        host.push(type="admin_ban", name="mallory", admin_key="host")
        while "banned by host" not in (await host.until("system"))["text"]:
            pass
        _, reply = await self.join("innocent", mallory)
        self.assertEqual(reply["type"], "error")
        self.assertIn("banned", reply["text"])


class MessageBindingTests(unittest.TestCase):
    def setUp(self):
        self.key = crypto.group_key(PASSWORD, "salt")
        packet = crypto.chat_packet(self.key, "alice", "general", "ship it")
        self.message = {**packet, "name": "alice", "mid": 1}

    def test_original_message_opens(self):
        self.assertEqual(crypto.open_chat(self.key, self.message), "ship it")

    def test_tampered_or_relabelled_ciphertext_fails(self):
        ct = self.message["ct"]
        flipped = ct[:20] + ("A" if ct[20] != "A" else "B") + ct[21:]
        for change in ({"name": "bob"}, {"room": "deploy"}, {"cid": crypto.new_cid()}, {"ct": flipped}):
            with self.subTest(change=list(change)), self.assertRaises(InvalidTag):
                crypto.open_chat(self.key, {**self.message, **change})

    def test_private_message_cannot_be_reflected(self):
        packet = crypto.dm_packet(self.key, "alice", "bob", "hi")
        self.assertEqual(crypto.open_dm(self.key, {**packet, "frm": "alice"}), "hi")
        with self.assertRaises(InvalidTag):
            crypto.open_dm(self.key, {**packet, "frm": "bob", "to": "alice"})

    def test_auth_token_differs_from_encryption_key(self):
        key, token = crypto.derive_keys(PASSWORD, "salt")
        self.assertNotEqual(key.hex(), token)


class CallSiteTests(unittest.TestCase):
    def test_every_encrypt_and_decrypt_call_passes_associated_data(self):
        root = Path(__file__).resolve().parent.parent
        for name in ("ui_client.py", "termchat.py", "server.py"):
            for node in ast.walk(ast.parse((root / name).read_text(encoding="utf-8"))):
                if isinstance(node, ast.Call):
                    func = getattr(node.func, "id", getattr(node.func, "attr", None))
                    if func in ("seal", "unseal", "seal_bytes", "unseal_bytes"):
                        self.assertEqual(len(node.args), 3, f"{name}:{node.lineno} {func}")


class SearchTests(unittest.TestCase):
    def test_full_text_and_mention_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = ClientDB(Path(tmp) / "c.db")
            rows = [(1, "chat", "alice", "10:00", "", "reconnect bug in relay"),
                    (2, "chat", "bob", "10:01", "", "ping @alice about deploy")]
            db.save_state("midnight", True, {}, {}, {}, [], rows)
            db.save_state("midnight", True, {}, {}, {}, [], rows)      # saving twice must not duplicate
            self.assertEqual([r[0] for r in db.search_messages("reconn")], [1])
            self.assertEqual([r[0] for r in db.search_messages("@alice")], [2])
            self.assertEqual(db.search_messages('he"llo'), [])
            db.close()


if __name__ == "__main__":
    unittest.main()
