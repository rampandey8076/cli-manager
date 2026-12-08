"""TermChat launcher (Team RAEV).

  python termchat.py                        join from anywhere (wss://... internet URL, invite code, or ip:port)
  python termchat.py server [port]          start encrypted server (internet wss:// + local LAN simultaneously)
  python termchat.py server --lan [port]    start offline local-network-only server
  python termchat.py public [port]          same as server [--tunnel auto|cloudflare|ssh]
"""
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
from getpass import getpass
from pathlib import Path

from invite import encode_invite, ensure_venv, lan_ip, parse_address

CONFIG = Path.home() / ".termchat.json"      # remembers server address + name (never the password)
LOCAL_CONFIG_NAME = ".termchat.json"
# Set this once after deploying (e.g. "wss://termchat-relay.onrender.com") so teammates only enter name + password:
DEFAULT_SERVER_URL = os.environ.get("TERMCHAT_SERVER", "wss://termchat-relay.onrender.com")


def _local_config() -> Path:
    return Path.cwd() / LOCAL_CONFIG_NAME


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load():
    data = _read_json(CONFIG)
    local = _local_config()
    if local.exists():
        data.update(_read_json(local))
    return data


def save(data):
    target = _local_config() if _local_config().exists() else CONFIG
    try:
        target.write_text(json.dumps(data, indent=2))
    except OSError:
        pass


