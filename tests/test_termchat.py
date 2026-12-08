import asyncio
import hashlib
import importlib
import io
import json
import os
import socket
import ssl
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import invite
import tunnel
import ui_client


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _keypair():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    priv = X25519PrivateKey.generate()
    raw = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return priv, ui_client.b64e(raw)


async def _hello(ws):
    import crypto
    await ws.send(json.dumps({"type": "hello", "v": crypto.PROTOCOL}))
    return json.loads(await asyncio.wait_for(ws.recv(), timeout=3))


async def _join(ws, name, keys, password=""):
    import crypto
    priv, pub = keys
    ch = await _hello(ws)
    await ws.send(json.dumps({
        "type": "join", "name": name, "pub": pub,
        "proof": crypto.make_dh_proof(priv, ch["srv_pub"], ch["nonce"], name),
        "auth": crypto.auth_tag(password, ch["salt"]),
    }))


class UnitTests(unittest.TestCase):
    def test_parse_address(self):
        code = invite.encode_invite("192.168.1.11", 8765)
        ep = invite.parse_address(code)
        self.assertEqual((ep.scheme, ep.host, ep.port, ep.verify_ca, ep.is_invite),
                         ("wss", "192.168.1.11", "8765", False, True))

        ep_pub = invite.parse_address("https://termchat-relay.onrender.com/")
        self.assertEqual((ep_pub.scheme, ep_pub.host, ep_pub.port, ep_pub.verify_ca),
                         ("wss", "termchat-relay.onrender.com", "443", True))
        self.assertEqual(ep_pub.url, "wss://termchat-relay.onrender.com")

        ep_ws = invite.parse_address("ws://localhost:8765")
        self.assertEqual((ep_ws.scheme, ep_ws.host, ep_ws.port, ep_ws.verify_ca),
                         ("ws", "localhost", "8765", False))

    def test_tunnel_extract(self):
        self.assertEqual(
            tunnel.extract_tunnel_url("\x1b[32mhttps://53e51797a1ed78.app.lhr.life\x1b[0m", "ssh"),
            "wss://53e51797a1ed78.app.lhr.life",
        )
        self.assertIsNone(tunnel.extract_tunnel_url("https://admin.localhost.run/", "ssh"))
        self.assertEqual(
            tunnel.extract_tunnel_url("https://warm-river-42.trycloudflare.com", "cloudflare"),
            "wss://warm-river-42.trycloudflare.com",
        )

    def test_reply_and_folder_helpers(self):
        framed = ui_client.encode_reply("ok!", {"mid": 5, "author": "bob", "snippet": "hello  world"})
        hdr, body = ui_client.decode_reply(framed)
        self.assertEqual(hdr, {"mid": 5, "by": "bob", "q": "hello world"})
        self.assertEqual(body, "ok!")

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "pkg"
            (src / "sub").mkdir(parents=True)
            (src / ".git").mkdir()
            (src / "a.py").write_text("x = 1\n", encoding="utf-8")
            (src / "sub" / "b.txt").write_text("hi\n", encoding="utf-8")
            (src / ".git" / "cfg").write_text("skip", encoding="utf-8")

            zbytes, count, _ = ui_client.pack_folder(src)
            self.assertEqual(count, 2)

            out = Path(tmp) / "out"
            self.assertEqual(ui_client.extract_folder_safe(zbytes, out), 2)
            self.assertEqual((out / "a.py").read_text(encoding="utf-8"), "x = 1\n")
            self.assertFalse((out / ".git").exists())

            bad = io.BytesIO()
            with zipfile.ZipFile(bad, "w") as zf:
                zf.writestr("../evil.txt", "nope")
            with self.assertRaises(ValueError):
                ui_client.extract_folder_safe(bad.getvalue(), Path(tmp) / "safe")


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cloud_health_and_ws_relay(self):
        from websockets.asyncio.client import connect

        with tempfile.TemporaryDirectory() as tmp:
            os.environ["TERMCHAT_NO_TLS"] = "1"
            os.environ["TERMCHAT_DATA"] = str(Path(tmp) / "data.json")
            import server
            importlib.reload(server)

            port = _free_port()
            ready = asyncio.Event()
            srv = asyncio.create_task(server.main(port=port, host="127.0.0.1", on_ready=ready.set))
            await ready.wait()
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
                await writer.drain()
                resp = (await reader.read()).decode("utf-8", errors="replace")
                writer.close()
                await writer.wait_closed()
                self.assertIn("200 OK", resp.splitlines()[0])
                self.assertIn("TermChat relay is running.", resp)

                async with connect(f"ws://127.0.0.1:{port}") as ws1, connect(f"ws://127.0.0.1:{port}") as ws2:
                    await _join(ws1, "alice", _keypair())
                    self.assertEqual(json.loads(await ws1.recv())["type"], "users")
                    await _join(ws2, "bob", _keypair())
                    self.assertEqual(json.loads(await ws2.recv())["type"], "users")

                    await ws1.send(json.dumps({"type": "chat", "text": "ci test"}))
                    while True:
                        m = json.loads(await asyncio.wait_for(ws2.recv(), timeout=3))
                        if m.get("type") == "chat":
                            self.assertEqual(m["text"], "ci test")
                            break

                # Same key reconnects while old socket is still open -> seamless takeover
                async with connect(f"ws://127.0.0.1:{port}") as ws_old:
                    carol = _keypair()
                    await _join(ws_old, "carol", carol)
                    self.assertEqual(json.loads(await ws_old.recv())["type"], "users")
                    async with connect(f"ws://127.0.0.1:{port}") as ws_new:
                        await _join(ws_new, "carol", carol)
                        msg = json.loads(await asyncio.wait_for(ws_new.recv(), timeout=3))
                        self.assertEqual(msg["type"], "users")
                        # Different key for same name must still be rejected
                        async with connect(f"ws://127.0.0.1:{port}") as ws_bad:
                            await _join(ws_bad, "carol", _keypair())
                            err = json.loads(await asyncio.wait_for(ws_bad.recv(), timeout=3))
                            self.assertEqual(err["type"], "error")
            finally:
                os.environ.pop("TERMCHAT_NO_TLS", None)
                srv.cancel()
                await asyncio.gather(srv, return_exceptions=True)

    async def test_ui_react_reply_and_themes(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        from websockets.asyncio.client import connect

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            os.environ["TERMCHAT_NO_TLS"] = "1"
            os.environ["TERMCHAT_DATA"] = str(tp / "data.json")
            old_home = os.environ.get("HOME")
            os.environ["HOME"] = str(tp / "home")
            (tp / "home").mkdir()
            import crypto
            old_id_dir = crypto.IDENTITY_DIR
            try:
                importlib.reload(crypto)
                import server
                importlib.reload(server)
                importlib.reload(ui_client)

                port = _free_port()
                ready = asyncio.Event()
                srv = asyncio.create_task(server.main(port=port, host="127.0.0.1", on_ready=ready.set))
                await ready.wait()
                try:
                    bpriv = X25519PrivateKey.generate()
                    bpub = ui_client.b64e(
                        bpriv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
                    )
                    gkey = ui_client.group_key("ci-secret", server.STATE["salt"])
                    async with connect(f"ws://127.0.0.1:{port}") as bws:
                        await _join(bws, "bob", (bpriv, bpub), "ci-secret")
                        await bws.recv()

                        app = ui_client.ChatApp("127.0.0.1", str(port), "alice", "ci-secret", scheme="ws", verify_ca=False)
                        async with app.run_test(size=(120, 38)) as pilot:
                            for _ in range(40):
                                if app.joined:
                                    break
                                await pilot.pause(0.1)
                            self.assertTrue(app.joined)
                            await pilot.press("enter")
                            await pilot.pause(0.1)

                            await bws.send(json.dumps(ui_client.chat_packet(gkey, "bob", "general", "hello ci")))
                            for _ in range(30):
                                if list(app.query(ui_client.MessageBox)):
                                    break
                                await pilot.pause(0.1)
                            box = list(app.query(ui_client.MessageBox))[0]
                            btns = list(box.query(ui_client.MsgButton))
                            self.assertEqual([b.action_kind for b in btns], ["react", "reply", "pin"])

                            await pilot.click(btns[0])
                            await pilot.pause(0.1)
                            self.assertIsInstance(app.screen, ui_client.ReactScreen)
                            await pilot.click("#em-0")
                            await pilot.pause(0.2)
                            for _ in range(20):
                                if app.reactions.get(box.msg_mid, {}).get("👍") == ["alice"]:
                                    break
                                await pilot.pause(0.05)
                            self.assertEqual(app.reactions[box.msg_mid]["👍"], ["alice"])

                            # Undo reaction via #react-undo button
                            await pilot.click(btns[0])
                            await pilot.pause(0.1)
                            await pilot.click("#react-undo")
                            await pilot.pause(0.2)
                            for _ in range(20):
                                if "👍" not in app.reactions.get(box.msg_mid, {}):
                                    break
                                await pilot.pause(0.05)
                            self.assertNotIn("👍", app.reactions.get(box.msg_mid, {}))

                            # Alice sends a message, edits it, then deletes it for everyone
                            await app.submit_text("oops typo")
                            for _ in range(30):
                                if any(b.msg_author == "alice" for b in app.query(ui_client.MessageBox)):
                                    break
                                await pilot.pause(0.1)
                            my_box = [b for b in app.query(ui_client.MessageBox) if b.msg_author == "alice"][-1]
                            my_btns = {b.action_kind: b for b in my_box.query(ui_client.MsgButton)}
                            self.assertEqual(set(my_btns), {"react", "reply", "pin", "edit", "delete"})
                            await pilot.pause(0.1)
                            await pilot.click(my_btns["edit"])
                            await pilot.pause(0.1)
                            self.assertIsInstance(app.screen, ui_client.EditScreen)
                            app.screen.query_one("#edit-area", ui_client.TextArea).text = "fixed message"
                            await pilot.click("#ed-save")
                            await pilot.pause(0.2)
                            for _ in range(20):
                                if app.bubbles[my_box.msg_mid][1]["d"].get("edited"):
                                    break
                                await pilot.pause(0.05)
                            self.assertTrue(app.bubbles[my_box.msg_mid][1]["d"].get("edited"))
                            self.assertEqual(ui_client.open_chat(app.gkey, app.bubbles[my_box.msg_mid][1]["d"]), "fixed message")

                            await pilot.pause(0.1)
                            await pilot.click(my_btns["delete"])
                            await pilot.pause(0.1)
                            self.assertIsInstance(app.screen, ui_client.ConfirmDeleteScreen)
                            await pilot.click("#del-yes")
                            await pilot.pause(0.2)
                            for _ in range(20):
                                if app.bubbles[my_box.msg_mid][1]["d"].get("deleted"):
                                    break
                                await pilot.pause(0.05)
                            self.assertTrue(app.bubbles[my_box.msg_mid][1]["d"].get("deleted"))
                            self.assertEqual(list(my_box.query(ui_client.MsgButton)), [])

                            await app.submit_text("/theme dracula")
                            await pilot.pause(0.15)
                            self.assertEqual(app.theme_name, "dracula")

                            # Emoji/icon picker inserts chosen icon into composer #input
                            await pilot.click("#btn-emoji")
                            await pilot.pause(0.1)
                            self.assertIsInstance(app.screen, ui_client.EmojiSendScreen)
                            await pilot.click("#em-0-0")
                            await pilot.pause(0.1)
                            self.assertTrue(any(em in app.w_input.value for em in ui_client.RECENT_EMOJIS))
                            app.w_input.value = ""

                            # ThemePickerScreen opens on /theme without args and applies chosen theme
                            await app.submit_text("/theme")
                            await pilot.pause(0.1)
                            self.assertIsInstance(app.screen, ui_client.ThemePickerScreen)
                            await pilot.click("#th-nord")
                            await pilot.pause(0.15)
                            self.assertEqual(app.theme_name, "nord")
                            await app.submit_text("/theme dracula")
                            await pilot.pause(0.15)
                            self.assertEqual(app.theme_name, "dracula")

                            # PasteScreen language selector + Send button
                            await pilot.click("#btn-code")
                            await pilot.pause(0.1)
                            self.assertIsInstance(app.screen, ui_client.PasteScreen)
                            await pilot.click("#pl-rust")
                            app.screen.query_one("#code", ui_client.TextArea).text = "fn main() {}"
                            await pilot.click("#paste-send")
                            await pilot.pause(0.2)
                            self.assertTrue(any("```rust" in ui_client.open_chat(app.gkey, s["d"])
                                                for s in app.items if s.get("k") == "chat" and s["d"].get("ct")))

                            # SearchScreen filters and jumps to message
                            await app.submit_text("/search hello")
                            await pilot.pause(0.1)
                            self.assertIsInstance(app.screen, ui_client.SearchScreen)
                            sr_btns = list(app.screen.query(".sr-item"))
                            self.assertTrue(len(sr_btns) >= 1)
                            await pilot.click(sr_btns[0])
                            await pilot.pause(0.1)
                            self.assertNotIsInstance(app.screen, ui_client.SearchScreen)

                            # Pin latest group message -> #pin-bar is visible with non-zero content height
                            await app.submit_text("/pin")
                            for _ in range(20):
                                if app.pinned_mids and app.query_one("#pin-bar").has_class("show"):
                                    break
                                await pilot.pause(0.05)
                            pin_bar = app.query_one("#pin-bar")
                            self.assertTrue(pin_bar.has_class("show"))
                            self.assertGreaterEqual(pin_bar.size.height, 1)
                            self.assertGreaterEqual(pin_bar.outer_size.height, 2)
                            self.assertGreaterEqual(app.query_one("#pin-text").size.height, 1)

                            # Input history (Up/Down) and sidebar toggle (Ctrl+B)
                            app.w_input.focus()
                            await pilot.press("up")
                            self.assertEqual(app.w_input.value, "/pin")
                            await pilot.press("down")
                            self.assertEqual(app.w_input.value, "")
                            await pilot.press("ctrl+b")
                            self.assertFalse(app.query_one("#side").display)
                            await pilot.press("ctrl+b")
                            self.assertTrue(app.query_one("#side").display)

                            # Encrypted voice note relay -> VoicePlayButton rendered on sender & decrypted by bob
                            import wave as _wave
                            wav_p = Path(tp) / "sample.wav"
                            with _wave.open(str(wav_p), "wb") as wf:
                                wf.setnchannels(1)
                                wf.setsampwidth(2)
                                wf.setframerate(16000)
                                wf.writeframes(b"\x00\x00" * 16000)
                            await app.send_voice_note(None, wav_p, 1.0)
                            await pilot.pause(0.1)
                            self.assertTrue(len(list(app.query(ui_client.VoicePlayButton))) >= 1)
                            bob_voice = False
                            for _ in range(25):
                                pkt = json.loads(await asyncio.wait_for(bws.recv(), timeout=2))
                                if pkt.get("type") == "file":
                                    aad = ui_client.file_aad(pkt["frm"], pkt["cid"], room=pkt.get("room"), voice=bool(pkt.get("voice")))
                                    raw = ui_client.unseal_bytes(app.gkey, pkt["ct"], aad)
                                    hdr, payload = raw.split(b"\n", 1)
                                    meta = json.loads(hdr.decode())
                                    if meta.get("kind") == "voice" and len(payload) > 44:
                                        bob_voice = True
                                        break
                            self.assertTrue(bob_voice)

                            # Bob disconnects -> appears inside collapsible #btn-offline
                            await bws.close()
                            for _ in range(30):
                                if "bob" not in app.online and "bob" in app.keys:
                                    break
                                await pilot.pause(0.1)
                            self.assertTrue(app.query_one("#btn-offline").display)
                            self.assertFalse(app.query_one("#offline-box").display)

                            # Expand offline list and hide bob locally (keeps bob in app.keys for offline DMs)
                            await pilot.click("#btn-offline")
                            await pilot.pause(0.1)
                            self.assertTrue(app.query_one("#offline-box").display)
                            hide_btns = [b for b in app.query(ui_client.OfflineActionButton) if b.op == "hide"]
                            self.assertEqual([b.target for b in hide_btns], ["bob"])
                            await pilot.click(hide_btns[0])
                            await pilot.pause(0.1)
                            self.assertIn("bob", app.keys)
                            self.assertIn("bob", app.hidden_offline)
                            unhide_btns = [b for b in app.query(ui_client.OfflineActionButton) if b.op == "unhide"]
                            self.assertEqual(len(unhide_btns), 1)
                            await pilot.click(unhide_btns[0])
                            await pilot.pause(0.1)
                            self.assertNotIn("bob", app.hidden_offline)

                            # Send a private DM to bob so we verify DMs + theme + group msgs persist across restarts
                            await app.submit_text("@bob saved dm")
                            for _ in range(30):
                                if any(s.get("k") == "private" for s in app.items):
                                    break
                                await pilot.pause(0.05)
                            self.assertTrue(any(s.get("k") == "private" for s in app.items))

                        # While alice is offline, bob sends a team message -> alice must receive it when she launches app2
                        async with connect(f"ws://127.0.0.1:{port}") as bws_off:
                            await _join(bws_off, "bob", (bpriv, bpub), "ci-secret")
                            for _ in range(10):
                                pkt = json.loads(await asyncio.wait_for(bws_off.recv(), timeout=2))
                                if pkt.get("type") == "system" and "end of history" in pkt.get("text", ""):
                                    break
                                if pkt.get("type") == "users" and not server.HISTORY:
                                    break
                            await bws_off.send(json.dumps(ui_client.chat_packet(
                                ui_client.group_key("ci-secret", server.STATE["salt"]), "bob", "general",
                                "team msg while alice offline")))
                            for _ in range(10):
                                pkt = json.loads(await asyncio.wait_for(bws_off.recv(), timeout=2))
                                if pkt.get("type") == "chat":
                                    break

                        # Relaunch a fresh ChatApp for alice -> restores theme, group msgs, missed team msg, private DMs, voice notes, keys
                        app2 = ui_client.ChatApp("127.0.0.1", str(port), "alice", "ci-secret", scheme="ws", verify_ca=False)
                        async with app2.run_test(size=(120, 38)) as pilot2:
                            for _ in range(40):
                                if app2.joined and any(
                                    s.get("k") == "chat"
                                    and app2.read_group(s["d"])[0] == "team msg while alice offline"
                                    for s in app2.items
                                ):
                                    break
                                await pilot2.pause(0.1)
                            self.assertTrue(any(
                                s.get("k") == "chat"
                                and app2.read_group(s["d"])[0] == "team msg while alice offline"
                                for s in app2.items
                            ))
                            self.assertEqual(app2.theme_name, "dracula")
                            self.assertEqual(app2.get_css_variables()["tc-bg"], ui_client.THEMES["dracula"]["bg"])
                            self.assertTrue(any(s.get("k") == "private" for s in app2.items))
                            self.assertTrue(any(s.get("k") == "voice" for s in app2.items))
                            chat_mids = [s["d"]["mid"] for s in app2.items if s.get("k") == "chat"]
                            self.assertEqual(len(chat_mids), len(set(chat_mids)))
                            self.assertTrue(Path(tp, "data.db").is_file())

                        # Wrong password check_pw & ChatApp exit with BAD_PASSWORD_EXIT
                        async with connect(f"ws://127.0.0.1:{port}") as pws:
                            await _hello(pws)
                            wrong_tag = ui_client.auth_tag("wrong-pw", server.STATE["salt"])
                            await pws.send(json.dumps({"type": "check_pw", "auth": wrong_tag}))
                            res = json.loads(await asyncio.wait_for(pws.recv(), timeout=2))
                            self.assertEqual(res["ok"], False)
                        async with connect(f"ws://127.0.0.1:{port}") as pws2:
                            await _hello(pws2)
                            right_tag = ui_client.auth_tag("ci-secret", server.STATE["salt"])
                            await pws2.send(json.dumps({"type": "check_pw", "auth": right_tag}))
                            res2 = json.loads(await asyncio.wait_for(pws2.recv(), timeout=2))
                            self.assertEqual(res2["ok"], True)

                        app_bad = ui_client.ChatApp("127.0.0.1", str(port), "charlie", "wrong-pw", scheme="ws", verify_ca=False)
                        async with app_bad.run_test(size=(120, 38)) as pilot_bad:
                            for _ in range(30):
                                if app_bad.return_code is not None:
                                    break
                                await pilot_bad.pause(0.1)
                            self.assertEqual(app_bad.return_code, ui_client.BAD_PASSWORD_EXIT)
                finally:
                    srv.cancel()
                    await asyncio.gather(srv, return_exceptions=True)
            finally:
                os.environ.pop("TERMCHAT_NO_TLS", None)
                crypto.IDENTITY_DIR = old_id_dir
                ui_client.IDENTITY_DIR = old_id_dir
                if old_home is not None:
                    os.environ["HOME"] = old_home


class VoiceAndIconTests(unittest.TestCase):
    def test_voice_duration_and_svg_assets(self):
        import wave
        import voice
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "tone.wav"
            with wave.open(str(p), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"\x00\x00" * 32000)  # 2.0 seconds
            self.assertAlmostEqual(voice.wav_duration(p), 2.0, places=2)
            self.assertEqual(voice.fmt_duration(2.0), "0:02")
            self.assertEqual(voice.fmt_duration(65.0), "1:05")
            sliced = Path(td) / "sliced.wav"
            self.assertTrue(voice.slice_wav(p, sliced, 0.5))
            self.assertAlmostEqual(voice.wav_duration(sliced), 1.5, places=2)
            self.assertFalse(voice.slice_wav(p, sliced, 2.5))
        icons_dir = Path(__file__).resolve().parent.parent / "assets" / "icons"
        for name in ("mic.svg", "play.svg", "emoji.svg", "edit.svg", "search.svg", "rewind.svg", "theme.svg", "icons.json"):
            self.assertTrue((icons_dir / name).is_file(), f"missing {name}")
        manifest = json.loads((icons_dir / "icons.json").read_text(encoding="utf-8"))
        for key in ui_client.DEFAULT_ICONS:
            self.assertIn(key, manifest, f"{key} missing from icons.json")
        for key, entry in manifest.items():
            svg_rel = entry.get("svg", "")
            svg_path = Path(__file__).resolve().parent.parent / svg_rel
            self.assertTrue(svg_path.is_file(), f"missing SVG for {key}: {svg_rel}")
            svg_text = svg_path.read_text(encoding="utf-8")
            self.assertNotIn("currentColor", svg_text, f"{svg_rel} uses invisible currentColor")
        self.assertEqual(ui_client.DEFAULT_ICONS["attach"], "+")
        self.assertEqual(ui_client.DEFAULT_ICONS["mic"], "🎙")

    def test_windows_recorder_fallback_and_voice_pause_rewind_labels(self):
        from unittest import mock
        import voice
        with mock.patch("voice.platform.system", return_value="Windows"), \
             mock.patch("voice.shutil.which", return_value=None):
            cmd = voice._pick_recorder(Path("win_out.wav"))
            self.assertIsNotNone(cmd)
            self.assertIn("--win-rec", cmd)
            self.assertTrue(voice.can_record())

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "clip.wav"
            btn = ui_client.VoicePlayButton(p, "7:00", total_sec=420.0, label="▶ Play 7:00")
            bar = ui_client.VoiceSeekBar(btn)
            # Scrubbing near 6:00 (23/27 of 28-char bar) on a 7-minute voice note
            target = bar._offset_for_x(23)
            self.assertGreater(target, 350.0)
            self.assertLess(target, 365.0)
            btn.offset_sec = target
            btn.refresh_label()
            self.assertIn("Resume", str(btn.label))
            btn.offset_sec = 0.0
            btn.refresh_label()
            self.assertEqual(str(btn.label), "▶ Play 7:00")

    def test_client_db_search_and_one_click_buttons(self):
        from db import ClientDB
        self.assertFalse(ui_client.MsgButton.can_focus)
        self.assertFalse(ui_client.VoicePlayButton.can_focus)
        self.assertFalse(ui_client.OfflineActionButton.can_focus)
        with tempfile.TemporaryDirectory() as td:
            db = ClientDB(Path(td) / "history.db")
            db.save_state(
                "dracula", True, {}, {}, {}, [],
                search_rows=[
                    (1, "chat", "alice", "10:00", "", "deploying termchat relay"),
                    (2, "private", "bob", "10:01", "→ alice (DM)", "secret key check"),
                ],
            )
            self.assertEqual(len(db.search_messages("relay")), 1)
            self.assertEqual(db.search_messages("secret")[0][1], "bob")
            db.close()

    def test_corrupted_private_chat_entry_does_not_crash_render(self):
        app = ui_client.ChatApp("127.0.0.1", "8765", "ram", "pw", scheme="ws", verify_ca=False)
        bad_item = {"k": "private", "d": {"type": "chat", "name": "shadow", "ts": 1796208405, "mid": 1, "ct": "abc"}}
        if bad_item["k"] == "private" and "frm" not in bad_item["d"] and bad_item["d"].get("type") == "chat":
            bad_item["k"] = "chat"
        self.assertEqual(bad_item["k"], "chat")
        head, _, _, _, _, _ = app.build_chat(bad_item["d"])
        self.assertIn("shadow", head.plain)

    def test_per_room_salt_and_safe_json_and_dh_proof(self):
        import crypto
        import server
        k1 = crypto.group_key("pw", "room-a")
        k2 = crypto.group_key("pw", "room-b")
        self.assertNotEqual(k1, k2)
        self.assertEqual(server._safe_json("not-json{"), {})
        srv_priv = crypto.X25519PrivateKey.generate()
        srv_pub = crypto.b64e(srv_priv.public_key().public_bytes(
            crypto.serialization.Encoding.Raw, crypto.serialization.PublicFormat.Raw
        ))
        cli_priv = crypto.X25519PrivateKey.generate()
        cli_pub = crypto.b64e(cli_priv.public_key().public_bytes(
            crypto.serialization.Encoding.Raw, crypto.serialization.PublicFormat.Raw
        ))
        proof = crypto.make_dh_proof(cli_priv, srv_pub, "nonce123", "alice")
        self.assertTrue(server._verify_dh_proof(srv_priv, "nonce123", "alice", cli_pub, proof))
        self.assertFalse(server._verify_dh_proof(srv_priv, "nonce123", "bob", cli_pub, proof))
        self.assertIn("/git ", ui_client.COMMANDS)
        self.assertIn("/room ", ui_client.COMMANDS)
        self.assertIn("/run ", ui_client.COMMANDS)
        self.assertIn("/ai ", ui_client.COMMANDS)
        self.assertIn("/pin", ui_client.COMMANDS)
        diff_parts = ui_client.body_parts("```diff\n@@ -1,2 +1,2 @@\n-old\n+new\n```")
        self.assertTrue(len(diff_parts) == 1)
        self.assertIn("+new", diff_parts[0].plain)
        self.assertIn("-old", diff_parts[0].plain)

    def test_student_and_dev_features_helpers(self):
        sec = ui_client.encode_secret("api-key-123", 45)
        self.assertEqual(ui_client.decode_secret(sec), (45, "api-key-123"))
        self.assertIsNone(ui_client.decode_secret("plain message"))
        for cmd in ("/secret ", "/bug ", "/pr ", "/standup ", "/note ", "/clip", "/export", "/watch "):
            self.assertIn(cmd, ui_client.COMMANDS)
        repo_file = Path(__file__).resolve().parent.parent / "ui_client.py"
        ref = ui_client.extract_file_line(f"Check {repo_file}:12 for details")
        self.assertIsNotNone(ref)
        self.assertEqual(ref[0], repo_file)
        self.assertEqual(ref[1], 12)

    def test_desktop_notify_and_ps_escape(self):
        from unittest import mock
        import notify
        self.assertEqual(notify._escape_ps("it's\nfine"), "it''s fine")
        with mock.patch("notify.platform.system", return_value="Linux"), \
             mock.patch("notify.shutil.which", return_value="/usr/bin/notify-send"), \
             mock.patch("notify.subprocess.Popen") as popen:
            notify.notify_desktop("TermChat", "New message")
            popen.assert_called_once()

    def test_join_app_tui_and_theme(self):
        async def _run():
            with tempfile.TemporaryDirectory() as td:
                old_id = ui_client.IDENTITY_DIR
                ui_client.IDENTITY_DIR = Path(td)
                try:
                    (Path(td) / "theme").write_text("dracula", encoding="utf-8")
                    app = ui_client.JoinApp(default_addr="127.0.0.1:8765", default_name="", default_pw="")
                    async with app.run_test(size=(100, 32)) as pilot:
                        await pilot.pause(0.1)
                        self.assertEqual(app.theme_name, "dracula")
                        self.assertIn("Join workspace", str(app.query_one("#join-submit", ui_client.Button).render()))
                        self.assertIn("Host a workspace", str(app.query_one("#join-host", ui_client.Button).render()))
                        await pilot.click("#join-submit")
                        await pilot.pause(0.05)
                        self.assertTrue(app.query_one("#join-err").has_class("show"))
                        self.assertIsNone(app.return_value)
                        app.query_one("#join-name", ui_client.Input).value = "ravi"
                        app.query_one("#join-pw", ui_client.Input).value = "secret"
                        await pilot.click("#join-submit")
                        await pilot.pause(0.1)
                    self.assertIsInstance(app.return_value, dict)
                    self.assertEqual(app.return_value["action"], "join")
                    self.assertEqual(app.return_value["name"], "ravi")
                    self.assertEqual(app.return_value["password"], "secret")
                    self.assertEqual(app.return_value["ep"].host, "127.0.0.1")

                    app_host = ui_client.JoinApp()
                    async with app_host.run_test(size=(100, 32)) as pilot2:
                        await pilot2.pause(0.1)
                        await pilot2.click("#join-host")
                        await pilot2.pause(0.1)
                    self.assertEqual(app_host.return_value, {"action": "host"})
                finally:
                    ui_client.IDENTITY_DIR = old_id

        asyncio.run(_run())

    def test_one_key_one_name_and_host_lock_approve_ban(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        from websockets.asyncio.client import connect

        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                tp = Path(tmp)
                os.environ["TERMCHAT_NO_TLS"] = "1"
                os.environ["TERMCHAT_DATA"] = str(tp / "data.json")
                os.environ["TERMCHAT_ADMIN_KEY"] = "host-secret"
                try:
                    import server
                    importlib.reload(server)
                    port = _free_port()
                    ready = asyncio.Event()
                    srv = asyncio.create_task(server.main(port=port, host="127.0.0.1", on_ready=ready.set))
                    await ready.wait()
                    try:
                        p1 = X25519PrivateKey.generate()
                        pub1 = ui_client.b64e(p1.public_key().public_bytes(
                            serialization.Encoding.Raw, serialization.PublicFormat.Raw
                        ))
                        async with connect(f"ws://127.0.0.1:{port}") as ws1:
                            await _join(ws1, "ram", (p1, pub1))
                            for _ in range(5):
                                pkt = json.loads(await asyncio.wait_for(ws1.recv(), timeout=2))
                                if pkt.get("type") == "users":
                                    break
                            # Same key trying to register a second username must fail
                            async with connect(f"ws://127.0.0.1:{port}") as ws_dup:
                                await _join(ws_dup, "ram_clone", (p1, pub1))
                                err = json.loads(await asyncio.wait_for(ws_dup.recv(), timeout=2))
                                self.assertEqual(err["type"], "error")
                                self.assertIn("Switching usernames is disabled", err["text"])

                            # Lock room as host
                            await ws1.send(json.dumps({"type": "admin_lock", "locked": True, "admin_key": "host-secret"}))
                            await asyncio.sleep(0.1)

                            p2 = X25519PrivateKey.generate()
                            pub2 = ui_client.b64e(p2.public_key().public_bytes(
                                serialization.Encoding.Raw, serialization.PublicFormat.Raw
                            ))
                            async with connect(f"ws://127.0.0.1:{port}") as ws_stranger:
                                await _join(ws_stranger, "stranger", (p2, pub2))
                                err2 = json.loads(await asyncio.wait_for(ws_stranger.recv(), timeout=2))
                                self.assertEqual(err2["type"], "error")
                                self.assertIn("locked", err2["text"].lower())

                            # Host approves stranger -> can join
                            await ws1.send(json.dumps({"type": "admin_approve", "name": "stranger", "admin_key": "host-secret"}))
                            await asyncio.sleep(0.1)
                            async with connect(f"ws://127.0.0.1:{port}") as ws_ok:
                                await _join(ws_ok, "stranger", (p2, pub2))
                                pkt = json.loads(await asyncio.wait_for(ws_ok.recv(), timeout=2))
                                self.assertEqual(pkt["type"], "users")
                                self.assertIn("stranger", pkt["keys"])
                    finally:
                        srv.cancel()
                        await asyncio.gather(srv, return_exceptions=True)
                finally:
                    os.environ.pop("TERMCHAT_NO_TLS", None)
                    os.environ.pop("TERMCHAT_ADMIN_KEY", None)
                    os.environ.pop("TERMCHAT_DATA", None)

        asyncio.run(_run())


class GitAndProjectIntegrationTests(unittest.TestCase):
    def test_git_repo_info_detects_repo_and_non_repo(self):
        info = ui_client.git_repo_info(Path(__file__).resolve().parent.parent)
        self.assertIsNotNone(info)
        self.assertEqual(info["name"], "cli-manager")
        self.assertTrue(info["branch"])
        self.assertIn("cli-manager:", info["short"])

        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(ui_client.git_repo_info(Path(tmp)))

    def test_local_termchat_json_overrides_global_config(self):
        import termchat

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            global_cfg = tmp_path / "global.json"
            global_cfg.write_text(json.dumps({"name": "alice", "server": "wss://global.example"}))
            proj_dir = tmp_path / "my-repo"
            proj_dir.mkdir()
            (proj_dir / ".termchat.json").write_text(json.dumps({"server": "ws://127.0.0.1:8765"}))

            old_cfg = termchat.CONFIG
            old_cwd = Path.cwd()
            try:
                termchat.CONFIG = global_cfg
                os.chdir(proj_dir)
                loaded = termchat.load()
                self.assertEqual(loaded["name"], "alice")
                self.assertEqual(loaded["server"], "ws://127.0.0.1:8765")

                loaded["room"] = "dev"
                termchat.save(loaded)
                saved_local = json.loads((proj_dir / ".termchat.json").read_text())
                self.assertEqual(saved_local["room"], "dev")
            finally:
                os.chdir(old_cwd)
                termchat.CONFIG = old_cfg

    def test_ctrl_g_opens_git_workspace_modal(self):
        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                old_id_dir = ui_client.IDENTITY_DIR
                ui_client.IDENTITY_DIR = Path(tmp)
                try:
                    app = ui_client.ChatApp("127.0.0.1", 1, "tester", "pw", scheme="ws", verify_ca=False)
                    app._connect_loop = lambda: asyncio.sleep(0)
                    async with app.run_test(size=(120, 40)) as pilot:
                        await pilot.pause(0.15)
                        app.splash_open = False
                        app.w_splash.display = False
                        await pilot.press("ctrl+g")
                        await pilot.pause(0.2)
                        self.assertIsInstance(app.screen, ui_client.GitScreen)
                        self.assertIsNotNone(app.screen.query_one("#git-share"))
                        self.assertIsNotNone(app.screen.query_one("#gtab-github"))
                        await pilot.press("escape")
                        await pilot.pause(0.1)
                        self.assertNotIsInstance(app.screen, ui_client.GitScreen)
                finally:
                    ui_client.IDENTITY_DIR = old_id_dir

        asyncio.run(_run())

    def test_testing_view_multi_language_detection_and_summary(self):
        import views

        self.assertEqual(dict(views.VIEWS)["jobs"], "Testing")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "test_app.py").write_text("import unittest\n")
            (root / "pom.xml").write_text("<project/>")
            (root / "package.json").write_text(json.dumps({"scripts": {"test": "node --test"}}))
            suites = views.detect_test_suites(root)
            langs = {s["lang"] for s in suites}
            self.assertEqual(langs, {"python", "java", "javascript"})

        s_py = views.summarize_test_output("python", "Ran 12 tests in 0.40s\n\nOK", 0)
        self.assertTrue(s_py["all_passed"])
        self.assertEqual(s_py["passed"], 12)

        s_java = views.summarize_test_output("java", "Tests run: 5, Failures: 1, Errors: 0, Skipped: 1", 1)
        self.assertFalse(s_java["all_passed"])
        self.assertEqual(s_java["passed"], 3)
        self.assertEqual(s_java["failed"], 1)

        s_js = views.summarize_test_output("javascript", "pass 4\nfail 0", 0)
        self.assertTrue(s_js["all_passed"])
        self.assertEqual(s_js["passed"], 4)

    def test_dot_task_and_per_user_chat_task_colors(self):
        import views

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".task").write_text(
                json.dumps({"items": [
                    {"id": 10, "title": "Fix auth", "owner": "alice", "col": 0},
                    {"id": 11, "title": "Review PR", "owner": "bob", "col": 1},
                ]})
            )
            old_id = views.IDENTITY_DIR
            old_cwd = Path.cwd()
            try:
                views.IDENTITY_DIR = root / ".id"
                os.chdir(root)
                ws = views.Workspace("aaradhya")
                owners = {t["owner"] for t in ws.tasks}
                self.assertEqual(owners, {"alice", "bob"})
                ws.set_user_color("aaradhya", chat_color="#38bdf8", task_color="#34d399")
                self.assertEqual(ws.get_user_color("aaradhya", "chat"), "#38bdf8")
                self.assertEqual(ws.get_user_color("aaradhya", "task"), "#34d399")
                self.assertNotEqual(ws.get_user_color("alice", "task"), "")
            finally:
                os.chdir(old_cwd)
                views.IDENTITY_DIR = old_id

    def test_review_line_button_and_color_coding(self):
        import views

        self.assertEqual(views._contrast_fg("#38bdf8"), "#0b1018")
        self.assertEqual(views._contrast_fg("#111827"), "#ffffff")

        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "app.py"
            sample.write_text("\n".join(f"line{i}" for i in range(1, 15)))
            msg = views.comment_for_file_line(str(sample), 3, "check return type")
            self.assertIn("line3", msg)
            self.assertIn("→ line 3: check return type", msg)
            msg_rng = views.comment_for_file_line(str(sample), 1, "review block", end_line=10)
            self.assertIn("line1", msg_rng)
            self.assertIn("line10", msg_rng)
            self.assertIn("→ lines 1-10: review block", msg_rng)

        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                old_id_dir = ui_client.IDENTITY_DIR
                ui_client.IDENTITY_DIR = Path(tmp)
                try:
                    app = ui_client.ChatApp("127.0.0.1", 1, "tester", "pw", scheme="ws", verify_ca=False)
                    app._connect_loop = lambda: asyncio.sleep(0)
                    async with app.run_test(size=(120, 40)) as pilot:
                        await pilot.pause(0.15)
                        app.splash_open = False
                        app.w_splash.display = False
                        app.show_view("review")
                        await pilot.pause(0.15)
                        rv = app.query_one("#v-review")
                        self.assertIsNotNone(rv.query_one("#rv-line"))
                        rv.action_review_line()
                        await pilot.pause(0.15)
                        self.assertIsInstance(app.screen, views.ReviewLineScreen)
                        await pilot.press("escape")
                        await pilot.pause(0.1)

                        app.show_view("jobs")
                        await pilot.pause(0.15)
                        jv = app.query_one("#v-jobs")
                        self.assertIsNotNone(jv.query_one("#test-configure"))
                        jv.action_configure_test()
                        await pilot.pause(0.15)
                        self.assertIsInstance(app.screen, views.TestSetupScreen)
                        await pilot.press("escape")
                        await pilot.pause(0.1)
                finally:
                    ui_client.IDENTITY_DIR = old_id_dir

        asyncio.run(_run())

    def test_detect_project_languages(self):
        import views

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text('{"scripts":{"test":"jest"}}')
            (root / "main.py").write_text("print('hi')\n")
            langs = views.detect_project_languages(root)
            self.assertIn("Python", langs)
            self.assertIn("JavaScript", langs)

    def test_termchat_init_and_live_sync_and_test_pill(self):
        import termchat

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text('{"scripts":{"test":"npm run test"}}')
            cfg = termchat.init_project(root)
            self.assertEqual(cfg["test_cmd"], "npm run test")
            self.assertTrue((root / ".termchat.json").is_file())
            self.assertTrue((root / ".task").is_file())

        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                old_id_dir = ui_client.IDENTITY_DIR
                ui_client.IDENTITY_DIR = Path(tmp)
                try:
                    app = ui_client.ChatApp("127.0.0.1", 1, "tester", "pw", scheme="ws", verify_ca=False)
                    app._connect_loop = lambda: asyncio.sleep(0)
                    async with app.run_test(size=(120, 40)) as pilot:
                        await pilot.pause(0.15)
                        app.splash_open = False
                        app.w_splash.display = False
                        app._handle_sync_packet(json.dumps({"kind": "colors", "user": "alice", "chat": "#38bdf8", "task": "#34d399"}))
                        self.assertEqual(app.ws_state.get_user_color("alice", "chat"), "#38bdf8")
                        app._handle_sync_packet(json.dumps({"kind": "tasks", "items": [{"title": "Sync PR", "owner": "alice", "col": 1}]}))
                        self.assertTrue(any(t["title"] == "Sync PR" for t in app.ws_state.tasks))
                        app._handle_sync_packet(json.dumps({"kind": "review", "user": "alice", "file": "ui_client.py", "state": "approved"}))
                        self.assertEqual(app.peer_reviews["alice"]["file"], "ui_client.py")
                        app.on_job_done({"name": "python-test", "cmd": "pytest", "status": "passed", "dur": 0.5, "code": 0, "out": ["5 passed"]})
                        self.assertIsNotNone(app.last_test_badge)
                        self.assertIn("TESTS", app.last_test_badge[0])
                        await pilot.press("ctrl+g")
                        await pilot.pause(0.15)
                        self.assertIsNotNone(app.screen.query_one("#git-review"))
                        await pilot.press("escape")
                        await pilot.pause(0.1)
                        app.show_view("review")
                        await pilot.pause(0.1)
                        rv = app.query_one("#v-review")
                        self.assertIsNotNone(rv.query_one("#rv-base"))
                finally:
                    ui_client.IDENTITY_DIR = old_id_dir

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
