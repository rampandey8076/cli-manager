"""Invite codes, address parsing, and local virtualenv bootstrap for TermChat."""
import importlib.util
import ipaddress
import os
import socket
import ssl
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


def ensure_venv(entry_file: str, required: tuple[str, ...] = ("websockets",)):
    """Re-exec using local ./venv when launched with system Python lacking dependencies."""
    if all(importlib.util.find_spec(pkg) is not None for pkg in required):
        return
    base = Path(entry_file).resolve().parent
    if os.environ.get("_TERMCHAT_VENV_EXEC") != "1":
        for name in ("venv", ".venv"):
            venv_dir = base / name
            venv_py = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            if venv_py.exists() and Path(sys.prefix).resolve() != venv_dir.resolve():
                os.environ["_TERMCHAT_VENV_EXEC"] = "1"
                if os.name == "nt":
                    raise SystemExit(subprocess.call([str(venv_py), *sys.argv]))
                os.execv(str(venv_py), [str(venv_py), *sys.argv])
    missing = ", ".join(pkg for pkg in required if importlib.util.find_spec(pkg) is None)
    print(f"Missing Python package(s): {missing}")
    print("Run setup once:")
    if os.name == "nt":
        print("  python -m venv venv && venv\\Scripts\\activate && pip install -r requirements.txt")
    else:
        print("  python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt")
    sys.exit(1)

ALPHA = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"          # no I, L, O, U (hard to confuse)


@dataclass(frozen=True)
class Endpoint:
    scheme: str
    host: str
    port: str
    path: str = ""
    verify_ca: bool = False
    is_invite: bool = False

    @property
    def url(self) -> str:
        default_port = "443" if self.scheme == "wss" else "80"
        host_part = f"[{self.host}]" if ":" in self.host else self.host
        port_part = "" if self.port == default_port else f":{self.port}"
        return f"{self.scheme}://{host_part}{port_part}{self.path}"

    @property
    def display(self) -> str:
        if self.verify_ca or self.scheme == "ws":
            return self.url
        host_part = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host_part}:{self.port}{self.path}"

    @property
    def save_value(self) -> str:
        return self.display


def _is_public_domain(host: str) -> bool:
    if not host or host.lower() == "localhost" or host.lower().endswith(".local"):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return "." in host


def parse_address(raw: str, default_no_tls: bool = False) -> Endpoint:
    """Parse an invite code, host[:port], or ws(s):// / http(s):// URL into an Endpoint."""
    s = raw.strip()
    if not s:
        raise ValueError("Empty server address")

    invite = parse_invite(s)
    if invite:
        return Endpoint(
            scheme="ws" if default_no_tls else "wss",
            host=invite[0],
            port=str(invite[1]),
            path="",
            verify_ca=False,
            is_invite=True,
        )

    lower = s.lower()
    if lower.startswith("https://"):
        s = "wss://" + s[8:]
        lower = "wss://" + lower[8:]
    elif lower.startswith("http://"):
        s = "ws://" + s[7:]
        lower = "ws://" + lower[7:]

    if lower.startswith("wss://") or lower.startswith("ws://"):
        parsed = urlparse(s)
        scheme = parsed.scheme.lower()
        host = parsed.hostname or ""
        if not host:
            raise ValueError("Invalid URL")
        port = str(parsed.port or (443 if scheme == "wss" else 80))
        path = parsed.path.rstrip("/")
        verify_ca = scheme == "wss" and port == "443" and _is_public_domain(host)
        return Endpoint(scheme=scheme, host=host, port=port, path=path, verify_ca=verify_ca)

    s = s.rstrip("/")
    if ":" in s and not s.startswith("["):
        host, port = s.rsplit(":", 1)
        if not host or not port.isdigit():
            raise ValueError("Invalid host:port address")
        scheme = "ws" if default_no_tls else "wss"
        verify_ca = scheme == "wss" and port == "443" and _is_public_domain(host)
        return Endpoint(scheme=scheme, host=host, port=port, path="", verify_ca=verify_ca)

    host = s.strip("[]")
    if _is_public_domain(host):
        return Endpoint(scheme="wss", host=host, port="443", path="", verify_ca=True)
    return Endpoint(
        scheme="ws" if default_no_tls else "wss",
        host=host,
        port="8765",
        path="",
        verify_ca=False,
    )


def describe_address(raw: str, default_no_tls: bool = False):
    """Live feedback for the join screen: -> (state, message).

    state is None (nothing typed yet), True (looks valid) or False (not recognised).
    Never raises; it only reuses parse_address so the preview matches what Join will do.
    """
    s = raw.strip()
    if not s:
        return None, ""
    if any(ch.isspace() for ch in s) and not parse_invite(s):
        return False, "Addresses can't contain spaces."
    compact = s.replace("-", "").replace(" ", "")
    if len(compact) == 11 and compact.isalnum() and not parse_invite(s):
        return False, "Looks like an invite code, but the checksum failed. Check for typos."
    try:
        ep = parse_address(s, default_no_tls=default_no_tls)
    except ValueError:
        return False, "Not recognised. Try an invite code, a wss:// URL or host:port."
    where = f"{ep.host}:{ep.port}" if ep.port not in ("443", "80") else ep.host
    if ep.is_invite:
        return True, f"Invite code OK -> {where}"
    if ep.verify_ca:
        return True, f"Public relay -> {where} (verified TLS)"
    return True, f"Direct connection -> {where}"


def lan_ip():
    """This laptop's address on the current network (no packet is sent). Works on a hotspot without internet."""
    for target in ("8.8.8.8", "10.255.255.255", "192.168.255.255"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((target, 80))
            ip = s.getsockname()[0]
            s.close()
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def _check(body):
    return ALPHA[sum(ALPHA.index(ch) * (i + 1) for i, ch in enumerate(body)) % 32]


def encode_invite(host, port):
    parts = [int(x) for x in host.split(".")]
    if len(parts) != 4 or any(not 0 <= p <= 255 for p in parts):
        raise ValueError("invite codes need an IPv4 address")
    n = int.from_bytes(bytes(parts) + int(port).to_bytes(2, "big"), "big")
    body = ""
    for _ in range(10):
        body = ALPHA[n & 31] + body
        n >>= 5
    s = body + _check(body)
    return f"{s[:4]}-{s[4:8]}-{s[8:]}"


def parse_invite(code):
    """-> (host, port) or None if this is not a valid invite code."""
    s = code.strip().upper().replace("-", "").replace(" ", "")
    s = s.replace("O", "0").replace("I", "1").replace("L", "1")
    if len(s) != 11 or any(ch not in ALPHA for ch in s) or _check(s[:10]) != s[10]:
        return None
    n = 0
    for ch in s[:10]:
        n = (n << 5) | ALPHA.index(ch)
    if n >> 48:
        return None
    b = n.to_bytes(6, "big")
    return ".".join(str(x) for x in b[:4]), int.from_bytes(b[4:], "big")


def verified_ssl_context() -> ssl.SSLContext:
    """Return a TLS client context with a working CA bundle (handles macOS python.org builds)."""
    if os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        return ssl.create_default_context()
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    ctx = ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    if not paths.cafile and not paths.capath and Path("/etc/ssl/cert.pem").is_file():
        ctx.load_verify_locations(cafile="/etc/ssl/cert.pem")
    return ctx