def ask(prompt, default=""):
    shown = f" [{default}]" if default else ""
    return input(f"{prompt}{shown}: ").strip() or default


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _auto_update():
    """If cloned via git, silently fast-forward pull latest updates and reload once."""
    if os.environ.get("TERMCHAT_NO_AUTO_UPDATE") == "1" or os.environ.get("_TERMCHAT_UPDATED") == "1":
        return
    repo = Path(__file__).resolve().parent
    stamp = Path.home() / ".termchat" / "last_pull"
    try:
        import time
        if stamp.exists() and time.time() - stamp.stat().st_mtime < 300:
            return
    except OSError:
        pass
    git_bin = shutil.which("git")
    if not git_bin or not (repo / ".git").is_dir():
        return
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text("1", encoding="utf-8")
        before = subprocess.check_output([git_bin, "-C", str(repo), "rev-parse", "HEAD"], timeout=1.0, stderr=subprocess.DEVNULL).strip()
        subprocess.run([git_bin, "-C", str(repo), "pull", "--ff-only", "--quiet"], timeout=1.0, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        after = subprocess.check_output([git_bin, "-C", str(repo), "rev-parse", "HEAD"], timeout=2, stderr=subprocess.DEVNULL).strip()
        if after and after != before:
            print("Updated TermChat to latest version.")
            os.environ["_TERMCHAT_UPDATED"] = "1"
            if os.name == "nt":
                raise SystemExit(subprocess.call([sys.executable, *sys.argv]))
            os.execv(sys.executable, [sys.executable, *sys.argv])
    except Exception:
        pass


def _check_server_password(ep, password: str):
    """Fetch per-server salt via hello->challenge, compute gkey, and check pw_tag. Returns (ok_or_None, gkey)."""
    import ssl
    from websockets.asyncio.client import connect
    from crypto import PROTOCOL, derive_keys, make_ca_ssl_context

    async def _probe():
        kw = {}
        if ep.scheme == "wss":
            if ep.verify_ca:
                kw["ssl"] = make_ca_ssl_context()
            else:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                kw["ssl"] = ctx
        gkey = None
        try:
            async with connect(ep.ws_url, open_timeout=2.0, **kw) as ws:
                await ws.send(json.dumps({"type": "hello", "v": PROTOCOL}))
                ch = json.loads(await asyncio.wait_for(ws.recv(), timeout=1.5))
                if ch.get("type") != "challenge" or ch.get("v") != PROTOCOL:
                    return None, None
                gkey, auth = derive_keys(password, ch.get("salt", ""))
                await ws.send(json.dumps({"type": "check_pw", "auth": auth}))
                raw = await asyncio.wait_for(ws.recv(), timeout=1.5)
                d = json.loads(raw)
                if d.get("type") == "pw_check":
                    return bool(d.get("ok")), gkey
        except Exception:
            return None, gkey
        return None, gkey

    return asyncio.run(_probe())


def _join_cli(cfg, default_no_tls: bool):
    ep = None
    env_server = os.environ.get("TERMCHAT_SERVER")
    saved_host = env_server or (None if "--ask-server" in sys.argv else cfg.get("host"))
    if saved_host:
        try:
            ep = parse_address(saved_host, default_no_tls=default_no_tls)
            print(f"Server: {ep.display}")
        except ValueError:
            ep = None
    while ep is None:
        raw = ask("Internet wss:// URL, invite code, or server address", cfg.get("host") or DEFAULT_SERVER_URL)
        try:
            ep = parse_address(raw, default_no_tls=default_no_tls)
        except ValueError as e:
            print(f"Invalid address ({e}). Try a wss://... URL, invite code, or ip:port.")
    if ep.is_invite:
        print(f"Invite accepted: {ep.display}")

    name = ""
    while not name or " " in name:
        name = ask("Your name", cfg.get("name", ""))
        if " " in name:
            print("Name can't contain spaces.")
    save({"host": ep.save_value, "name": name})
    from ui_client import BAD_PASSWORD_EXIT, ChatApp

    env_pw = os.environ.get("TERMCHAT_PASSWORD")
    for attempt in range(1, 4):
        if env_pw is not None and attempt == 1:
            password = env_pw
        elif attempt == 1:
            password = getpass("Write password to enter (hidden, Enter = none): ")
        else:
            password = getpass(f"Write password to enter (attempt {attempt}/3): ")
        ok, gkey = _check_server_password(ep, password)
        if ok is False:
            if attempt < 3:
                print("Wrong password. Please try again.")
                continue
            print("Wrong password (3/3 attempts). Exiting.")
            raise SystemExit(1)
        app = ChatApp(
            ep.host,
            ep.port,
            name,
            password,
            scheme=ep.scheme,
            verify_ca=ep.verify_ca,
            path=ep.path,
            gkey=gkey,
        )
        app.run()
        if app.return_code == BAD_PASSWORD_EXIT:
            if attempt < 3:
                print("Wrong password. Please try again.")
                continue
            print("Wrong password (3/3 attempts). Exiting.")
            raise SystemExit(1)
        break


def run_notify_daemon():
    """Lightweight background notifier: alerts on new messages/errors & when internet reconnects."""
    cfg = load()
    default_no_tls = os.environ.get("TERMCHAT_NO_TLS") == "1"
    raw_host = os.environ.get("TERMCHAT_SERVER") or cfg.get("host") or DEFAULT_SERVER_URL
    ep = parse_address(raw_host, default_no_tls=default_no_tls)
    name = (cfg.get("name") or ask("Your name", "")).strip().lower()
    password = os.environ.get("TERMCHAT_PASSWORD") or getpass("Write password for notifications (hidden, Enter = none): ")

    from cryptography.hazmat.primitives import serialization
    from websockets.asyncio.client import connect
    from crypto import (PROTOCOL, b64e, derive_keys, dm_key, load_identity, make_ca_ssl_context, make_dh_proof,
                        open_chat, open_dm)
    from notify import notify_desktop

    priv = load_identity(name)
    pub = b64e(priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    print(f"TermChat background notifier running for {name} @ {ep.display} (Ctrl+C to stop)...")

    async def _loop():
        import ssl
        import time
        keys = {}
        last_err = ""
        was_down = False
        while True:
            kw = {}
            if ep.scheme == "wss":
                if ep.verify_ca:
                    kw["ssl"] = make_ca_ssl_context()
                else:
                    ctx = ssl.create_default_context()
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                    kw["ssl"] = ctx
            try:
                async with connect(ep.ws_url, open_timeout=18 if ep.verify_ca else 6, ping_interval=15, ping_timeout=10, **kw) as ws:
                    await ws.send(json.dumps({"type": "hello", "v": PROTOCOL}))
                    ch = json.loads(await asyncio.wait_for(ws.recv(), timeout=4.0))
                    if ch.get("type") != "challenge" or ch.get("v") != PROTOCOL:
                        raise RuntimeError("Server version is incompatible")
                    gkey, auth = derive_keys(password, ch.get("salt", ""))
                    await ws.send(json.dumps({
                        "type": "join", "name": name, "pub": pub,
                        "proof": make_dh_proof(priv, ch["srv_pub"], ch["nonce"], name),
                        "auth": auth, "notify_only": True, "since_mid": 999999999,
                    }))
                    if was_down:
                        notify_desktop("TermChat Connected", f"Internet reached: {ep.display}")
                        was_down = False
                    last_err = ""
                    async for raw in ws:
                        d = json.loads(raw)
                        t = d.get("type")
                        if t == "users":
                            for u, k in d.get("keys", {}).items():
                                keys.setdefault(u, k)
                        elif t == "chat" and d.get("name") != name:
                            if time.time() - (d.get("ts") or 0) < 30:
                                txt = "" if gkey else d.get("text", "")
                                if gkey:
                                    try:
                                        txt = open_chat(gkey, d)
                                    except Exception:
                                        txt = "New encrypted message"
                                notify_desktop(f"#{d.get('room') or 'general'} · {d['name']}", txt[:160])
                        elif t == "private" and d.get("frm") != name:
                            txt = "New private message"
                            if d.get("ct") and d.get("frm") in keys:
                                try:
                                    txt = open_dm(dm_key(priv, keys[d["frm"]]), d)
                                except Exception:
                                    pass
                            notify_desktop(f"Private DM · {d['frm']}", txt[:160])
                        elif t == "error":
                            notify_desktop("TermChat Error", d.get("text", "Server error"))
            except Exception as e:
                was_down = True
                err_s = str(e) or type(e).__name__
                if err_s != last_err:
                    last_err = err_s
                    notify_desktop("TermChat Connection Issue", err_s[:160])
                await asyncio.sleep(3.0)

    asyncio.run(_loop())


def join():
    _auto_update()
    cfg = load()
    default_no_tls = os.environ.get("TERMCHAT_NO_TLS") == "1"
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        _join_cli(cfg, default_no_tls)
        return

    from ui_client import BAD_PASSWORD_EXIT, ChatApp, JoinApp

    env_server = os.environ.get("TERMCHAT_SERVER")
    default_addr = env_server or ("" if "--ask-server" in sys.argv else (cfg.get("host") or DEFAULT_SERVER_URL))
    default_name = cfg.get("name") or os.environ.get("USER") or os.environ.get("USERNAME") or ""
    default_pw = os.environ.get("TERMCHAT_PASSWORD", "")
    err_msg = ""
    focus_field = ""

    for attempt in range(1, 4):
        res = JoinApp(
            default_addr=default_addr,
            default_name=default_name,
            default_pw=default_pw,
            error=err_msg,
            focus_field=focus_field,
            default_no_tls=default_no_tls,
        ).run()
        if not res:
            return
        if res.get("action") == "host":
            serve()
            return
        ep = res["ep"]
        name = res["name"]
        password = res["password"]
        default_addr = ep.save_value
        default_name = name
        default_pw = ""
        save({"host": ep.save_value, "name": name})

        app = ChatApp(
            ep.host,
            ep.port,
            name,
            password,
            scheme=ep.scheme,
            verify_ca=ep.verify_ca,
            path=ep.path,
        )
        app.run()
        if app.return_code == BAD_PASSWORD_EXIT:
            if attempt < 3:
                err_msg = (
                    f"Wrong password (attempt {attempt}/3). Try again — or if using a shared relay, "
                    "another user/restart may have set its password (host your own with 'Host a workspace')."
                )
                focus_field = "pw"
                continue
            print("Wrong password (3/3 attempts). Exiting.")
            raise SystemExit(1)
        break


def _parse_serve_args(argv, force_public=False):
    public = True if force_public else (os.environ.get("TERMCHAT_LAN_ONLY") != "1")
    preferred = "auto"
    port = "8765"
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("--public", "-p"):
            public = True
        elif arg in ("--lan", "--local", "--offline"):
            public = False
        elif arg == "--tunnel" and i + 1 < len(argv):
            i += 1
            preferred = argv[i]
        elif arg.startswith("--tunnel="):
            preferred = arg.split("=", 1)[1]
        elif arg.isdigit():
            port = arg
        else:
            print(f"Unknown option: {arg}")
            print(__doc__)
            sys.exit(2)
        i += 1
    return public, preferred, port


async def _supervise_tunnel(tunnel_port: int, preferred: str):
    import server
    import tunnel

    def on_url(wss_url: str, provider: str):
        server.set_public_url(wss_url)
        print("\n" + "=" * 62)
        print(f"ANYWHERE ON THE INTERNET (E2E Encrypted · {provider} tunnel)")
        print(f"  {wss_url}")
        print("Teammates on ANY network run:  python termchat.py")
        print("and paste that wss:// address + your team password.")
        print("(Host on this laptop can join with:  localhost  or that URL)")
        print("=" * 62 + "\n")

    while True:
        try:
            await tunnel.run_tunnel(tunnel_port, preferred=preferred, on_url=on_url)
        except asyncio.CancelledError:
            server.set_public_url(None)
            raise
        except RuntimeError as e:
            server.set_public_url(None)
            first_line = str(e).splitlines()[0]
            print(f"\n[!] Internet tunnel unavailable ({first_line})")
            print("    Server is still running locally; retrying internet tunnel in 12s...\n")
            await asyncio.sleep(12)


async def _run_dual(port: int, tunnel_port: int | None, preferred: str):
    import server

    ready = asyncio.Event()
    server_task = asyncio.create_task(
        server.main(port=port, host="0.0.0.0", on_ready=ready.set, tunnel_port=tunnel_port)
    )
    await ready.wait()

    tasks = {server_task}
    if tunnel_port is not None:
        print(f"Opening free public tunnel ({preferred}) so teammates on any network can join...")
        tasks.add(asyncio.create_task(_supervise_tunnel(tunnel_port, preferred)))

    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    for task in done:
        exc = task.exception()
        if exc:
            print(f"\nStopped: {exc}")
            sys.exit(1)


def serve(force_public=False):
    public, preferred, port = _parse_serve_args(sys.argv[2:], force_public=force_public)
    ip = lan_ip()
    print(f"Local / nearby address:  {ip}:{port}")
    try:
        print(f"Local invite code:       {encode_invite(ip, port)}")
    except ValueError:
        pass

    tunnel_port = None
    if public:
        import tunnel

        try:
            picked = tunnel.pick_provider(preferred)
        except ValueError as e:
            print(e)
            sys.exit(2)
        if not picked:
            print("[!] No tunnel binary (cloudflared or ssh) found; running local network only.")
            print(tunnel.install_help())
        else:
            tunnel_port = _free_loopback_port()

    sys.argv = ["server.py", port]
    try:
        asyncio.run(_run_dual(int(port), tunnel_port, preferred))
    except KeyboardInterrupt:
        print("\nServer stopped.")


def init_project(root: Path | None = None) -> dict:
    """Scaffold project-local .termchat.json and .task for team collaboration."""
    base = root or Path.cwd()
    cfg_path = base / LOCAL_CONFIG_NAME
    task_path = base / ".task"
    existing = _read_json(cfg_path)
    test_cmd = existing.get("test_cmd", "")
    if not test_cmd:
        if (base / "package.json").exists():
            test_cmd = "npm run test"
        elif (base / "pom.xml").exists():
            test_cmd = "mvn test"
        elif (base / "tests").is_dir():
            test_cmd = "python -m unittest discover -s tests -v"
        elif any(base.glob("test_*.py")):
            test_cmd = "pytest -q"
    cfg = {
        "server": existing.get("server") or DEFAULT_SERVER_URL,
        "room": existing.get("room") or "general",
        "test_cmd": test_cmd,
    }
    if existing.get("name"):
        cfg["name"] = existing["name"]
    cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    if not task_path.exists():
        task_path.write_text(json.dumps({"items": []}, indent=2) + "\n", encoding="utf-8")
    return cfg


def main():
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "server":
            serve(force_public=False)
        elif len(sys.argv) > 1 and sys.argv[1] == "public":
            serve(force_public=True)
        elif len(sys.argv) > 1 and sys.argv[1] == "init":
            cfg = init_project()
            print(f"Initialized TermChat in {Path.cwd()} (.termchat.json + .task)")
            print(f"  server   : {cfg['server']}")
            print(f"  room     : #{cfg['room']}")
            if cfg.get("test_cmd"):
                print(f"  test_cmd : {cfg['test_cmd']}")
        elif len(sys.argv) > 1 and sys.argv[1] in ("--notify", "notify"):
            run_notify_daemon()
        elif len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help", "help"):
            print(__doc__)
        else:
            join()
    except (KeyboardInterrupt, EOFError):
        print("\nBye!")


if __name__ == "__main__":
    ensure_venv(__file__, required=("websockets", "cryptography", "textual"))
    main()
