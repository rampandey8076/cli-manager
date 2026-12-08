"""TermChat client (Team RAEV) - private, end-to-end encrypted team chat in your terminal.

Run: python ui_client.py <host> <port> <name> [team-password]   (or just: python termchat.py)

  hello team          to everyone (encrypted with the team password)
  @ekta hello         private message (end-to-end encrypted; kept for her if offline)
  /code file.py       share a code file with syntax highlighting   /paste  multi-line snippet
  /send file          share a file (/send @ekta file = private)
  /react up           react to the latest message   /theme dracula   /invite   /who  /fp
  F1 = About   F2 = key fingerprints   Tab = autocomplete
"""
import asyncio
import base64
import hashlib
import io
import json
import os
import re
import ssl
import sys
import tempfile
import time
import zipfile
from pathlib import Path

if __name__ == "__main__":
    from invite import ensure_venv
    ensure_venv(__file__, required=("websockets", "cryptography", "textual"))

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from rich import box as rich_box
from rich.cells import cell_len
from rich.console import Group
from rich.panel import Panel
from rich.style import Style
from rich.syntax import Syntax
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.containers import Container, Horizontal, HorizontalScroll, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.suggester import Suggester
from textual.widgets import Button, ContentSwitcher, DirectoryTree, Footer, Input, Static, TextArea, Tree
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidMessage

from crypto import (
    BAD_PASSWORD_EXIT,
    IDENTITY_DIR,
    b64d,
    b64e,
    dm_key,
    fingerprint,
    PROTOCOL,
    auth_tag,
    chat_packet,
    derive_keys,
    dm_packet,
    file_aad,
    group_key,
    new_cid,
    norm_room,
    open_chat,
    open_dm,
    valid_pub,
    chat_aad,
    dm_aad,
    load_identity,
    make_ca_ssl_context,
    make_dh_proof,
    pin_check,
    seal,
    seal_bytes,
    server_fingerprint,
    unseal,
    unseal_bytes,
)
from db import ClientDB
from invite import Endpoint, encode_invite, lan_ip, parse_address
from notify import notify_desktop
import views
from voice import fmt_duration, play_audio_blocking, start_playback, start_recording, stop_playback, stop_recording, wav_duration


RECEIVE_DIR = Path.home() / "TermChat_received"     # received files are saved here
MAX_FILE_BYTES = 2 * 1024 * 1024                    # 2 MB limit
MAX_TEXT_BYTES = 12000                              # per message (keeps encrypted size under the server limit)
MAX_WS = 6 * 1024 * 1024
NO_TLS = os.environ.get("TERMCHAT_NO_TLS") == "1"
COMMANDS = ["/send ", "/code ", "/paste", "/git ", "/run ", "/watch ", "/ai ", "/secret ", "/bug ", "/pr ", "/standup ", "/note ",
            "/clip", "/export", "/room ", "/pin", "/lock-room", "/unlock-room", "/approve ", "/kick ", "/ban ", "/admin ",
            "/react ", "/search ", "/find ", "/theme ", "/invite", "/receipts ", "/who", "/fp",
            "/clear", "/help", "/quit"]
COMMAND_DOCS = [
    ("/search", "search message history (Ctrl+K)"),
    ("/theme", "open theme picker (Ctrl+T)"),
    ("/room", "switch channel (#general, #bugs, #deploy)"),
    ("/secret", "masked auto-deleting secret/password"),
    ("/bug", "bug report with OS/Python/git info"),
    ("/standup", "daily/project standup update"),
    ("/pr", "share PR or assignment review card"),
    ("/note", "share structured study/project note"),
    ("/clip", "paste & highlight code from clipboard"),
    ("/export", "save channel chat as Markdown (.md)"),
    ("/watch", "run tests/build in background & report"),
    ("/git", "share git status / diff / log"),
    ("/run", "run shell command & share output"),
    ("/ai", "ask AI about latest code/error"),
    ("/pin", "pin latest message"),
    ("/paste", "multi-line code snippet"),
    ("/code", "share a code file"),
    ("/send", "send file or folder (Ctrl+F)"),
    ("/react", "react to a message"),
    ("/invite", "show invite code / URL"),
    ("/who", "who is online"),
    ("/fp", "key fingerprints (F2)"),
    ("/receipts", "toggle read receipts (on/off)"),
    ("/clear", "clear local chat view (Ctrl+L)"),
    ("/help", "about & shortcuts (F1)"),
    ("/quit", "leave TermChat (Ctrl+Q)"),
]
EMOJI = {
    "up": "👍", "heart": "♥", "fire": "🔥", "rocket": "🚀", "eyes": "👀",
    "bug": "🐞", "fix": "🛠", "fast": "⚡", "100": "💯", "ok": "✔",
}
REACTION_META = {
    "👍": ("LGTM", "#22c55e"),
    "♥": ("Love", "#ef4444"),
    "🔥": ("Fire", "#f97316"),
    "🚀": ("Ship", "#38bdf8"),
    "👀": ("Review", "#a78bfa"),
    "🐞": ("Bug", "#f43f5e"),
    "🛠": ("Fix", "#fbbf24"),
    "⚡": ("Fast", "#eab308"),
    "💯": ("100%", "#ec4899"),
    "✔": ("Done", "#10b981"),
}
DEFAULT_ICONS = {
    "logo": "◆", "attach": "+", "code": "</>", "send": "➤",
    "react": "☺", "reply": "↩", "file": "▫", "folder": "▤",
    "lock": "◆", "globe": "◈", "close": "✕", "check": "✔",
    "mic": "🎙", "play": "▶", "emoji": "😀",
    "edit": "✎", "search": "⌕", "rewind": "↺", "theme": "◐",
}


def load_icons() -> dict[str, str]:
    icons = dict(DEFAULT_ICONS)
    manifest = Path(__file__).with_name("assets") / "icons" / "icons.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        for k, v in data.items():
            if isinstance(v, dict) and v.get("glyph"):
                icons[k] = str(v["glyph"])
    except Exception:
        pass
    return icons


ICONS = load_icons()
LANGS = {".py": "python", ".js": "javascript", ".ts": "typescript", ".c": "c", ".h": "c", ".cpp": "cpp",
         ".java": "java", ".go": "go", ".rs": "rust", ".sh": "bash", ".json": "json", ".html": "html",
         ".css": "css", ".md": "markdown", ".sql": "sql", ".yml": "yaml", ".yaml": "yaml", ".toml": "toml",
         ".rb": "ruby", ".php": "php", ".lua": "lua", ".kt": "kotlin", ".swift": "swift"}
FENCE = re.compile(r"```([\w+#-]*(?::\d+)?)\n(.*?)```", re.S)   # ```python:212 starts line numbers at 212
REPLY_PREFIX = "\x1fREPLY:"
SKIP_DIRS = {".git", "venv", ".venv", "__pycache__", "node_modules", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
MAX_FOLDER_FILES = 500
MAX_EXTRACT_BYTES = 20 * 1024 * 1024


def encode_reply(text: str, reply_to: dict | None) -> str:
    if not reply_to:
        return text
    q = " ".join(str(reply_to.get("snippet", "")).split())[:90]
    hdr = {
        "mid": reply_to.get("mid"),
        "by": str(reply_to.get("author", ""))[:24],
        "q": q,
    }
    return f"{REPLY_PREFIX}{json.dumps(hdr, separators=(',', ':'))}\n{text}"


def decode_reply(text: str) -> tuple[dict | None, str]:
    if text.startswith(REPLY_PREFIX) and "\n" in text:
        head, body = text.split("\n", 1)
        try:
            hdr = json.loads(head[len(REPLY_PREFIX):])
            if isinstance(hdr, dict) and "by" in hdr and "q" in hdr:
                return hdr, body
        except (ValueError, TypeError):
            pass
    return None, text


def make_snippet(text: str) -> str:
    _, body = decode_reply(text)
    clean = FENCE.sub(lambda m: f"[{(m.group(1) or 'code').split(':')[0]}] {m.group(2)}", body)
    flat = " ".join(clean.split())
    return (flat[:71] + "…") if len(flat) > 72 else flat


def pack_folder(folder: Path) -> tuple[bytes, int, int]:
    """Zip a folder cleanly, skipping build/env artifacts and enforcing MAX_FILE_BYTES."""
    if not folder.is_dir():
        raise ValueError(f"Not a folder: {folder}")
    buf = io.BytesIO()
    count = 0
    raw_total = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(folder):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not (Path(root) / d).is_symlink())
            for fname in sorted(files):
                if fname.endswith(".pyc") or fname == ".DS_Store":
                    continue
                fpath = Path(root) / fname
                if fpath.is_symlink():
                    continue
                count += 1
                if count > MAX_FOLDER_FILES:
                    raise ValueError(f"Folder has too many files (max {MAX_FOLDER_FILES})")
                rel = fpath.relative_to(folder).as_posix()
                data = fpath.read_bytes()
                raw_total += len(data)
                if raw_total > MAX_EXTRACT_BYTES:
                    raise ValueError(f"Folder uncompressed size too large (max {MAX_EXTRACT_BYTES // (1024 * 1024)} MB)")
                zf.writestr(rel, data)
    if count == 0:
        raise ValueError("Folder is empty (no eligible files to send)")
    zip_bytes = buf.getvalue()
    if len(zip_bytes) > MAX_FILE_BYTES:
        raise ValueError(f"Compressed folder is too big ({len(zip_bytes) // 1024 + 1} KB, max {MAX_FILE_BYTES // 1024} KB)")
    return zip_bytes, count, raw_total


