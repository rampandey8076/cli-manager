"""Zero-account public tunnels for TermChat (Cloudflare Quick Tunnel or localhost.run over SSH)."""
import asyncio
import inspect
import re
import shutil

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07]*\x07")

PROVIDERS = {
    "cloudflare": {
        "bin": "cloudflared",
        "pattern": re.compile(r"https://([a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.trycloudflare\.com)\b"),
    },
    "ssh": {
        "bin": "ssh",
        "pattern": re.compile(r"https://([a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.lhr\.life)\b"),
    },
}


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def pick_provider(preferred: str = "auto") -> tuple[str, str] | None:
    """Return (provider_name, executable_path) or None if no supported tunnel binary is found."""
    pref = (preferred or "auto").strip().lower()
    if pref == "auto":
        order = ("cloudflare", "ssh")
    elif pref in PROVIDERS:
        order = (pref,)
    else:
        raise ValueError(f"Unknown tunnel provider '{preferred}'. Choose: auto, cloudflare, ssh.")

    for name in order:
        exe = shutil.which(PROVIDERS[name]["bin"])
        if exe:
            return name, exe
    return None


def build_command(provider: str, exe: str, port: int) -> list[str]:
    if provider == "cloudflare":
        return [exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"]
    if provider == "ssh":
        return [
            exe,
            "-T",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ExitOnForwardFailure=yes",
            "-o",
            "ServerAliveInterval=30",
            "-R",
            f"80:127.0.0.1:{port}",
            "nokey@localhost.run",
        ]
    raise ValueError(f"Unknown tunnel provider: {provider}")


def extract_tunnel_url(line: str, provider: str) -> str | None:
    """Extract a public wss:// URL from a tunnel log line, stripping ANSI escapes first."""
    clean = strip_ansi(line)
    spec = PROVIDERS.get(provider)
    if not spec:
        return None
    m = spec["pattern"].search(clean)
    return f"wss://{m.group(1)}" if m else None


async def _emit(cb, *args):
    if not cb:
        return
    res = cb(*args)
    if inspect.isawaitable(res):
        await res


def install_help() -> str:
    return (
        "No tunnel tool found. Install one of:\n"
        "  - OpenSSH client ('ssh', usually pre-installed on Linux/macOS/Windows 10+)\n"
        "  - Cloudflare Tunnel ('cloudflared'): https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/\n"
        "Or deploy server.py for free on Render.com (see SETUP.txt)."
    )


async def run_tunnel(port: int, preferred: str = "auto", on_url=None, on_log=None):
    """Run a free zero-account tunnel forwarding public HTTPS/WSS to 127.0.0.1:<port>."""
    picked = pick_provider(preferred)
    if not picked:
        raise RuntimeError(install_help())

    provider, exe = picked
    cmd = build_command(provider, exe, port)
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    found_url = None
    recent_lines: list[str] = []
    try:
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = strip_ansi(raw.decode("utf-8", errors="replace")).strip()
            if line:
                recent_lines.append(line)
                if len(recent_lines) > 15:
                    recent_lines.pop(0)
                await _emit(on_log, line)
            if line:
                url = extract_tunnel_url(line, provider)
                if url and url != found_url:
                    found_url = url
                    await _emit(on_url, url, provider)

        rc = await proc.wait()
        tail = "\n  ".join(recent_lines[-6:])
        if not found_url:
            raise RuntimeError(
                f"Tunnel ({provider}) exited with code {rc} before providing a public URL.\n"
                + (f"Recent output:\n  {tail}\n" if tail else "")
                + "Tip: try installing 'cloudflared' (free, no account) or deploy for free on Render.com (see SETUP.txt)."
            )
        raise RuntimeError(
            f"Tunnel ({provider}) closed unexpectedly (exit code {rc})."
            + (f"\nRecent output:\n  {tail}" if tail else "")
        )
    finally:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                proc.kill()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    pass