def extract_folder_safe(zip_bytes: bytes, dest_dir: Path) -> int:
    """Safely extract a zip archive into dest_dir, blocking Zip Slip and symlinks."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    base = dest_dir.resolve()
    count = 0
    extracted_bytes = 0
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                continue
            rel = info.filename.replace("\\", "/").lstrip("/")
            if not rel:
                continue
            target = (base / rel).resolve()
            if not target.is_relative_to(base) or target == base:
                raise ValueError(f"Unsafe path in archive: {info.filename}")
            data = zf.read(info)
            extracted_bytes += len(data)
            if extracted_bytes > MAX_EXTRACT_BYTES:
                raise ValueError("Archive exceeds maximum extracted size limit")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            count += 1
    return count


# ======================= themes =======================
THEMES = {
    "vscode": dict(bg="#1e1e1e", panel="#252526", edge="#3c3c3c", text="#d4d4d4", muted="#9d9d9d",
                   faint="#7a7a7a", accent="#4fc1ff", violet="#c586c0", green="#4ec9b0", amber="#dcdcaa",
                   red="#f44747", blue="#569cd6", code="#1b1b1c", syntax="one-dark",
                   users=["#4fc1ff", "#c586c0", "#4ec9b0", "#dcdcaa", "#ce9178", "#9cdcfe", "#b5cea8", "#f44747"]),
    "github": dict(bg="#0d1117", panel="#161b22", edge="#30363d", text="#e6edf3", muted="#8b949e",
                   faint="#6e7681", accent="#58a6ff", violet="#bc8cff", green="#3fb950", amber="#d29922",
                   red="#f85149", blue="#79c0ff", code="#0d1117", syntax="github-dark",
                   users=["#58a6ff", "#bc8cff", "#3fb950", "#d29922", "#ff7b72", "#79c0ff", "#56d364", "#ffa657"]),
    "midnight": dict(bg="#0d1117", panel="#161b22", edge="#263a52", text="#e6edf3", muted="#9aa4b2",
                     faint="#7d8590", accent="#79c0ff", violet="#d2a8ff", green="#9be9a8", amber="#e3b341",
                     red="#ff7b72", blue="#79c0ff", code="#0d1117", syntax="one-dark",
                     users=["#9be9a8", "#79c0ff", "#d2a8ff", "#ffa657", "#e3b341", "#2dd4bf", "#ff7b72", "#a5b4fc"]),
    "sunset": dict(bg="#140f1c", panel="#231a30", edge="#4a323c", text="#f0e8f5", muted="#b3a7bd",
                   faint="#8d8198", accent="#ffa657", violet="#ff7ba0", green="#a6e3a1", amber="#e3b341",
                   red="#ff7b72", blue="#79c0ff", code="#140f1c", syntax="one-dark",
                   users=["#a6e3a1", "#79c0ff", "#d2a8ff", "#ffa657", "#e3b341", "#ff7ba0", "#ff7b72", "#a5b4fc"]),
    "dracula": dict(bg="#1e1f29", panel="#282a36", edge="#44475a", text="#f8f8f2", muted="#c9cde0",
                    faint="#9ea5c4", accent="#8be9fd", violet="#bd93f9", green="#50fa7b", amber="#f1fa8c",
                    red="#ff6e6e", blue="#80bfff", code="#21222c", syntax="dracula",
                    users=["#8be9fd", "#ff79c6", "#50fa7b", "#ffb86c", "#bd93f9", "#f1fa8c", "#ff9580", "#80bfff"]),
    "nord": dict(bg="#2e3440", panel="#3b4252", edge="#4c566a", text="#eceff4", muted="#d8dee9",
                 faint="#a9b4c8", accent="#88c0d0", violet="#b48ead", green="#a3be8c", amber="#ebcb8b",
                 red="#e08791", blue="#81a1c1", code="#2b303b", syntax="nord",
                 users=["#88c0d0", "#b48ead", "#a3be8c", "#ebcb8b", "#81a1c1", "#d08770", "#8fbcbb", "#e0a3b5"]),
    "matrix": dict(bg="#06100e", panel="#0f211d", edge="#1d4636", text="#d8f5e8", muted="#93ab9f",
                   faint="#728a7e", accent="#6ee7a0", violet="#2dd4bf", green="#6ee7a0", amber="#e3b341",
                   red="#ff7b72", blue="#79c0ff", code="#06100e", syntax="monokai",
                   users=["#6ee7a0", "#2dd4bf", "#9be9a8", "#e3b341", "#79c0ff", "#b6ff9e", "#ff7b72", "#d2a8ff"]),
    "light": dict(bg="#f6f7fb", panel="#e6e9f3", edge="#bcc3da", text="#1f2937", muted="#475569",
                  faint="#5b677c", accent="#0e7490", violet="#6d28d9", green="#047857", amber="#b45309",
                  red="#b91c1c", blue="#1d4ed8", code="#eef0f7", syntax="default",
                  users=["#1d4ed8", "#be185d", "#4d7c0f", "#b45309", "#7e22ce", "#0f766e", "#c2410c", "#4338ca"]),
}
T = dict(THEMES["midnight"])        # the active theme (module-level so every widget reads the same colors)
views.T = T                         # workspace views read the same live theme dict


def color_for(name):
    return T["users"][sum(map(ord, name)) % len(T["users"])]


def _rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


LOGO = ["▀█▀ █▀▀ █▀█ █▀▄▀█ █▀▀ █ █ ▄▀█ ▀█▀",
        " █  ██▄ █▀▄ █ ▀ █ █▄▄ █▀█ █▀█  █ "]


def logo_text():
    t = Text(justify="center")
    a, b = _rgb(T["accent"]), _rgb(T["violet"])
    for row in LOGO:
        for i, ch in enumerate(row):
            f = i / max(1, len(row) - 1)
            r, g, bl = (int(a[k] + (b[k] - a[k]) * f) for k in range(3))
            t.append(ch, style=f"bold rgb({r},{g},{bl})")
        t.append("\n")
    return t


def hhmm(d):
    return time.strftime("%H:%M", time.localtime(d.get("ts") or time.time()))


SECRET_PREFIX = "\x1fSECRET:"
FILE_LINE_RE = re.compile(
    r'(?:File\s+"([^"]+)",\s+line\s+(\d+)|([\w./\\-]+\.(?:py|js|ts|tsx|jsx|go|rs|java|c|cpp|h|rb|php|sh|json|yaml|yml|md)):(\d+))'
)


def encode_secret(text: str, ttl: int = 60) -> str:
    return f"{SECRET_PREFIX}{max(5, int(ttl))}:{text}"


def decode_secret(text: str) -> tuple[int, str] | None:
    if not text.startswith(SECRET_PREFIX):
        return None
    rest = text[len(SECRET_PREFIX):]
    if ":" not in rest:
        return None
    ttl_s, secret = rest.split(":", 1)
    try:
        return int(ttl_s), secret
    except ValueError:
        return None


def extract_file_line(text: str) -> tuple[Path, int] | None:
    for m in FILE_LINE_RE.finditer(text):
        raw_p = m.group(1) or m.group(3)
        raw_ln = m.group(2) or m.group(4)
        if not raw_p or not raw_ln:
            continue
        p = Path(raw_p)
        if not p.is_file():
            cand = Path.cwd() / raw_p
            if cand.is_file():
                p = cand
            else:
                continue
        return p, int(raw_ln)
    return None


def read_clipboard_text() -> str:
    import platform
    import shutil
    import subprocess
    sys_name = platform.system()
    cmds = []
    if sys_name == "Linux":
        if shutil.which("wl-paste"):
            cmds.append(["wl-paste", "-n"])
        if shutil.which("xclip"):
            cmds.append(["xclip", "-o", "-selection", "clipboard"])
        if shutil.which("xsel"):
            cmds.append(["xsel", "--clipboard", "--output"])
    elif sys_name == "Darwin" and shutil.which("pbpaste"):
        cmds.append(["pbpaste"])
    elif sys_name == "Windows":
        cmds.append(["powershell", "-NoProfile", "-Command", "Get-Clipboard"])
    for cmd in cmds:
        try:
            out = subprocess.check_output(cmd, timeout=2.0, stderr=subprocess.DEVNULL, text=True)
            if out:
                return out
        except Exception:
            pass
    return ""


def body_parts(text, me=None):
    """Message text -> list of renderables. Fenced ``` blocks become syntax-highlighted code."""
    def plain(s):
        t = Text(s)
        if me:
            t.highlight_regex(rf"(?<!\w)@{re.escape(me)}\b", style=f"bold {T['amber']}")
        return t
    parts, pos = [], 0
    for m in FENCE.finditer(text):
        pre = text[pos:m.start()].strip("\n")
        if pre:
            parts.append(plain(pre))
        lang, _, start = (m.group(1) or "text").lower().partition(":")
        start_line = int(start) if start.isdigit() else 1
        lang = lang or "text"
        code_body = m.group(2).rstrip("\n")
        if lang == "diff":
            dt = Text()
            for idx, ln in enumerate(code_body.splitlines(), start=1):
                num = f"{idx:>3} │ "
                if ln.startswith("+") and not ln.startswith("+++"):
                    dt.append(num + ln + "\n", style=f"{T['green']} on {T['code']}")
                elif ln.startswith("-") and not ln.startswith("---"):
                    dt.append(num + ln + "\n", style=f"{T['red']} on {T['code']}")
                elif ln.startswith("@@"):
                    dt.append(num + ln + "\n", style=f"bold {T['violet']} on {T['code']}")
                else:
                    dt.append(num + ln + "\n", style=f"{T['text']} on {T['code']}")
            dt.rstrip()
            parts.append(dt)
        else:
            syn = Syntax(code_body, lang, theme=T["syntax"],
                         line_numbers=True, start_line=start_line, word_wrap=True, background_color=T["code"])
            parts.append(Panel(
                syn,
                box=rich_box.ROUNDED,
                border_style=T["edge"],
                style=f"on {T['code']}",
                title=f"[{T['muted']}]{lang}[/]",
                title_align="left",
                subtitle=f"[{T['accent']}]c Copy[/]",
                subtitle_align="right",
                padding=(0, 1),
            ))
        pos = m.end()
    tail = text[pos:].strip("\n")
    if tail or not parts:
        parts.append(plain(tail))
    return parts


class Complete(Suggester):
    """Ghost-text autocomplete for @names, /commands, themes and reactions (Tab or Right arrow)."""

    def __init__(self, chat):
        super().__init__(use_cache=False, case_sensitive=True)
        self.chat = chat

    async def get_suggestion(self, value):
        v = value.lower()
        pool = None
        if v.startswith("@") and " " not in v:
            pool = [f"@{u} " for u in sorted(self.chat.keys) if u != self.chat.username]
        elif v.startswith("/send @") and v.count(" ") == 1:
            pool = [f"/send @{u} " for u in sorted(self.chat.keys) if u != self.chat.username]
        elif v.startswith("/theme ") and v.count(" ") == 1:
            pool = [f"/theme {n}" for n in THEMES]
        elif v.startswith("/react ") and v.count(" ") == 1:
            pool = [f"/react {n}" for n in EMOJI]
        elif v.startswith("/receipts ") and v.count(" ") == 1:
            pool = ["/receipts on", "/receipts off"]
        elif v.startswith("/") and " " not in v:
            pool = COMMANDS
        for s in pool or []:
            if s.startswith(v) and s.strip() != v:
                return value + s[len(value):]
        return None


class Bubble(Static):
    """One system/info/file/welcome card."""


class MsgButton(Button):
    """Per-message action button (React / Reply) without static IDs so theme rebuilds stay safe."""

    can_focus = False

    def __init__(self, label: str, action_kind: str, mid: int, author: str, snippet: str,
                 peer: str | None = None, tooltip: str | None = None):
        super().__init__(label, compact=True, flat=True, classes="act-btn", tooltip=tooltip)
        self.action_kind = action_kind
        self.msg_mid = mid
        self.msg_author = author
        self.msg_snippet = snippet
        self.msg_peer = peer


class RoomButton(Button):
    """1-click channel switcher button in the sidebar."""

    can_focus = False

    def __init__(self, room: str, active: bool = False):
        cls = "room-btn active" if active else "room-btn"
        lbl = f"# {room}"
        super().__init__(lbl, id=f"room-{room}", compact=True, flat=True, classes=cls)
        self.room = room

    def set_active(self, active: bool, unread: int = 0):
        self.set_class(active, "active")
        if active:
            self.label = f"# {self.room}"
        elif unread > 0:
            self.label = Text.assemble((f"# {self.room}  ", T["muted"]), (f"{unread}", f"bold {T['amber']}"))
        else:
            self.label = f"# {self.room}"


class OfflineActionButton(Button):
    """Button inside the collapsible offline roster (DM, remove one, or clear all)."""

    can_focus = False

    def __init__(self, label: str, op: str, target: str = "", classes: str = "", tooltip: str | None = None):
        super().__init__(label, compact=True, flat=True, classes=classes, tooltip=tooltip)
        self.op = op
        self.target = target


class ReactPillButton(Button):
    """Clickable reaction pill at the bottom of a message bubble (1-click toggle/undo)."""

    can_focus = False

    def __init__(self, mid: int, emoji: str, count: int, mine: bool, peer: str | None = None):
        cls = "react-pill mine" if mine else "react-pill"
        super().__init__(f"{emoji} {count}", compact=True, flat=True, classes=cls,
                         tooltip="Click to toggle / undo reaction")
        self.msg_mid = mid
        self.emoji = emoji
        self.msg_peer = peer


class MessageBox(Vertical):
    """Interactive rounded chat card with inline header actions (☺ / ↩ / ✎ / ✕) and message body."""

    def __init__(self, head_renderable, body_renderable, classes: str, mid: int | None = None,
                 author: str = "", snippet: str = "", peer: str | None = None,
                 can_act: bool = False, mine: bool = False, deleted: bool = False,
                 react_pills: list[tuple[str, int, bool]] | None = None,
                 file_ref: tuple[Path, int] | None = None, is_secret: bool = False):
        super().__init__(classes=classes)
        self.head_renderable = head_renderable
        self.body_renderable = body_renderable
        self.msg_mid = mid
        self.msg_author = author
        self.msg_snippet = snippet
        self.msg_peer = peer
        self.mine = mine
        self.deleted = deleted
        self.can_act = can_act and (mid is not None) and (not deleted)
        self.react_pills = react_pills or []
        self.file_ref = file_ref
        self.is_secret = is_secret

    def compose(self) -> ComposeResult:
        with Horizontal(classes="msg-head"):
            yield Static(self.head_renderable, classes="msg-meta")
            if self.can_act:
                yield MsgButton(ICONS["react"], "react", self.msg_mid, self.msg_author, self.msg_snippet,
                                self.msg_peer, tooltip="React / undo reaction")
                yield MsgButton(ICONS["reply"], "reply", self.msg_mid, self.msg_author, self.msg_snippet,
                                self.msg_peer, tooltip="Reply to message")
                if self.is_secret:
                    yield MsgButton("👁", "reveal", self.msg_mid, self.msg_author, self.msg_snippet,
                                    self.msg_peer, tooltip="Reveal / mask secret")
                if self.file_ref is not None:
                    yield MsgButton(f"📂 L{self.file_ref[1]}", "open_file", self.msg_mid, self.msg_author,
                                    self.msg_snippet, self.msg_peer, tooltip=f"Preview {self.file_ref[0].name}:{self.file_ref[1]}")
                if self.file_ref is not None or "has-code" in self.classes:
                    yield MsgButton("🔍 Review", "open_review", self.msg_mid, self.msg_author,
                                    self.msg_snippet, self.msg_peer, tooltip="Open in Review tab (3)")
                if "has-code" in self.classes:
                    yield MsgButton("📋", "copy", self.msg_mid, self.msg_author, self.msg_snippet,
                                    self.msg_peer, tooltip="Copy code to clipboard")
                if self.msg_peer is None:
                    yield MsgButton("📌", "pin", self.msg_mid, self.msg_author, self.msg_snippet,
                                    self.msg_peer, tooltip="Pin / unpin message")
                if self.mine:
                    yield MsgButton(ICONS["edit"], "edit", self.msg_mid, self.msg_author, self.msg_snippet,
                                    self.msg_peer, tooltip="Edit message")
                    yield MsgButton(ICONS["close"], "delete", self.msg_mid, self.msg_author, self.msg_snippet,
                                    self.msg_peer, tooltip="Delete for everyone")
        yield Static(self.body_renderable, classes="msg-body")
        with Horizontal(classes="react-pills" if self.react_pills else "react-pills empty"):
            for em, cnt, mine in self.react_pills:
                yield ReactPillButton(self.msg_mid, em, cnt, mine, self.msg_peer)

    def update_message(self, head_renderable, body_renderable, deleted: bool = False,
                       react_pills: list[tuple[str, int, bool]] | None = None):
        self.head_renderable = head_renderable
        self.body_renderable = body_renderable
        self.query_one(".msg-meta", Static).update(head_renderable)
        self.query_one(".msg-body", Static).update(body_renderable)
        if react_pills is not None:
            self.react_pills = react_pills
            try:
                bar = self.query_one(".react-pills", Horizontal)
                bar.set_class(not react_pills, "empty")
                for child in list(bar.children):
                    child.remove()
                for em, cnt, mine in react_pills:
                    bar.mount(ReactPillButton(self.msg_mid, em, cnt, mine, self.msg_peer))
            except NoMatches:
                pass
        if deleted and not self.deleted:
            self.deleted = True
            self.can_act = False
            for btn in list(self.query(MsgButton)):
                btn.remove()


class ReactScreen(ModalScreen):
    """Developer-focused colored reaction picker modal."""
    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("1", "pick_0", "👍", show=False),
        Binding("2", "pick_1", "♥", show=False),
        Binding("3", "pick_2", "🔥", show=False),
        Binding("4", "pick_3", "🚀", show=False),
        Binding("5", "pick_4", "👀", show=False),
        Binding("6", "pick_5", "🐞", show=False),
        Binding("7", "pick_6", "🛠", show=False),
        Binding("8", "pick_7", "⚡", show=False),
        Binding("9", "pick_8", "💯", show=False),
        Binding("0", "pick_9", "✔", show=False),
    ]
    CSS = """
    ReactScreen { align: center middle; background: black 65%; }
    #react-card { width: 64; max-width: 96%; height: auto; background: $tc-panel;
                  border: round $tc-accent; padding: 1 2; }
    #react-head { height: auto; margin-bottom: 1; }
    .react-row { height: auto; align-horizontal: left; margin-bottom: 1; }
    .emoji-btn { min-width: 5; width: auto; height: 2; padding: 0 1; margin-right: 1;
                 background: $tc-bg; color: $tc-text; border: none; content-align: center middle; }
    .emoji-btn:hover { background: $tc-accent 28%; color: $tc-accent; text-style: bold; }
    .emoji-btn.active { background: $tc-accent 30%; border: round $tc-accent; text-style: bold; }
    #react-more { min-width: 9; background: $tc-bg; color: $tc-muted; }
    #react-undo { min-width: 16; width: auto; height: 1; padding: 0 2; margin-bottom: 1;
                  background: $tc-red 16%; color: $tc-red; border: none; }
    #react-undo:hover { background: $tc-red 30%; text-style: bold; }
    #react-hint { height: auto; border-top: solid $tc-edge; padding-top: 1; }
    """

    def __init__(self, author: str, snippet: str, active: set[str] | None = None):
        super().__init__()
        self.author = author
        self.snippet = snippet
        self.active = active or set()
        self.choices = list(EMOJI.values())

    def compose(self) -> ComposeResult:
        with Vertical(id="react-card"):
            head = Text()
            head.append("React to ", style=f"bold {T['accent']}")
            head.append(self.author, style=f"bold {color_for(self.author)}")
            if self.snippet:
                head.append(f"\n“{self.snippet}”", style=T["muted"])
            yield Static(head, id="react-head")
            with Horizontal(classes="react-row"):
                for idx in range(min(6, len(self.choices))):
                    em = self.choices[idx]
                    label, _ = REACTION_META.get(em, ("", T["text"]))
                    cls = "emoji-btn active" if em in self.active else "emoji-btn"
                    yield Button(em, id=f"em-{idx}", compact=True, classes=cls,
                                 tooltip=f"{label} (press {idx + 1})")
                yield Button("+ more", id="react-more", compact=True, classes="emoji-btn",
                             tooltip="Pick any emoji")
            if len(self.choices) > 6:
                with Horizontal(classes="react-row"):
                    for idx in range(6, len(self.choices)):
                        em = self.choices[idx]
                        label, _ = REACTION_META.get(em, ("", T["text"]))
                        cls = "emoji-btn active" if em in self.active else "emoji-btn"
                        yield Button(em, id=f"em-{idx}", compact=True, classes=cls,
                                     tooltip=f"{label} (press {0 if idx == 9 else idx + 1})")
            if self.active:
                with Horizontal(classes="react-row"):
                    yield Button("✕ Undo", id="react-undo", compact=True)
            yield Static(Text("+ react · 1-6 quick pick · r reply · p pin · click your chip again to remove", style=T["faint"]), id="react-hint")

    def on_button_pressed(self, event: Button.Pressed):
        bid = event.button.id or ""
        if bid == "react-undo":
            self.dismiss("__UNDO__")
        elif bid == "react-more":
            self.dismiss("__MORE__")
        elif bid.startswith("em-"):
            self.dismiss(self.choices[int(bid.split("-", 1)[1])])

    def action_pick_0(self): self.dismiss(self.choices[0])
    def action_pick_1(self): self.dismiss(self.choices[1])
    def action_pick_2(self): self.dismiss(self.choices[2])
    def action_pick_3(self): self.dismiss(self.choices[3])
    def action_pick_4(self): self.dismiss(self.choices[4])
    def action_pick_5(self): self.dismiss(self.choices[5])
    def action_pick_6(self): self.dismiss(self.choices[6])
    def action_pick_7(self): self.dismiss(self.choices[7])
    def action_pick_8(self): self.dismiss(self.choices[8])
    def action_pick_9(self): self.dismiss(self.choices[9])
    def action_cancel(self): self.dismiss(None)


class EditScreen(ModalScreen):
    """Modal to edit one of your own sent messages."""
    BINDINGS = [Binding("escape", "cancel", "Cancel"), Binding("ctrl+s", "save", "Save")]
    CSS = """
    EditScreen { align: center middle; background: black 70%; }
    #edit-card { width: 76; max-width: 94%; height: 18; background: $tc-panel;
                 border: round $tc-accent; padding: 1 2; }
    #edit-title { height: 1; margin-bottom: 1; }
    #edit-area { height: 1fr; background: $tc-bg; color: $tc-text; }
    #edit-actions { height: auto; margin-top: 1; align-horizontal: right; }
    .ed-btn { min-width: 10; width: auto; height: 1; padding: 0 2; margin-left: 1; border: none; }
    #ed-save { background: $tc-accent; color: $tc-bg; text-style: bold; }
    #ed-cancel { background: $tc-bg; color: $tc-muted; }
    """

    def __init__(self, initial_text: str):
        super().__init__()
        self.initial_text = initial_text

    def compose(self) -> ComposeResult:
        with Vertical(id="edit-card"):
            yield Static(Text.assemble((f"{ICONS['edit']} Edit message", f"bold {T['accent']}"),
                                       ("   Ctrl+S save · Esc cancel", T["faint"])), id="edit-title")
            yield TextArea(self.initial_text, id="edit-area", show_line_numbers=False)
            with Horizontal(id="edit-actions"):
                yield Button("Save", id="ed-save", compact=True, classes="ed-btn")
                yield Button("Cancel", id="ed-cancel", compact=True, classes="ed-btn")

    def on_mount(self):
        self.query_one("#edit-area", TextArea).focus()

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "ed-save":
            self.action_save()
        elif event.button.id == "ed-cancel":
            self.action_cancel()

    def action_save(self):
        self.dismiss(self.query_one("#edit-area", TextArea).text)

    def action_cancel(self):
        self.dismiss(None)


class ConfirmDeleteScreen(ModalScreen):
    """Confirmation dialog before deleting a message for everyone."""
    BINDINGS = [Binding("escape", "cancel", "Cancel"), Binding("n", "cancel", "Cancel"),
                Binding("y", "confirm", "Delete")]
    CSS = """
    ConfirmDeleteScreen { align: center middle; background: black 70%; }
    #del-card { width: 56; max-width: 92%; height: auto; background: $tc-panel;
                border: round $tc-red; padding: 1 2; }
    #del-body { height: auto; margin-bottom: 1; }
    #del-actions { height: auto; align-horizontal: right; }
    .del-btn { min-width: 10; width: auto; height: 1; padding: 0 2; margin-left: 1; border: none; }
    #del-yes { background: $tc-red; color: $tc-bg; text-style: bold; }
    #del-no { background: $tc-bg; color: $tc-muted; }
    """

    def __init__(self, snippet: str):
        super().__init__()
        self.snippet = snippet

    def compose(self) -> ComposeResult:
        with Vertical(id="del-card"):
            t = Text()
            t.append("Delete message for everyone?\n", style=f"bold {T['red']}")
            if self.snippet:
                t.append(f"“{self.snippet}”\n", style=T["muted"])
            t.append("This removes the message for all teammates.  (y delete · n/Esc cancel)", style=T["faint"])
            yield Static(t, id="del-body")
            with Horizontal(id="del-actions"):
                yield Button("Delete for everyone", id="del-yes", compact=True, classes="del-btn")
                yield Button("Cancel", id="del-no", compact=True, classes="del-btn")

    def on_mount(self):
        self.query_one("#del-no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed):
        self.dismiss(event.button.id == "del-yes")

    def action_confirm(self):
        self.dismiss(True)

    def action_cancel(self):
        self.dismiss(False)


class FilePreviewScreen(ModalScreen):
    """Preview a referenced file:line snippet and optionally open in VS Code."""

    BINDINGS = [Binding("escape", "cancel", "Close")]
    CSS = """
    FilePreviewScreen { align: center middle; background: black 70%; }
    #fprev-card { width: 88; max-width: 96%; height: 26; max-height: 90%; background: $tc-panel;
                  border: round $tc-accent; padding: 1 2; }
    #fprev-title { height: 1; margin-bottom: 1; }
    #fprev-body { height: 1fr; background: $tc-bg; border: round $tc-edge; padding: 0 1;
                  scrollbar-background: $tc-bg; scrollbar-color: $tc-edge;
                  scrollbar-color-hover: $tc-accent; scrollbar-size-vertical: 1; }
    #fprev-foot { height: auto; margin-top: 1; align-horizontal: right; }
    .fprev-btn { min-width: 12; width: auto; height: 1; padding: 0 2; margin-left: 1; border: none; }
    #fprev-code { background: $tc-accent; color: $tc-bg; text-style: bold; }
    #fprev-close { background: $tc-bg; color: $tc-muted; }
    """

    def __init__(self, path: Path, line_no: int):
        super().__init__()
        self.file_path = path
        self.line_no = line_no

    def compose(self) -> ComposeResult:
        with Vertical(id="fprev-card"):
            yield Static(Text.assemble((f"📂 {self.file_path.name}:{self.line_no}", f"bold {T['accent']}"),
                                       (f"   ({self.file_path})", T["faint"])), id="fprev-title")
            with VerticalScroll(id="fprev-body"):
                try:
                    lines = self.file_path.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError as e:
                    yield Static(Text(f"Could not read file: {e}", style=T["red"]))
                else:
                    start = max(1, self.line_no - 8)
                    end = min(len(lines), self.line_no + 10)
                    snippet = "\n".join(lines[start - 1:end])
                    lang = LANGS.get(self.file_path.suffix.lower(), "text")
                    yield Static(Syntax(snippet, lang, theme=T["syntax"], line_numbers=True,
                                        start_line=start, highlight_lines={self.line_no},
                                        word_wrap=True, background_color=T["code"]))
            with Horizontal(id="fprev-foot"):
                yield Button("Open in VS Code", id="fprev-code", compact=True, classes="fprev-btn")
                yield Button("Close", id="fprev-close", compact=True, classes="fprev-btn")

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "fprev-code":
            import shutil
            import subprocess
            code_bin = shutil.which("code")
            if code_bin:
                subprocess.Popen([code_bin, "-g", f"{self.file_path}:{self.line_no}"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.dismiss(True)
            else:
                self.dismiss("no_vscode")
        else:
            self.dismiss(False)

    def action_cancel(self):
        self.dismiss(False)


EMOJI_CATEGORIES: list[tuple[str, str, list[tuple[str, str]]]] = [
    ("smileys", "😀 Smileys", [
        ("😀", "grinning smile happy"), ("😃", "smiley happy"), ("😄", "grin laugh"), ("😁", "beaming grin"),
        ("😆", "laughing haha"), ("😅", "sweat smile"), ("😂", "joy laugh crying"), ("🤣", "rofl laugh"),
        ("🥹", "touched tear happy"), ("😊", "blush smile"), ("😇", "angel innocent"), ("🙂", "slight smile"),
        ("😉", "wink"), ("😌", "relieved calm"), ("😍", "heart eyes love"), ("🥰", "hearts love"),
        ("😘", "kiss love"), ("😋", "yum tongue"), ("😜", "wink tongue"), ("🤪", "zany crazy"),
        ("🤨", "raised eyebrow"), ("🧐", "monocle inspect"), ("🤓", "nerd glasses"), ("😎", "cool sunglasses"),
        ("🤩", "star struck wow"), ("🥳", "party celebrate"), ("😏", "smirk"), ("😒", "unamused"),
        ("😔", "pensive sad"), ("😢", "cry sad"), ("😭", "sob crying"), ("😤", "triumph huff"),
        ("😡", "angry mad"), ("🤯", "mind blown explode"), ("😳", "flushed"), ("😱", "scream shock"),
        ("🤗", "hug"), ("🤔", "thinking hmm"), ("🤭", "oops giggle"), ("🤫", "shh quiet"),
        ("😴", "sleep tired"), ("🤢", "sick"), ("🤧", "sneeze"), ("😷", "mask"),
    ]),
    ("gestures", "👍 Gestures", [
        ("👍", "thumbs up yes ok like"), ("👎", "thumbs down no dislike"), ("👏", "clap applause"), ("🙌", "raise hands celebrate"),
        ("🤝", "handshake deal"), ("🙏", "pray thanks please"), ("✌️", "peace victory"), ("🤞", "fingers crossed luck"),
        ("👌", "ok perfect"), ("🤌", "pinched fingers"), ("👋", "wave hello bye"), ("🤙", "call me shaka"),
        ("💪", "strong muscle flex"), ("☝️", "point up"), ("👇", "point down"), ("👉", "point right"),
        ("❤️", "red heart love"), ("🧡", "orange heart"), ("💛", "yellow heart"), ("💚", "green heart"),
        ("💙", "blue heart"), ("💜", "purple heart"), ("🖤", "black heart"), ("💔", "broken heart"),
        ("💯", "100 percent"), ("💥", "boom collision"), ("✨", "sparkles magic"), ("💫", "dizzy star"),
    ]),
    ("dev", "💻 Dev & Work", [
        ("🔥", "fire lit hot"), ("🚀", "rocket launch ship"), ("⚡", "zap fast lightning"), ("💡", "idea bulb"),
        ("🛠", "tools fix build"), ("🔧", "wrench fix"), ("⚙️", "gear settings"), ("🐞", "ladybug bug"),
        ("🐛", "bug issue"), ("🧪", "test tube experiment"), ("💻", "laptop computer code"), ("🖥️", "desktop monitor"),
        ("⌨️", "keyboard type"), ("📱", "phone mobile"), ("📡", "satellite signal"), ("🔒", "lock secure"),
        ("🔓", "unlock"), ("🔑", "key"), ("📁", "folder"), ("📄", "file document"),
        ("📝", "memo note edit"), ("📌", "pin"), ("📎", "paperclip attach"), ("🔍", "search find"),
        ("📊", "chart stats"), ("✅", "check done ok"), ("❌", "cross error no"), ("⚠️", "warning alert"),
        ("⏳", "hourglass wait"), ("☕", "coffee break"), ("🎧", "headphones audio"), ("🎉", "tada party"),
    ]),
]
SEND_EMOJIS = [item for _, _, items in EMOJI_CATEGORIES for item in items]
RECENT_EMOJIS: list[str] = ["😀", "😂", "🥹", "👍", "❤️", "🔥", "🚀", "🙏", "🎉"]


class EmojiTileButton(Button):
    can_focus = False

    def __init__(self, emoji: str, **kwargs):
        self.emoji = emoji
        super().__init__(emoji, compact=True, flat=True, **kwargs)


class VoicePlayButton(Button):
    can_focus = False

    def __init__(self, audio_path: Path, dur_str: str, total_sec: float = 0.0, **kwargs):
        self.audio_path = audio_path
        self.dur_str = dur_str
        self.total_sec = total_sec or wav_duration(audio_path)
        self.offset_sec = 0.0
        self.playing = False
        self.play_proc = None
        self.play_tmp = None
        self.play_started_at = 0.0
        self.seek_bar = None
        super().__init__(**kwargs)

    def current_pos(self) -> float:
        if self.playing:
            pos = self.offset_sec + max(0.0, time.time() - self.play_started_at)
            return min(self.total_sec, pos) if self.total_sec > 0 else pos
        return self.offset_sec

    def refresh_label(self):
        if self.playing:
            self.label = f"⏸ Pause {fmt_duration(self.current_pos())} / {self.dur_str}"
        elif self.offset_sec > 0.2:
            self.label = f"{ICONS['play']} Resume {fmt_duration(self.offset_sec)} / {self.dur_str}"
        else:
            self.label = f"{ICONS['play']} Play {self.dur_str}"
        if self.seek_bar is not None:
            self.seek_bar.refresh_bar()


class VoiceSeekBar(Static):
    """Clickable and draggable seek scrubber bar for voice messages."""

    BAR_WIDTH = 28

    def __init__(self, play_btn: VoicePlayButton, **kwargs):
        self.play_btn = play_btn
        self._dragging = False
        self._was_playing = False
        play_btn.seek_bar = self
        super().__init__(self._build_bar(), **kwargs)

    def _build_bar(self) -> Text:
        total = self.play_btn.total_sec
        pos = self.play_btn.current_pos()
        frac = max(0.0, min(1.0, pos / total)) if total > 0 else 0.0
        idx = min(self.BAR_WIDTH - 1, max(0, int(round(frac * (self.BAR_WIDTH - 1)))))
        wave = "▁▃▅▇█▆▄▂▅▇█▆▃▁▃▅▇▆▄▂▅▇█▆▄▂▃▅"
        t = Text()
        for i, ch in enumerate(wave[:self.BAR_WIDTH]):
            if i < idx:
                t.append(ch, style=f"bold {T['accent']}")
            elif i == idx:
                t.append(ch, style=f"bold {T['green']}")
            else:
                t.append(ch, style=T["faint"])
        return t

    def refresh_bar(self):
        if self.is_mounted:
            self.update(self._build_bar())

    def _offset_for_x(self, x: int) -> float:
        if self.play_btn.total_sec <= 0:
            return 0.0
        frac = max(0.0, min(1.0, x / float(max(1, self.BAR_WIDTH - 1))))
        return min(max(0.0, self.play_btn.total_sec - 0.1), frac * self.play_btn.total_sec)

    def on_mouse_down(self, event):
        event.stop()
        self._dragging = True
        self._was_playing = self.play_btn.playing
        if self._was_playing:
            self.app._pause_voice_btn(self.play_btn, reset=False)
        self.play_btn.offset_sec = self._offset_for_x(event.x)
        self.play_btn.refresh_label()
        self.capture_mouse()

    def on_mouse_move(self, event):
        if not self._dragging:
            return
        event.stop()
        self.play_btn.offset_sec = self._offset_for_x(event.x)
        self.play_btn.refresh_label()

    def on_mouse_up(self, event):
        if not self._dragging:
            return
        event.stop()
        self._dragging = False
        self.release_mouse()
        self.play_btn.offset_sec = self._offset_for_x(event.x)
        self.play_btn.refresh_label()
        if self._was_playing:
            self.app.run_worker(self.app.toggle_voice_note(self.play_btn), group="audio")


class VoiceRewindButton(Button):
    can_focus = False

    def __init__(self, play_btn: VoicePlayButton, **kwargs):
        self.play_btn = play_btn
        super().__init__(**kwargs)


class VoiceSkipButton(Button):
    can_focus = False

    def __init__(self, play_btn: VoicePlayButton, delta_sec: float, **kwargs):
        self.play_btn = play_btn
        self.delta_sec = delta_sec
        super().__init__(**kwargs)


class EmojiSendScreen(ModalScreen):
    """Emoji picker matching the 3 · ☺ Emoji mockup (search above tabs, 9-col grid, keyboard nav)."""

    BINDINGS = [Binding("escape", "cancel", "Close")]
    CSS = """
    EmojiSendScreen { align: center middle; background: black 65%; }
    #em-box { width: 64; max-width: 96%; height: 24; max-height: 90%; background: $tc-panel;
              border: round $tc-accent; padding: 1 2; }
    #em-search { background: $tc-bg; border: round $tc-edge; color: $tc-text; margin-bottom: 1; }
    #em-search:focus { border: round $tc-accent; }
    #em-tabs { height: 1; margin-bottom: 1; }
    .em-tab { min-width: 8; width: auto; height: 1; padding: 0 1; margin-right: 1;
              background: transparent; color: $tc-muted; border: none; content-align: center middle; }
    .em-tab:hover { background: $tc-accent 18%; color: $tc-accent; }
    .em-tab.active { background: $tc-accent 25%; color: $tc-accent; text-style: bold; }
    #em-grid { height: 1fr; background: $tc-bg; padding: 0 1; overflow-x: hidden;
               scrollbar-background: $tc-bg; scrollbar-color: $tc-edge;
               scrollbar-color-hover: $tc-accent; scrollbar-size-vertical: 1; }
    .em-sec { height: 1; color: $tc-muted; margin-top: 1; }
    .em-row { width: 1fr; height: auto; align-horizontal: left; margin-bottom: 0; overflow-x: hidden; }
    .em-tile { min-width: 5; width: 5; height: 2; padding: 0; margin: 0 1 0 0;
               background: transparent; color: $tc-text; border: none; content-align: center middle; }
    .em-tile:hover, .em-tile.sel { background: $tc-accent 40%; border: none; text-style: bold; }
    #em-hint { height: auto; margin-top: 1; border-top: solid $tc-edge; padding-top: 1; color: $tc-faint; }
    #em-foot { height: 1; margin-top: 0; align-horizontal: right; }
    #em-cancel { min-width: 8; width: auto; height: 1; padding: 0 1; border: none;
                 background: transparent; color: $tc-muted; }
    #em-cancel:hover { color: $tc-text; background: $tc-edge; }
    """

    def __init__(self):
        super().__init__()
        self.cat = "recent"
        self.tab_order = ["recent", "smileys", "gestures", "dev", "symbols"]
        self.tiles: list[EmojiTileButton] = []
        self.sel_idx = 0

    def compose(self) -> ComposeResult:
        with Vertical(id="em-box"):
            yield Input(placeholder="/ Search emoji...", id="em-search")
            with Horizontal(id="em-tabs"):
                for cid, lbl in [("recent", "Recent"), ("smileys", "Faces"), ("gestures", "Hands"),
                                 ("dev", "Objects"), ("symbols", "Symbols")]:
                    cls = "em-tab active" if cid == self.cat else "em-tab"
                    yield Button(lbl, id=f"emtab-{cid}", compact=True, classes=cls)
            yield VerticalScroll(id="em-grid")
            yield Static(":grinning: selected · ←↑↓→ move · Enter insert · Tab category · Esc close", id="em-hint")
            with Horizontal(id="em-foot"):
                yield Button("Close", id="em-cancel", compact=True)

    async def on_mount(self):
        self.query_one("#em-search", Input).focus()
        await self._render_grid("")

    async def _render_grid(self, query: str):
        q = query.strip().lower()
        grid = self.query_one("#em-grid", VerticalScroll)
        await grid.remove_children()
        self.tiles = []
        self.sel_idx = 0

        async def _mount_section(title: str, items: list[tuple[str, str]]):
            if not items:
                return
            if title:
                await grid.mount(Static(Text(title, style=f"bold {T['muted']}"), classes="em-sec"))
            for r in range(0, len(items), 9):
                chunk = items[r:r + 9]
                btns = []
                for em, desc in chunk:
                    idx = len(self.tiles)
                    bid = "em-0-0" if idx == 0 else f"em-t-{idx}"
                    cls = "em-tile sel" if idx == 0 else "em-tile"
                    btn = EmojiTileButton(em, id=bid, classes=cls, tooltip=desc.split()[0].title())
                    btn.em_desc = desc.split()[0]
                    self.tiles.append(btn)
                    btns.append(btn)
                await grid.mount(Horizontal(*btns, classes="em-row"))

        if q:
            for _, title, items in EMOJI_CATEGORIES:
                filtered = [(em, desc) for em, desc in items if q in desc.lower() or q in em]
                await _mount_section(title, filtered)
        elif self.cat == "recent":
            desc_map = {em: desc for _, _, items in EMOJI_CATEGORIES for em, desc in items}
            rec = [(e, desc_map.get(e, "recent")) for e in RECENT_EMOJIS]
            all_rest = []
            for _, _, items in EMOJI_CATEGORIES:
                for em, desc in items:
                    if em not in RECENT_EMOJIS:
                        all_rest.append((em, desc))
            await _mount_section("", rec + all_rest[:27])
        elif self.cat == "symbols":
            sym_items = [x for x in EMOJI_CATEGORIES[2][2] if any(w in x[1] for w in ("check", "cross", "warning", "lock", "key", "pin", "fire", "zap", "100"))]
            await _mount_section("", sym_items or EMOJI_CATEGORIES[2][2])
        else:
            for cid, _, items in EMOJI_CATEGORIES:
                if cid == self.cat:
                    await _mount_section("", items)
        self._update_hint()

    def _update_hint(self):
        try:
            name = getattr(self.tiles[self.sel_idx], "em_desc", "emoji") if self.tiles else "none"
            self.query_one("#em-hint", Static).update(
                f":{name}: selected · ←↑↓→ move · Enter insert · Tab category · Esc close"
            )
        except NoMatches:
            pass

    def _select_tile(self, new_idx: int):
        if not self.tiles:
            return
        self.tiles[self.sel_idx].remove_class("sel")
        self.sel_idx = max(0, min(len(self.tiles) - 1, new_idx))
        self.tiles[self.sel_idx].add_class("sel")
        self._update_hint()

    def _pick_emoji(self, em: str):
        if em in RECENT_EMOJIS:
            RECENT_EMOJIS.remove(em)
        RECENT_EMOJIS.insert(0, em)
        del RECENT_EMOJIS[12:]
        self.dismiss(em)

    async def on_key(self, event):
        if event.key == "tab":
            event.stop()
            event.prevent_default()
            nxt = self.tab_order[(self.tab_order.index(self.cat) + 1) % len(self.tab_order)]
            self.cat = nxt
            for b in self.query(".em-tab"):
                b.set_class(b.id == f"emtab-{nxt}", "active")
            await self._render_grid(self.query_one("#em-search", Input).value)
        elif event.key in ("left", "right", "up", "down") and self.tiles:
            step = {"left": -1, "right": 1, "up": -9, "down": 9}[event.key]
            self._select_tile(self.sel_idx + step)
            event.stop()
            event.prevent_default()

    def on_input_submitted(self, event: Input.Submitted):
        if event.input.id == "em-search" and self.tiles:
            self._pick_emoji(self.tiles[self.sel_idx].emoji)

    async def on_input_changed(self, event: Input.Changed):
        if event.input.id == "em-search":
            await self._render_grid(event.value)

    async def on_button_pressed(self, event: Button.Pressed):
        btn = event.button
        if isinstance(btn, EmojiTileButton):
            self._pick_emoji(btn.emoji)
            return
        bid = btn.id or ""
        if bid == "em-cancel":
            self.dismiss(None)
        elif bid.startswith("emtab-"):
            self.cat = bid[6:]
            for b in self.query(".em-tab"):
                b.set_class(b.id == bid, "active")
            await self._render_grid(self.query_one("#em-search", Input).value)

    def action_cancel(self):
        self.dismiss(None)


class ThemePickerScreen(ModalScreen):
    """Interactive theme selector with live color swatch previews."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]
    CSS = """
    ThemePickerScreen { align: center middle; background: black 65%; }
    #th-card { width: 62; max-width: 94%; height: auto; background: $tc-panel;
               border: round $tc-accent; padding: 1 2; }
    #th-title { height: 1; }
    #th-sub { height: 1; margin-bottom: 1; }
    .th-btn { width: 1fr; height: 1; padding: 0 1; margin-bottom: 1;
              background: $tc-bg; color: $tc-text; border: none; content-align: left middle; }
    .th-btn:hover { background: $tc-accent 22%; color: $tc-accent; text-style: bold; }
    .th-btn.active { background: $tc-accent 18%; border-left: thick $tc-accent; text-style: bold; }
    #th-foot { height: auto; margin-top: 1; align-horizontal: right; }
    #th-cancel { min-width: 10; width: auto; height: 1; padding: 0 2; border: none;
                 background: $tc-bg; color: $tc-muted; }
    """

    def __init__(self, current_theme: str):
        super().__init__()
        self.current_theme = current_theme

    def compose(self) -> ComposeResult:
        with Vertical(id="th-card"):
            yield Static(Text(f"{ICONS['theme']} Choose Theme", style=f"bold {T['accent']}"), id="th-title")
            yield Static(Text("Click a theme or press Enter   ·   Esc cancel", style=T["muted"]), id="th-sub")
            for name, pal in THEMES.items():
                is_cur = name == self.current_theme
                lbl = Text()
                for key in ("bg", "panel", "accent", "violet", "green", "amber"):
                    lbl.append("██", style=pal[key])
                lbl.append(f"  {name:<10}", style=f"bold {pal['accent'] if is_cur else T['text']}")
                if is_cur:
                    lbl.append("  ● current", style=f"bold {T['green']}")
                cls = "th-btn active" if is_cur else "th-btn"
                yield Button(lbl, id=f"th-{name}", compact=True, classes=cls)
            with Horizontal(id="th-foot"):
                yield Button("Close", id="th-cancel", compact=True)

    def on_button_pressed(self, event: Button.Pressed):
        bid = event.button.id or ""
        if bid == "th-cancel":
            self.dismiss(None)
        elif bid.startswith("th-"):
            self.dismiss(bid[3:])

    def on_key(self, event):
        if event.key in ("up", "down"):
            btns = list(self.query(".th-btn"))
            if not btns:
                return
            focused = self.focused
            idx = btns.index(focused) if focused in btns else 0
            nxt = (idx - 1) % len(btns) if event.key == "up" else (idx + 1) % len(btns)
            btns[nxt].focus()
            event.stop()
            event.prevent_default()

    def action_cancel(self):
        self.dismiss(None)


class SearchResultButton(Button):
    """Search result row holding the target message ID without static widget IDs."""

    def __init__(self, label, mid: int, **kwargs):
        super().__init__(label, **kwargs)
        self.target_mid = mid


class SearchScreen(ModalScreen):
    """Search through chat history and jump directly to a message."""

    BINDINGS = [Binding("escape", "cancel", "Close")]
    CSS = """
    SearchScreen { align: center middle; background: black 65%; }
    #sr-card { width: 84; max-width: 96%; height: 28; max-height: 90%; background: $tc-panel;
               border: round $tc-accent; padding: 1 2; }
    #sr-title { height: 1; margin-bottom: 1; }
    #sr-input { background: $tc-bg; border: round $tc-edge; color: $tc-text; margin-bottom: 1; }
    #sr-input:focus { border: round $tc-accent; }
    #sr-count { height: 1; margin-bottom: 1; }
    #sr-results { height: 1fr; background: $tc-bg; border: round $tc-edge; padding: 0 1;
                  scrollbar-background: $tc-bg; scrollbar-color: $tc-edge;
                  scrollbar-color-hover: $tc-accent; scrollbar-size-vertical: 1; }
    .sr-item { width: 1fr; height: auto; min-height: 1; padding: 0 1; margin-bottom: 0;
               background: transparent; color: $tc-text; border: none; content-align: left middle; }
    .sr-item:hover { background: $tc-accent 20%; color: $tc-accent; }
    #sr-empty { padding: 1 1; color: $tc-faint; }
    """

    def __init__(self, entries: list[tuple[int, str, str, str, str]], initial_query: str = "", search_fn=None):
        super().__init__()
        self.entries = entries
        self.initial_query = initial_query
        self.search_fn = search_fn
        self.first_mid: int | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="sr-card"):
            yield Static(Text.assemble((f"{ICONS['search']} Search Chat History", f"bold {T['accent']}"),
                                       ("   Enter jump to top match · Esc close", T["faint"])), id="sr-title")
            yield Input(value=self.initial_query, placeholder="Filter by message text, @user, or code...", id="sr-input")
            yield Static("", id="sr-count")
            yield VerticalScroll(id="sr-results")

    async def on_mount(self):
        inp = self.query_one("#sr-input", Input)
        inp.focus()
        await self._refresh_results(self.initial_query)

    async def _refresh_results(self, query: str):
        q = query.strip().lower()
        terms = q.split()
        matches = []
        if self.search_fn is not None:
            try:
                matches = self.search_fn(query)
            except Exception:
                matches = []
        if not matches:
            for mid, author, ts_str, scope, snippet in self.entries:
                hay = f"{author} {scope} {snippet}".lower()
                if not terms or all(t in hay for t in terms):
                    matches.append((mid, author, ts_str, scope, snippet))
                    if len(matches) >= 40:
                        break
        self.first_mid = matches[0][0] if matches else None
        count_lbl = self.query_one("#sr-count", Static)
        if not self.entries:
            count_lbl.update(Text("No messages in history yet", style=T["faint"]))
        elif q:
            suffix = "+" if len(matches) == 40 else ""
            count_lbl.update(Text(f"{len(matches)}{suffix} match{'es' if len(matches) != 1 else ''}", style=T["muted"]))
        else:
            count_lbl.update(Text(f"Showing latest {len(matches)} message(s)", style=T["muted"]))

        box = self.query_one("#sr-results", VerticalScroll)
        await box.remove_children()
        if not matches:
            await box.mount(Static(Text("No matching messages found.", style=f"italic {T['faint']}"), id="sr-empty"))
            return
        for mid, author, ts_str, scope, snippet in matches:
            lbl = Text()
            lbl.append(f"{ts_str} ", style=T["faint"])
            lbl.append(f"{author}", style=f"bold {color_for(author)}")
            if scope:
                lbl.append(f" {scope}", style=T["violet"])
            lbl.append(f"  {snippet}", style=T["text"])
            await box.mount(SearchResultButton(lbl, mid, compact=True, flat=True, classes="sr-item"))

    async def on_input_changed(self, event: Input.Changed):
        if event.input.id == "sr-input":
            await self._refresh_results(event.value)

    def on_input_submitted(self, event: Input.Submitted):
        if event.input.id == "sr-input" and self.first_mid is not None:
            self.dismiss(self.first_mid)

    def on_button_pressed(self, event: Button.Pressed):
        if isinstance(event.button, SearchResultButton):
            self.dismiss(event.button.target_mid)

    def on_key(self, event):
        if event.key not in ("up", "down"):
            return
        items = list(self.query(".sr-item"))
        if not items:
            return
        inp = self.query_one("#sr-input", Input)
        if self.focused is inp and event.key == "down":
            items[0].focus()
            event.stop()
            event.prevent_default()
        elif isinstance(self.focused, SearchResultButton) and self.focused in items:
            idx = items.index(self.focused)
            if event.key == "up":
                (inp if idx == 0 else items[idx - 1]).focus()
            elif idx < len(items) - 1:
                items[idx + 1].focus()
            event.stop()
            event.prevent_default()

    def action_cancel(self):
        self.dismiss(None)


class AttachMenuScreen(ModalScreen):
    """Compact attach menu matching the + Attach mockup."""

    BINDINGS = [Binding("escape", "cancel", "Close")]
    CSS = """
    AttachMenuScreen { align: center middle; background: black 65%; }
    #att-card { width: 44; max-width: 94%; height: auto; background: $tc-panel;
                border: round $tc-accent; padding: 1 1; }
    .att-item { width: 1fr; height: 1; padding: 0 1; margin-bottom: 0;
                background: transparent; color: $tc-text; border: none; content-align: left middle; }
    .att-item:hover, .att-item:focus { background: $tc-accent 20%; color: $tc-accent; text-style: bold; }
    #att-hint { height: auto; margin-top: 1; padding: 0 1; color: $tc-faint; }
    """

    def compose(self) -> ComposeResult:
        items = [
            ("files", "Files & folders", "^F"),
            ("img", "Image / screenshot", "^I"),
            ("paste", "Paste from clipboard", "^V"),
            ("git", "Share git status", "/git"),
        ]
        with Vertical(id="att-card"):
            for op, label, key in items:
                lbl = Text.assemble((f"{label:<28}", T["text"]), (f"{key:>8}", T["muted"]))
                yield Button(lbl, id=f"att-{op}", compact=True, flat=True, classes="att-item")
            yield Static("↑↓ select · Enter choose · Esc close · drag a file here to attach", id="att-hint")

    def on_mount(self):
        self.query_one("#att-files", Button).focus()

    def on_key(self, event):
        if event.key not in ("up", "down"):
            return
        btns = list(self.query(".att-item"))
        if not btns:
            return
        idx = btns.index(self.focused) if self.focused in btns else 0
        nxt = (idx - 1) % len(btns) if event.key == "up" else (idx + 1) % len(btns)
        btns[nxt].focus()
        event.stop()
        event.prevent_default()

    def on_button_pressed(self, event: Button.Pressed):
        bid = event.button.id or ""
        if bid.startswith("att-"):
            self.dismiss(bid[4:])

    def action_cancel(self):
        self.dismiss(None)


def _run_git(args: list[str], cwd: Path | None = None, timeout: float = 5.0) -> tuple[bool, str]:
    """Run a git subcommand and return (ok, combined_output)."""
    import shutil
    import subprocess

    git_bin = shutil.which("git")
    if not git_bin:
        return False, "git is not installed on this machine."
    try:
        out = subprocess.check_output(
            [git_bin, *args],
            cwd=str(cwd) if cwd else None,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
        return True, out.strip()
    except subprocess.CalledProcessError as exc:
        return False, (exc.output or str(exc)).strip()
    except Exception as exc:
        return False, str(exc)


def github_repo_info(cwd: Path | None = None) -> dict | None:
    """Detect GitHub owner/repo from git origin remote, plus gh CLI availability."""
    import shutil

    ok, remote = _run_git(["remote", "get-url", "origin"], cwd=cwd, timeout=2.0)
    if not ok or not remote:
        return None
    url = remote.splitlines()[0].strip()
    m = re.search(r"github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?$", url)
    if not m:
        return None
    slug = f"{m.group(1)}/{m.group(2)}"
    return {"slug": slug, "url": f"https://github.com/{slug}", "has_gh": bool(shutil.which("gh"))}


def git_repo_info(cwd: Path | None = None) -> dict | None:
    """Return current Git repository name, branch, dirty file count, and GitHub info, or None."""
    ok, root_out = _run_git(["rev-parse", "--show-toplevel"], cwd=cwd, timeout=2.0)
    if not ok or not root_out:
        return None
    root = Path(root_out.splitlines()[0].strip())
    ok_b, br_out = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=root, timeout=2.0)
    branch = br_out.splitlines()[0].strip() if ok_b and br_out else "HEAD"
    ok_s, st_out = _run_git(["status", "--porcelain"], cwd=root, timeout=2.5)
    dirty = len([ln for ln in st_out.splitlines() if ln.strip()]) if ok_s and st_out else 0
    gh = github_repo_info(root)
    gh_tag = " · GH" if gh else ""
    short = f"⎇ {root.name}:{branch}{gh_tag}" + (f" *{dirty}" if dirty else "")
    return {"root": str(root), "name": root.name, "branch": branch, "dirty": dirty, "github": gh, "short": short}


class GitScreen(ModalScreen):
    """Interactive Git + Chat workspace modal: inspect status/diff/log, commit/pull/push, and share to chat."""
    BINDINGS = [
        Binding("escape", "cancel", "Close"),
        Binding("r", "refresh_git", "Refresh"),
    ]
    CSS = """
    GitScreen { align: center middle; background: black 70%; }
    #git-card { width: 90; max-width: 96%; height: 85%; background: $tc-panel;
                border: round $tc-accent; padding: 1 2; }
    #git-title { text-style: bold; color: $tc-accent; height: 1; }
    #git-sub { color: $tc-muted; height: 1; margin-bottom: 1; }
    #git-tabs { height: 3; margin-bottom: 1; }
    .git-tab { min-width: 11; width: auto; height: 3; margin-right: 1;
               background: #1f2226; color: $tc-text; border: none;
               border-top: tall #ffffff 18%; border-bottom: tall #000000 40%; text-style: bold; }
    .git-tab:hover { background: #2c3138; }
    .git-tab.active { border: none; border-top: tall #60b8ff; border-bottom: tall #004578;
                      background: #0178d4; color: #ffffff; text-style: bold; }
    #git-scroll { height: 1fr; background: $tc-bg; border: round $tc-edge; padding: 1; margin-bottom: 1; }
    #git-out { width: 1fr; height: auto; }
    #git-msg { margin-bottom: 1; background: $tc-bg; border: round $tc-edge; color: $tc-text; }
    #git-msg:focus { border: round $tc-accent; }
    #git-actions { height: 3; }
    .git-act { min-width: 12; width: auto; height: 3; margin-right: 1;
               background: #1f2226; color: $tc-text; border: none;
               border-top: tall #ffffff 18%; border-bottom: tall #000000 40%; text-style: bold; }
    .git-act:hover { background: #2c3138; }
    #git-share { background: #0178d4; color: #ffffff; border: none;
                 border-top: tall #60b8ff; border-bottom: tall #004578; text-style: bold; }
    #git-share:hover { background: #1a88e0; }
    """

    def __init__(self, room_name: str, cwd: Path | None = None):
        super().__init__()
        self.room_name = room_name
        self.cwd = cwd
        self.tab = "status"
        self.last_output = ""
        self.repo: dict | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="git-card"):
            yield Static("⎇ GIT + GITHUB WORKSPACE", id="git-title")
            yield Static("Detecting repository…", id="git-sub")
            with Horizontal(id="git-tabs"):
                yield Button("Status", id="gtab-status", classes="git-tab active")
                yield Button("Diff", id="gtab-diff", classes="git-tab")
                yield Button("Log", id="gtab-log", classes="git-tab")
                yield Button("GitHub", id="gtab-github", classes="git-tab")
            with VerticalScroll(id="git-scroll"):
                yield Static("", id="git-out")
            yield Input(placeholder="Commit message (for Commit All)…", id="git-msg")
            with Horizontal(id="git-actions"):
                yield Button(f"Share to #{self.room_name}", id="git-share", classes="git-act")
                yield Button("Review in Tab 3", id="git-review", classes="git-act")
                yield Button("Refresh", id="git-refresh", classes="git-act")
                yield Button("Pull", id="git-pull", classes="git-act")
                yield Button("Commit All", id="git-commit", classes="git-act")
                yield Button("Push", id="git-push", classes="git-act")
                yield Button("Close", id="git-close", classes="git-act")

    def on_mount(self):
        self.run_worker(self._load_tab(), group="git-ui", exclusive=True)

    async def _load_tab(self):
        info = await asyncio.to_thread(git_repo_info, self.cwd)
        self.repo = info
        sub = self.query_one("#git-sub", Static)
        out_w = self.query_one("#git-out", Static)
        if not info:
            sub.update("Not inside a Git repository.")
            self.last_output = ""
            out_w.update(Text("Run TermChat inside a cloned Git project or run `git init`.", style=T["faint"]))
            return
        gh = info.get("github")
        gh_lbl = f"  ·  GitHub: {gh['slug']}" if gh else ""
        sub.update(f"{info['name']}  ·  branch {info['branch']}  ·  {info['dirty']} uncommitted{gh_lbl}")
        if self.tab == "github":
            lines = []
            if gh:
                lines.append(f"Repository : {gh['url']}")
                lines.append(f"Compare/PR : {gh['url']}/compare/{info['branch']}?expand=1")
                if gh["has_gh"]:
                    import subprocess
                    def _gh_info():
                        out_parts = []
                        for title, cmd in (("Pull Requests", ["gh", "pr", "list", "--limit", "8"]),
                                           ("Open Issues", ["gh", "issue", "list", "--limit", "8"])):
                            try:
                                res = subprocess.check_output(cmd, cwd=info["root"], stderr=subprocess.STDOUT, text=True, timeout=5)
                                out_parts.append(f"── {title} ──\n{res.strip() or '(none)'}")
                            except Exception as exc:
                                out_parts.append(f"── {title} ──\n{str(exc).strip()}")
                        return "\n\n".join(out_parts)
                    lines.append("")
                    lines.append(await asyncio.to_thread(_gh_info))
                else:
                    lines.append("\nInstall GitHub CLI (`gh auth login`) to view PRs & issues here.")
            else:
                lines.append("No GitHub `origin` remote detected.")
                lines.append("Add one with: git remote add origin https://github.com/<owner>/<repo>.git")
            self.last_output = "\n".join(lines)
            out_w.update(Text(self.last_output, style=T["text"]))
            return
        cmd_map = {
            "status": ["status", "-sb"],
            "diff": ["diff", "--stat"],
            "log": ["log", "-n", "12", "--oneline", "--decorate"],
        }
        ok, out = await asyncio.to_thread(_run_git, cmd_map[self.tab], Path(info["root"]), 5.0)
        if self.tab == "diff" and ok and out:
            ok2, patch = await asyncio.to_thread(_run_git, ["diff", "--no-color"], Path(info["root"]), 5.0)
            if ok2 and patch:
                out = out + "\n\n" + patch[:6000]
        self.last_output = out or ("(working tree clean)" if self.tab == "status" else "(no output)")
        out_w.update(Text(self.last_output, style=T["text"] if ok else T["red"]))

    def _set_tab(self, tab: str):
        self.tab = tab
        for name in ("status", "diff", "log", "github"):
            btn = self.query_one(f"#gtab-{name}", Button)
            btn.set_classes("git-tab active" if name == tab else "git-tab")
        self.run_worker(self._load_tab(), group="git-ui", exclusive=True)

    async def _run_action(self, action: str):
        if not self.repo:
            self.app.notify("Not inside a Git repository", severity="warning")
            return
        root = Path(self.repo["root"])
        out_w = self.query_one("#git-out", Static)
        if action == "pull":
            out_w.update(Text("Running git pull --ff-only…", style=T["faint"]))
            ok, out = await asyncio.to_thread(_run_git, ["pull", "--ff-only"], root, 15.0)
        elif action == "push":
            out_w.update(Text("Running git push…", style=T["faint"]))
            ok, out = await asyncio.to_thread(_run_git, ["push"], root, 15.0)
        elif action == "commit":
            msg = self.query_one("#git-msg", Input).value.strip()
            if not msg:
                self.app.notify("Enter a commit message first", severity="warning")
                self.query_one("#git-msg", Input).focus()
                return
            ok_add, add_out = await asyncio.to_thread(_run_git, ["add", "-A"], root, 8.0)
            if not ok_add:
                out_w.update(Text(add_out, style=T["red"]))
                return
            ok, out = await asyncio.to_thread(_run_git, ["commit", "-m", msg], root, 8.0)
            if ok:
                self.query_one("#git-msg", Input).value = ""
        else:
            return
        self.last_output = out or "(done)"
        out_w.update(Text(self.last_output, style=T["green"] if ok else T["red"]))
        await self._load_tab()

    def on_button_pressed(self, event: Button.Pressed):
        bid = event.button.id or ""
        if bid.startswith("gtab-"):
            self._set_tab(bid[5:])
        elif bid == "git-refresh":
            self.action_refresh_git()
        elif bid == "git-pull":
            self.run_worker(self._run_action("pull"), group="git-ui", exclusive=True)
        elif bid == "git-commit":
            self.run_worker(self._run_action("commit"), group="git-ui", exclusive=True)
        elif bid == "git-push":
            self.run_worker(self._run_action("push"), group="git-ui", exclusive=True)
        elif bid == "git-share":
            if not self.last_output:
                self.app.notify("Nothing to share yet", severity="warning")
                return
            title = f"git {self.tab}"
            if self.repo:
                title = f"{self.repo['name']}:{self.repo['branch']} · git {self.tab}"
            self.dismiss(("share", title, self.last_output))
        elif bid == "git-review":
            typed = self.query_one("#git-msg", Input).value.strip()
            if typed:
                base_ref = typed if "..." in typed else f"{typed}...HEAD"
            else:
                ok_om, _ = _run_git(["rev-parse", "--verify", "origin/main"], Path(self.repo["root"]) if self.repo else None, 2.0)
                ok_m, _ = _run_git(["rev-parse", "--verify", "main"], Path(self.repo["root"]) if self.repo else None, 2.0)
                base_ref = "origin/main...HEAD" if ok_om else ("main...HEAD" if ok_m else "HEAD")
            self.dismiss(("review", base_ref))
        elif bid == "git-close":
            self.dismiss(None)

    def action_refresh_git(self):
        self.run_worker(self._load_tab(), group="git-ui", exclusive=True)

    def action_cancel(self):
        self.dismiss(None)


class FilePickerScreen(ModalScreen):
    """Interactive File & Folder Manager to attach files, folders (.zip), or code snippets."""
    BINDINGS = [Binding("escape", "cancel", "Cancel")]
    CSS = """
    FilePickerScreen { align: center middle; background: black 70%; }
    #fp-box { width: 96; max-width: 96%; height: 88%; background: $tc-panel;
              border: round $tc-accent; padding: 1 2; }
    #fp-title { height: 1; }
    #fp-path { height: 1; margin-bottom: 1; }
    #fp-toolbar { height: auto; margin-bottom: 1; align-vertical: middle; }
    .fp-nav { min-width: 6; width: auto; height: 1; padding: 0 1; margin-right: 1;
              background: $tc-bg; color: $tc-text; border: none; }
    .fp-nav:hover { background: $tc-accent 25%; color: $tc-accent; }
    #fp-target { min-width: 16; width: auto; height: 1; padding: 0 1;
                 background: $tc-violet 24%; color: $tc-text; border: none; }
    #fp-target:hover { background: $tc-violet 45%; }
    #fs-tree { height: 1fr; background: $tc-bg; border: round $tc-edge; padding: 0 1;
               scrollbar-background: $tc-bg; scrollbar-color: $tc-edge;
               scrollbar-color-hover: $tc-accent; scrollbar-size-vertical: 1; }
    #fp-sel { height: auto; min-height: 1; max-height: 3; margin-top: 1; padding: 0 1; background: $tc-bg; color: $tc-text; }
    #fp-actions { height: auto; margin-top: 1; align-horizontal: right; }
    .fp-act { min-width: 10; width: auto; height: 1; padding: 0 2; margin-left: 1; border: none; }
    #fp-send { background: $tc-accent; color: $tc-bg; text-style: bold; }
    #fp-send:disabled { background: $tc-edge; color: $tc-faint; }
    #fp-code { background: $tc-green 25%; color: $tc-green; }
    #fp-code:disabled { background: $tc-edge; color: $tc-faint; }
    #fp-cancel { background: $tc-bg; color: $tc-muted; }
    """

    def __init__(self, start_dir: Path, online_users: list[str], me: str, has_group_key: bool):
        super().__init__()
        self.project_dir = Path.cwd()
        self.root_dir = start_dir
        self.selected_path: Path | None = None
        self.targets: list[str | None] = []
        if has_group_key:
            self.targets.append(None)
        for u in sorted(online_users):
            if u != me:
                self.targets.append(u)
        self.target_idx = 0

    @property
    def current_target(self) -> str | None:
        return self.targets[self.target_idx] if self.targets else None

    def target_label(self) -> str:
        if not self.targets:
            return "To: (set password or wait for peer)"
        t = self.current_target
        return "To: Everyone (encrypted)" if t is None else f"To: @{t} (private)"

    def compose(self) -> ComposeResult:
        with Vertical(id="fp-box"):
            yield Static(Text.assemble((f"{ICONS['attach']} File & Folder Manager", f"bold {T['accent']}"),
                                       ("   click a file or folder to select", T["muted"])), id="fp-title")
            yield Static(Text(str(self.root_dir), style=T["faint"]), id="fp-path")
            with Horizontal(id="fp-toolbar"):
                yield Button("Project", id="fp-proj", compact=True, classes="fp-nav")
                yield Button("Home", id="fp-home", compact=True, classes="fp-nav")
                yield Button("Up ↑", id="fp-up", compact=True, classes="fp-nav")
                yield Button(self.target_label(), id="fp-target", compact=True)
            yield DirectoryTree(str(self.root_dir), id="fs-tree")
            yield Static(Text("Select a file or folder above...", style=T["muted"]), id="fp-sel")
            with Horizontal(id="fp-actions"):
                yield Button("Send File", id="fp-send", compact=True, disabled=True, classes="fp-act")
                yield Button("Send as Code", id="fp-code", compact=True, disabled=True, classes="fp-act")
                yield Button("Cancel", id="fp-cancel", compact=True, classes="fp-act")

    def on_mount(self):
        self.query_one("#fs-tree", DirectoryTree).focus()

    def _set_root(self, new_root: Path):
        if new_root.is_dir():
            self.root_dir = new_root
            self.query_one("#fs-tree", DirectoryTree).path = str(new_root)
            self.query_one("#fp-path", Static).update(Text(str(new_root), style=T["faint"]))
            self._select(new_root)

    def _select(self, path: Path):
        self.selected_path = path
        sel = self.query_one("#fp-sel", Static)
        btn_send = self.query_one("#fp-send", Button)
        btn_code = self.query_one("#fp-code", Button)
        can_send_target = bool(self.targets)
        if path.is_dir():
            sel.update(Text.assemble((f"{ICONS['folder']} Folder: ", f"bold {T['amber']}"), (path.name or str(path), f"bold {T['text']}"),
                                     ("  (will be zipped & encrypted, max 2 MB)", T["faint"])))
            btn_send.label = "Send Folder (.zip)"
            btn_send.disabled = not can_send_target
            btn_code.disabled = True
        elif path.is_file():
            try:
                sz = path.stat().st_size
                sz_txt = f"{sz / 1024:.1f} KB" if sz < 1024 * 1024 else f"{sz / (1024 * 1024):.2f} MB"
            except OSError:
                sz, sz_txt = 0, "?"
            over = sz > MAX_FILE_BYTES
            info = Text.assemble((f"{ICONS['file']} File: ", f"bold {T['accent']}"), (path.name, f"bold {T['text']}"),
                                 (f"  ({sz_txt})", T["red"] if over else T["muted"]))
            if over:
                info.append("  — exceeds 2 MB limit", style=T["red"])
            sel.update(info)
            btn_send.label = "Send File"
            btn_send.disabled = over or (not can_send_target)
            btn_code.disabled = False
        else:
            btn_send.disabled = True
            btn_code.disabled = True

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted):
        data = getattr(event.node, "data", None)
        if data is not None and hasattr(data, "path"):
            self._select(Path(data.path))

    def on_directory_tree_file_selected(self, event: DirectoryTree.FileSelected):
        event.stop()
        self._select(Path(event.path))

    def on_directory_tree_directory_selected(self, event: DirectoryTree.DirectorySelected):
        self._select(Path(event.path))

    def on_button_pressed(self, event: Button.Pressed):
        bid = event.button.id
        if bid == "fp-proj":
            self._set_root(self.project_dir)
        elif bid == "fp-home":
            self._set_root(Path.home())
        elif bid == "fp-up":
            self._set_root(self.root_dir.parent)
        elif bid == "fp-target":
            if len(self.targets) > 1:
                self.target_idx = (self.target_idx + 1) % len(self.targets)
                event.button.label = self.target_label()
        elif bid == "fp-send" and self.selected_path is not None:
            kind = "folder" if self.selected_path.is_dir() else "file"
            self.dismiss((kind, self.selected_path, self.current_target))
        elif bid == "fp-code" and self.selected_path is not None and self.selected_path.is_file():
            self.dismiss(("code", self.selected_path, self.current_target))
        elif bid == "fp-cancel":
            self.dismiss(None)

    def action_cancel(self):
        self.dismiss(None)


class AboutScreen(ModalScreen):
    BINDINGS = [Binding("escape", "dismiss", "Close"), Binding("f1", "dismiss", "Close"),
                Binding("q", "dismiss", "Close")]
    CSS = """
    AboutScreen { align: center middle; background: black 70%; }
    #about { width: 86; max-width: 96%; height: 92%; background: $tc-panel; border: round $tc-accent;
             padding: 1 2; scrollbar-background: $tc-panel; scrollbar-color: $tc-edge;
             scrollbar-color-hover: $tc-accent; scrollbar-size-vertical: 1; }
    """

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="about"):
            yield Static(self.content())

    def content(self):
        t = Text()
        h = lambda s: t.append(f"\n{s}\n", style=f"bold {T['accent']}")
        p = lambda s, st=None: t.append(s + "\n", style=st or T["text"])
        t.append(logo_text())
        t.append("\nPrivate team chat that lives in your terminal.\n", style=f"bold {T['text']}")
        h("THE PROBLEM")
        p("Developers live in the terminal, but to talk to a teammate they must leave it and open a heavy "
          "chat app that eats RAM, needs good internet and keeps messages on someone else's server.")
        h("OUR SOLUTION")
        p("TermChat runs inside the terminal on Arch Linux, Windows and macOS. One command starts an encrypted "
          "relay that works across ANY network over the internet (no same Wi-Fi required) or offline LAN.")
        h("THREE LAYERS OF PRIVACY")
        p("  ◆ Private @messages: X25519 key exchange + ChaCha20-Poly1305 (end-to-end).")
        p("  ◆ Group chat: locked with a key made from your team password (scrypt).")
        p("  ◆ Transport is TLS (CA-verified WSS over internet tunnels, or pinned cert on LAN).")
        p("  ◆ Both the relay and internet tunnel are 100% blind: they only ever see ciphertext, never a key.")
        p("  ◆ F2 shows key fingerprints: compare them on a call to detect tampering.")
        h("MADE FOR DEVELOPERS")
        p("  ◆ Click React or Reply right under any message bubble (just like WhatsApp).")
        p(f"  ◆ Click {ICONS['attach']} (or press Ctrl+F) to open the File & Folder Manager and send files or zipped folders.")
        p("  ◆ /code file.py or </> button shares code with syntax highlighting.")
        p("  ◆ Offline? Private messages wait on the server, still encrypted, until the person returns.")
        p("  ◆ Auto-reconnect, typing indicators, voice notes (Ctrl+R), search (Ctrl+K), 8 themes (Ctrl+T).")
        h("COMMANDS & SHORTCUTS")
        for k, v in [("hello team", "message everyone  (hey @ekta = mention)"),
                     ("@ekta hi", "private message (Tab or click a name in TEAM)"),
                     ("/search / ^K", "search chat history and jump to any message"),
                     ("/theme / ^T", "open theme picker (or /theme dracula)"),
                     ("/code f.py", "share a code file  |  /paste = multi-line snippet"),
                     ("/send path", "share a file or folder (2 MB)  |  /send @ekta path = private"),
                     ("/react up", "react to the latest message (or click ☺ on a message)"),
                     ("/invite", "show the invite code or wss:// URL for this server"),
                     ("/receipts off", "stop sending read receipts"),
                     ("/who  /fp", "who is online  |  key fingerprints (F2)"),
                     ("^B  ^L  ^Q", "toggle sidebar  |  clear chat  |  quit")]:
            t.append(f"  {k:<14}", style=f"bold {T['accent']}")
            t.append(v + "\n", style=T["muted"])
        h("BUILT BY")
        p("Team RAEV: Ram · Aradhya · Ekta · Vedica", T["muted"])
        t.append("\nPress Esc to close", style=T["faint"])
        return t


PASTE_LANGS = ["python", "javascript", "typescript", "bash", "json", "rust", "go", "text"]


class PasteScreen(ModalScreen):
    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("ctrl+s", "send", "Send"),
        Binding("ctrl+enter", "send", "Send", show=False),
    ]
    CSS = """
    PasteScreen { align: center middle; background: black 65%; }
    #paste { width: 96; max-width: 96%; height: 28; background: $tc-panel; border: round $tc-green; padding: 1 2; }
    #paste-title { height: 1; margin-bottom: 1; }
    #paste-langs { height: 1; margin-bottom: 1; scrollbar-size-horizontal: 0; }
    .pl-btn { min-width: 6; width: auto; height: 1; padding: 0 1; margin-right: 1;
              background: $tc-bg; color: $tc-muted; border: none; }
    .pl-btn:hover { background: $tc-green 22%; color: $tc-green; }
    .pl-btn.active { background: $tc-green; color: $tc-bg; text-style: bold; }
    #code { height: 1fr; background: $tc-bg; color: $tc-text; border: none; }
    #paste-foot { height: auto; margin-top: 1; border-top: solid $tc-edge; padding-top: 1; align-vertical: middle; }
    #paste-hint { width: 1fr; height: 1; }
    .paste-act { min-width: 10; width: auto; height: 1; padding: 0 2; margin-left: 1; border: none; }
    #paste-send { background: $tc-green; color: $tc-bg; text-style: bold; }
    #paste-cancel { background: $tc-bg; color: $tc-muted; }
    """

    def __init__(self, lang: str = "python"):
        super().__init__()
        self.lang = (lang or "text").lower()

    def _title_text(self) -> Text:
        return Text.assemble(("CODE MODE", f"bold {T['green']}"),
                             ("  ·  language: ", T["muted"]),
                             (f"{self.lang} ▾", f"bold {T['accent']}"),
                             ("   (auto-formatted)", T["faint"]))

    def compose(self) -> ComposeResult:
        langs = list(PASTE_LANGS)
        if self.lang not in langs:
            langs.insert(0, self.lang)
        with Vertical(id="paste"):
            yield Static(self._title_text(), id="paste-title")
            with HorizontalScroll(id="paste-langs"):
                for l in langs:
                    cls = "pl-btn active" if l == self.lang else "pl-btn"
                    yield Button(l, id=f"pl-{l}", compact=True, classes=cls)
            yield TextArea(id="code", show_line_numbers=True)
            with Horizontal(id="paste-foot"):
                yield Static(Text("Enter new line · Ctrl+S send as code block · Tab indent · Esc back to text", style=T["faint"]), id="paste-hint")
                yield Button("Send", id="paste-send", compact=True, classes="paste-act")
                yield Button("Cancel", id="paste-cancel", compact=True, classes="paste-act")

    def on_mount(self):
        self.query_one("#code", TextArea).focus()

    def on_button_pressed(self, event: Button.Pressed):
        bid = event.button.id or ""
        if bid == "paste-send":
            self.action_send()
        elif bid == "paste-cancel":
            self.action_cancel()
        elif bid.startswith("pl-"):
            self.lang = bid[3:]
            for btn in self.query(".pl-btn"):
                btn.set_class(btn.id == bid, "active")
            self.query_one("#paste-title", Static).update(self._title_text())
            self.query_one("#code", TextArea).focus()

    def action_send(self):
        self.dismiss((self.lang, self.query_one("#code", TextArea).text))

    def action_cancel(self):
        self.dismiss(None)


CSS = """
Screen { background: $tc-bg; layers: base overlay; }
#root { layer: base; height: 100%; }

#topbar { dock: top; height: 3; background: $tc-bg; border-bottom: solid $tc-edge; padding: 0 2; align-vertical: middle; }
#brand { width: 1fr; height: 1; overflow: hidden; }
.pill { height: 1; width: auto; padding: 0 1; margin-left: 1; text-style: bold; }
.pill.ok { background: $tc-green 16%; color: $tc-green; }
.pill.bad { background: $tc-red 20%; color: $tc-red; }
.pill.warn { background: $tc-amber 18%; color: $tc-amber; }
.pill.info { background: $tc-panel; color: $tc-muted; }

#body { height: 1fr; padding: 0; }
#side { width: 30; background: $tc-panel; border-right: solid $tc-edge; padding: 1 1 0 1; }
#side-scroll { height: 1fr; padding: 0 1;
               scrollbar-background: $tc-panel; scrollbar-color: $tc-edge;
               scrollbar-color-hover: $tc-accent; scrollbar-size-vertical: 1; }
#channels-head { height: auto; margin-bottom: 0; }
#channels { height: auto; margin-bottom: 1; }
.room-btn { min-width: 0; width: 1fr; height: 1; padding: 0 1; margin-bottom: 0;
            background: transparent; color: $tc-muted; border: none; content-align: left middle; }
.room-btn:hover { background: $tc-accent 15%; color: $tc-accent; }
.room-btn.active { background: $tc-green 22%; color: $tc-green; text-style: bold; }
#side-bottom { height: auto; padding: 1 1; border-top: solid $tc-edge; background: $tc-panel; }
#side-btns { height: 3; margin-bottom: 1; }
.side-act { min-width: 8; width: auto; height: 3; padding: 0 1; margin-right: 1;
            background: $tc-bg; color: $tc-text; border: round $tc-edge; content-align: center middle; }
.side-act:hover { border: round $tc-accent; background: $tc-accent 18%; color: $tc-accent; text-style: bold; }
#side-footer { height: auto; padding: 0; background: transparent; text-align: left; }
#chan-bar { height: 2; background: $tc-bg; border-bottom: solid $tc-edge; padding: 0 2; align-vertical: middle; }
#chan-info { width: 1fr; height: 1; overflow: hidden; }
#btn-chan-search { min-width: 14; width: auto; height: 1; padding: 0 1; background: transparent;
                   color: $tc-accent; border: none; }
#btn-chan-search:hover { background: $tc-accent 18%; text-style: bold; }
#pin-bar { display: none; height: 2; min-height: 2; width: 100%; background: $tc-amber 12%; border-left: thick $tc-amber;
           border-bottom: solid $tc-edge; padding: 0 2; align-vertical: middle; }
#pin-bar.show { display: block; }
#pin-text { width: 1fr; height: 1; color: $tc-amber; }
#btn-pin-jump, #btn-pin-close { min-width: 6; width: auto; height: 1; padding: 0 1; margin-left: 1;
                                background: transparent; color: $tc-amber; border: none; text-style: bold; }
#btn-pin-jump:hover { background: $tc-amber 25%; }
#btn-pin-close { color: $tc-muted; min-width: 3; }
#people, #security, #shortcuts { height: auto; padding: 0; margin-bottom: 1; background: transparent; }
#people { link-style: none; link-style-hover: bold; link-color: $tc-muted; link-color-hover: $tc-accent;
          link-background: transparent; link-background-hover: $tc-accent 15%; margin-bottom: 0; }
#btn-offline { display: none; min-width: 0; width: 1fr; height: 1; padding: 0; margin-top: 0; margin-bottom: 1;
               background: transparent; color: $tc-faint; border: none; content-align: left middle; }
#btn-offline:hover { color: $tc-accent; background: $tc-bg 40%; }
#offline-box { display: none; height: auto; padding-left: 1; margin-bottom: 1; }
.off-row { height: 1; width: 1fr; align-vertical: middle; }
.off-dm { min-width: 0; width: 1fr; height: 1; padding: 0; background: transparent; color: $tc-muted;
          border: none; content-align: left middle; }
.off-dm:hover { color: $tc-accent; }
.off-del { min-width: 3; width: auto; height: 1; padding: 0 1; background: transparent; color: $tc-faint; border: none; }
.off-del:hover { color: $tc-red; background: $tc-red 18%; }
.off-clear { min-width: 0; width: 1fr; height: 1; padding: 0; margin-top: 1; background: $tc-red 12%;
             color: $tc-red; border: none; content-align: center middle; }
.off-clear:hover { background: $tc-red 26%; text-style: bold; }
#main { width: 1fr; padding: 0; background: $tc-bg; }

#chat { height: 1fr; border: none; background: $tc-bg; padding: 1 2 0 2;
        scrollbar-background: $tc-bg; scrollbar-color: $tc-edge;
        scrollbar-color-hover: $tc-accent; scrollbar-size-vertical: 1; }
.row { height: auto; width: 1fr; margin-bottom: 0; }
.row.right { align-horizontal: right; }
.row.center { align-horizontal: center; }

.b { width: auto; max-width: 82%; height: auto; padding: 0 1; margin-bottom: 1; color: $tc-text; }
.b.has-code { width: 82%; }
.b.theirs { background: $tc-panel; border: round $tc-edge; }
.b.mine { background: $tc-green 16%; border: round $tc-green; }
.b.private.theirs { background: $tc-violet 12%; border: round $tc-violet; }
.b.private.mine { background: $tc-green 16%; border: round $tc-violet; }
.b.mention { background: $tc-amber 10%; border-left: thick $tc-amber; padding: 0 2; }
.b.locked { width: auto; min-width: 32; background: $tc-red 12%; border: round $tc-red; padding: 0 2; }
.b.file { width: auto; max-width: 78%; background: $tc-panel; border: round $tc-edge; padding: 0 2; }
.b.err { width: auto; min-width: 24; background: $tc-red 12%; border: round $tc-red; padding: 0 2; }
.b.info { width: auto; min-width: 24; background: $tc-panel; border: round $tc-amber; padding: 0 2; }
.b.highlight { background: $tc-amber 20%; border-left: thick $tc-amber; padding: 0 2; }
.b.welcome { width: 74; max-width: 94%; background: $tc-panel; border: round $tc-accent; padding: 1 3; }
.sys { width: 1fr; height: auto; color: $tc-faint; text-align: center; margin-bottom: 1; }
.date-div { width: 1fr; height: 1; color: $tc-faint; text-align: center; margin: 1 0; }
.divider { width: 1fr; height: auto; color: $tc-red; text-style: bold; text-align: center; margin-bottom: 1; }

.msg-head { width: auto; height: 1; margin-bottom: 0; align-vertical: middle; }
.msg-meta { width: auto; height: 1; margin-right: 1; }
.msg-body { width: auto; height: auto; }
.act-btn { min-width: 3; width: auto; height: 1; padding: 0; margin-left: 0;
           background: transparent; color: $tc-faint; border: none; }
.act-btn:hover { background: $tc-accent 25%; color: $tc-accent; text-style: bold; }
.act-btn:focus { background: transparent; color: $tc-accent; }
.react-pills { width: auto; height: auto; margin-top: 1; }
.react-pills.empty { display: none; }
.react-pill { min-width: 5; width: auto; height: 1; padding: 0 1; margin-right: 1;
              background: $tc-panel; color: $tc-text; border: none; }
.react-pill:hover { background: $tc-accent 25%; color: $tc-accent; }
.react-pill.mine { background: $tc-code; color: $tc-accent; text-style: bold; }

#typing { height: 1; padding: 0 3; background: $tc-bg; }
#jump-bar { display: none; height: 1; padding: 0 3; background: $tc-bg; align-horizontal: right; }
#jump-bar.show { display: block; }
#btn-jump-bottom { min-width: 18; width: auto; height: 1; padding: 0 2; border: none;
                   background: $tc-accent 22%; color: $tc-accent; text-style: bold; }
#btn-jump-bottom:hover { background: $tc-accent; color: $tc-bg; }
#composer-wrap { height: auto; background: $tc-bg; border-top: solid $tc-edge; padding: 0 2; }
#mode-row { height: 1; padding: 0 1; align-vertical: middle; }
#mode { width: 1fr; height: 1; overflow: hidden; }
#draft-status { width: auto; height: 1; color: $tc-faint; }
#reply-bar { display: none; height: 1; background: $tc-bg; border-left: thick $tc-accent;
             padding: 0 1; margin-bottom: 0; align-vertical: middle; }
#reply-bar.show { display: block; }
#reply-text { width: 1fr; height: 1; color: $tc-text; }
#btn-cancel-reply { min-width: 3; width: auto; height: 1; padding: 0 1;
                    background: transparent; color: $tc-muted; border: none; }
#btn-cancel-reply:hover { color: $tc-red; }

#rec-bar { display: none; height: 3; background: $tc-red 10%; border: round $tc-red;
           padding: 0 1; margin-bottom: 0; align-vertical: middle; }
#rec-bar.show { display: block; }
#rec-text { width: 1fr; height: 1; color: $tc-red; text-style: bold; }
.rec-btn { min-width: 8; width: auto; height: 1; padding: 0 1; margin-left: 1;
           background: transparent; border: none; }
#btn-rec-send { color: $tc-green; text-style: bold; }
#btn-rec-send:hover { background: $tc-green 20%; }
#btn-rec-cancel { color: $tc-muted; }
#btn-rec-cancel:hover { color: $tc-red; }

#composer { height: auto; align-vertical: middle; }
.comp-btn { min-width: 5; width: auto; height: 3; padding: 0 1; margin-right: 1;
            background: $tc-bg; color: $tc-muted; border: round $tc-edge; content-align: center middle; }
.comp-btn:hover { border: round $tc-accent; color: $tc-accent; background: $tc-accent 12%; }
.comp-btn:focus { border: round $tc-edge; background: $tc-bg; color: $tc-accent; }
.comp-mic { min-width: 6; margin-right: 0; margin-left: 1; color: $tc-text; }
.comp-mic.recording { border: round $tc-red; color: $tc-red; background: $tc-red 15%; }
.comp-send { margin-right: 0; margin-left: 1; border: round $tc-accent; color: $tc-accent; background: $tc-accent 14%; }
.comp-send:hover { border: round $tc-accent; color: $tc-bg; background: $tc-accent; }
.voice-card { width: auto; height: auto; padding: 0 1; align-vertical: middle; }
.voice-seek { width: 28; height: 1; margin: 0 1; }
.voice-meta { width: auto; height: 1; margin-right: 1; color: $tc-muted; }
.voice-controls { width: auto; height: 1; margin-top: 0; }
.voice-play { min-width: 12; width: auto; height: 1; padding: 0 1;
              background: $tc-bg; color: $tc-accent; border: none; text-style: bold; }
.voice-play:hover { background: $tc-accent 20%; color: $tc-accent; }
.voice-rewind, .voice-skip { min-width: 4; width: auto; height: 1; padding: 0 1; margin-left: 1;
                background: $tc-bg; color: $tc-muted; border: none; }
.voice-rewind:hover, .voice-skip:hover { background: $tc-accent 20%; color: $tc-accent; }
#input { width: 1fr; background: $tc-bg; border: round $tc-edge; color: $tc-text; }
#input:focus { border: round $tc-accent; }
#input.mode-private { border: round $tc-violet; }
#input.mode-cmd { border: round $tc-amber; }

Footer { background: $tc-panel; }
Footer .footer-key--key { color: $tc-accent; background: $tc-panel; text-style: bold; }
Footer .footer-key--description { color: $tc-muted; background: $tc-panel; }

#splash { layer: overlay; width: 100%; height: 100%; background: $tc-bg; align: center middle; }
#splash-card { width: 70; max-width: 96%; height: auto; padding: 1 3; border: round $tc-edge;
               background: $tc-panel; text-align: center; }
/* ---- design: termchat-tui ---- */
#topbar { height: 1; border: none; background: $tc-panel; padding: 0 1; }
.pill { margin-left: 1; }
.pill.info { background: $tc-bg; color: $tc-text; }

#side { width: 30; background: $tc-bg; border-right: solid $tc-edge; padding: 1 0 0 0; }
.room-btn { text-align: left; content-align: left middle; border: none; padding: 0; }
.room-btn:hover { background: $tc-green 10%; color: $tc-text; }
.room-btn.active { background: $tc-green 20%; color: $tc-green; text-style: bold; }
#btn-offline { text-align: left; }
#side-bottom { background: $tc-bg; padding: 0; }
#side-btns { height: 3; margin-bottom: 0; }
.side-act { min-width: 11; height: 3; border: none; border-top: tall #ffffff 18%; border-bottom: tall #000000 40%;
            background: #1f2226; color: $tc-text; text-style: bold; }
.side-act:hover { border: none; border-top: tall #60b8ff; border-bottom: tall #004578; background: #0178d4; color: #ffffff; }
#side-footer { border-top: solid $tc-edge; }

#chan-bar { height: 1; border: none; background: $tc-panel; }
#btn-chan-actions { min-width: 14; width: auto; height: 1; padding: 0 1; margin-left: 1;
                    background: transparent; color: $tc-accent; border: none; }
#btn-chan-actions:hover { background: $tc-accent 18%; }
#pin-bar { height: 1; margin: 1 2 0 2; padding: 0 1; border: none; background: $tc-amber 12%; }

.row.right { align-horizontal: left; }
.b { width: 1fr; max-width: 100%; padding: 0 1; margin-bottom: 1; }
.b.has-code { width: 1fr; }
.b.theirs { background: $tc-panel; border: none; }
.b.mine { background: $tc-accent 18%; border: none; }
.b.private.theirs, .b.private.mine { background: $tc-violet 18%; border: none; }
.b.mention, .b.highlight { background: $tc-amber 16%; border: none; padding: 0 1; }
.b.locked, .b.err { background: $tc-red 14%; border: none; padding: 0 1; }
.b.info { background: $tc-panel; border: none; }
.b.file { width: 1fr; background: $tc-panel; border: none; }
.b.welcome { width: 74; max-width: 94%; padding: 1 3; }
.react-pills { margin-top: 0; }
.react-pill { background: transparent; color: $tc-accent; }

#composer-wrap { background: $tc-bg; border: none; padding: 0 2; }
#mode-row, #reply-bar { background: $tc-bg; padding: 0; }
.comp-btn { min-width: 6; height: 3; border: none; border-top: tall #ffffff 18%; border-bottom: tall #000000 40%;
            background: #1f2226; color: $tc-text; text-style: bold; }
.comp-btn:hover { border: none; border-top: tall #ffffff 24%; border-bottom: tall #000000 40%; background: #2c3138; color: #ffffff; }
.comp-btn:focus { border: none; border-top: tall #ffffff 18%; border-bottom: tall #000000 40%; background: #1f2226; color: $tc-accent; }
.comp-mic.recording { border: none; border-top: tall #ff9aa2; border-bottom: tall #660000; background: $tc-red; color: #ffffff; }
.comp-send, .comp-send:focus { border: none; border-top: tall #60b8ff; border-bottom: tall #004578; background: #0178d4; color: #ffffff; text-style: bold; }
.comp-send:hover { border: none; border-top: tall #88ccff; border-bottom: tall #004578; background: #1a88e0; color: #ffffff; }
#input { border: tall $tc-edge; background: $tc-panel; }
#input:focus { border: tall $tc-accent; }
#input.mode-private { border: tall $tc-violet; }
#input.mode-cmd { border: tall $tc-amber; }
Button.-primary { background: #0178d4; color: #ffffff; border: none;
                  border-top: tall #60b8ff; border-bottom: tall #004578; text-style: bold; }
Button.-primary:hover { background: #1a88e0; }
"""


def load_saved_theme() -> str:
    try:
        name = (IDENTITY_DIR / "theme").read_text(encoding="utf-8").strip()
        if name in THEMES:
            return name
    except OSError:
        pass
    return "midnight"


class JoinApp(App):
    """Minimalist TUI workspace join screen matching the active or default TermChat theme."""

    TITLE = "TermChat"
    BINDINGS = [
        Binding("tab", "focus_next", "Next field"),
        Binding("shift+tab", "focus_previous", "Previous"),
        Binding("enter", "submit", "Continue"),
        Binding("escape", "cancel", "Cancel"),
        Binding("f1", "help", "Help"),
        Binding("ctrl+q", "cancel", "Quit", show=False),
    ]
    CSS = """
    Screen { background: $tc-bg; }
    #join-top { dock: top; height: 1; background: $tc-panel; border: none; padding: 0 2; align-vertical: middle; }
    #join-brand { width: 1fr; height: 1; overflow: hidden; }
    #join-badge { width: auto; height: 1; color: $tc-accent; text-style: bold; }
    #join-wrap { height: 1fr; align: center middle; padding: 0 2; }
    #join-outer { width: 72; max-width: 96%; height: auto; }
    #join-logo { height: auto; margin-bottom: 0; text-align: center; }
    #join-card { width: 1fr; height: auto; background: $tc-panel; border: round $tc-accent 55%;
                 border-title-color: $tc-accent; padding: 1 3; }
    #join-intro { height: auto; margin-bottom: 0; }
    .join-lbl { height: 1; margin-top: 1; color: $tc-text; text-style: bold; }
    .join-input { width: 1fr; height: 1; background: $tc-bg; color: $tc-text;
                  border: none; border-left: thick $tc-edge; padding: 0 1; }
    .join-input:focus { border-left: thick $tc-accent; background: $tc-accent 14%; color: $tc-text; text-style: bold; }
    .join-hint { height: 1; color: $tc-faint; margin-bottom: 0; }
    #join-err { display: none; height: auto; margin-top: 1; padding: 0 1;
                background: $tc-red 16%; color: $tc-red; }
    #join-err.show { display: block; }
    #join-actions { height: 3; margin-top: 1; align-vertical: middle; }
    #join-submit { min-width: 20; width: auto; height: 3; padding: 0 2; margin-right: 2;
                   background: #0178d4; color: #ffffff; border: none;
                   border-top: tall #60b8ff; border-bottom: tall #004578; text-style: bold; }
    #join-submit:hover { background: #1a88e0; }
    #join-host { min-width: 20; width: auto; height: 3; padding: 0 2;
                 background: #1f2226; color: $tc-text; border: none;
                 border-top: tall #ffffff 18%; border-bottom: tall #000000 40%; text-style: bold; }
    #join-host:hover { background: #2c3138; }
    #join-note { height: 1; margin-top: 1; padding-left: 1; color: $tc-faint; text-align: center; }
    Footer { background: $tc-panel; border: none; }
    Footer .footer-key--key { color: $tc-accent; background: $tc-panel; text-style: bold; }
    Footer .footer-key--description { color: $tc-muted; background: $tc-panel; }
    """

    def get_css_variables(self):
        v = super().get_css_variables()
        v.update({f"tc-{k}": val for k, val in T.items() if isinstance(val, str) and val.startswith("#")})
        return v

    def __init__(self, default_addr: str = "", default_name: str = "", default_pw: str = "",
                 error: str = "", focus_field: str = "", default_no_tls: bool = False):
        super().__init__()
        self.theme_name = load_saved_theme()
        T.clear()
        T.update(THEMES[self.theme_name])
        self.default_addr = default_addr
        self.default_name = default_name
        self.default_pw = default_pw
        self.initial_error = error
        self.focus_field = focus_field
        self.default_no_tls = default_no_tls

    def compose(self) -> ComposeResult:
        repo = git_repo_info()
        badge_txt = repo["short"] if repo else "END-TO-END ENCRYPTED"
        with Horizontal(id="join-top"):
            yield Static(Text.assemble(("◆ TERMCHAT / RAEV", f"bold {T['accent']}"),
                                       ("   ·   private team chat & dev workspace", T["muted"])),
                         id="join-brand")
            yield Static(Text(badge_txt, style=f"bold {T['accent']}"), id="join-badge")
        with VerticalScroll(id="join-wrap"):
            with Vertical(id="join-outer"):
                yield Static(logo_text(), id="join-logo")
                card = Vertical(id="join-card")
                card.border_title = "Connect to your team"
                with card:
                    yield Static(Text.assemble(
                        ("Your team, code, reviews and tests. One terminal.\n", T["text"]),
                        ("No account required. Bring an invite from your host.", T["muted"]),
                    ), id="join-intro")
                    yield Static(Text.assemble(("1  ", T["accent"]), ("Invite code or server address", f"bold {T['text']}")),
                                 classes="join-lbl")
                    yield Input(value=self.default_addr, placeholder="7K2M-9QXA-4VB or wss://... or localhost",
                                id="join-addr", classes="join-input")
                    yield Static("Accepts an invite, wss:// URL or local address.", classes="join-hint")
                    yield Static(Text.assemble(("2  ", T["accent"]), ("Display name", f"bold {T['text']}")),
                                 classes="join-lbl")
                    yield Input(value=self.default_name, placeholder="e.g. ravi",
                                id="join-name", classes="join-input")
                    yield Static("This is how your teammates will see you.", classes="join-hint")
                    yield Static(Text.assemble(("3  ", T["accent"]), ("Team password", f"bold {T['text']}")),
                                 classes="join-lbl")
                    yield Input(value=self.default_pw, password=True, placeholder="Enter team password (or leave blank)",
                                id="join-pw", classes="join-input")
                    yield Static("Used to encrypt your group conversations.", classes="join-hint")
                    yield Static("", id="join-err")
                    with Horizontal(id="join-actions"):
                        yield Button("Join workspace", id="join-submit", variant="primary")
                        yield Button("Host a workspace", id="join-host")
                yield Static("Server and name are remembered. Passwords are not.", id="join-note")
        yield Footer()

    def on_mount(self):
        if self.initial_error:
            self._show_error(self.initial_error)
        target = "#join-addr"
        if self.focus_field == "pw":
            target = "#join-pw"
        elif self.focus_field == "name":
            target = "#join-name"
        elif self.default_addr and not self.default_name:
            target = "#join-name"
        elif self.default_addr and self.default_name and not self.default_pw:
            target = "#join-pw"
        inp = self.query_one(target, Input)
        inp.focus()
        inp.cursor_position = len(inp.value)

    def on_resize(self, event):
        # tall inputs only when the terminal has room; small terminals keep the compact form
        self.screen.set_class(event.size.height >= 44, "roomy")

    def _show_error(self, msg: str):
        err = self.query_one("#join-err", Static)
        err.update(Text(f"✖ {msg}", style=f"bold {T['red']}"))
        err.add_class("show")

    def on_input_submitted(self, event: Input.Submitted):
        if event.input.id == "join-addr":
            self.query_one("#join-name", Input).focus()
        elif event.input.id == "join-name":
            self.query_one("#join-pw", Input).focus()
        elif event.input.id == "join-pw":
            self.action_submit()

    def on_key(self, event):
        if event.key in ("up", "down"):
            order = [
                self.query_one("#join-addr", Input),
                self.query_one("#join-name", Input),
                self.query_one("#join-pw", Input),
                self.query_one("#join-submit", Button),
                self.query_one("#join-host", Button),
            ]
            if self.focused in order:
                idx = order.index(self.focused)
                nxt = (idx - 1) % len(order) if event.key == "up" else (idx + 1) % len(order)
                order[nxt].focus()
                event.stop()
                event.prevent_default()
        elif event.key == "ctrl+u" and isinstance(self.focused, Input):
            self.focused.value = ""
            event.stop()
            event.prevent_default()

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "join-submit":
            self.action_submit()
        elif event.button.id == "join-host":
            self.exit({"action": "host"})

    def action_submit(self):
        addr = self.query_one("#join-addr", Input).value.strip()
        name = self.query_one("#join-name", Input).value.strip()
        pw = self.query_one("#join-pw", Input).value
        if not addr:
            self._show_error("Please enter an invite code or server address.")
            self.query_one("#join-addr", Input).focus()
            return
        try:
            ep = parse_address(addr, default_no_tls=self.default_no_tls)
        except ValueError as e:
            self._show_error(f"Invalid address ({e}). Try a wss:// URL, invite code, or ip:port.")
            self.query_one("#join-addr", Input).focus()
            return
        if not name or " " in name:
            self._show_error("Display name is required and cannot contain spaces.")
            self.query_one("#join-name", Input).focus()
            return
        if not pw and not getattr(self, "_blank_pw_ok", False):
            self._blank_pw_ok = True
            self._show_error("No password: group messages will not be protected by a team secret. "
                             "Press Join again to continue anyway.")
            self.query_one("#join-pw", Input).focus()
            return
        self.exit({"action": "join", "ep": ep, "name": name, "password": pw})

    def action_cancel(self):
        self.exit(None)

    def action_help(self):
        self.push_screen(AboutScreen())


class ChatApp(App):
    TITLE = "TermChat"
    CSS = CSS + views.VIEWS_CSS
    BINDINGS = [
        Binding("f1", "about", "Help"),
        Binding("f3", "toggle_sidebar", "Channels", show=False),
        Binding("f8", "toggle_voice", "Voice", show=False),
        Binding("f9", "open_files", "Files", show=False),
        Binding("f5", "run_recipe('test')", "Test"),
        Binding("f6", "run_recipe('lint')", "Lint"),
        Binding("f7", "run_recipe('relay')", "Relay"),
        Binding("1", "show_view('today')", "Today", show=False),
        Binding("2", "show_view('chat')", "Chat", show=False),
        Binding("3", "show_view('review')", "Review", show=False),
        Binding("4", "show_view('jobs')", "Testing", show=False),
        Binding("5", "show_view('tasks')", "Tasks", show=False),
        Binding("6", "show_view('setup')", "Setup", show=False),
        Binding("f2", "keys", "Security"),
        Binding("ctrl+k", "search_chat", "Search"),
        Binding("ctrl+g", "git_workspace", "Git"),
        Binding("ctrl+t", "theme_picker", "Theme"),
        Binding("ctrl+f", "open_files", "Files"),
        Binding("ctrl+b", "toggle_sidebar", "Channels"),
        Binding("ctrl+r", "toggle_voice", "Voice"),
        Binding("ctrl+l", "clear", "Clear"),
        Binding("escape", "cancel_reply", "Cancel reply", show=False),
        Binding("tab", "complete", "Autocomplete", show=False, priority=True),
        Binding("ctrl+q", "quit", "Quit"),
        Binding("ctrl+c", "quit", "Quit", show=False),
    ]

    def get_css_variables(self):
        v = super().get_css_variables()
        v.update({f"tc-{k}": val for k, val in T.items() if isinstance(val, str) and val.startswith("#")})
        return v

    def __init__(self, host, port, name, password="", scheme=None, verify_ca=None, path="", gkey=None):
        super().__init__()
        if scheme is None or verify_ca is None:
            raw_addr = host if "://" in str(host) else (f"{host}:{port}" if port else str(host))
            ep = parse_address(raw_addr, default_no_tls=NO_TLS)
        else:
            ep = Endpoint(
                scheme=scheme,
                host=str(host),
                port=str(port or ("443" if scheme == "wss" else "80")),
                path=path or "",
                verify_ca=bool(verify_ca),
            )
        self.scheme = ep.scheme
        self.host = ep.host
        self.port = ep.port
        self.path = ep.path
        self.verify_ca = ep.verify_ca
        self.ws_url = ep.url
        self.display_addr = ep.display
        self.username = name.lower()
        self.ws = None
        self.priv = load_identity(self.username)
        self.pub = b64e(self.priv.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw))
        self._password = password
        # placeholder until the server sends its salt, so plaintext is never accepted meanwhile
        self.gkey = gkey if gkey is not None else group_key(password)
        self.auth = ""
        self.pending_keys: dict[str, str] = {}   # peers whose key changed and is not yet trusted
        self.cid_mids: dict[str, object] = {}    # client message id -> server mid (replay detection)
        self.keys = {}              # every registered user -> public key (from server)
        self.online = set()
        self.conn = "wait"          # wait | ok | bad
        self.joined = False         # server accepted us on the current connection
        self.was_joined = False     # we have been connected before (so this is a reconnect)
        self.fatal = False
        self.attempt = 0
        self.steps = {"keys": "ok", "tls": "wait" if self.scheme == "wss" else "warn", "connect": "wait",
                      "crypto": "ok" if self.gkey else "warn"}
        self.tls_fp, self.tls_new = None, False
        self.splash_open = True
        self.min_splash_done = False
        self.git_info: dict | None = None
        self._git_last_poll: float = 0.0
        self.last_test_badge: tuple[str, str] | None = None
        self.peer_reviews: dict[str, dict] = {}
        # transcript + chat state
        self.items = []
        self.bubbles = {}           # mid -> (MessageBox, spec)
        self.seen_ids = set()
        self.group_log = []         # [(mid, name)] of group messages, oldest first
        self.reactions = {}         # mid -> {emoji: [names]}
        self.seen_by = {}           # mid of my private message -> name who read it
        self.typing, self.last_typing = {}, 0.0
        self.blurred, self.unread, self.divider_shown = False, 0, False
        self.receipts, self.pending_seen = True, []
        self.reply_to = None
        self.show_offline = False
        self.hidden_offline = self._load_hidden_offline()
        self.public_url = self.ws_url if self.verify_ca else None
        self.theme_name = "midnight"
        self._save_timer = None
        self._save_dirty = False
        self._last_typing_text = None
        self.rec_proc = None
        self.rec_path = None
        self.rec_start = 0.0
        self._rec_timer_tick = -1
        self.active_voice_btn: VoicePlayButton | None = None
        self._syncing_history = False
        self._history_enc_total = 0
        self._history_enc_ok = 0
        self._db: ClientDB | None = None
        self.max_mid = 0
        self._gkey_updated = False
        self.current_room = "general"
        self.rooms = ["general", "bugs", "deploy", "random"]
        self.room_unread: dict[str, int] = {}
        self.dm_unread: dict[str, int] = {}
        self.pinned_mids: list[int] = []
        self.revealed_secrets: set[int] = set()
        self._secret_timers: set[int] = set()
        self.admin_key = os.environ.get("TERMCHAT_ADMIN_KEY", "")
        self.input_history: list[str] = []
        self._hist_idx: int | None = None
        self._hist_draft: str = ""
        self.sidebar_hidden_by_user: bool = False
        self._unseen_below: int = 0
        self._last_date_str: str | None = None
        self.ws_state = views.Workspace(self.username)
        self.current_view = "chat"

    def _load_hidden_offline(self) -> set[str]:
        try:
            data = json.loads((IDENTITY_DIR / "hidden_offline.json").read_text(encoding="utf-8"))
            if isinstance(data, list):
                return {str(x).lower() for x in data}
        except Exception:
            pass
        return set()

    def _save_hidden_offline(self):
        try:
            IDENTITY_DIR.mkdir(parents=True, exist_ok=True)
            (IDENTITY_DIR / "hidden_offline.json").write_text(
                json.dumps(sorted(self.hidden_offline)), encoding="utf-8"
            )
        except OSError:
            pass

    def _state_path(self) -> Path:
        h = hashlib.sha256(f"{self.username}@{self.host}:{self.port}".encode()).hexdigest()[:12]
        safe = re.sub(r"[^a-z0-9_-]", "_", self.username)
        return IDENTITY_DIR / f"state_{safe}_{h}.json"

    def _get_db(self) -> ClientDB:
        db_path = self._state_path().with_suffix(".db")
        if self._db is None or self._db.db_path != db_path:
            self._db = ClientDB(db_path)
        return self._db

    def _load_local_state(self) -> list[dict]:
        try:
            d = self._get_db().load_state(legacy_json=self._state_path())
        except Exception:
            return []
        self.keys.update(d.get("keys", {}))
        for k, v in d.get("reactions", {}).items():
            try:
                self.reactions[int(k)] = v
            except (TypeError, ValueError):
                pass
        for k, v in d.get("seen_by", {}).items():
            try:
                self.seen_by[int(k)] = v
            except (TypeError, ValueError):
                pass
        if "receipts" in d:
            self.receipts = bool(d["receipts"])
        if d.get("theme") in THEMES:
            self.apply_theme_vars(d["theme"])
        items = d.get("items", [])
        return items if isinstance(items, list) else []

    def _save_local_state(self, immediate: bool = False):
        if immediate:
            if self._save_timer is not None:
                try:
                    self._save_timer.stop()
                except Exception:
                    pass
                self._save_timer = None
            self._save_dirty = False
            self._write_local_state_now()
            return
        self._save_dirty = True
        if self._save_timer is None:
            try:
                self._save_timer = self.set_timer(0.35, self._flush_local_state)
            except Exception:
                self._save_dirty = False
                self._write_local_state_now()

    def _flush_local_state(self):
        self._save_timer = None
        if self._save_dirty:
            self._save_dirty = False
            try:
                self.run_worker(asyncio.to_thread(self._write_local_state_now), group="db", exclusive=True)
            except Exception:
                self._write_local_state_now()

    def _write_local_state_now(self):
        try:
            IDENTITY_DIR.mkdir(parents=True, exist_ok=True)
            saved_items = [s for s in self.items if s.get("k") in ("chat", "private", "file", "voice")][-1000:]
            search_rows = [
                (mid, "private" if scope else "chat", author, ts_str, scope, snippet)
                for mid, author, ts_str, scope, snippet in self._searchable_entries()
            ]
            self._get_db().save_state(
                self.theme_name,
                self.receipts,
                dict(self.keys),
                dict(self.reactions),
                dict(self.seen_by),
                saved_items,
                search_rows=search_rows,
            )
        except Exception:
            pass

    def on_unmount(self):
        if self.rec_proc is not None:
            stop_recording(self.rec_proc)
            self.rec_proc = None
        if self.active_voice_btn is not None:
            self._pause_voice_btn(self.active_voice_btn)
        if self._save_dirty:
            self._save_dirty = False
            self._write_local_state_now()
        if self._db is not None:
            self._db.close()
            self._db = None

    # ------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        with Vertical(id="root"):
            with Horizontal(id="topbar"):
                yield Static(id="brand")
                yield Static("", id="p-git", classes="pill info")
                yield Static("", id="p-test", classes="pill info")
                yield Static("", id="p-new", classes="pill warn")
                yield Static("", id="p-conn", classes="pill info")
                yield Static("", id="p-lock", classes="pill info")
                yield Static("", id="p-online", classes="pill info")
            with Horizontal(id="body"):
                yield views.NavRail(id="nav")
                with ContentSwitcher(initial="v-chat", id="views"):
                    with Horizontal(id="v-chat"):
                        with Vertical(id="side"):
                            with VerticalScroll(id="side-scroll"):
                                yield Static(id="channels-head")
                                with Vertical(id="channels"):
                                    for rm in self.rooms:
                                        yield RoomButton(rm, active=(rm == self.current_room))
                                yield Static(id="people")
                                yield Button("", id="btn-offline", compact=True, flat=True)
                                yield Vertical(id="offline-box")
                            with Vertical(id="side-bottom"):
                                with Horizontal(id="side-btns"):
                                    yield Button("/invite", id="btn-side-invite", compact=True, classes="side-act")
                                    yield Button("F2 Keys", id="btn-side-sec", compact=True, classes="side-act")
                                yield Static(id="side-footer")
                        with Vertical(id="main"):
                            with Horizontal(id="chan-bar"):
                                yield Static(id="chan-info")
                                yield Button("⌕ Search ^K", id="btn-chan-search", compact=True, flat=True)
                                yield Button("⌘ Actions ^P", id="btn-chan-actions", compact=True, flat=True)
                            with Horizontal(id="pin-bar"):
                                yield Static("", id="pin-text")
                                yield Button("p View", id="btn-pin-jump", compact=True, flat=True)
                                yield Button("✕", id="btn-pin-close", compact=True, flat=True)
                            yield VerticalScroll(id="chat")
                            with Horizontal(id="jump-bar"):
                                yield Button("↓ Jump to latest", id="btn-jump-bottom", compact=True, flat=True)
                            yield Static(id="typing")
                            with Vertical(id="composer-wrap"):
                                with Horizontal(id="mode-row"):
                                    yield Static(id="mode")
                                    yield Static("", id="draft-status")
                                with Horizontal(id="reply-bar"):
                                    yield Static("", id="reply-text")
                                    yield Button("✕", id="btn-cancel-reply", compact=True, flat=True)
                                with Horizontal(id="rec-bar"):
                                    yield Static("", id="rec-text")
                                    yield Button(f"{ICONS['send']} Send", id="btn-rec-send", classes="rec-btn", compact=True, flat=True)
                                    yield Button(f"{ICONS['close']} Cancel", id="btn-rec-cancel", classes="rec-btn", compact=True, flat=True)
                                with Horizontal(id="composer"):
                                    yield Button(ICONS["attach"], id="btn-attach", classes="comp-btn", compact=True,
                                                 tooltip="File & Folder Manager (Ctrl+F)")
                                    yield Button(ICONS["code"], id="btn-code", classes="comp-btn", compact=True,
                                                 tooltip="Paste code snippet")
                                    yield Button("☺", id="btn-emoji", classes="comp-btn", compact=True,
                                                 tooltip="Send emoji / icon")
                                    yield Input(placeholder="Message #general...",
                                                id="input", suggester=Complete(self))
                                    yield Button("Mic", id="btn-voice", classes="comp-btn comp-mic", compact=True,
                                                 tooltip="Record voice message (Ctrl+R)")
                                    yield Button(ICONS["send"], id="btn-send", classes="comp-btn comp-send", compact=True,
                                                 tooltip="Send message")
                    yield views.TodayView(id="v-today")
                    yield views.ReviewView(id="v-review")
                    yield views.JobsView(id="v-jobs")
                    yield views.TasksView(id="v-tasks")
                    yield views.SetupView(id="v-setup")
            yield Footer()
        with Container(id="splash"):
            yield Static(id="splash-card")

    def on_mount(self):
        self.w_chat = self.query_one("#chat", VerticalScroll)
        self.w_people = self.query_one("#people", Static)
        self.w_offline_btn = self.query_one("#btn-offline", Button)
        self.w_offline_box = self.query_one("#offline-box", Vertical)
        try:
            self.w_security = self.query_one("#security", Static)
        except NoMatches:
            self.w_security = None
        self.w_mode = self.query_one("#mode", Static)
        self.w_typing = self.query_one("#typing", Static)
        self.w_input = self.query_one("#input", Input)
        self.w_splash = self.query_one("#splash")
        self.apply_density()
        self.query_one("#nav", views.NavRail).set_active("chat", {})
        self.set_interval(2.0, self.refresh_workspace_badges)
        self.run_worker(self._poll_git_info(), group="git", exclusive=True)
        try:
            name = (IDENTITY_DIR / "theme").read_text().strip()
            if name in THEMES:
                self.apply_theme_vars(name)
        except OSError:
            pass
        saved_items = self._load_local_state()
        for it in saved_items:
            src = it["d"] if isinstance(it.get("d"), dict) else it
            if src.get("cid"):
                self.cid_mids[src["cid"]] = src.get("mid")
        self.refresh_css()
        self.w_input.disabled = True
        self.render_chrome()
        self.items.append({"k": "welcome"})
        self.render_item(self.items[0])
        for s in saved_items[-60:]:
            k = s.get("k")
            if k == "private" and isinstance(s.get("d"), dict) and "frm" not in s["d"]:
                if s["d"].get("type") == "chat" and "name" in s["d"]:
                    s["k"] = k = "chat"
                else:
                    continue
            if k == "chat" and isinstance(s.get("d"), dict):
                mid = s["d"].get("mid")
                if mid is not None:
                    self.seen_ids.add(("c", mid, s["d"].get("ts") or 0))
                    self.max_mid = max(self.max_mid, int(mid))
                    self.group_log.append((mid, s["d"].get("name", "")))
            elif k == "private" and isinstance(s.get("d"), dict):
                mid = s["d"].get("mid")
                if mid is not None:
                    self.seen_ids.add(("p", mid, s["d"].get("ts") or 0))
                    self.max_mid = max(self.max_mid, int(mid))
            elif k == "voice" and s.get("mid") is not None:
                self.seen_ids.add(("f", s["mid"], s.get("ts") or 0))
                self.max_mid = max(self.max_mid, int(s["mid"]))
            self.items.append(s)
            self.render_item(s)
        if saved_items:
            self.refresh_top()
            self.call_after_refresh(self.w_chat.scroll_end, animate=False)
            self.min_splash_done = True
            self.close_splash()
        else:
            self.set_timer(0.02, self.min_splash_over)
            self.set_timer(0.5, self.close_splash)
        self.set_interval(0.8, self.tick)
        self.run_worker(self.listen(), group="listen", exclusive=True)

    def render_chrome(self):
        self.render_splash()
        self.refresh_top()
        self.render_channels()
        self.render_chan_bar()
        self.render_people()
        self.render_security()
        self.render_shortcuts()
        self.render_side_footer()
        self.render_pin_bar()
        self.update_mode(self.w_input.value)

    def render_chan_bar(self):
        topics = {
            "general": "Everyday progress, questions and small wins.",
            "bugs": "Issue triage, tracebacks and quick fixes.",
            "deploy": "Releases, CI checks and server status.",
            "random": "Off-topic banter, links and team updates.",
        }
        topic = topics.get(self.current_room, f"Channel #{self.current_room}")
        t = Text.assemble((f"#{self.current_room}  ", f"bold {T['green']}"), (topic, T["muted"]))
        try:
            self.query_one("#chan-info", Static).update(t)
        except NoMatches:
            pass

    def render_channels(self):
        t = Text()
        self._section_head(t, "CHANNELS")
        t.rstrip()
        try:
            self.query_one("#channels-head", Static).update(t)
            for b in self.query(RoomButton):
                b.set_active(b.room == self.current_room, self.room_unread.get(b.room, 0))
        except NoMatches:
            pass

    def render_side_footer(self):
        t = Text()
        t.append("● ", style=f"bold {T['green']}")
        t.append(f"{self.username}\n", style=f"bold {T['text']}")
        cipher = "ChaCha20-Poly1305" if self.gkey else "Plaintext"
        t.append(f"Available · {cipher}", style=T["faint"])
        try:
            self.query_one("#side-footer", Static).update(t)
        except NoMatches:
            pass

    def render_pin_bar(self):
        try:
            bar = self.query_one("#pin-bar")
            lbl = self.query_one("#pin-text", Static)
        except NoMatches:
            return
        pinned = [m for m in self.pinned_mids if m in self.bubbles]
        if not pinned:
            bar.remove_class("show")
            return
        mid = pinned[-1]
        bub, _ = self.bubbles[mid]
        snip = getattr(bub, "msg_snippet", "") or "Pinned message"
        author = getattr(bub, "msg_author", "")
        lbl.update(Text.assemble(("PINNED  ", f"bold {T['amber']}"), (f"{author} · ", f"bold {color_for(author)}"), (snip, T["amber"])))
        bar.add_class("show")

    async def switch_room(self, room: str):
        r = room.strip().lstrip("#").lower()[:24] or "general"
        if r not in self.rooms:
            self.rooms.append(r)
            try:
                await self.query_one("#channels", Vertical).mount(RoomButton(r, active=True))
            except Exception:
                pass
        self.current_room = r
        self.room_unread.pop(r, None)
        self.render_channels()
        self.render_chan_bar()
        self.refresh_top()
        self.update_mode(self.w_input.value)
        try:
            self.w_input.placeholder = f"Message #{self.current_room}..."
        except Exception:
            pass
        await self.rebuild_chat()

    def _section_head(self, t: Text, title: str):
        t.append(f"{title}\n", style=f"bold {T['faint']}")

    def render_security(self):
        if getattr(self, "w_security", None) is None:
            return
        t = Text()
        self._section_head(t, "SECURITY")
        t.append("Cipher  ", style=T["faint"])
        if self.gkey:
            t.append("ChaCha20-Poly1305\n", style=T["green"])
        else:
            t.append("Plaintext (no pw)\n", style=T["amber"])
        t.append("DM Key  ", style=T["faint"])
        t.append(f"X25519 · {fingerprint(self.pub)[:9]}\n", style=T["accent"])
        t.append("Link    ", style=T["faint"])
        if self.scheme == "wss" and self.verify_ca:
            t.append("CA-Verified WSS\n", style=T["green"])
        elif self.scheme == "wss":
            t.append("Pinned LAN TLS\n", style=T["green"])
        else:
            t.append("Local WS\n", style=T["amber"])
        t.append("Reach   ", style=T["faint"])
        if self.public_url or self.verify_ca:
            t.append("Anywhere (Internet)", style=T["green"])
        else:
            t.append("Local Network", style=T["muted"])
        self.w_security.update(t)

    def render_shortcuts(self):
        try:
            w = self.query_one("#shortcuts", Static)
        except NoMatches:
            return
        s = Text()
        self._section_head(s, "SHORTCUTS")
        for k, v in [("hello", "everyone"), ("@name", "private msg"), (f"{ICONS['attach']} / ^F", "files & folders"),
                     (ICONS["code"], "paste code"), ("/git", "share git status"),
                     (f"{ICONS['react']} / {ICONS['reply']}", "react / reply"),
                     ("^K /search", "find msgs"), ("^T /theme", "colors"), ("^B", "toggle sidebar"),
                     ("/invite", "invite link"), ("Tab", "autocomplete"), ("F1", "about")]:
            pad = " " * max(1, 10 - cell_len(k))
            s.append(f"{k}{pad}", style=T["accent"])
            s.append(f"{v}\n", style=T["muted"])
        s.rstrip()
        w.update(s)

    # ------------------------------------------------------------ splash
    def render_splash(self):
        icon = {"ok": ("✔", T["green"]), "warn": ("!", T["amber"]), "wait": ("…", T["accent"]),
                "fail": ("✖", T["red"])}
        fp = self.tls_fp or ""
        short = " ".join(fp[i:i + 4] for i in range(0, 12, 4)).upper()
        if self.scheme == "ws":
            tls_ok = "TLS is off (ws://)"
            tls_warn = "TLS is off (ws://)"
        elif self.verify_ca:
            tls_ok = "TLS secured · verified CA certificate (HTTPS/WSS)"
            tls_warn = "TLS is off"
        else:
            tls_ok = f"TLS secured · server fingerprint {short}" + (" (first visit, saved)" if self.tls_new else " (matches saved)")
            tls_warn = "TLS is off (TERMCHAT_NO_TLS=1)"
        tls = {"wait": "Securing the connection (TLS)", "fail": "TLS check failed",
               "warn": tls_warn, "ok": tls_ok}
        labels = {
            "keys": "Identity key ready",
            "tls": tls[self.steps["tls"]],
            "connect": {"wait": f"Connecting to {self.display_addr}", "ok": f"Connected to {self.display_addr}",
                        "fail": f"Could not reach {self.display_addr}, retrying"}[self.steps["connect"]],
            "crypto": "Group chat encrypted with your team password" if self.gkey
                      else "No team password: group chat NOT encrypted",
        }
        t = Text(justify="center")
        t.append(logo_text())
        t.append("\nPrivate team chat that lives in your terminal\n", style=f"bold {T['text']}")
        t.append("end-to-end encrypted · works over any network · blind relay · zero accounts\n\n", style=T["muted"])
        for key in ("keys", "tls", "connect", "crypto"):
            ch, col = icon[self.steps[key]]
            line = Text(justify="left")
            line.append(f"  {ch} ", style=f"bold {col}")
            line.append(labels[key] + "\n", style=T["text"])
            t.append(line)
        t.append("\nTeam RAEV  ·  Ram · Aradhya · Ekta · Vedica\n", style=T["faint"])
        t.append("press any key to continue", style=T["faint"])
        self.query_one("#splash-card", Static).update(t)

    def min_splash_over(self):
        self.min_splash_done = True
        if self.steps["connect"] == "ok" or self.fatal:
            self.close_splash()

    def close_splash(self):
        if not self.splash_open:
            return
        self.splash_open = False
        self.w_splash.display = False
        self.w_input.disabled = False
        self.w_input.focus()

    def on_key(self, event):
        if self.splash_open:
            event.stop()
            event.prevent_default()
            self.close_splash()
            return
        if len(self.screen_stack) == 1 and self.w_input.has_focus and self.input_history:
            if event.key == "up":
                event.stop()
                event.prevent_default()
                if self._hist_idx is None:
                    self._hist_draft = self.w_input.value
                    self._hist_idx = len(self.input_history) - 1
                elif self._hist_idx > 0:
                    self._hist_idx -= 1
                self.w_input.value = self.input_history[self._hist_idx]
                self.w_input.cursor_position = len(self.w_input.value)
            elif event.key == "down" and self._hist_idx is not None:
                event.stop()
                event.prevent_default()
                if self._hist_idx < len(self.input_history) - 1:
                    self._hist_idx += 1
                    self.w_input.value = self.input_history[self._hist_idx]
                else:
                    self._hist_idx = None
                    self.w_input.value = self._hist_draft
                self.w_input.cursor_position = len(self.w_input.value)

    # ------------------------------------------------------------ focus (for "new messages" + receipts)
    def on_app_blur(self, event=None):
        self.blurred = True

    def on_app_focus(self, event=None):
        self.blurred = False
        self.unread, self.divider_shown = 0, False
        if self.dm_unread:
            self.dm_unread.clear()
            self.render_people()
        self.refresh_top()
        for mid, frm in self.pending_seen:
            self.send_seen(mid, frm)
        self.pending_seen = []

    # ------------------------------------------------------------ top bar / sidebar / mode line
    def set_pill(self, wid, text, kind):
        w = self.query_one(wid, Static)
        w.update(text)
        w.set_classes(f"pill {kind}")

    def refresh_top(self):
        brand = Text.assemble(("◆ TERMCHAT / RAEV", f"bold {T['accent']}"),
                              (f"  {self.username} @ {self.display_addr}", T["faint"]))
        self.query_one("#brand", Static).update(brand)
        try:
            pgit = self.query_one("#p-git", Static)
            if self.git_info:
                pgit.display = True
                kind = "warn" if self.git_info["dirty"] else "info"
                pgit.update(Text(self.git_info["short"], style=Style(meta={"@click": "app.git_workspace"})))
                pgit.set_classes(f"pill {kind}")
            else:
                pgit.display = False
        except NoMatches:
            pass
        try:
            ptest = self.query_one("#p-test", Static)
            if self.last_test_badge:
                t_txt, t_kind = self.last_test_badge
                ptest.display = True
                ptest.update(Text(t_txt, style=Style(meta={"@click": "app.show_view('jobs')"})))
                ptest.set_classes(f"pill {t_kind}")
            else:
                ptest.display = False
        except NoMatches:
            pass
        new = self.query_one("#p-new", Static)
        new.display = self.unread > 0
        new.update(f"{self.unread} new")
        self.set_pill("#p-online", f"{len(self.online)} ONLINE", "info")
        if self.conn == "ok":
            text, kind = "● CONNECTED", "ok"
        elif self.conn == "bad":
            text, kind = "● REJECTED" if self.fatal else "● DISCONNECTED", "bad"
        else:
            text, kind = ("● RECONNECTING" + (f" ({self.attempt})" if self.attempt > 1 else "")
                          if self.was_joined or self.attempt else "● CONNECTING"), "warn"
        self.set_pill("#p-conn", text, kind)
        if self.gkey:
            self.set_pill("#p-lock", "◆ GROUP ENCRYPTED", "ok")
        else:
            self.set_pill("#p-lock", "▲ UNENCRYPTED", "warn")

    def render_people(self):
        t = Text()
        self._section_head(t, "DIRECT MESSAGES")
        on = sorted(self.online)
        all_off = sorted(set(self.keys) - self.online)
        off = [u for u in all_off if u not in self.hidden_offline]
        hidden_count = len(all_off) - len(off)
        if not on and not all_off:
            t.append("waiting for server...", style=T["faint"])
        for u in on:
            t.append("● ", style=T["green"])
            if u == self.username:
                t.append(u, style=f"bold {color_for(u)}")
                t.append("  you", style=T["faint"])
            else:
                t.append(u, style=Style(color=color_for(u), bold=True, underline=False,
                                        meta={"@click": f"app.dm_user({u!r})"}))
                cnt = self.dm_unread.get(u, 0)
                if cnt:
                    t.append(f"  {cnt}", style=f"bold {T['amber']}")
            t.append("\n")
        if len(on) > 1:
            t.append("click a name to DM\n", style=f"italic {T['faint']}")
        t.rstrip()
        self.w_people.update(t)

        if all_off:
            arrow = "▾" if self.show_offline else "▸"
            suffix = f" · {hidden_count} hidden" if hidden_count else ""
            self.w_offline_btn.label = f"{arrow} offline ({len(off)}{suffix})"
            self.w_offline_btn.display = True
        else:
            self.show_offline = False
            self.w_offline_btn.display = False

        self.w_offline_box.display = bool(all_off) and self.show_offline
        if self.w_offline_box.children:
            self.w_offline_box.remove_children()
        if all_off and self.show_offline:
            for u in off:
                self.w_offline_box.mount(
                    Horizontal(
                        OfflineActionButton(f"○ {u}", "dm", u, classes="off-dm", tooltip=f"Message @{u} (delivered when online)"),
                        OfflineActionButton(ICONS["close"], "hide", u, classes="off-del", tooltip=f"Hide {u} from sidebar"),
                        classes="off-row",
                    )
                )
            if len(off) > 1:
                self.w_offline_box.mount(
                    OfflineActionButton("Hide all offline", "hide_all", classes="off-clear",
                                        tooltip="Hide all offline users from your sidebar")
                )
            if hidden_count:
                self.w_offline_box.mount(
                    OfflineActionButton(f"Show hidden ({hidden_count})", "unhide", classes="off-dm",
                                        tooltip="Restore hidden offline users to your sidebar")
                )

    def update_mode(self, value):
        inp = self.w_input
        inp.remove_class("mode-private", "mode-cmd")
        t = Text()
        if self.conn != "ok" and self.was_joined or self.fatal:
            t.append("OFFLINE  ", style=f"bold {T['red']}")
            t.append("you can't send until you reconnect" if not self.fatal else "the server rejected this connection",
                     style=T["muted"])
        elif value.startswith("@"):
            inp.add_class("mode-private")
            name = value[1:].split(" ", 1)[0].lower()
            if not name:
                t.append("PRIVATE  ", style=f"bold {T['violet']}")
                t.append("type a name, then your message", style=T["muted"])
            elif name in self.keys:
                t.append("PRIVATE → ", style=f"bold {T['violet']}")
                t.append(name, style=f"bold {color_for(name)}")
                t.append("   end-to-end encrypted", style=T["green"])
                if name not in self.online:
                    t.append(f"  ·  {name} is offline, delivered when they return", style=T["amber"])
            else:
                matches = [u for u in sorted(self.keys) if u.startswith(name) and u != self.username]
                if matches:
                    t.append("PRIVATE  ", style=f"bold {T['violet']}")
                    t.append(f"press Tab to complete @{matches[0]}", style=T["muted"])
                else:
                    t.append(f"No user named '{name}' has joined yet", style=T["red"])
        elif value.startswith("/"):
            inp.add_class("mode-cmd")
            typed = value.split(maxsplit=1)[0].lower()
            matches = [(c, d) for c, d in COMMAND_DOCS if c.startswith(typed)]
            if len(matches) == 1:
                c, d = matches[0]
                t.append(f"{c}  ", style=f"bold {T['amber']}")
                t.append(d, style=T["muted"])
            elif matches and len(typed) > 1:
                t.append("COMMAND  ", style=f"bold {T['amber']}")
                t.append("  ·  ".join(f"{c} ({d})" for c, d in matches[:3]), style=T["muted"])
            else:
                t.append("COMMAND  ", style=f"bold {T['amber']}")
                t.append("/search /theme /paste /code /send /react /invite /who /fp /clear /help /quit", style=T["muted"])
        else:
            t.append(f"TO #{self.current_room}  ", style=f"bold {T['accent']}")
            if self.gkey:
                t.append("everyone in this channel · encrypted with the team password", style=T["green"])
            else:
                t.append("everyone in this channel · not encrypted (no team password)", style=T["amber"])
        self.w_mode.update(t)
        try:
            self.query_one("#draft-status", Static).update(
                Text("Draft saved locally", style=T["faint"]) if value else ""
            )
        except NoMatches:
            pass

    def on_input_changed(self, event: Input.Changed):
        v = event.value
        self.update_mode(v)
        if v and not v.startswith(("/", "@")) and self.joined and time.time() - self.last_typing > 2.5:
            self.last_typing = time.time()
            self.run_worker(self.send_json({"type": "typing"}), group="net")

    def tick(self):
        now = time.time()
        self.typing = {n: ts for n, ts in self.typing.items() if now - ts < 3.5}
        names = sorted(self.typing)
        if not names:
            text = ""
        elif len(names) == 1:
            text = f"{names[0]} is typing…"
        elif len(names) == 2:
            text = f"{names[0]} and {names[1]} are typing…"
        else:
            text = f"{len(names)} people are typing…"
        if text != self._last_typing_text:
            self._last_typing_text = text
            self.w_typing.update(Text(text, style=f"italic {T['faint']}"))
        if self.rec_proc is not None:
            sec = int(now - self.rec_start)
            wave_chars = "▁▂▃▅▇█▆▄▂▅▇█▅▃▁▂▄▆█▅▃"
            shift = int(now * 6) % len(wave_chars)
            wave = wave_chars[shift:] + wave_chars[:shift]
            try:
                self.query_one("#rec-text", Static).update(
                    Text.assemble(
                        (f"● REC {fmt_duration(sec)}  ", f"bold {T['red']}"),
                        (wave[:18], T["red"]),
                        ("   max 2:00 · Esc cancel · Ctrl+R / Send", T["faint"]),
                    )
                )
            except NoMatches:
                pass
        if self.active_voice_btn is not None and self.active_voice_btn.playing:
            self.active_voice_btn.refresh_label()
        if self._unseen_below and self._near_bottom():
            self._clear_jump_bar()

    def _near_bottom(self) -> bool:
        try:
            return self.w_chat.scroll_y >= max(0.0, self.w_chat.max_scroll_y - 3.0)
        except Exception:
            return True

    def _clear_jump_bar(self):
        self._unseen_below = 0
        try:
            self.query_one("#jump-bar").remove_class("show")
        except NoMatches:
            pass

    def _show_jump_bar(self):
        try:
            bar = self.query_one("#jump-bar")
            btn = self.query_one("#btn-jump-bottom", Button)
            n = self._unseen_below
            btn.label = f"↓ {n} new message{'s' if n != 1 else ''} — jump to latest"
            bar.add_class("show")
        except NoMatches:
            pass

    # ------------------------------------------------------------ transcript rendering
    def push(self, spec):
        was_near_bottom = self._near_bottom()
        self.items.append(spec)
        del self.items[:-400]
        self.render_item(spec)
        for old in list(self.w_chat.children)[:-250]:
            old.remove()
        if not self._syncing_history:
            self.refresh_top()
        is_mine = False
        k = spec.get("k")
        if k == "chat":
            is_mine = spec.get("d", {}).get("name") == self.username
        elif k == "private":
            is_mine = spec.get("d", {}).get("frm") == self.username
        elif k in ("file", "voice"):
            is_mine = spec.get("side") == "right"
        if was_near_bottom or is_mine or k in ("welcome", "error", "info"):
            self._clear_jump_bar()
            self.call_after_refresh(self.w_chat.scroll_end, animate=False)
        elif k in ("chat", "private", "file", "voice"):
            self._unseen_below += 1
            self._show_jump_bar()

    def _react_pills(self, mid) -> list[tuple[str, int, bool]]:
        r = self.reactions.get(mid)
        if not r:
            return []
        return [(em, len(names), self.username in names) for em, names in r.items() if names]

    def reaction_line(self, mid):
        r = self.reactions.get(mid)
        if not r:
            return None
        t = Text()
        for emoji, names in r.items():
            mine = self.username in names
            _, col = REACTION_META.get(emoji, ("", T["accent"]))
            t.append(f" {emoji} {len(names)} ", style=f"bold {col} on {T['code']}" if mine
                     else f"{col} on {T['panel']}")
            t.append(" ")
        return t

    def render_reply_quote(self, reply_hdr, is_private=False):
        bar_col = T["violet"] if is_private else T["accent"]
        q = Text()
        q.append("┃ ", style=f"bold {bar_col} on {T['code']}")
        q.append(f"↩ {reply_hdr['by']}\n", style=f"bold {color_for(reply_hdr['by'])} on {T['code']}")
        q.append("┃ ", style=f"bold {bar_col} on {T['code']}")
        q.append(reply_hdr["q"], style=f"{T['muted']} on {T['code']}")
        return q

    def build_chat(self, d):
        mine = d["name"] == self.username
        head = Text()
        head.append(f"{hhmm(d)}  ", style=T["faint"])
        author_lbl = "You" if mine else d["name"]
        head.append(f"{author_lbl:<10}", style=f"bold {self.chat_color_for(d['name'], mine)}")
        if d.get("deleted"):
            parts = [Text("⊘ This message was deleted", style=f"italic {T['faint']}")]
            cls = "mine" if mine else "theirs"
            return head, Group(*parts), cls, mine, False, ""

        text, tag = self.read_group(d)
        if tag == "(enc)":
            head.append("◆", style=T["green"])
        elif tag == "(plain)":
            head.append("▲ unencrypted", style=T["amber"])
        if d.get("edited"):
            head.append("  (edited)", style=T["faint"])
        if mine and tag != "(locked)":
            head.append("  ✓ Sent", style=T["green"])
        parts = []
        snippet = ""
        if tag == "(locked)":
            parts.append(Text.assemble(("✕ Can't decrypt – key mismatch  ", f"bold {T['red']}"),
                                       ("F2 Check keys", f"bold {T['text']}")))
            cls = "locked"
        else:
            reply_hdr, clean_text = decode_reply(text)
            if reply_hdr:
                parts.append(self.render_reply_quote(reply_hdr, is_private=False))
            sec = decode_secret(clean_text)
            if sec is not None:
                ttl, secret_val = sec
                mid = d.get("mid")
                if mid in self.revealed_secrets:
                    parts.append(Text(f"🔓 SECRET: {secret_val}", style=f"bold {T['amber']}"))
                else:
                    parts.append(Text(f"🔒 SECRET (auto-deletes in {ttl}s)  ·  click 👁 to reveal", style=f"bold {T['amber']}"))
                snippet = "[secret]"
                if mine and mid is not None and mid not in self._secret_timers:
                    self._secret_timers.add(mid)
                    self.set_timer(ttl, lambda m=mid: self._auto_delete_secret(m, None))
            else:
                parts += body_parts(clean_text, None if mine else self.username)
                snippet = make_snippet(clean_text)
            cls = "mine" if mine else "theirs"
            if FENCE.search(clean_text):
                cls += " has-code"
            if not mine and re.search(rf"(?<!\w)@{re.escape(self.username)}\b", clean_text, re.I):
                cls += " mention"
        return head, Group(*parts), cls, mine, tag != "(locked)", snippet

    def build_private(self, d):
        mine = d["frm"] == self.username
        head = Text()
        head.append(f"{hhmm(d)}  ", style=T["faint"])
        if mine:
            head.append("You", style=f"bold {T['accent']}")
            head.append(" → ", style=T["violet"])
            head.append(d["to"], style=f"bold {color_for(d['to'])}")
        else:
            head.append(d["frm"], style=f"bold {color_for(d['frm'])}")
            head.append(" → you", style=T["violet"])
        head.append("  PRIVATE", style=f"bold {T['violet']}")
        if d.get("deleted"):
            parts = [Text("⊘ This message was deleted", style=f"italic {T['faint']}")]
            cls = f"private {'mine' if mine else 'theirs'}"
            return head, Group(*parts), cls, mine, False, ""

        text, tag = self.read_private(d)
        if tag == "(enc)":
            head.append("  ◆", style=T["green"])
        if d.get("edited"):
            head.append("  (edited)", style=T["faint"])
        parts = []
        snippet = ""
        if tag == "(locked)":
            parts.append(Text.assemble(("✕ Can't decrypt – key mismatch  ", f"bold {T['red']}"),
                                       ("F2 Check keys", f"bold {T['text']}")))
            cls = "locked"
        else:
            reply_hdr, clean_text = decode_reply(text)
            if reply_hdr:
                parts.append(self.render_reply_quote(reply_hdr, is_private=True))
            sec = decode_secret(clean_text)
            if sec is not None:
                ttl, secret_val = sec
                mid = d.get("mid")
                if mid in self.revealed_secrets:
                    parts.append(Text(f"🔓 SECRET: {secret_val}", style=f"bold {T['amber']}"))
                else:
                    parts.append(Text(f"🔒 SECRET (auto-deletes in {ttl}s)  ·  click 👁 to reveal", style=f"bold {T['amber']}"))
                snippet = "[secret]"
                if mine and mid is not None and mid not in self._secret_timers:
                    self._secret_timers.add(mid)
                    self.set_timer(ttl, lambda m=mid, p=d["to"]: self._auto_delete_secret(m, p))
            else:
                parts += body_parts(clean_text)
                snippet = make_snippet(clean_text)
            cls = f"private {'mine' if mine else 'theirs'}"
            if FENCE.search(clean_text):
                cls += " has-code"
        if mine:
            foot = Text()
            if d.get("queued"):
                foot.append(f"{d['to']} is offline: delivered when they come online", style=f"italic {T['amber']}")
            elif d.get("mid") in self.seen_by:
                foot.append("✓✓ seen", style=T["green"])
            else:
                foot.append("✓ delivered", style=T["faint"])
            parts.append(foot)
        return head, Group(*parts), cls, mine, tag != "(locked)", snippet

    def mount_row(self, widget, side):
        row = Horizontal(widget, classes=f"row {side}")
        self.w_chat.mount(row)
        return row

    def _maybe_date_divider(self, ts):
        lt = time.localtime(ts or time.time())
        key = time.strftime("%Y-%m-%d", lt)
        if key == self._last_date_str:
            return
        self._last_date_str = key
        today = time.strftime("%Y-%m-%d", time.localtime())
        yest = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
        day_lbl = time.strftime("%-d %B", lt) if sys.platform != "win32" else time.strftime("%d %B", lt).lstrip("0")
        if key == today:
            label = f"Today, {day_lbl}"
        elif key == yest:
            label = f"Yesterday, {day_lbl}"
        else:
            label = day_lbl
        self.w_chat.mount(Static(Text(f"────────────────────  {label}  ────────────────────", style=T["faint"]), classes="date-div"))

    def render_item(self, s):
        k = s["k"]
        if k == "chat":
            d = s["d"]
            if (d.get("room") or "general") != self.current_room:
                return
            self._maybe_date_divider(d.get("ts"))
            head, body, cls, mine, can_act, snippet = self.build_chat(d)
            mid = d.get("mid")
            raw_txt, rtag = self.read_group(d)
            _, cbody = decode_reply(raw_txt) if rtag != "(locked)" else (None, "")
            bub = MessageBox(head, body, classes=f"b {cls}", mid=mid, author=d["name"],
                             snippet=snippet, peer=None, can_act=can_act,
                             mine=mine, deleted=bool(d.get("deleted")),
                             react_pills=self._react_pills(mid),
                             file_ref=extract_file_line(cbody) if cbody else None,
                             is_secret=decode_secret(cbody) is not None if cbody else False)
            self._apply_box_color(bub, d["name"], mine)
            self.mount_row(bub, "right" if mine else "left")
            if mid is not None:
                self.bubbles[mid] = (bub, s)
                if mid in self.pinned_mids:
                    self.render_pin_bar()
            return
        if k == "private":
            d = s["d"]
            self._maybe_date_divider(d.get("ts"))
            head, body, cls, mine, can_act, snippet = self.build_private(d)
            mid = d.get("mid")
            peer = d["to"] if mine else d["frm"]
            bub = MessageBox(head, body, classes=f"b {cls}", mid=mid, author=d["frm"],
                             snippet=snippet, peer=peer, can_act=can_act,
                             mine=mine, deleted=bool(d.get("deleted")),
                             react_pills=self._react_pills(mid))
            self._apply_box_color(bub, d["frm"], mine)
            self.mount_row(bub, "right" if mine else "left")
            if mid is not None:
                self.bubbles[mid] = (bub, s)
        elif k == "system":
            text = s["text"]
            if text.startswith("---"):
                text = "──  " + text.strip("- ") + "  ──"
            self.w_chat.mount(Static(Text(text), classes="sys"))
        elif k == "divider":
            self.w_chat.mount(Static(Text("──────────────────────  NEW  ──────────────────────"), classes="divider"))
        elif k == "error":
            self.mount_row(Bubble(Text.assemble(("✖ ", f"bold {T['red']}"), (s["text"], T["text"])), classes="b err"), "left")
        elif k == "info":
            t = Text.assemble((s["title"] + "\n", f"bold {T['amber']}"))
            for i, line in enumerate(s["lines"]):
                for text, col in line:
                    t.append(text, style=T.get(col, col))
                if i < len(s["lines"]) - 1:
                    t.append("\n")
            self.mount_row(Bubble(t, classes="b info"), "left")
        elif k == "file":
            t = Text()
            t.append(s["title"], style=f"bold {T['green']}")
            t.append(f"  {s['sub']}  ◆\n", style=T["muted"])
            t.append(s["name"], style=f"bold {T['text']}")
            if s.get("extra"):
                t.append("\n" + s["extra"], style=T["faint"])
            self.mount_row(Bubble(t, classes="b file"), s.get("side", "left"))
        elif k == "voice":
            if s.get("room") and s.get("room") != self.current_room:
                return
            hdr = Text()
            hdr.append(f"{hhmm(s)}  ", style=T["faint"])
            hdr.append(f"{ICONS['mic']} VOICE MESSAGE", style=f"bold {T['green']}")
            hdr.append(f"  {s['sub']}", style=T["muted"])
            meta_txt = Text.assemble((f"0:00 / {s['dur']}  ", T["text"]),
                                     (f"{s.get('kb', 1)} KB ", T["faint"]),
                                     ("◆", T["green"]))
            p = Path(s["path"])
            btn = VoicePlayButton(p, s["dur"], float(s.get("dur_sec") or 0.0),
                                  label=f"{ICONS['play']} Play {s['dur']}",
                                  classes="voice-play", compact=True, flat=True)
            seek = VoiceSeekBar(btn, classes="voice-seek")
            back = VoiceSkipButton(btn, -10.0, label="-10s", classes="voice-skip",
                                   compact=True, flat=True, tooltip="Jump back 10s")
            fwd = VoiceSkipButton(btn, 10.0, label="+10s", classes="voice-skip",
                                  compact=True, flat=True, tooltip="Jump forward 10s")
            rew = VoiceRewindButton(btn, label=ICONS["rewind"], classes="voice-rewind",
                                    compact=True, flat=True, tooltip="Rewind to start (0:00)")
            self.mount_row(
                Vertical(
                    Static(hdr),
                    Horizontal(btn, seek, Static(meta_txt, classes="voice-meta"), back, fwd, rew, classes="voice-card"),
                    classes="b file",
                ),
                s.get("side", "left"),
            )
        elif k == "welcome":
            t = Text()
            t.append(logo_text())
            t.append(f"\nWelcome, {self.username}\n", style=f"bold {T['accent']}")
            t.append("End-to-End Encrypted Developer Terminal Workspace\n", style=f"bold {T['text']}")
            t.append("ChaCha20-Poly1305 · X25519 · SQLite Search · Voice · Code & Git\n\n", style=T["green"])
            for a, b in [("hello team", "message everyone"), ("@name hi", "private message (or click a name)"),
                         ("/git [diff|log]", "share live git status, diff, or commits"),
                         (f"{ICONS['react']} / {ICONS['reply']} / 📋", "react, reply, or copy code in 1 click"),
                         (f"{ICONS['attach']} or Ctrl+F", "send file or folder"),
                         (f"{ICONS['mic']} or Ctrl+R", "record & send voice message"),
                         (f"{ICONS['emoji']} / Ctrl+K", "WhatsApp emoji picker / search history")]:
                pad = " " * max(1, 20 - cell_len(a))
                t.append(f"  {a}{pad}", style=T["accent"])
                t.append(b + "\n", style=T["muted"])
            t.rstrip()
            self.mount_row(Bubble(t, classes="b welcome"), "center")

    def add_system(self, text):
        self.push({"k": "system", "text": text})

    def add_error(self, text):
        self.push({"k": "error", "text": text})
        if self.blurred:
            notify_desktop("TermChat Error", text)

    def add_info(self, title, lines):
        """lines: list of lines, each a list of (text, theme-color-name) pieces."""
        self.push({"k": "info", "title": title, "lines": lines})

    async def rebuild_chat(self):
        if self.active_voice_btn is not None:
            self._pause_voice_btn(self.active_voice_btn)
        await self.w_chat.remove_children()
        self.bubbles.clear()
        self._last_date_str = None
        self._clear_jump_bar()
        for s in self.items:
            self.render_item(s)
        self.render_pin_bar()
        self.call_after_refresh(self.w_chat.scroll_end, animate=False)

    def refresh_bubble(self, mid):
        e = self.bubbles.get(mid)
        if not e:
            return
        bub, s = e
        res = self.build_chat(s["d"]) if s["k"] == "chat" else self.build_private(s["d"])
        head, body = res[0], res[1]
        if isinstance(bub, MessageBox):
            bub.update_message(head, body, deleted=bool(s["d"].get("deleted")),
                               react_pills=self._react_pills(mid))
        else:
            bub.update(body)

    # ------------------------------------------------------------ networking
    async def send_json(self, obj):
        if self.ws:
            try:
                await self.ws.send(json.dumps(obj))
            except Exception:
                pass

    def send_seen(self, mid, frm):
        self.run_worker(self.send_json({"type": "seen", "mid": mid, "to": frm}), group="net")

    async def listen(self):
        """Connect, and keep reconnecting (1s, 2s, 4s, 8s...) until the server rejects us."""
        while not self.fatal:
            self.joined = False
            silent_drop = False
            try:
                await self.session()
            except asyncio.CancelledError:
                raise
            except NoMatches:
                return                      # the screen is gone: the app is shutting down
            except ConnectionClosed:
                silent_drop = True
                reason = "Connection interrupted"
            except ssl.SSLError as e:
                self.steps["tls"] = "fail"
                reason = f"TLS certificate verification failed for {self.display_addr}: {e}"
            except OSError:
                if self.host in ("localhost", "127.0.0.1", "::1"):
                    reason = f"Can't reach {self.display_addr}. Start the server in another terminal: python termchat.py server"
                elif self.verify_ca:
                    reason = f"Can't reach {self.display_addr}. Check your internet connection and verify the server/tunnel is running"
                else:
                    reason = f"Can't reach {self.display_addr}. Make sure the server is running and reachable (use the wss:// internet link if on different networks)"
            except Exception as e:
                reason = f"Connection problem: {e}"
            else:
                silent_drop = True
                reason = "Connection lost"
            self.ws = None
            if self.fatal or not self.is_running:
                break
            lost_after_join = self.joined
            self.attempt = 1 if lost_after_join else self.attempt + 1
            self.conn = "wait"
            self.steps["connect"] = "fail"
            self.render_splash()
            self.refresh_top()
            self.update_mode(self.w_input.value)
            self.w_input.placeholder = "Reconnecting...  (you can keep typing commands)"
            if (not silent_drop and (lost_after_join or self.attempt == 1)) or (silent_drop and self.attempt == 2):
                self.add_error(reason.rstrip(".?") + (". Reconnecting..." if lost_after_join else ". Retrying..."))
            await asyncio.sleep(min(2.0, 0.35 * (2 ** min(self.attempt - 1, 3))))
        self.conn = "bad"
        self.refresh_top()
        self.update_mode(self.w_input.value)
        self.w_input.placeholder = "Disconnected. Press Ctrl+Q to quit."
        if self.min_splash_done:
            self.close_splash()

    async def session(self):
        kw = {}
        if self.scheme == "wss":
            if self.verify_ca:
                kw["ssl"] = make_ca_ssl_context()
            else:
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE          # we pin the certificate fingerprint instead
                kw["ssl"] = ctx

        async def _open(url: str, conn_kw: dict):
            async with connect(url, max_size=MAX_WS, open_timeout=18 if self.verify_ca else 6,
                               ping_interval=10, ping_timeout=8, **conn_kw) as ws:
                if self.scheme == "wss":
                    if self.verify_ca:
                        self.tls_fp, self.tls_new = None, False
                    else:
                        fp = server_fingerprint(ws)
                        status = pin_check(f"{self.host}:{self.port}", fp) if fp else "changed"
                        if status == "changed":
                            self.fatal = True
                            self.steps["tls"] = "fail"
                            self.render_splash()
                            self.add_error("SERVER IDENTITY CHANGED. This may be an attacker, or the host reinstalled. "
                                           "If you trust it, delete ~/.termchat/known_servers.json and reconnect.")
                            return
                        self.tls_fp, self.tls_new = fp, status == "new"
                    self.steps["tls"] = "ok"
                    self.render_splash()
                self.ws = ws
                await ws.send(json.dumps({"type": "hello", "v": PROTOCOL}))
                ch_raw = await asyncio.wait_for(ws.recv(), timeout=12.0)
                ch = json.loads(ch_raw)
                if ch.get("type") != "challenge" or ch.get("v") != PROTOCOL or not ch.get("salt"):
                    self.fatal = True
                    self.add_error(ch.get("text") or "This server runs an incompatible version. Update the server.")
                    return
                if self._password:
                    new_gkey, self.auth = await asyncio.to_thread(derive_keys, self._password, ch["salt"])
                    if new_gkey != self.gkey:
                        self.gkey = new_gkey
                        self._gkey_updated = True
                proof = make_dh_proof(self.priv, ch["srv_pub"], ch["nonce"], self.username)
                await ws.send(json.dumps({
                    "type": "join",
                    "name": self.username,
                    "pub": self.pub,
                    "proof": proof,
                    "auth": self.auth,
                    "token": os.environ.get("TERMCHAT_ACCESS_TOKEN", ""),
                    "since_mid": self.max_mid,
                }))
                async for raw in ws:
                    d = json.loads(raw)
                    if not self.joined and d.get("type") == "users":
                        self.on_joined()
                    self.handle(d)

        if self.scheme == "wss" and self.host in ("localhost", "127.0.0.1", "::1"):
            try:
                await _open(self.ws_url, kw)
            except (ssl.SSLError, ConnectionResetError, EOFError, InvalidMessage):
                if self.joined:
                    raise
                self.scheme = "ws"
                host_part = f"[{self.host}]" if ":" in self.host else self.host
                self.ws_url = f"ws://{host_part}:{self.port}{self.path}"
                self.display_addr = self.ws_url
                self.steps["tls"] = "warn"
                self.render_splash()
                self.render_security()
                self.refresh_top()
                await _open(self.ws_url, {})
        else:
            await _open(self.ws_url, kw)

    def on_joined(self):
        attempts = self.attempt
        self.joined = True
        self.attempt = 0
        self.conn, self.steps["connect"] = "ok", "ok"
        self.w_input.placeholder = f"Message #{self.current_room}..."
        self.render_splash()
        self.render_security()
        self.refresh_top()
        self.update_mode(self.w_input.value)
        if self.was_joined and attempts > 1:
            self.add_system("Reconnected")
            self.notify("You are back online.", title="Reconnected", timeout=3)
            if self.blurred:
                notify_desktop("TermChat Reconnected", "Internet / server connection restored.")
        self.was_joined = True
        self.min_splash_done = True
        self.close_splash()
        if self._gkey_updated:
            self._gkey_updated = False
            self.run_worker(self.rebuild_chat(), group="ui")

    # ---- incoming ----
    def read_group(self, d):
        """-> (text, tag)"""
        if d.get("ct"):
            if self.gkey:
                try:
                    return open_chat(self.gkey, d), "(enc)"
                except Exception:
                    pass
            return "", "(locked)"
        if self.gkey:                  # never show unencrypted text in an encrypted workspace
            return "", "(locked)"
        return d.get("text", ""), ""

    def read_private(self, d):
        peer = d["to"] if d["frm"] == self.username else d["frm"]
        if d.get("ct") and peer in self.keys:
            try:
                return open_dm(dm_key(self.priv, self.keys[peer]), d), "(enc)"
            except Exception:
                return "", "(locked)"
        return "", "(locked)"

    def is_replay(self, d) -> bool:
        cid, mid = d.get("cid"), d.get("mid")
        if not cid:
            return False
        if cid in self.cid_mids and (mid is None or self.cid_mids[cid] != mid):
            self.add_error("Blocked a replayed message. The server may be misbehaving.")
            return True
        self.cid_mids[cid] = mid
        return False

    def accept_keys(self, keys: dict):
        """Pin each peer's first key. A different key is held back until the user runs /trust."""
        for user, pub in keys.items():
            if not valid_pub(pub):
                continue
            old = self.keys.get(user)
            if old is None or old == pub or user == self.username:
                self.keys[user] = pub
                self.pending_keys.pop(user, None)
            elif self.pending_keys.get(user) != pub:
                self.pending_keys[user] = pub
                self.bell()
                warning = (f"WARNING: {user}'s encryption key CHANGED. Private messages to them are blocked. "
                           f"New fingerprint: {fingerprint(pub)}. Verify it with them, then /trust {user}")
                self.add_error(warning)
                self.notify(warning, title="Security warning", severity="error", timeout=20)

    def key_blocked(self, peer) -> bool:
        if peer and peer in self.pending_keys:
            self.add_error(f"Not sent: {peer}'s key changed. Verify it, then /trust {peer}")
            return True
        return False

    def note_unread(self):
        if self.blurred:
            self.unread += 1
            if not self.divider_shown:
                self.divider_shown = True
                self.push({"k": "divider"})
            self.refresh_top()

    def handle(self, d):
        t = d.get("type")
        if t in ("chat", "private", "file") and self.is_replay(d):
            return
        if t == "chat":
            mid = d.get("mid")
            if mid is not None:
                seen_key = ("c", mid, d.get("ts") or 0)
                if seen_key in self.seen_ids:
                    entry = self.bubbles.get(mid)
                    if entry and entry[1].get("k") == "chat" and d != entry[1]["d"]:
                        entry[1]["d"].clear()
                        entry[1]["d"].update(d)
                        self.refresh_bubble(mid)
                        self._save_local_state()
                    return
                self.seen_ids.add(seen_key)
                self.max_mid = max(self.max_mid, int(mid))
                self.group_log.append((mid, d["name"]))
            mine = d["name"] == self.username
            self.typing.pop(d["name"], None)
            text, tag = self.read_group(d)
            if tag != "(locked)" and text.startswith("__TERMCHAT_SYNC__:"):
                self._handle_sync_packet(text[len("__TERMCHAT_SYNC__:"):])
                return
            if self._syncing_history and d.get("ct") and not d.get("deleted"):
                self._history_enc_total += 1
                if tag != "(locked)":
                    self._history_enc_ok += 1
            live = time.time() - (d.get("ts") or 0) < 30
            rm = d.get("room") or "general"
            if not mine:
                self.note_unread()
                if live and self.blurred:
                    notify_desktop(
                        f"#{rm} · {d['name']}",
                        make_snippet(text) if tag != "(locked)" else "New encrypted message",
                    )
                if rm != self.current_room and not self._syncing_history:
                    self.room_unread[rm] = self.room_unread.get(rm, 0) + 1
                    self.render_channels()
                if live and tag != "(locked)" and re.search(rf"(?<!\w)@{re.escape(self.username)}\b", text, re.I):
                    self.bell()
                    self.notify(f"{d['name']} mentioned you", title="Mention", timeout=4)
            self.push({"k": "chat", "d": d})
            if not self._syncing_history:
                self._save_local_state()
        elif t == "private":
            mid = d.get("mid")
            if mid is not None:
                seen_key = ("p", mid, d.get("ts") or 0)
                if seen_key in self.seen_ids:
                    return
                self.seen_ids.add(seen_key)
                self.max_mid = max(self.max_mid, int(mid))
            mine = d["frm"] == self.username
            if mine and d.get("queued"):
                self.notify(f"{d['to']} is offline. Your message is saved and will be delivered later.",
                            title="Queued", timeout=4)
            if not mine:
                self.note_unread()
                if self.blurred:
                    self.dm_unread[d["frm"]] = self.dm_unread.get(d["frm"], 0) + 1
                    self.render_people()
                if time.time() - (d.get("ts") or 0) < 30:
                    self.bell()
                    if self.blurred:
                        ptxt, ptag = self.read_private(d)
                        notify_desktop(f"Private DM · {d['frm']}", make_snippet(ptxt) if ptag != "(locked)" else "New private message")
                if mid is not None and self.receipts:
                    if self.blurred:
                        self.pending_seen.append((mid, d["frm"]))
                    else:
                        self.send_seen(mid, d["frm"])
            self.push({"k": "private", "d": d})
            self._save_local_state()
        elif t == "system":
            text = d["text"]
            if text == "--- recent group messages ---":
                self._syncing_history = True
                self._history_enc_total = 0
                self._history_enc_ok = 0
            elif text == "--- end of history ---":
                self._syncing_history = False
                self.refresh_top()
                self._save_local_state()
                if self._history_enc_total > 0 and self._history_enc_ok == 0:
                    self.add_error("Could not decrypt history messages (check team password or clear old history with Ctrl+L).")
            if self.was_joined and (text in ("--- recent group messages ---", "--- end of history ---")
                                    or text == f"{self.username} joined"):
                return
            self.add_system(text)
        elif t == "file":
            self.receive_file(d)
        elif t == "users":
            self.accept_keys(d.get("keys", {}))
            self.online = set(d["users"])
            self.render_people()
            self.refresh_top()
            self._save_local_state()
        elif t == "server_info":
            self.public_url = d.get("public_url") or (self.ws_url if self.verify_ca else None)
            if d.get("next_mid") is not None:
                try:
                    nxt = int(d["next_mid"])
                    if nxt <= self.max_mid:
                        self.max_mid = max(0, nxt - 1)
                except (TypeError, ValueError):
                    pass
            self.render_security()
        elif t == "reactions":
            for k, v in d.get("data", {}).items():
                self.reactions[int(k)] = v
                self.refresh_bubble(int(k))
            self._save_local_state()
        elif t == "pins":
            self.pinned_mids = [int(m) for m in d.get("mids", [])]
            self.render_pin_bar()
        elif t == "pin":
            mid = int(d.get("mid", 0))
            if d.get("pinned"):
                if mid not in self.pinned_mids:
                    self.pinned_mids.append(mid)
                    self.ws_state.log_incident(f"message #{mid} pinned")
            elif mid in self.pinned_mids:
                self.pinned_mids.remove(mid)
            self.render_pin_bar()
        elif t == "dm_react":
            mid = int(d.get("mid", 0))
            emoji = d.get("emoji", "")
            frm = d.get("frm", "")
            if mid and emoji and frm:
                who = self.reactions.setdefault(mid, {}).setdefault(emoji, [])
                if frm in who:
                    who.remove(frm)
                else:
                    who.append(frm)
                if not who:
                    del self.reactions[mid][emoji]
                self.refresh_bubble(mid)
                self._save_local_state()
        elif t == "edit":
            mid = int(d.get("mid", 0))
            entry = self.bubbles.get(mid)
            if entry:
                _, s = entry
                s["d"].pop("text", None); s["d"].pop("ct", None)
                if d.get("ct"):
                    s["d"]["ct"] = d["ct"]
                if d.get("text"):
                    s["d"]["text"] = d["text"]
                s["d"]["edited"] = True
                self.refresh_bubble(mid)
                self._save_local_state()
        elif t == "delete":
            mid = int(d.get("mid", 0))
            entry = self.bubbles.get(mid)
            if entry:
                _, s = entry
                s["d"].pop("text", None); s["d"].pop("ct", None)
                s["d"]["deleted"] = True
                self.reactions.pop(mid, None)
                self.refresh_bubble(mid)
                self._save_local_state()
        elif t == "seen":
            self.seen_by[d["mid"]] = d["frm"]
            self.refresh_bubble(d["mid"])
            self._save_local_state()
        elif t == "typing":
            self.typing[d["name"]] = time.time()
        elif t == "error":
            if d.get("code") == "bad_password":
                self.fatal = True
                self.exit(return_code=BAD_PASSWORD_EXIT)
                return
            if not self.joined and "already online" not in d["text"]:
                self.fatal = True
            self.add_error(d["text"])

    def receive_file(self, d):
        mid = d.get("mid")
        if mid is not None:
            seen_key = ("f", mid, d.get("ts") or 0)
            if seen_key in self.seen_ids:
                return
            self.seen_ids.add(seen_key)
            self.max_mid = max(self.max_mid, int(mid))
        sender = d.get("frm", "?")
        try:
            if d.get("to"):
                key = dm_key(self.priv, self.keys[sender])
            elif self.gkey:
                key = self.gkey
            else:
                raise ValueError("no team password")
            aad = file_aad(sender, d.get("cid", ""), to=d.get("to"), room=d.get("room"), voice=bool(d.get("voice")))
            header, _, data = unseal_bytes(key, d["ct"], aad).partition(b"\n")
            meta = json.loads(header)
            kind = meta.get("kind", "file")
            fname = Path(meta["f"].replace("\\", "/")).name
            if fname in ("", ".", ".."):
                fname = "folder" if kind == "dir" else "file"
        except Exception:
            self.add_error(f"{sender} sent a file I could not decrypt (wrong password or key)")
            return
        RECEIVE_DIR.mkdir(parents=True, exist_ok=True)
        scope = "privately" if d.get("to") else "to everyone"
        if kind == "dir":
            dest = RECEIVE_DIR / fname
            n = 1
            while dest.exists():
                dest = RECEIVE_DIR / f"{fname}_{n}"
                n += 1
            try:
                file_count = extract_folder_safe(data, dest)
            except Exception as e:
                self.add_error(f"Could not extract folder from {sender}: {e}")
                return
            self.note_unread()
            self.bell()
            self.push({"k": "file", "title": "FOLDER RECEIVED", "sub": f"from {sender} {scope}",
                       "name": f"{ICONS['folder']} {dest.name}/  ({file_count} files · {len(data) // 1024 + 1} KB)",
                       "extra": f"extracted in {dest}"})
            self.notify(f"Folder {dest.name}/ ({file_count} files) from {sender}", title="Folder received", timeout=5)
            return

        dest = RECEIVE_DIR / fname
        n = 1
        while dest.exists():                       # never overwrite
            dest = RECEIVE_DIR / f"{Path(fname).stem}_{n}{Path(fname).suffix}"
            n += 1
        dest.write_bytes(data)
        self.note_unread()
        self.bell()
        if meta.get("kind") == "voice":
            dur = float(meta.get("dur") or wav_duration(dest))
            dur_str = fmt_duration(dur)
            self.push({"k": "voice", "mid": mid, "cid": d.get("cid"), "ts": d.get("ts") or 0, "sub": f"from {sender} {scope}",
                       "dur": dur_str, "dur_sec": round(dur, 2), "kb": len(data) // 1024 + 1, "path": str(dest)})
            self._save_local_state()
            self.notify(f"Voice message ({dur_str}) from {sender}", title="Voice message", timeout=5)
            if self.blurred:
                notify_desktop(f"Voice message · {sender}", f"{dur_str} ({scope})")
            return
        self.push({"k": "file", "title": "FILE RECEIVED", "sub": f"from {sender} {scope}",
                   "name": f"{dest.name}  ({len(data) // 1024 + 1} KB)", "extra": f"saved in {dest}"})
        self.notify(f"{dest.name} from {sender}", title="File received", timeout=5)
        if self.blurred:
            notify_desktop(f"File received · {sender}", dest.name)

    # ---- outgoing ----
    def clear_reply(self):
        self.reply_to = None
        try:
            self.query_one("#reply-bar").remove_class("show")
        except NoMatches:
            pass

    def start_reply(self, mid: int, author: str, snippet: str, peer: str | None = None):
        self.reply_to = {"mid": mid, "author": author, "snippet": snippet, "peer": peer}
        bar = self.query_one("#reply-bar")
        lbl = self.query_one("#reply-text", Static)
        prefix = f"@{peer} · " if peer else ""
        lbl.update(Text.assemble(("↩ Replying to ", f"bold {T['accent']}"),
                                 (f"{prefix}{author}: ", f"bold {color_for(author)}"),
                                 (f"“{snippet}”", T["muted"])))
        bar.add_class("show")
        if peer and not self.w_input.value.lower().startswith(f"@{peer} "):
            self.w_input.value = f"@{peer} "
            self.w_input.cursor_position = len(self.w_input.value)
        self.w_input.focus()

    async def send_group(self, text):
        if self.reply_to and self.reply_to.get("peer") is None:
            text = encode_reply(text, self.reply_to)
            self.clear_reply()
        if len(text.encode()) > MAX_TEXT_BYTES:
            self.add_error(f"Message too long ({len(text.encode())} bytes, max {MAX_TEXT_BYTES}). Use /send for big files")
        elif self.gkey:
            await self.ws.send(json.dumps(chat_packet(self.gkey, self.username, self.current_room, text)))
        else:
            await self.ws.send(json.dumps({"type": "chat", "room": self.current_room, "text": text}))

    async def send_file(self, target, path_str):
        p = Path(str(path_str).strip().strip('"').strip("'")).expanduser()
        if not p.exists():
            self.add_error(f"File or folder not found: {p}")
            return
        if target and target not in self.online:
            self.add_error(f"'{target}' is offline. Files can only be sent to people who are online")
            return
        if not target and not self.gkey:
            self.add_error("Set a team password to send to everyone, or use /send @name path")
            return
        if self.key_blocked(target):
            return
        key = dm_key(self.priv, self.keys[target]) if target else self.gkey
        cid = new_cid()
        aad = file_aad(self.username, cid, to=target)
        who = f"@{target}" if target else "everyone"
        if p.is_dir():
            try:
                zip_bytes, file_count, _ = await asyncio.to_thread(pack_folder, p)
            except ValueError as e:
                self.add_error(str(e))
                return
            raw = json.dumps({"f": p.name, "kind": "dir", "count": file_count}).encode() + b"\n" + zip_bytes
            msg = {"type": "file", "cid": cid, "ct": seal_bytes(key, raw, aad)}
            if target:
                msg["to"] = target
            await self.ws.send(json.dumps(msg))
            self.push({"k": "file", "title": "FOLDER SENT", "sub": f"to {who}", "side": "right",
                       "name": f"{ICONS['folder']} {p.name}/  ({file_count} files · {len(zip_bytes) // 1024 + 1} KB)"})
            self._save_local_state()
            return
        if not p.is_file():
            self.add_error(f"Not a regular file or folder: {p}")
            return
        if p.stat().st_size > MAX_FILE_BYTES:
            self.add_error("File too big (max 2 MB)")
            return
        file_bytes = await asyncio.to_thread(p.read_bytes)
        raw = json.dumps({"f": p.name, "kind": "file"}).encode() + b"\n" + file_bytes
        msg = {"type": "file", "cid": cid, "ct": seal_bytes(key, raw, aad)}
        if target:
            msg["to"] = target
        await self.ws.send(json.dumps(msg))
        self.push({"k": "file", "title": "FILE SENT", "sub": f"to {who}", "side": "right",
                   "name": f"{p.name}  ({p.stat().st_size // 1024 + 1} KB)"})
        self._save_local_state()

    def _voice_target(self) -> str | None:
        val = self.w_input.value.strip()
        if val.startswith("@"):
            name = val[1:].split(" ", 1)[0].lower()
            if name in self.keys:
                return name
        return None

    def _set_rec_ui(self, active: bool):
        try:
            bar = self.query_one("#rec-bar")
            btn = self.query_one("#btn-voice", Button)
            if active:
                bar.add_class("show")
                btn.add_class("recording")
                self.w_input.display = False
                self.w_mode.update(Text.assemble(
                    (f"RECORDING TO #{self.current_room} ", f"bold {T['accent']}"),
                    ("· encrypted with the team password", T["green"]),
                ))
            else:
                bar.remove_class("show")
                btn.remove_class("recording")
                self.w_input.display = True
                self.update_mode(self.w_input.value)
        except NoMatches:
            pass

    def action_toggle_voice(self):
        if self.splash_open:
            return
        if self.rec_proc is not None:
            self.finish_voice(send=True)
            return
        if not self.joined:
            self.add_error("Not connected yet")
            return
        target = self._voice_target()
        if not target and not self.gkey:
            self.add_error("Set a team password to send voice to everyone, or type @name first")
            return
        voice_dir = IDENTITY_DIR / "sent_voice"
        voice_dir.mkdir(parents=True, exist_ok=True)
        out = voice_dir / f"voice_{int(time.time())}.wav"
        try:
            proc = start_recording(out)
        except Exception as e:
            self.add_error(f"Microphone unavailable: {e}")
            return
        self.rec_proc = proc
        self.rec_path = out
        self.rec_start = time.time()
        self._rec_timer_tick = -1
        self._set_rec_ui(True)
        try:
            self.query_one("#rec-text", Static).update(
                Text.assemble(
                    ("● REC 0:00  ", f"bold {T['red']}"),
                    ("▁▂▃▅▇▆▄▂▁▂▃▅▇▆▄▂▁▂", T["red"]),
                    ("   max 2:00 · Esc cancel · Ctrl+R / Send", T["faint"]),
                )
            )
        except NoMatches:
            pass

    def finish_voice(self, send: bool):
        proc = self.rec_proc
        path = self.rec_path
        elapsed = max(0.0, time.time() - self.rec_start)
        self.rec_proc = None
        self.rec_path = None
        self._rec_timer_tick = -1
        self._set_rec_ui(False)
        stop_recording(proc)
        if not send or not path or not path.exists() or path.stat().st_size <= 44:
            if path and path.exists():
                try:
                    path.unlink()
                except OSError:
                    pass
            if send:
                self.add_error("Voice recording was empty")
            return
        dur = wav_duration(path) or elapsed
        target = self._voice_target()
        self.run_worker(self.send_voice_note(target, path, dur), group="net")

    async def send_voice_note(self, target: str | None, wav_path: Path, dur: float):
        if not self.joined or not self.ws:
            self.add_error("Not connected")
            return
        if target and target not in self.keys:
            self.add_error(f"Unknown user '{target}'")
            return
        if not target and not self.gkey:
            self.add_error("Set a team password to send voice to everyone, or type @name first")
            return
        data = await asyncio.to_thread(wav_path.read_bytes)
        if len(data) > MAX_FILE_BYTES:
            self.add_error("Voice message too long (max 2 MB)")
            return
        if self.key_blocked(target):
            return
        key = dm_key(self.priv, self.keys[target]) if target else self.gkey
        who = f"@{target}" if target else "everyone"
        dur_str = fmt_duration(dur)
        raw = json.dumps({"f": wav_path.name, "kind": "voice", "dur": round(dur, 2)}).encode() + b"\n" + data
        room, cid = norm_room(self.current_room), new_cid()
        aad = file_aad(self.username, cid, to=target, room=room, voice=True)
        msg = {"type": "file", "voice": True, "room": room, "cid": cid, "ct": seal_bytes(key, raw, aad)}
        if target:
            msg["to"] = target
        await self.ws.send(json.dumps(msg))
        self.push({"k": "voice", "sub": f"to {who}", "side": "right",
                   "room": None if target else self.current_room,
                   "dur": dur_str, "dur_sec": round(dur, 2), "kb": len(data) // 1024 + 1, "path": str(wav_path)})
        self._save_local_state()

    def _pause_voice_btn(self, btn: VoicePlayButton, reset: bool = False):
        if btn.playing:
            elapsed = max(0.0, time.time() - btn.play_started_at)
            btn.offset_sec = 0.0 if reset else min(btn.total_sec or (btn.offset_sec + elapsed), btn.offset_sec + elapsed)
            btn.playing = False
        elif reset:
            btn.offset_sec = 0.0
        proc, tmp = btn.play_proc, btn.play_tmp
        btn.play_proc = None
        btn.play_tmp = None
        stop_playback(proc, tmp)
        if self.active_voice_btn is btn:
            self.active_voice_btn = None
        btn.refresh_label()

    async def toggle_voice_note(self, btn: VoicePlayButton):
        if btn.playing:
            self._pause_voice_btn(btn, reset=False)
            return
        if not btn.audio_path.exists():
            self.add_error(f"Audio file missing: {btn.audio_path.name}")
            return
        if self.active_voice_btn is not None and self.active_voice_btn is not btn:
            self._pause_voice_btn(self.active_voice_btn, reset=False)
        if btn.total_sec <= 0:
            btn.total_sec = wav_duration(btn.audio_path)
        if btn.total_sec > 0 and btn.offset_sec >= btn.total_sec - 0.15:
            btn.offset_sec = 0.0
        try:
            proc, tmp = start_playback(btn.audio_path, btn.offset_sec)
        except Exception as e:
            self.add_error(f"Playback failed: {e}")
            return
        btn.play_proc = proc
        btn.play_tmp = tmp
        btn.play_started_at = time.time()
        btn.playing = True
        self.active_voice_btn = btn
        btn.refresh_label()
        rc = await asyncio.to_thread(proc.wait)
        if btn.play_proc is proc:
            # Finished playing naturally -> reset back to 0:00
            btn.play_proc = None
            tmp_done, btn.play_tmp = btn.play_tmp, None
            if tmp_done is not None:
                try:
                    tmp_done.unlink(missing_ok=True)
                except OSError:
                    pass
            btn.playing = False
            btn.offset_sec = 0.0
            if self.active_voice_btn is btn:
                self.active_voice_btn = None
            btn.refresh_label()
            if rc not in (0, None, -15, -2):
                pass

    def rewind_voice_note(self, rew: VoiceRewindButton):
        self._pause_voice_btn(rew.play_btn, reset=True)

    def seek_voice_note(self, btn: VoicePlayButton, target_sec: float):
        was_playing = btn.playing
        if was_playing:
            self._pause_voice_btn(btn, reset=False)
        if btn.total_sec <= 0 and btn.audio_path.exists():
            btn.total_sec = wav_duration(btn.audio_path)
        limit = max(0.0, btn.total_sec - 0.1) if btn.total_sec > 0 else max(0.0, target_sec)
        btn.offset_sec = max(0.0, min(limit, target_sec))
        btn.refresh_label()
        if was_playing:
            self.run_worker(self.toggle_voice_note(btn), group="audio")

    async def send_code_file(self, p: Path, lang: str | None = None):
        if not p.is_file():
            self.add_error(f"File not found: {p}")
            return
        try:
            code = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            self.add_error("That doesn't look like a text file")
            return
        chosen_lang = (lang or LANGS.get(p.suffix.lower(), "text")).lower()
        await self.send_snippet(p.name, chosen_lang, code)

    async def send_snippet(self, name, lang, code):
        code = code.rstrip("\n")
        note = ""
        while len((f"{name}\n```{lang}\n{code}\n```").encode()) > MAX_TEXT_BYTES and "\n" in code:
            code = code.rsplit("\n", 1)[0]
            note = "\n... (truncated)"
        await self.send_group(f"{name}\n```{lang}\n{code}{note}\n```")

    def after_paste(self, lang, code):
        if code and code.strip() and self.joined:
            self.run_worker(self.send_snippet("snippet", lang, code), group="net")

    def show_fingerprints(self):
        lines = [[(f"{u:<10}", color_for(u)), (fingerprint(k), "text")] for u, k in sorted(self.keys.items())]
        lines.append([("Compare these with your teammate on a call. If they match, nobody tampered with the keys.", "faint")])
        self.add_info("KEY FINGERPRINTS", lines)

    async def apply_theme(self, name):
        self.apply_theme_vars(name)
        try:
            IDENTITY_DIR.mkdir(parents=True, exist_ok=True)
            (IDENTITY_DIR / "theme").write_text(name)
        except OSError:
            pass
        self.refresh_css()
        self.render_chrome()
        await self.rebuild_chat()
        self._save_local_state(immediate=True)

    def apply_theme_vars(self, name):
        self.theme_name = name
        T.clear()
        T.update(THEMES[name])

    async def on_button_pressed(self, event: Button.Pressed):
        btn = event.button
        if isinstance(btn, RoomButton):
            self.run_worker(self.switch_room(btn.room), group="ui")
            if not self.splash_open:
                self.w_input.focus()
            return
        if isinstance(btn, ReactPillButton):
            if self.joined and btn.msg_mid is not None:
                payload = {"type": "react", "mid": btn.msg_mid, "emoji": btn.emoji}
                if btn.msg_peer:
                    payload["to"] = btn.msg_peer
                self.run_worker(self.send_json(payload), group="net")
            return
        if isinstance(btn, MsgButton):
            if not self.joined:
                self.add_error("Not connected to the server yet")
                return
            if btn.action_kind == "react":
                active = {em for em, who in self.reactions.get(btn.msg_mid, {}).items() if self.username in who}

                def on_pick(res, mid=btn.msg_mid, peer=btn.msg_peer, cur_active=sorted(active)):
                    if res == "__MORE__":
                        def on_any_emoji(em, m=mid, p=peer):
                            if em and self.joined:
                                payload = {"type": "react", "mid": m, "emoji": em}
                                if p:
                                    payload["to"] = p
                                self.run_worker(self.send_json(payload), group="net")
                            if not self.splash_open:
                                self.w_input.focus()
                        self.push_screen(EmojiSendScreen(), on_any_emoji)
                        return
                    if res == "__UNDO__" and self.joined:
                        for em in cur_active:
                            payload = {"type": "react", "mid": mid, "emoji": em}
                            if peer:
                                payload["to"] = peer
                            self.run_worker(self.send_json(payload), group="net")
                    elif res and self.joined:
                        payload = {"type": "react", "mid": mid, "emoji": res}
                        if peer:
                            payload["to"] = peer
                        self.run_worker(self.send_json(payload), group="net")
                    if not self.splash_open:
                        self.w_input.focus()

                self.push_screen(ReactScreen(btn.msg_author, btn.msg_snippet, active), on_pick)
            elif btn.action_kind == "reply":
                self.start_reply(btn.msg_mid, btn.msg_author, btn.msg_snippet, btn.msg_peer)
            elif btn.action_kind == "reveal":
                if btn.msg_mid in self.revealed_secrets:
                    self.revealed_secrets.discard(btn.msg_mid)
                else:
                    self.revealed_secrets.add(btn.msg_mid)
                self.refresh_bubble(btn.msg_mid)
            elif btn.action_kind == "open_file":
                entry = self.bubbles.get(btn.msg_mid)
                if entry:
                    bub, _ = entry
                    if getattr(bub, "file_ref", None):
                        p, ln = bub.file_ref
                        self.push_screen(FilePreviewScreen(p, ln))
            elif btn.action_kind == "open_review":
                entry = self.bubbles.get(btn.msg_mid)
                target_file = None
                if entry and getattr(entry[0], "file_ref", None):
                    target_file = str(entry[0].file_ref[0])
                self.show_view("review")
                if target_file:
                    try:
                        rv = self.query_one("#v-review", views.ReviewView)
                        if target_file in self.ws_state.diff.get("patches", {}):
                            rv.show_file(target_file)
                    except Exception:
                        pass
            elif btn.action_kind == "copy":
                entry = self.bubbles.get(btn.msg_mid)
                if entry:
                    _, s = entry
                    raw_text, tag = self.read_private(s["d"]) if s["k"] == "private" else self.read_group(s["d"])
                    if tag != "(locked)":
                        _, clean_body = decode_reply(raw_text)
                        m = FENCE.search(clean_body)
                        clip_txt = m.group(2).strip() if m else clean_body
                        self.copy_to_clipboard(clip_txt)
                        self.notify("Copied code to clipboard", title="Copied", timeout=2)
                if not self.splash_open:
                    self.w_input.focus()
            elif btn.action_kind == "pin":
                if self.joined and btn.msg_mid is not None:
                    self.run_worker(self.send_json({"type": "pin", "mid": btn.msg_mid}), group="net")
            elif btn.action_kind == "edit":
                entry = self.bubbles.get(btn.msg_mid)
                if not entry:
                    return
                _, s = entry
                raw_text, tag = self.read_private(s["d"]) if s["k"] == "private" else self.read_group(s["d"])
                if tag == "(locked)":
                    return
                reply_hdr, clean_body = decode_reply(raw_text)

                def on_edit(new_body, mid=btn.msg_mid, peer=btn.msg_peer, rh=reply_hdr):
                    if new_body is not None and new_body.strip() and self.joined:
                        full = encode_reply(new_body.strip(), {"mid": rh.get("mid"), "author": rh["by"], "snippet": rh["q"]}) if rh else new_body.strip()
                        if len(full.encode()) > MAX_TEXT_BYTES:
                            self.add_error(f"Edited message too long (max {MAX_TEXT_BYTES} bytes)")
                        else:
                            payload = {"type": "edit", "mid": mid}
                            original = self.bubbles[mid][1]["d"] if mid in self.bubbles else {}
                            cid = original.get("cid", "")
                            if peer:
                                if self.key_blocked(peer):
                                    return
                                payload["to"] = peer
                                payload["ct"] = seal(dm_key(self.priv, self.keys[peer]), full,
                                                     dm_aad(self.username, peer, cid))
                            elif self.gkey:
                                payload["ct"] = seal(self.gkey, full,
                                                     chat_aad(self.username, original.get("room"), cid))
                            else:
                                payload["text"] = full
                            self.run_worker(self.send_json(payload), group="net")
                    if not self.splash_open:
                        self.w_input.focus()

                self.push_screen(EditScreen(clean_body), on_edit)
            elif btn.action_kind == "delete":
                def on_del(confirmed, mid=btn.msg_mid, peer=btn.msg_peer):
                    if confirmed and self.joined:
                        payload = {"type": "delete", "mid": mid}
                        if peer:
                            payload["to"] = peer
                        self.run_worker(self.send_json(payload), group="net")
                    if not self.splash_open:
                        self.w_input.focus()

                self.push_screen(ConfirmDeleteScreen(btn.msg_snippet), on_del)
            return
        if isinstance(btn, VoicePlayButton):
            self.run_worker(self.toggle_voice_note(btn), group="audio")
            return
        if isinstance(btn, VoiceRewindButton):
            self.rewind_voice_note(btn)
            return
        if isinstance(btn, VoiceSkipButton):
            self.seek_voice_note(btn.play_btn, btn.play_btn.current_pos() + btn.delta_sec)
            return
        if isinstance(btn, OfflineActionButton):
            if btn.op == "dm":
                self.action_dm_user(btn.target)
            elif btn.op == "hide":
                self.hidden_offline.add(btn.target)
                self._save_hidden_offline()
                self.render_people()
            elif btn.op == "hide_all":
                self.hidden_offline.update(set(self.keys) - self.online)
                self._save_hidden_offline()
                self.render_people()
            elif btn.op == "unhide":
                self.hidden_offline.clear()
                self._save_hidden_offline()
                self.render_people()
            return
        bid = btn.id
        if bid == "btn-offline":
            self.show_offline = not self.show_offline
            self.render_people()
            return
        if bid == "btn-attach":
            if not self.joined:
                self.add_error("Not connected yet")
                return

            def on_att(op):
                if op in ("files", "img"):
                    self.action_open_files()
                elif op == "code":
                    def on_paste(res):
                        if res:
                            lang, code = res
                            self.after_paste(lang, code)
                        if not self.splash_open:
                            self.w_input.focus()
                    self.push_screen(PasteScreen("python"), on_paste)
                elif op == "paste":
                    clip = read_clipboard_text()
                    if clip:
                        pos = self.w_input.cursor_position
                        val = self.w_input.value
                        self.w_input.value = val[:pos] + clip + val[pos:]
                        self.w_input.cursor_position = pos + len(clip)
                    else:
                        self.notify("Clipboard empty or unavailable — paste with Cmd+V / Ctrl+V", timeout=3)
                    if not self.splash_open:
                        self.w_input.focus()
                elif op == "git":
                    self.run_worker(self.submit_text("/git"), group="net")
                    if not self.splash_open:
                        self.w_input.focus()
                elif not self.splash_open:
                    self.w_input.focus()

            self.push_screen(AttachMenuScreen(), on_att)
        elif bid == "btn-code":
            if self.joined:
                def on_paste(res):
                    if res:
                        lang, code = res
                        self.after_paste(lang, code)
                    if not self.splash_open:
                        self.w_input.focus()
                self.push_screen(PasteScreen("python"), on_paste)
            else:
                self.add_error("Not connected yet")
        elif bid == "btn-emoji":
            def on_emoji(em):
                if em:
                    pos = self.w_input.cursor_position
                    val = self.w_input.value
                    self.w_input.value = val[:pos] + em + val[pos:]
                    self.w_input.cursor_position = pos + len(em)
                if not self.splash_open:
                    self.w_input.focus()
            self.push_screen(EmojiSendScreen(), on_emoji)
        elif bid == "btn-voice":
            self.action_toggle_voice()
        elif bid == "btn-rec-send":
            self.finish_voice(send=True)
            if not self.splash_open:
                self.w_input.focus()
        elif bid == "btn-rec-cancel":
            self.finish_voice(send=False)
            if not self.splash_open:
                self.w_input.focus()
        elif bid == "btn-pin-jump":
            pinned = [m for m in self.pinned_mids if m in self.bubbles]
            if pinned:
                self.jump_to_message(pinned[-1])
        elif bid == "btn-pin-close":
            try:
                self.query_one("#pin-bar").remove_class("show")
            except NoMatches:
                pass
        elif bid == "btn-send":
            val = self.w_input.value
            self.w_input.value = ""
            await self.submit_text(val)
            if len(self.screen_stack) == 1 and not self.splash_open:
                self.w_input.focus()
        elif bid == "btn-cancel-reply":
            self.action_cancel_reply()
            if not self.splash_open:
                self.w_input.focus()
        elif bid == "btn-jump-bottom":
            self._clear_jump_bar()
            self.w_chat.scroll_end(animate=False)
            if not self.splash_open:
                self.w_input.focus()
        elif bid == "btn-chan-actions":
            self.action_command_palette()
        elif bid == "btn-chan-search":
            self.action_search_chat()
        elif bid == "btn-side-invite":
            await self.submit_text("/invite")
            if not self.splash_open:
                self.w_input.focus()
        elif bid == "btn-side-sec":
            self.action_keys()
            if not self.splash_open:
                self.w_input.focus()

    async def on_input_submitted(self, event: Input.Submitted):
        val = event.value
        if val.strip() and not val.strip().startswith("/") and not self.joined:
            self.add_error("Not sent: you are disconnected. Your draft is kept; press Enter after reconnecting.")
            return
        event.input.value = ""
        await self.submit_text(val)

    async def submit_text(self, raw_value: str):
        text = raw_value.strip()
        if not text:
            return
        self._hist_idx = None
        self._hist_draft = ""
        if not self.input_history or self.input_history[-1] != text:
            self.input_history.append(text)
            del self.input_history[:-50]
        cmd = text.split(maxsplit=1)[0].lower() if text.startswith("/") else ""
        arg = text[len(cmd):].strip() if cmd else ""
        if cmd == "/quit":
            self.exit()
        elif cmd in ("/help", "/about"):
            self.action_about()
        elif cmd == "/clear":
            self.action_clear()
        elif cmd == "/secret":
            if not arg:
                self.add_error("Usage: /secret <text>  or  /secret 30 <text>  (auto-deletes after timer)")
                return
            parts_s = arg.split(maxsplit=1)
            if len(parts_s) == 2 and parts_s[0].isdigit():
                ttl = max(5, min(300, int(parts_s[0])))
                sec_body = parts_s[1]
            else:
                ttl = 60
                sec_body = arg
            if self.joined:
                await self.send_group(encode_secret(sec_body, ttl))
            else:
                self.add_error("Not connected yet")
        elif cmd == "/bug":
            import platform
            import shutil
            import subprocess
            branch = ""
            git_bin = shutil.which("git")
            if git_bin:
                try:
                    branch = subprocess.check_output([git_bin, "rev-parse", "--abbrev-ref", "HEAD"],
                                                     timeout=1.5, stderr=subprocess.DEVNULL, text=True).strip()
                except Exception:
                    pass
            env_info = f"OS: {platform.system()} {platform.release()} | Python: {platform.python_version()}"
            if branch:
                env_info += f" | Branch: {branch}"
            msg = f"🐞 **BUG REPORT**\n{arg or '(describe issue)'}\n```text\n{env_info}\n```"
            if self.joined:
                await self.send_group(msg)
            else:
                self.add_info("BUG REPORT", [[(msg, "text")]])
        elif cmd == "/standup":
            body = arg or "Yesterday: ...\nToday: ...\nBlockers: None"
            msg = f"📋 **STANDUP / PROJECT UPDATE**\n{body}"
            if self.joined:
                await self.send_group(msg)
            else:
                self.add_info("STANDUP", [[(msg, "text")]])
        elif cmd == "/pr":
            if not arg:
                self.add_error("Usage: /pr <title or URL>")
                return
            msg = f"🔀 **PR / ASSIGNMENT REVIEW**\n{arg}"
            if self.joined:
                await self.send_group(msg)
            else:
                self.add_info("PR REVIEW", [[(msg, "text")]])
        elif cmd == "/note":
            if not arg:
                self.add_error("Usage: /note <study or project note>")
                return
            msg = f"📝 **NOTE**\n{arg}"
            if self.joined:
                await self.send_group(msg)
            else:
                self.add_info("NOTE", [[(msg, "text")]])
        elif cmd == "/clip":
            clip = await asyncio.to_thread(read_clipboard_text)
            if not clip.strip():
                self.add_error("Clipboard is empty (or no clipboard tool found)")
                return
            lang = arg.lower().strip() or "text"
            if self.joined:
                await self.send_snippet("clipboard", lang, clip)
            else:
                self.add_info("CLIPBOARD", [[(clip[:400], "text")]])
        elif cmd == "/export":
            RECEIVE_DIR.mkdir(parents=True, exist_ok=True)
            out_p = RECEIVE_DIR / f"termchat_{self.current_room}_{time.strftime('%Y%m%d_%H%M%S')}.md"
            lines = [f"# TermChat Export — #{self.current_room}\n"]
            for s in self.items:
                k = s.get("k")
                if k == "chat" and (s["d"].get("room") or "general") == self.current_room:
                    txt, tag = self.read_group(s["d"])
                    if tag != "(locked)" and not s["d"].get("deleted") and decode_secret(txt) is None:
                        lines.append(f"- **{s['d'].get('name')}** ({hhmm(s['d'])}): {txt}")
                elif k == "private":
                    txt, tag = self.read_private(s["d"])
                    if tag != "(locked)" and not s["d"].get("deleted") and decode_secret(txt) is None:
                        lines.append(f"- **[DM] {s['d'].get('frm')} → {s['d'].get('to')}** ({hhmm(s['d'])}): {txt}")
            out_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.add_info("EXPORTED MARKDOWN", [[("Saved in: ", "faint"), (str(out_p), "green")]])
        elif cmd == "/watch":
            if not arg:
                self.add_error("Usage: /watch <command>   (e.g. /watch pytest)")
                return
            self.add_system(f"Watching: `{arg}` (running in background...)")
            self.run_worker(self._watch_command(arg), group="watch")
        elif cmd == "/room":
            if arg:
                await self.switch_room(arg)
            else:
                self.add_info("CHANNELS", [[(f"# {r}" + ("  (current)" if r == self.current_room else ""), "accent")] for r in self.rooms]
                              + [[("Use:  /room bugs  or click a channel in the sidebar", "faint")]])
        elif cmd == "/pin":
            if self.group_log and self.joined:
                await self.send_json({"type": "pin", "mid": self.group_log[-1][0]})
            else:
                self.add_error("No group message to pin yet")
        elif cmd == "/admin":
            if not arg:
                self.add_error("Usage: /admin <TERMCHAT_ADMIN_KEY>")
            else:
                self.admin_key = arg.strip()
                self.add_system("Host admin key set for this session.")
        elif cmd in ("/lock-room", "/unlock-room"):
            if not self.admin_key:
                self.add_error("Set host key first: /admin <key>  (or TERMCHAT_ADMIN_KEY)")
            elif self.joined:
                await self.send_json({"type": "admin_lock", "locked": cmd == "/lock-room", "admin_key": self.admin_key})
        elif cmd in ("/approve", "/kick", "/ban"):
            target_u = arg.lstrip("@").strip().lower()
            if not target_u:
                self.add_error(f"Usage: {cmd} @name")
            elif not self.admin_key:
                self.add_error("Set host key first: /admin <key>  (or TERMCHAT_ADMIN_KEY)")
            elif self.joined:
                kind_map = {"/approve": "admin_approve", "/kick": "admin_kick", "/ban": "admin_ban"}
                await self.send_json({"type": kind_map[cmd], "name": target_u, "admin_key": self.admin_key})
        elif cmd == "/run":
            if not arg:
                self.add_error("Usage: /run <command>   (e.g. /run python -V)")
                return
            import subprocess
            try:
                res = await asyncio.to_thread(
                    subprocess.run, arg, shell=True, capture_output=True, text=True, timeout=8.0
                )
                out = ((res.stdout or "") + (res.stderr or "")).strip() or f"(exit {res.returncode})"
            except Exception as e:
                self.add_error(f"/run failed: {e}")
                return
            if self.joined:
                await self.send_snippet(f"$ {arg}", "bash", out)
            else:
                self.add_info(f"$ {arg}", [[(ln, "text")] for ln in out.splitlines()[:12]])
        elif cmd == "/ai":
            if not arg:
                self.add_info("AI ASSISTANT", [
                    [("Usage: ", "faint"), ("/ai explain  |  /ai fix <question>  |  /ai share <question>", "accent")],
                    [("Backends: ", "faint"), ("GEMINI_API_KEY, OPENAI_API_KEY, or local Ollama (localhost:11434)", "text")],
                ])
                return
            share_out = False
            prompt = arg
            if arg.lower().startswith("share "):
                share_out = True
                prompt = arg[6:].strip()
            ctx = ""
            for s in reversed(self.items):
                if s.get("k") == "chat":
                    txt, tag = self.read_group(s["d"])
                    if tag != "(locked)" and txt.strip():
                        ctx = txt.strip()[:2000]
                        break
            self.run_worker(self._run_ai_query(prompt, ctx, share=share_out), group="ai")
        elif cmd in ("/search", "/find"):
            self.action_search_chat(arg)
        elif cmd == "/color":
            self.action_assign_colors()
        elif cmd == "/git":
            if arg.lower() in ("ui", "gui", "modal"):
                self.action_git_workspace()
                return
            import shutil, subprocess
            git_bin = shutil.which("git")
            if not git_bin:
                self.add_error("git is not installed")
                return
            sub = arg.lower().strip()
            git_cmd = [git_bin, "status", "-sb"]
            title = "git status"
            if sub == "diff":
                git_cmd = [git_bin, "diff", "--no-color"]
                title = "git diff"
            elif sub == "log":
                git_cmd = [git_bin, "log", "-n", "5", "--oneline"]
                title = "git log"
            try:
                out = subprocess.check_output(git_cmd, timeout=2.5, stderr=subprocess.STDOUT, text=True).strip()
            except Exception as e:
                self.add_error(f"git failed: {e}")
                return
            if not out:
                out = "(clean working tree)"
            if self.joined:
                await self.send_snippet(title, "diff" if sub == "diff" else "bash", out)
            else:
                self.add_info(title.upper(), [[(line, "text")] for line in out.splitlines()[:12]])
        elif cmd == "/mentions":
            self.action_search_chat(f"@{self.username}")
        elif cmd in ("/poll", "/todo"):
            items = [x.strip() for x in arg.split("|") if x.strip()]
            if cmd == "/poll" and len(items) < 3:
                self.add_error("Usage: /poll Question | option 1 | option 2")
            elif not items:
                self.add_error("Usage: /todo first task | second task")
            elif not self.joined:
                self.add_error("Not connected yet")
            elif cmd == "/poll":
                options = "\n".join(f"  {n}. {o}" for n, o in enumerate(items[1:], 1))
                await self.send_group(f"POLL: {items[0]}\n{options}\nReply with your option number.")
            else:
                await self.send_group("TO-DO\n" + "\n".join(f"  [ ] {t}" for t in items))
        elif cmd == "/trust":
            peer = arg.strip().lstrip("@").lower()
            if peer not in self.pending_keys:
                self.add_error("Usage: /trust name  (only after a key-change warning)")
            else:
                self.keys[peer] = self.pending_keys.pop(peer)
                self._save_local_state()
                self.add_system(f"Now trusting {peer}'s new key: {fingerprint(self.keys[peer])}")
                await self.rebuild_chat()
        elif cmd == "/theme":
            if arg.lower() in THEMES:
                self.run_worker(self.apply_theme(arg.lower()), group="theme", exclusive=True)
            elif arg:
                self.add_info("THEMES", [[(n + ("   (current)" if n == self.theme_name else ""), "accent")] for n in THEMES]
                              + [[("Use:  /theme dracula", "faint")]])
            else:
                self.action_theme_picker()
        elif cmd == "/receipts":
            if arg.lower() in ("on", "off"):
                self.receipts = arg.lower() == "on"
            self.add_info("READ RECEIPTS", [[("sending read receipts: " + ("ON" if self.receipts else "OFF"), "text")],
                                            [("/receipts on  or  /receipts off", "faint")]])
        elif cmd == "/invite":
            internet_addr = self.public_url or (self.ws_url if self.verify_ca else None)
            lines = []
            if internet_addr:
                lines.append([("internet ", "faint"), (internet_addr, "accent")])
                lines.append([("Share with teammates anywhere — any Wi-Fi or mobile data.", "faint")])
            if not self.verify_ca:
                host = lan_ip() if self.host in ("localhost", "127.0.0.1", "::1") else self.host
                try:
                    code = encode_invite(host, self.port)
                    lines.append([("nearby   ", "faint"), (f"{code}  ({host}:{self.port})", "text")])
                except ValueError:
                    lines.append([("nearby   ", "faint"), (f"{host}:{self.port}", "text")])
                if not internet_addr:
                    lines.append([("Start with 'python termchat.py server' (with internet) to get a public wss:// link.", "faint")])
            self.add_info("INVITE FRIENDS", lines)
        elif cmd == "/paste":
            if self.joined:
                lang = (arg.split()[0] if arg else "text").lower()
                def on_paste_cmd(res):
                    if res:
                        chosen_lang, code = res
                        self.after_paste(chosen_lang, code)
                    if not self.splash_open:
                        self.w_input.focus()
                self.push_screen(PasteScreen(lang), on_paste_cmd)
            else:
                self.add_error("Not connected yet")
        elif not self.joined:
            self.add_error("Not connected to the server (reconnecting...)")
        elif cmd == "/who":
            on, off = sorted(self.online), sorted(set(self.keys) - self.online)
            self.add_info("WHO IS HERE", [[("online:  ", "green"), (", ".join(on) or "-", "text")],
                                          [("offline: ", "faint"), (", ".join(off) or "-", "muted")]])
        elif cmd == "/fp":
            self.show_fingerprints()
        elif cmd == "/react":
            parts = arg.split()
            if not parts:
                self.add_info("REACT", [[("/react up   /react heart   /react laugh   /react fire   /react eyes   /react ok", "text")],
                                        [("/react up 2  reacts to the 2nd latest message from someone else", "faint")]])
            else:
                emoji = EMOJI.get(parts[0].lower(), parts[0])
                n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
                others = [m for m, nm in self.group_log if nm != self.username]
                if len(emoji) > 4:
                    self.add_error("Unknown reaction. Try: /react up")
                elif len(others) < n or n < 1:
                    self.add_error("No message to react to")
                else:
                    await self.ws.send(json.dumps({"type": "react", "mid": others[-n], "emoji": emoji}))
        elif cmd == "/code":
            parts = arg.split()
            if not parts:
                self.add_error("Usage: /code path/to/file.py")
            else:
                p = Path(parts[0].strip('"').strip("'")).expanduser()
                await self.send_code_file(p, parts[1] if len(parts) > 1 else None)
        elif cmd == "/send":
            rest, target = arg, None
            if rest.startswith("@"):
                parts = rest[1:].split(maxsplit=1)
                target, rest = parts[0].lower(), (parts[1] if len(parts) > 1 else "")
            if not rest:
                self.add_error("Usage: /send file_or_folder    or    /send @name file_or_folder")
            else:
                await self.send_file(target, rest)
        elif text.startswith("@"):
            parts = text[1:].split(maxsplit=1)
            if len(parts) < 2:
                self.add_error("Usage: @name your message")
            elif parts[0].lower() not in self.keys:
                self.add_error(f"Unknown user '{parts[0]}' (nobody with that name has joined yet)")
            else:
                to = parts[0].lower()
                body = parts[1]
                if self.reply_to and self.reply_to.get("peer") == to:
                    body = encode_reply(body, self.reply_to)
                    self.clear_reply()
                if len(body.encode()) > MAX_TEXT_BYTES:
                    self.add_error(f"Message too long (max {MAX_TEXT_BYTES} bytes)")
                elif not self.key_blocked(to):
                    await self.ws.send(json.dumps(dm_packet(dm_key(self.priv, self.keys[to]), self.username, to, body)))
        elif cmd:
            self.add_error("Unknown command. Press F1 for help")
        else:
            await self.send_group(text)

    # ------------------------------------------------------------ actions
    # ------------------------------------------------------------ workspace views (Today / Review / Jobs / Tasks / Setup)
    def apply_density(self):
        self.set_class(self.ws_state.settings.get("density") == "compact", "density-compact")

    def action_show_view(self, name: str):
        self.show_view(name)

    def show_view(self, name: str):
        if self.splash_open or len(self.screen_stack) > 1:
            return
        if name not in dict(views.VIEWS):
            return
        self.current_view = name
        self.query_one("#views", ContentSwitcher).current = f"v-{name}"
        if name == "chat":
            self.w_input.focus()
        else:
            view = self.query_one(f"#v-{name}")
            res = view.refresh_view()
            if asyncio.iscoroutine(res):
                self.run_worker(res, exclusive=True, group=f"refresh-{name}")
            first = {"today": "#needs-list", "review": "#rv-files", "jobs": "#jobs-list",
                     "tasks": "#col-0", "setup": "#setup-list"}[name]
            self.call_after_refresh(lambda: self.query_one(first).focus())
        self.refresh_workspace_badges()

    def get_system_commands(self, screen):
        yield from super().get_system_commands(screen)
        yield (
            "Git + GitHub + Chat Workspace (Ctrl+G)",
            self.action_git_workspace,
            "Inspect git status/diff/log, GitHub PRs/issues, commit/pull/push, and share to chat",
        )
        yield (
            "Assign Chat & Task Box Colors (/color)",
            self.action_assign_colors,
            "Customize chat bubble and .task box colors for yourself or contributors",
        )

    def chat_color_for(self, name: str, mine: bool = False) -> str:
        custom = (self.ws_state.settings.get("user_colors") or {}).get((name or "").lower(), {})
        if custom.get("chat"):
            return custom["chat"]
        return T["accent"] if mine else color_for(name)

    def _apply_box_color(self, box: MessageBox, author: str, mine: bool = False):
        custom = (self.ws_state.settings.get("user_colors") or {}).get((author or "").lower(), {})
        col_hex = custom.get("chat") or (T["accent"] if mine else color_for(author))
        if col_hex:
            try:
                from textual.color import Color
                base_bg = Color.parse(T["bg"])
                user_col = Color.parse(col_hex)
                box.styles.background = base_bg.blend(user_col, factor=0.30 if mine else 0.24)
                box.styles.border = ("none", col_hex)
            except Exception:
                pass

    def action_assign_colors(self):
        if self.splash_open or len(self.screen_stack) > 1:
            return
        cur_chat = self.ws_state.get_user_color(self.username, "chat")
        cur_task = self.ws_state.get_user_color(self.username, "task")

        def _done(res):
            if res:
                user, chat_c, task_c = res
                self.ws_state.set_user_color(user, chat_c, task_c)
                for bub, spec in self.bubbles.values():
                    d = spec.get("d") or {}
                    auth = d.get("name") or d.get("frm") or ""
                    if auth.lower() == user:
                        self._apply_box_color(bub, auth, auth == self.username)
                if self.current_view == "tasks":
                    self.query_one("#v-tasks").refresh_view()
                if self.joined:
                    self.run_worker(self._broadcast_sync({"kind": "colors", "user": user, "chat": chat_c, "task": task_c}), group="net")
                self.notify(f"Saved colors for {user}")
            if not self.splash_open:
                self.w_input.focus()

        self.push_screen(views.ColorAssignScreen(self.username, cur_chat, cur_task), _done)

    async def _broadcast_sync(self, payload: dict):
        if not self.joined or self.ws is None:
            return
        try:
            await self.send_group("__TERMCHAT_SYNC__:" + json.dumps(payload, separators=(",", ":")))
        except Exception:
            pass

    def sync_tasks_to_room(self):
        if self.joined:
            self.run_worker(self._broadcast_sync({"kind": "tasks", "items": self.ws_state.tasks[-60:]}), group="net")

    def sync_review_to_room(self, file_path: str, state: str):
        if self.joined:
            self.run_worker(self._broadcast_sync({"kind": "review", "user": self.username, "file": file_path, "state": state}), group="net")

    def _handle_sync_packet(self, raw_json: str):
        try:
            data = json.loads(raw_json)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        kind = data.get("kind")
        if kind == "colors":
            user = str(data.get("user") or "").strip().lower()
            chat_c = str(data.get("chat") or "").strip()
            task_c = str(data.get("task") or "").strip()
            if user:
                self.ws_state.set_user_color(user, chat_c, task_c)
                for bub, spec in self.bubbles.values():
                    d = spec.get("d") or {}
                    auth = d.get("name") or d.get("frm") or ""
                    if auth.lower() == user:
                        self._apply_box_color(bub, auth, auth == self.username)
                if self.current_view == "tasks":
                    self.query_one("#v-tasks").refresh_view()
        elif kind == "tasks":
            items = data.get("items")
            if isinstance(items, list):
                existing = {(t.get("owner", ""), t.get("title", "")): t for t in self.ws_state.tasks}
                changed = False
                for it in items:
                    if not isinstance(it, dict) or not it.get("title"):
                        continue
                    key = (str(it.get("owner") or "").lower(), str(it["title"]))
                    if key in existing:
                        if existing[key].get("col") != it.get("col"):
                            existing[key]["col"] = int(it.get("col", 0))
                            changed = True
                    else:
                        self.ws_state.add_task(str(it["title"]), key[0], str(it.get("due") or ""), int(it.get("col", 0)), str(it.get("thread") or ""))
                        changed = True
                if changed:
                    self.ws_state.save_tasks()
                    if self.current_view == "tasks":
                        self.query_one("#v-tasks").refresh_view()
        elif kind == "review":
            user = str(data.get("user") or "").strip().lower()
            if user and user != self.username:
                self.peer_reviews[user] = {
                    "file": str(data.get("file") or ""),
                    "state": str(data.get("state") or "reviewing"),
                }
                if self.current_view == "review":
                    try:
                        self.query_one("#v-review", views.ReviewView).render_reviewers()
                    except NoMatches:
                        pass

    async def _poll_git_info(self):
        self._git_last_poll = time.time()
        info = await asyncio.to_thread(git_repo_info)
        if info != self.git_info:
            self.git_info = info
            try:
                self.refresh_top()
            except NoMatches:
                pass

    async def _share_git_to_chat(self, title: str, body: str):
        lang = "diff" if "diff" in title.lower() else "bash"
        if self.joined:
            await self.send_snippet(title, lang, body)
        else:
            self.add_info(title.upper(), [[(line, "text")] for line in body.splitlines()[:12]])

    def action_git_workspace(self):
        if self.splash_open or len(self.screen_stack) > 1:
            return
        def _done(res):
            self.run_worker(self._poll_git_info(), group="git", exclusive=True)
            if isinstance(res, tuple) and len(res) == 3 and res[0] == "share":
                _, title, body = res
                self.run_worker(self._share_git_to_chat(title, body), group="net")
            elif isinstance(res, tuple) and len(res) == 2 and res[0] == "review":
                _, base_ref = res
                try:
                    rv = self.query_one("#v-review", views.ReviewView)
                    rv.diff_base = base_ref
                    rv.query_one("#rv-base", views.Button).label = "b Base: HEAD" if base_ref == "HEAD" else "b Base: Branch"
                except NoMatches:
                    pass
                self.show_view("review")
                return
            if not self.splash_open:
                self.w_input.focus()
        self.push_screen(GitScreen(self.current_room), _done)

    def refresh_workspace_badges(self):
        if time.time() - self._git_last_poll >= 4.0:
            self.run_worker(self._poll_git_info(), group="git", exclusive=True)
        try:
            badges = {"chat": sum(self.room_unread.values()) + sum(self.dm_unread.values()),
                      "jobs": len(self.ws_state.failed_jobs()),
                      "tasks": len(self.ws_state.due_for_me())}
            self.query_one("#nav", views.NavRail).set_active(self.current_view, badges)
            if self.current_view == "today":
                self.query_one("#v-today").refresh_view()
        except NoMatches:
            pass

    def action_run_recipe(self, which: str):
        if self.splash_open or len(self.screen_stack) > 1:
            return
        self.show_view("jobs")
        self.query_one("#v-jobs").run_recipe(which)

    def open_target(self, target: str):
        kind, _, val = target.partition(":")
        if kind == "view":
            self.show_view(val)
        elif kind == "room":
            self.show_view("chat")
            if val != self.current_room:
                self.run_worker(self.switch_room(val), group="room")

    def on_job_done(self, job: dict):
        self.ws_state.log_incident(f"test {job['name']} {job['status']} in {job['dur']:.1f}s")
        s_info = views.summarize_test_output(job.get("name", ""), "\n".join(job["out"]), job["code"])
        if s_info["all_passed"]:
            self.last_test_badge = (f"✔ TESTS {s_info['passed'] or 'PASS'}", "ok")
        else:
            self.last_test_badge = (f"✖ TESTS {s_info['failed'] or 'FAIL'}", "bad")
        try:
            self.refresh_top()
        except NoMatches:
            pass
        if job["status"] == "failed" and self.ws_state.settings.get("alert_failed_jobs") and (self.blurred or self.current_view != "jobs"):
            notify_desktop("TermChat test failed", f"{job['name']} (exit {job['code']})")
            self.notify(f"{job['name']} failed · press 4", severity="error")
        self.refresh_workspace_badges()

    def post_to_room(self, text: str):
        if not self.joined:
            self.notify("Not connected to the relay yet. Nothing was sent.", severity="warning")
            return
        self.run_worker(self.send_group(text), group="net")
        self.notify(f"Sent to #{self.current_room}")

    async def share_to_room(self, text: str, ttl: int = 0):
        if not self.joined:
            self.notify("Not connected to the relay yet. Nothing was sent.", severity="warning")
            return
        await self.send_group(encode_secret(text, ttl) if ttl else text)
        self.notify(f"Sent to #{self.current_room}")

    async def ask_ai_private(self, question: str, context: str, backend: str, jobs_view):
        jobs_view.show_ai_answer("thinking…")
        ans = await self._run_ai_query(question, context, share=False, backend=backend, quiet=True)
        jobs_view.show_ai_answer(ans or "")

    def standup_draft(self):
        text = self.query_one("#v-tasks").standup_text()

        def done(res):
            if res and not res.get("copy_only"):
                self.run_worker(self.share_to_room("📋 STANDUP\n" + res["text"]), group="net")
        self.push_screen(views.ShareScreen(f"Send standup to #{self.current_room}?", text, max(0, len(self.online) - 1),
                                           mask=False, allow_ttl=False, allow_attach=False), done)

    def open_in_editor(self, path: Path, line: int = 1):
        import shlex
        import subprocess
        tpl = self.ws_state.settings.get("editor") or "code -g"
        try:
            if "{file}" in tpl:
                argv = shlex.split(tpl.replace("{file}", shlex.quote(str(path))).replace("{line}", str(line)))
            else:
                argv = shlex.split(tpl) + [f"{path}:{line}"]
            subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        except Exception as e:
            self.notify(f"Could not open editor ({e}). Setup → Developer → editor", severity="error")

    def action_about(self):
        self.push_screen(AboutScreen())

    def action_keys(self):
        if self.keys:
            self.show_fingerprints()

    def action_cancel_reply(self):
        self.clear_reply()

    def action_dm_user(self, name: str):
        if name == self.username:
            return
        if self.dm_unread.pop(name, None):
            self.render_people()
        self.w_input.value = f"@{name} "
        self.w_input.cursor_position = len(self.w_input.value)
        self.w_input.focus()

    def action_open_files(self):
        if not self.joined:
            self.add_error("Not connected yet")
            return

        def on_pick(res):
            if res:
                kind, path, target = res
                if kind in ("file", "folder"):
                    self.run_worker(self.send_file(target, str(path)), group="net")
                elif kind == "code":
                    self.run_worker(self.send_code_file(path), group="net")
            if not self.splash_open:
                self.w_input.focus()

        self.push_screen(FilePickerScreen(Path.cwd(), sorted(self.online), self.username, bool(self.gkey)), on_pick)

    def action_clear(self):
        if self.active_voice_btn is not None:
            self._pause_voice_btn(self.active_voice_btn)
        self.items.clear()
        self.bubbles.clear()
        self.group_log.clear()
        self._last_date_str = None
        self._clear_jump_bar()
        self.w_chat.remove_children()
        self.refresh_top()
        self._save_local_state(immediate=True)

    def action_complete(self):
        try:
            self.w_input.action_cursor_right()
        except Exception:
            pass

    def action_toggle_sidebar(self):
        self.sidebar_hidden_by_user = not self.sidebar_hidden_by_user
        self.query_one("#side").display = (not self.sidebar_hidden_by_user) and (self.size.width >= 90)

    def action_theme_picker(self):
        def on_pick(name):
            if name and name in THEMES:
                self.run_worker(self.apply_theme(name), group="theme", exclusive=True)
            if not self.splash_open:
                self.w_input.focus()
        self.push_screen(ThemePickerScreen(self.theme_name), on_pick)

    def _searchable_entries(self) -> list[tuple[int, str, str, str, str]]:
        out = []
        for s in reversed(self.items):
            k = s.get("k")
            if k not in ("chat", "private"):
                continue
            d = s.get("d", {})
            mid = d.get("mid")
            if mid is None or d.get("deleted") or mid not in self.bubbles:
                continue
            if k == "chat":
                text, tag = self.read_group(d)
                author = d.get("name", "?")
                scope = ""
            else:
                text, tag = self.read_private(d)
                author = d.get("frm", "?")
                peer = d.get("to", "?")
                scope = f"→ {peer} (DM)"
            if tag == "(locked)":
                continue
            out.append((mid, author, hhmm(d), scope, make_snippet(text)))
        return out

    def jump_to_message(self, mid: int):
        entry = self.bubbles.get(mid)
        if not entry:
            return
        bub, _ = entry
        try:
            self.w_chat.scroll_to_widget(bub, animate=False)
            bub.add_class("highlight")
            self.set_timer(1.6, lambda b=bub: b.remove_class("highlight") if b.is_mounted else None)
        except Exception:
            pass

    def _safe_db_search(self, query: str):
        try:
            return self._get_db().search_messages(query)
        except Exception:
            return []

    def _auto_delete_secret(self, mid: int, peer: str | None):
        if self.joined:
            payload = {"type": "delete", "mid": mid}
            if peer:
                payload["to"] = peer
            self.run_worker(self.send_json(payload), group="net")

    async def _watch_command(self, cmd_str: str):
        import subprocess
        t0 = time.time()
        try:
            res = await asyncio.to_thread(
                subprocess.run, cmd_str, shell=True, capture_output=True, text=True, timeout=60.0
            )
            dur = round(time.time() - t0, 1)
            out = ((res.stdout or "") + (res.stderr or "")).strip()
            tail = "\n".join(out.splitlines()[-15:]) if out else f"(exit {res.returncode})"
            badge = "✔ PASSED" if res.returncode == 0 else f"✖ FAILED (exit {res.returncode})"
            msg = f"{badge} `{cmd_str}` in {dur}s\n```bash\n{tail}\n```"
        except Exception as e:
            msg = f"✖ WATCH ERROR `{cmd_str}`: {e}"
        if self.joined:
            await self.send_group(msg)
        else:
            self.add_info("WATCH RESULT", [[(msg, "text")]])

    async def _run_ai_query(self, prompt: str, context: str, share: bool = False,
                            backend: str = "auto", quiet: bool = False):
        full_prompt = f"{prompt}\n\nLatest chat context:\n{context}" if context else prompt

        def _call_ai() -> str:
            import urllib.request
            gemini_key = os.environ.get("GEMINI_API_KEY", "").strip() if backend in ("auto", "gemini") else ""
            openai_key = os.environ.get("OPENAI_API_KEY", "").strip() if backend in ("auto", "openai") else ""
            if gemini_key:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={gemini_key}"
                body = json.dumps({"contents": [{"parts": [{"text": full_prompt}]}]}).encode()
                req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    data = json.loads(resp.read().decode())
                return data["candidates"][0]["content"]["parts"][0]["text"].strip()
            if openai_key:
                url = "https://api.openai.com/v1/chat/completions"
                body = json.dumps({"model": "gpt-4o-mini", "messages": [{"role": "user", "content": full_prompt}]}).encode()
                req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "Authorization": f"Bearer {openai_key}"})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    data = json.loads(resp.read().decode())
                return data["choices"][0]["message"]["content"].strip()
            # Fallback to local Ollama
            url = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")
            model = os.environ.get("OLLAMA_MODEL", "llama3.2")
            body = json.dumps({"model": model, "prompt": full_prompt, "stream": False}).encode()
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode())
            return str(data.get("response", "")).strip()

        try:
            ans = await asyncio.to_thread(_call_ai)
        except Exception as e:
            msg = f"AI unavailable ({e}). Set GEMINI_API_KEY, OPENAI_API_KEY, or run Ollama locally."
            if quiet:
                return msg
            self.add_error(msg)
            return
        if not ans:
            if quiet:
                return "AI returned an empty response"
            self.add_error("AI returned an empty response")
            return
        if quiet:
            return ans
        if share and self.joined:
            await self.send_group(f"🤖 AI ({prompt[:40]}):\n{ans[:3500]}")
        else:
            self.add_info("AI ASSISTANT", [[(ln, "text")] for ln in ans.splitlines()[:18]])

    def action_search_chat(self, initial_query: str = ""):
        def on_jump(mid):
            if mid is not None:
                self.jump_to_message(mid)
            if not self.splash_open:
                self.w_input.focus()
        self.push_screen(
            SearchScreen(self._searchable_entries(), initial_query, search_fn=self._safe_db_search),
            on_jump,
        )

    def on_resize(self, event):
        self.query_one("#side").display = (not self.sidebar_hidden_by_user) and (event.size.width >= 90)


if __name__ == "__main__":
    raw_host = sys.argv[1] if len(sys.argv) > 1 else "localhost"
    if len(sys.argv) >= 3 and "://" in raw_host and not sys.argv[2].isdigit():
        port = None
        name = sys.argv[2]
        password = sys.argv[3] if len(sys.argv) > 3 else os.environ.get("TERMCHAT_PASSWORD", "")
    else:
        port = sys.argv[2] if len(sys.argv) > 2 else ("443" if "://" in raw_host else "8765")
        name = sys.argv[3] if len(sys.argv) > 3 else input("Your name: ")
        password = sys.argv[4] if len(sys.argv) > 4 else os.environ.get("TERMCHAT_PASSWORD", "")
    ChatApp(raw_host, port, name, password).run()
