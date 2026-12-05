"""TermChat workspace views (Today, Review, Jobs, Tasks, Setup) plus the left nav rail.

Implements the "TermChat Developer UX" mockup on top of the existing chat screen.
Everything here runs on your own machine: jobs, git, tasks and settings never leave it unless
you press Send in a confirmation dialog.  ui_client.ChatApp hosts these widgets and
sets `views.T` to its live theme dict.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

from rich.text import Text
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from crypto import IDENTITY_DIR

T: dict = {}            # live theme colors, assigned by ui_client (same dict object, mutated in place)
MASK = "••••••••"
VIEWS = [("today", "Today"), ("chat", "Chat"), ("review", "Review"),
         ("jobs", "Jobs"), ("tasks", "Tasks"), ("setup", "Setup")]
MAX_SHARE_LINES = 40


def col(name: str, default: str = "#9aa4b2") -> str:
    return T.get(name, default)


# --------------------------------------------------------------------------- pure helpers
_SECRET_RES = [
    re.compile(r"(?im)\b([A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|PWD|CREDENTIAL)[A-Z0-9_]*)(\s*[=:]\s*)(?!•)(\S+)"),
    re.compile(r"(?i)\b(bearer)(\s+)([A-Za-z0-9._~+/=-]{12,})"),
    re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|xox[abprs]-[A-Za-z0-9-]{10,})\b"),
]


def mask_secrets(text: str) -> tuple[str, int]:
    """Best-effort masking of secret-looking values. Returns (masked_text, number_masked)."""
    n_total = 0
    out = text
    for i, rx in enumerate(_SECRET_RES):
        if i < 2:
            out, n = rx.subn(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", out)
        else:
            out, n = rx.subn(MASK, out)
        n_total += n
    return out, n_total


_TB_RES = [re.compile(r'File "([^"]+)", line (\d+)'),
           re.compile(r"^\s*([\w./\\:-]+\.\w+):(\d+)(?::\d+)?\b", re.M)]


def find_locations(text: str, base: Path | None = None) -> list[tuple[Path, int]]:
    """Clickable file:line locations in job output (Python tracebacks and compiler-style lines)."""
    base = base or Path.cwd()
    seen, out = set(), []
    for rx in _TB_RES:
        for m in rx.finditer(text):
            p = Path(m.group(1))
            p = p if p.is_absolute() else base / p
            key = (str(p), int(m.group(2)))
            if key in seen or not p.is_file():
                continue
            seen.add(key)
            out.append((p, int(m.group(2))))
    return out


def error_signature(text: str) -> str:
    for ln in reversed([x.strip() for x in text.splitlines() if x.strip()]):
        if re.match(r"^\w*(Error|Exception)\b", ln) or "Error:" in ln:
            return ln
    return ""


def parse_task_text(raw: str) -> dict:
    """'fix relay @ram due:today' -> {title, owner, due}"""
    owner, due = "", ""
    words = []
    for w in raw.split():
        if w.startswith("@") and len(w) > 1:
            owner = w[1:].lower()
        elif w.lower().startswith("due:"):
            v = w[4:].lower()
            due = (date.today().isoformat() if v == "today" else
                   (date.today() + timedelta(days=1)).isoformat() if v == "tomorrow" else v)
        else:
            words.append(w)
    return {"title": " ".join(words), "owner": owner, "due": due}


def due_label(due: str) -> str:
    if not due:
        return ""
    today = date.today().isoformat()
    return "due today" if due == today else "overdue" if due < today else f"due {due[5:]}"


def fmt_elapsed(sec: float) -> str:
    sec = int(max(0, sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def fix_python(cmd: str) -> str:
    """macOS/Linux often only have `python3`. If `python` is missing, use the interpreter running TermChat."""
    m = re.match(r"^\s*(python3?)(?=\s|$)", cmd)
    if m and shutil.which(m.group(1)) is None:
        exe = sys.executable or "python3"
        exe = subprocess.list2cmdline([exe]) if os.name == "nt" else shlex.quote(exe)
        return exe + cmd[m.end():]
    return cmd


def git(*args: str, timeout: float = 6.0) -> str:
    try:
        r = subprocess.run(["git", *args], capture_output=True, text=True, timeout=timeout, cwd=Path.cwd())
        return r.stdout if r.returncode == 0 else ""
    except Exception:
        return ""


def detect_project() -> dict:
    root = git("rev-parse", "--show-toplevel").strip()
    base = Path(root) if root else Path.cwd()
    tests = "unittest" if any(base.glob("tests/test_*.py")) or any(base.glob("test_*.py")) else ""
    if not tests and ((base / "pytest.ini").exists() or (base / "conftest.py").exists()):
        tests = "pytest"
    return {"repo": base.name, "branch": git("rev-parse", "--abbrev-ref", "HEAD").strip() or "-",
            "commit": git("rev-parse", "--short", "HEAD").strip(), "tests": tests or "none"}


def collect_diff() -> dict:
    """Working-tree changes vs HEAD: files with +/- counts and per-file patches."""
    info = {"files": [], "patches": {}, "branch": "-", "commit": ""}
    proj = detect_project()
    info["branch"], info["commit"] = proj["branch"], proj["commit"]
    stat = git("diff", "HEAD", "--numstat")
    for ln in stat.splitlines()[:40]:
        parts = ln.split("\t")
        if len(parts) == 3:
            a = int(parts[0]) if parts[0].isdigit() else 0
            d = int(parts[1]) if parts[1].isdigit() else 0
            info["files"].append((parts[2], a, d))
            info["patches"][parts[2]] = git("diff", "HEAD", "--no-color", "-U3", "--", parts[2])
    return info


LANG_BY_EXT = {".py": "python", ".js": "javascript", ".ts": "typescript", ".json": "json", ".md": "markdown",
               ".sh": "bash", ".yml": "yaml", ".yaml": "yaml", ".toml": "toml", ".html": "html", ".css": "css",
               ".go": "go", ".rs": "rust", ".java": "java", ".c": "c", ".cpp": "cpp", ".txt": "text"}


def parse_diff_rows(patch: str) -> list[dict]:
    """Patch -> rows with real line numbers: {kind: hunk|add|del|ctx, old, new, text}."""
    rows, old, new = [], 0, 0
    in_hunk = False
    for ln in patch.splitlines():
        m = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)", ln)
        if m:
            old, new, in_hunk = int(m.group(1)), int(m.group(2)), True
            rows.append({"kind": "hunk", "old": None, "new": None, "text": ln})
        elif not in_hunk:
            continue
        elif ln.startswith("+"):
            rows.append({"kind": "add", "old": None, "new": new, "text": ln[1:]})
            new += 1
        elif ln.startswith("-"):
            rows.append({"kind": "del", "old": old, "new": None, "text": ln[1:]})
            old += 1
        elif ln.startswith("\\"):
            continue
        else:
            rows.append({"kind": "ctx", "old": old, "new": new, "text": ln[1:] if ln.startswith(" ") else ln})
            old += 1
            new += 1
    return rows


def row_line(r: dict) -> int | None:
    return r["new"] if r["new"] is not None else r["old"]


def comment_message(path: str, rows: list[dict], idx: int, text: str, context: int = 2) -> str:
    """Comment as a chat code block with REAL line numbers (```python:212), then the comment itself."""
    r = rows[idx]
    removed = r["kind"] == "del"
    side = "old" if removed else "new"
    keep = ("ctx", "del") if removed else ("ctx", "add")
    near = [x for x in rows[max(0, idx - 6): idx + 7] if x["kind"] in keep and x[side] is not None]
    pos = next(i for i, x in enumerate(near) if x is r)
    near = near[max(0, pos - context): pos + context + 1]
    lo, hi = near[0][side], near[-1][side]
    target = r[side]
    lang = LANG_BY_EXT.get(Path(path).suffix.lower(), "text")
    span = f"{path}:{lo}-{hi}" if hi != lo else f"{path}:{lo}"
    note = " (removed line, old numbering)" if removed else " (changed line)" if r["kind"] == "add" else ""
    body = "\n".join(x["text"] for x in near)
    return f"💬 {span} · {lang}{note}\n```{lang}:{lo}\n{body}\n```\n→ line {target}: {text}"


def first_changed_line(patch: str) -> int:
    m = re.search(r"^@@ -\d+(?:,\d+)? \+(\d+)", patch, re.M)
    return int(m.group(1)) if m else 1


# --------------------------------------------------------------------------- persistent state
class Workspace:
    """Local-only state: settings, tasks, incident log and the list of jobs run this session."""

    def __init__(self, user: str):
        self.user = user
        proj = detect_project()
        self.project = proj
        test_cmd = "python -m unittest" if proj["tests"] == "unittest" else "pytest" if proj["tests"] == "pytest" else ""
        self.defaults = {"test_cmd": test_cmd, "lint_cmd": "ruff check .",
                         "relay_cmd": "python termchat.py server", "editor": "code -g",
                         "mask_secrets": True, "density": "comfortable", "alert_failed_jobs": True,
                         "ai_backend": "local"}
        self.settings = {**self.defaults, **self._load("workspace_settings.json", {})}
        safe = re.sub(r"[^a-z0-9_-]", "_", user.lower())
        self._tasks_file = f"workspace_tasks_{safe}.json"
        data = self._load(self._tasks_file, {})
        self.tasks: list[dict] = data.get("items", [])
        self.next_id: int = int(data.get("next", 1 + max([t.get("id", 0) for t in self.tasks] or [0])))
        self.incident: dict | None = data.get("incident")
        self.jobs: list[dict] = []
        self.diff: dict = {"files": [], "patches": {}, "branch": proj["branch"], "commit": proj["commit"]}
        self.review_state = "pending"

    # -- json files
    def _load(self, name: str, default):
        try:
            return json.loads((Path(IDENTITY_DIR) / name).read_text(encoding="utf-8"))
        except Exception:
            return default

    def _write(self, name: str, data):
        try:
            Path(IDENTITY_DIR).mkdir(parents=True, exist_ok=True)
            (Path(IDENTITY_DIR) / name).write_text(json.dumps(data, indent=1), encoding="utf-8")
        except OSError:
            pass

    def save_settings(self):
        self._write("workspace_settings.json", self.settings)

    def save_tasks(self):
        self._write(self._tasks_file, {"items": self.tasks, "next": self.next_id, "incident": self.incident})

    # -- tasks
    def add_task(self, title: str, owner: str = "", due: str = "", col_: int = 0, thread: str = "") -> dict:
        t = {"id": self.next_id, "title": title.strip(), "owner": owner or self.user, "due": due,
             "col": col_, "thread": thread}
        self.next_id += 1
        self.tasks.append(t)
        self.save_tasks()
        return t

    def task(self, tid: int) -> dict | None:
        return next((t for t in self.tasks if t["id"] == tid), None)

    def due_for_me(self) -> list[dict]:
        today = date.today().isoformat()
        return [t for t in self.tasks if t["col"] != 2 and t.get("owner") == self.user
                and t.get("due") and t["due"] <= today]

    # -- incident
    def log_incident(self, text: str):
        if self.incident:
            self.incident["timeline"].append([time.time(), text])
            self.save_tasks()

    # -- jobs
    def latest_jobs(self) -> list[dict]:
        seen, out = set(), []
        for j in self.jobs:
            if j["name"] not in seen:
                seen.add(j["name"])
                out.append(j)
        return out

    def failed_jobs(self) -> list[dict]:
        return [j for j in self.latest_jobs() if j["status"] == "failed"]


# --------------------------------------------------------------------------- modal screens
class PromptScreen(ModalScreen):
    """One-line prompt. Returns the text, or None when cancelled."""
    BINDINGS = [Binding("escape", "cancel", "Cancel")]
    CSS = """
    PromptScreen { align: center middle; background: $tc-bg 70%; }
    #pr-box { width: 70; max-width: 96%; height: auto; padding: 1 2; border: round $tc-accent; background: $tc-panel; }
    #pr-title { text-style: bold; color: $tc-text; }
    #pr-hint { color: $tc-muted; margin-bottom: 1; }
    """

    def __init__(self, title: str, hint: str = "", value: str = "", confirm_only: bool = False):
        super().__init__()
        self.p_title, self.p_hint, self.p_value, self.confirm_only = title, hint, value, confirm_only

    def compose(self):
        with Vertical(id="pr-box"):
            yield Static(self.p_title, id="pr-title")
            yield Static(self.p_hint + ("  Enter confirm · Esc cancel" if self.confirm_only else "  Enter ok · Esc cancel"), id="pr-hint")
            if not self.confirm_only:
                yield Input(value=self.p_value, id="pr-input")

    def on_mount(self):
        if not self.confirm_only:
            self.query_one("#pr-input", Input).focus()

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        self.dismiss(event.value.strip() or None)

    def on_key(self, event):
        if self.confirm_only and event.key == "enter":
            event.stop()
            self.dismiss("yes")

    def action_cancel(self):
        self.dismiss(None)


class ShareScreen(ModalScreen):
    """Review-before-send dialog with secret masking. Returns {"text", "ttl", "attach"} or None."""
    BINDINGS = [Binding("escape", "cancel", "Cancel"), Binding("enter", "send", "Send", priority=False),
                Binding("e", "edit", "Edit"), Binding("c", "copy", "Copy only"),
                Binding("ctrl+s", "save_edit", "Save edit", show=False)]
    CSS = """
    ShareScreen { align: center middle; background: $tc-bg 70%; }
    #sh-box { width: 96; max-width: 96%; height: auto; max-height: 94%; padding: 1 2; border: round $tc-amber; background: $tc-panel; }
    #sh-title { text-style: bold; color: $tc-text; }
    #sh-sub { color: $tc-muted; margin-bottom: 1; }
    #sh-body { height: auto; max-height: 14; background: $tc-bg; border: round $tc-edge; padding: 0 1; overflow-y: auto; }
    #sh-edit { height: 12; display: none; }
    #sh-warn { color: $tc-amber; margin: 1 0 0 0; }
    #sh-btns { height: 3; margin-top: 1; }
    #sh-btns Button { margin-right: 1; min-width: 12; }
    #sh-send { background: $tc-accent; color: $tc-bg; text-style: bold; }
    """

    def __init__(self, title: str, text: str, people: int, mask: bool = True, allow_ttl: bool = True,
                 allow_attach: bool = True, send_label: str = "Send"):
        super().__init__()
        self.s_title, self.raw, self.people, self.mask = title, text, people, mask
        self.allow_ttl, self.allow_attach, self.send_label = allow_ttl, allow_attach, send_label
        self.editing = False

    def _masked(self) -> tuple[str, int]:
        return mask_secrets(self.raw) if self.mask else (self.raw, 0)

    def compose(self):
        with Vertical(id="sh-box"):
            yield Static(self.s_title, id="sh-title")
            yield Static(f"Nothing has been sent · {self.people} {'person' if self.people == 1 else 'people'} will see it", id="sh-sub")
            yield Static(id="sh-body")
            yield TextArea(self.raw, id="sh-edit")
            yield Static("", id="sh-warn")
            if self.allow_attach:
                yield Checkbox("Attach branch and commit", True, id="sh-attach")
            if self.allow_ttl:
                yield Checkbox("Delete after 10 minutes", False, id="sh-ttl")
            with Horizontal(id="sh-btns"):
                yield Button(f"Enter {self.send_label}" + (" masked" if self.mask else ""), id="sh-send", compact=True)
                yield Button("e Edit", id="sh-edit-btn", compact=True)
                yield Button("c Copy only", id="sh-copy", compact=True)
                yield Button("Esc Cancel", id="sh-cancel", compact=True)

    def on_mount(self):
        self.refresh_preview()
        self.query_one("#sh-send", Button).focus()

    def refresh_preview(self):
        masked, n = self._masked()
        body = Text()
        for ln in masked.splitlines() or [""]:
            hit = MASK in ln
            body.append(ln + "\n", style=f"bold {col('red')}" if hit else col("text"))
        self.query_one("#sh-body", Static).update(body)
        warn = self.query_one("#sh-warn", Static)
        warn.update(f"! {n} possible secret{'s' if n != 1 else ''} masked. Masking is a best guess, so read before sending." if n
                    else "No secrets spotted (best guess). Read it before sending.")

    def result_text(self) -> str:
        return self._masked()[0]

    def _result(self) -> dict:
        def val(i):
            try:
                return self.query_one(i, Checkbox).value
            except Exception:
                return False
        return {"text": self.result_text(), "ttl": 600 if val("#sh-ttl") else 0, "attach": val("#sh-attach")}

    def action_send(self):
        if self.editing:
            return
        self.dismiss(self._result())

    def action_edit(self):
        if self.editing:
            return
        self.editing = True
        self.query_one("#sh-body").display = False
        ta = self.query_one("#sh-edit", TextArea)
        ta.display = True
        ta.focus()
        self.query_one("#sh-sub", Static).update("Editing · Ctrl+S save · Esc discard edit")

    def action_save_edit(self):
        if not self.editing:
            return
        self.raw = self.query_one("#sh-edit", TextArea).text
        self._leave_edit()

    def _leave_edit(self):
        self.editing = False
        self.query_one("#sh-edit").display = False
        self.query_one("#sh-body").display = True
        self.query_one("#sh-sub", Static).update(f"Nothing has been sent · {self.people} {'person' if self.people == 1 else 'people'} will see it")
        self.refresh_preview()
        self.query_one("#sh-send", Button).focus()

    def action_copy(self):
        if self.editing:
            return
        self.app.copy_to_clipboard(self.result_text())
        self.dismiss({"text": self.result_text(), "ttl": 0, "attach": False, "copy_only": True})

    def action_cancel(self):
        if self.editing:
            self._leave_edit()
        else:
            self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        bid = event.button.id
        if bid == "sh-send":
            self.action_send()
        elif bid == "sh-edit-btn":
            self.action_edit()
        elif bid == "sh-copy":
            self.action_copy()
        elif bid == "sh-cancel":
            self.action_cancel()


class AskAIScreen(ModalScreen):
    """Ask AI with explicit context. Returns {"question", "backend", "context"} or None."""
    BINDINGS = [Binding("escape", "cancel", "Cancel")]
    CSS = """
    AskAIScreen { align: center middle; background: $tc-bg 70%; }
    #ai-box { width: 86; max-width: 96%; height: auto; padding: 1 2; border: round $tc-violet; background: $tc-panel; }
    #ai-title { text-style: bold; color: $tc-text; }
    .ai-lbl { color: $tc-muted; margin-top: 1; }
    #ai-where { width: 100%; height: 3; border: tall $tc-edge; background: $tc-bg; text-align: left; }
    #ai-btns { height: 3; margin-top: 1; }
    #ai-btns Button { margin-right: 1; }
    #ai-go { background: $tc-accent; color: $tc-bg; text-style: bold; }
    """

    def __init__(self, question: str, contexts: list[tuple[str, str]], backends: list[tuple[str, str]], current: str):
        super().__init__()
        self.question, self.contexts, self.backends = question, contexts, backends
        self.idx = max(0, next((i for i, (k, _) in enumerate(backends) if k == current), 0))

    def compose(self):
        with Vertical(id="ai-box"):
            yield Static("Ask AI", id="ai-title")
            yield Static("Question", classes="ai-lbl")
            yield Input(value=self.question, id="ai-q")
            yield Static("Where it goes  (Enter on the box to change)", classes="ai-lbl")
            yield Button(self.backends[self.idx][1], id="ai-where", compact=True)
            yield Static("CONTEXT · nothing selected by default", classes="ai-lbl")
            for i, (label, _) in enumerate(self.contexts):
                yield Checkbox(label, False, id=f"ai-ctx-{i}")
            with Horizontal(id="ai-btns"):
                yield Button("Enter Ask privately", id="ai-go", compact=True)
                yield Button("Esc Cancel", id="ai-cancel", compact=True)
            yield Static("Answers show only to you until you choose to share.", classes="ai-lbl")

    def on_mount(self):
        self.query_one("#ai-q", Input).focus()

    def _go(self):
        ctx = [body for i, (_, body) in enumerate(self.contexts) if self.query_one(f"#ai-ctx-{i}", Checkbox).value]
        self.dismiss({"question": self.query_one("#ai-q", Input).value.strip(),
                      "backend": self.backends[self.idx][0], "context": "\n\n".join(ctx)})

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        if event.value.strip():
            self._go()

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        if event.button.id == "ai-where":
            self.idx = (self.idx + 1) % len(self.backends)
            event.button.label = self.backends[self.idx][1]
        elif event.button.id == "ai-go":
            if self.query_one("#ai-q", Input).value.strip():
                self._go()
        else:
            self.dismiss(None)

    def action_cancel(self):
        self.dismiss(None)


# --------------------------------------------------------------------------- nav rail
class NavRail(Vertical):
    def compose(self):
        for i, (key, label) in enumerate(VIEWS, 1):
            yield Button(f"{i} {label}", id=f"nav-{key}", classes="nav-btn", compact=True, flat=True)

    def set_active(self, current: str, badges: dict[str, int]):
        for i, (key, label) in enumerate(VIEWS, 1):
            b = self.query_one(f"#nav-{key}", Button)
            b.set_class(key == current, "active")
            n = badges.get(key, 0)
            b.label = f"{i} {label}" + (f" {n}" if n else "")

    def on_button_pressed(self, event: Button.Pressed):
        bid = event.button.id or ""
        if bid.startswith("nav-"):
            event.stop()
            self.app.show_view(bid[4:])


def hint(text: str) -> Static:
    return Static(text, classes="view-hint")


def head_text(title: str, sub: str = "") -> Text:
    t = Text()
    t.append(title, style=f"bold {col('text')}")
    if sub:
        t.append("  " + sub, style=col("faint"))
    return t


# --------------------------------------------------------------------------- Today
class TodayView(Vertical):
    BINDINGS = [Binding("s", "standup", "Standup draft")]

    def compose(self):
        yield Static(id="today-head", classes="view-head")
        with Grid(id="today-grid"):
            yield OptionList(id="needs-list", classes="panel")
            yield Static(id="away-body", classes="panel")
            yield Static(id="build-body", classes="panel")
            yield Static(id="team-body", classes="panel")
        yield hint("1-6 switch view · Enter open · s standup draft · ? help (F1)")

    def on_mount(self):
        self.query_one("#needs-list").border_title = "NEEDS YOU"
        self.query_one("#away-body").border_title = "WHILE YOU WERE AWAY"
        self.query_one("#build-body").border_title = "BUILD AND CHECKS"
        self.query_one("#team-body").border_title = "TEAM NOW"

    def refresh_view(self):
        app, ws = self.app, self.app.ws_state
        proj = ws.project
        self.query_one("#today-head", Static).update(head_text("Today", f"{proj['repo']} · {proj['branch']}"))
        # NEEDS YOU
        nl = self.query_one("#needs-list", OptionList)
        nl.clear_options()
        rows: list[tuple[Text, str]] = []
        me = app.username
        cutoff = time.time() - 86400
        n_m = 0
        for s in reversed(app.items[-300:]):
            d = s.get("d") if s.get("k") == "chat" else None
            if not isinstance(d, dict) or d.get("name") == me or d.get("deleted"):
                continue
            if (d.get("ts") or 0) and d["ts"] < cutoff:
                continue
            try:
                text, tag = app.read_group(d)
            except Exception:
                continue
            if tag != "(locked)" and f"@{me}" in text.lower():
                room = d.get("room") or "general"
                snippet = text.replace("\n", " ")[:50]
                rows.append((Text.assemble((f"@you in #{room}", f"underline {col('accent')}"), (f" · {d['name']}: {snippet}", col("text"))),
                             f"room:{room}"))
                n_m += 1
                if n_m == 3:
                    break
        if ws.diff["files"]:
            rows.append((Text.assemble(("Review", f"underline {col('accent')}"),
                                       (f" · {len(ws.diff['files'])} changed file(s) on {ws.diff['branch']}", col("text"))), "view:review"))
        for t in ws.due_for_me()[:3]:
            rows.append((Text.assemble(("Task due", f"underline {col('accent')}"), (f" · {t['title']}", col("text"))), "view:tasks"))
        for j in ws.failed_jobs()[:2]:
            rows.append((Text.assemble((f"{j['name']} failed", f"bold {col('red')}"), (" · open", f"underline {col('accent')}")), "view:jobs"))
        nl.border_title = f"NEEDS YOU · {len(rows)}"
        if rows:
            for i, (label, target) in enumerate(rows):
                nl.add_option(Option(label, id=f"{i}|{target}"))
        else:
            nl.add_option(Option(Text("Nothing needs you right now", style=col("muted")), id="none", disabled=True))
        # WHILE YOU WERE AWAY
        away = Text()
        total = 0
        for rm in app.rooms:
            n = app.room_unread.get(rm, 0)
            if n:
                away.append(f"#{rm} {n} new\n", style=col("text"))
                total += n
        for who, n in sorted(app.dm_unread.items()):
            if n:
                away.append(f"@{who} {n} new\n", style=col("text"))
                total += n
        if not total:
            away.append("All caught up\n", style=col("muted"))
        away.append("Built from local history, not sent to any AI", style=col("faint"))
        self.query_one("#away-body", Static).update(away)
        # BUILD AND CHECKS
        build = Text()
        jobs = ws.latest_jobs()
        for j in jobs[:6]:
            icon, color = {"passed": ("✔", "green"), "failed": ("✖", "red"), "running": ("●", "amber")}.get(j["status"], ("■", "muted"))
            build.append(f"{icon} ", style=col(color))
            build.append(f"{j['name']} {j['status']}\n", style=col("text"))
        if not jobs:
            build.append("No jobs yet\nF5 test · F6 lint · F7 relay\n", style=col("muted"))
        build.append(f"tests: {proj['tests']}", style=col("faint"))
        self.query_one("#build-body", Static).update(build)
        # TEAM NOW
        team = Text()
        people = sorted(set(app.online) | {me})
        for p in people:
            if p in app.pending_keys:
                team.append("◐ ", style=col("amber"))
                team.append(f"{p} key changed · messages held\n", style=col("text"))
            else:
                team.append("● ", style=col("green"))
                team.append(f"{p}{' (you)' if p == me else ''}\n", style=col("text"))
        team.append("Presence only · statuses are not shared", style=col("faint"))
        self.query_one("#team-body", Static).update(team)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected):
        event.stop()
        oid = event.option_id or ""
        if "|" in oid:
            self.app.open_target(oid.split("|", 1)[1])

    def action_standup(self):
        self.app.standup_draft()


# --------------------------------------------------------------------------- Review
class ReviewView(Vertical):
    BINDINGS = [Binding("a", "approve", "Approve"), Binding("q", "changes", "Request changes"),
                Binding("y", "copy_patch", "Copy patch"), Binding("m", "comment", "Comment"),
                Binding("o", "open_editor", "Open in editor"), Binding("right_square_bracket", "next_file", "Next"),
                Binding("left_square_bracket", "prev_file", "Prev")]

    def __init__(self, **kw):
        super().__init__(**kw)
        self.current: str | None = None
        self.rows: list[dict] = []

    def compose(self):
        with Horizontal(id="rv-body"):
            with Vertical(id="rv-left"):
                yield Static("CHANGED FILES", classes="sec-title")
                yield OptionList(id="rv-files")
                yield Static(id="rv-reviewers")
            with Vertical(id="rv-right"):
                yield Static(id="rv-head", classes="view-head")
                yield OptionList(id="rv-diff")
                with Horizontal(id="rv-btns"):
                    yield Button("a Approve", id="rv-approve", compact=True)
                    yield Button("q Request changes", id="rv-changes", compact=True)
                    yield Button("y Copy patch", id="rv-copy", compact=True)
        yield hint("Enter open file · ↑↓ pick a line · m comment on that line · ] next file · [ previous · o open in editor")

    async def refresh_view(self):
        ws = self.app.ws_state
        ws.diff = await asyncio.to_thread(collect_diff)
        fl = self.query_one("#rv-files", OptionList)
        fl.clear_options()
        for path, a, d in ws.diff["files"]:
            fl.add_option(Option(Text.assemble((path, col("text")), (f" +{a} −{d}", col("faint"))), id=path))
        if ws.diff["files"]:
            keep = self.current if self.current in ws.diff["patches"] else ws.diff["files"][0][0]
            self.show_file(keep)
            fl.highlighted = [f[0] for f in ws.diff["files"]].index(keep)
        else:
            self.current = None
            self.query_one("#rv-head", Static).update(head_text("No local changes", ws.diff["branch"]))
            self.rows = []
            dl = self.query_one("#rv-diff", OptionList)
            dl.clear_options()
            dl.add_option(Option(Text("Nothing to review. Edit something, or use /git diff to share a diff.", style=col("muted")), disabled=True))
        self.query_one("#rv-reviewers", Static).update(Text.assemble(
            ("REVIEWERS\n", f"bold {col('muted')}"), (f"you {ws.review_state}", col("text"))))

    def show_file(self, path: str):
        ws = self.app.ws_state
        self.current = path
        patch = ws.diff["patches"].get(path, "")
        self.query_one("#rv-head", Static).update(head_text(path, f"{ws.diff['branch']} @ {ws.diff['commit']}"))
        self.rows = parse_diff_rows(patch)[:1500]
        dl = self.query_one("#rv-diff", OptionList)
        dl.clear_options()
        first = None
        for i, r in enumerate(self.rows):
            o = f"{r['old']:>4}" if r["old"] is not None else "    "
            n = f"{r['new']:>4}" if r["new"] is not None else "    "
            if r["kind"] == "hunk":
                label = Text(f"     {r['text']}", style=f"bold {col('blue')}")
            else:
                sign, color = {"add": ("+", "green"), "del": ("-", "red"), "ctx": (" ", "text")}[r["kind"]]
                label = Text.assemble((f"{o} {n} │ ", col("faint")), (f"{sign} {r['text']}", col(color)))
                if first is None and r["kind"] != "ctx":
                    first = i
            dl.add_option(Option(label, id=str(i)))
        if self.rows:
            dl.highlighted = first if first is not None else 0

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted):
        if event.option_list.id == "rv-files" and event.option_id:
            event.stop()
            self.show_file(event.option_id)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected):
        event.stop()
        if event.option_list.id == "rv-files":
            self.query_one("#rv-diff", OptionList).focus()
        elif event.option_list.id == "rv-diff":
            self.action_comment()

    def _step(self, delta: int):
        files = [f[0] for f in self.app.ws_state.diff["files"]]
        if files and self.current in files:
            i = (files.index(self.current) + delta) % len(files)
            self.query_one("#rv-files", OptionList).highlighted = i

    def action_next_file(self): self._step(1)
    def action_prev_file(self): self._step(-1)

    def _summary(self) -> str:
        d = self.app.ws_state.diff
        a = sum(f[1] for f in d["files"])
        r = sum(f[2] for f in d["files"])
        return f"{d['branch']} @ {d['commit']} · {len(d['files'])} file(s) +{a} −{r}"

    def action_approve(self):
        ws = self.app.ws_state
        if not ws.diff["files"]:
            return
        ws.review_state = "approved"
        self.app.post_to_room(f"✔ REVIEW APPROVED · {self._summary()}")
        self.run_worker(self.refresh_view(), exclusive=True, group="rv")

    def action_changes(self):
        if not self.app.ws_state.diff["files"]:
            return

        def done(text):
            if text:
                self.app.ws_state.review_state = "changes requested"
                self.app.post_to_room(f"✖ CHANGES REQUESTED · {self._summary()}\n{text}")
                self.run_worker(self.refresh_view(), exclusive=True, group="rv")
        self.app.push_screen(PromptScreen("Request changes", "What needs to change?"), done)

    def _cursor_row(self) -> int | None:
        i = self.query_one("#rv-diff", OptionList).highlighted
        if i is None or i >= len(self.rows) or self.rows[i]["kind"] == "hunk":
            return None
        return i

    def action_comment(self):
        if not self.current:
            return
        idx = self._cursor_row()
        if idx is None:
            self.app.notify("Pick a code line first (↑↓ in the diff).", severity="warning")
            return
        path, row = self.current, self.rows[idx]
        line = row_line(row)

        def done(text):
            if text:
                self.app.post_to_room(comment_message(path, self.rows, idx, text))
        self.app.push_screen(PromptScreen(f"Comment on {path}:{line}", "Sent as a code block with line numbers to the current channel."), done)

    def action_copy_patch(self):
        d = self.app.ws_state.diff
        patch = d["patches"].get(self.current or "", "") or "".join(d["patches"].values())
        if patch:
            self.app.copy_to_clipboard(patch)
            self.app.notify("Patch copied")

    def action_open_editor(self):
        if self.current:
            idx = self._cursor_row()
            line = (row_line(self.rows[idx]) if idx is not None else None) or first_changed_line(
                self.app.ws_state.diff["patches"].get(self.current, ""))
            self.app.open_in_editor(Path(self.current), line)

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        {"rv-approve": self.action_approve, "rv-changes": self.action_changes,
         "rv-copy": self.action_copy_patch}.get(event.button.id or "", lambda: None)()


# --------------------------------------------------------------------------- Jobs
class JobsView(Vertical):
    BINDINGS = [Binding("r", "rerun", "Rerun"), Binding("s", "share", "Share"), Binding("i", "ask_ai", "Ask AI"),
                Binding("x", "stop", "Stop"), Binding("f", "filter", "Filter"), Binding("n", "next_error", "Next error"),
                Binding("c", "copy", "Copy"), Binding("o", "open_editor", "Open in editor")]

    def __init__(self, **kw):
        super().__init__(**kw)
        self.sel: int | None = None        # job id
        self.errors_only = False
        self.loc_idx = 0

    def compose(self):
        with Horizontal(id="jobs-body"):
            with Vertical(id="jobs-left"):
                yield Static("Jobs · run on your machine only", classes="sec-title")
                yield OptionList(id="jobs-list")
                yield Static(id="jobs-recipes")
            with Vertical(id="jobs-right"):
                yield Static(id="job-head", classes="view-head")
                with VerticalScroll(id="job-scroll"):
                    yield Static(id="job-out")
                yield Static(id="job-jump")
                with Horizontal(id="job-btns"):
                    yield Button("r Rerun", id="job-rerun", compact=True)
                    yield Button("s Share…", id="job-share", compact=True)
                    yield Button("i Ask AI…", id="job-ai", compact=True)
        yield hint("x stop · f filter output · n next error · c copy · o open in editor · F5 test · F6 lint · F7 relay")

    # -- running
    def run_recipe(self, which: str):
        s = self.app.ws_state.settings
        name, cmd = {"test": ("test", s["test_cmd"]), "lint": ("lint", s["lint_cmd"]), "relay": ("relay", s["relay_cmd"])}[which]
        if not cmd:
            self.app.notify(f"No {which} command set. Setup → Developer.", severity="warning")
            return
        self.start_job(name, cmd)

    def start_job(self, name: str, cmd: str):
        ws = self.app.ws_state
        job = {"id": int(time.time() * 1000), "name": name, "cmd": fix_python(cmd), "status": "running", "out": [],
               "start": time.time(), "dur": 0.0, "code": None, "proc": None}
        ws.jobs.insert(0, job)
        del ws.jobs[30:]
        self.sel = job["id"]
        self.loc_idx = 0
        self.app.run_worker(self._run(job), group=f"job-{job['id']}")
        self.render_all()

    async def _run(self, job: dict):
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "NO_COLOR": "1"}
        try:
            proc = await asyncio.create_subprocess_shell(
                job["cmd"], stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=Path.cwd(), env=env)
            job["proc"] = proc
            last = 0.0
            assert proc.stdout is not None
            async for raw in proc.stdout:
                job["out"].append(raw.decode("utf-8", "replace").rstrip("\r\n"))
                if len(job["out"]) > 2000:
                    del job["out"][:500]
                if time.time() - last > 0.2:
                    last = time.time()
                    self._live(job)
            job["code"] = await proc.wait()
        except Exception as e:  # command not found, cwd gone, etc.
            job["out"].append(f"could not run: {e}")
            job["code"] = 127
        job["dur"] = time.time() - job["start"]
        job["proc"] = None
        if job["status"] != "stopped":
            job["status"] = "passed" if job["code"] == 0 else "failed"
        self.app.on_job_done(job)
        self._live(job)

    def _live(self, job):
        if self.is_attached and self.app.current_view == "jobs" and self.sel == job["id"]:
            self.render_all()

    # -- rendering
    def current_job(self) -> dict | None:
        return next((j for j in self.app.ws_state.jobs if j["id"] == self.sel), None)

    def render_all(self):
        if not self.is_mounted:
            return
        ws = self.app.ws_state
        jl = self.query_one("#jobs-list", OptionList)
        jl.clear_options()
        for j in ws.jobs:
            icon, color = {"passed": ("✔ passed", "green"), "failed": ("✖ failed", "red"),
                           "running": ("● running", "amber"), "stopped": ("■ stopped", "muted")}[j["status"]]
            dur = (time.time() - j["start"]) if j["status"] == "running" else j["dur"]
            jl.add_option(Option(Text.assemble((icon + " ", col(color)), (j["name"], col("text")),
                                               (f" {dur:.1f}s", col("faint"))), id=str(j["id"])))
        job = self.current_job() or (ws.jobs[0] if ws.jobs else None)
        if job and self.sel is None:
            self.sel = job["id"]
        if job:
            jl.highlighted = [j["id"] for j in ws.jobs].index(job["id"])
        s = ws.settings
        self.query_one("#jobs-recipes", Static).update(Text.assemble(
            ("SAVED RECIPES\n", f"bold {col('muted')}"),
            (f"F5 test  {s['test_cmd'] or '(not set)'}\n", col("text")),
            (f"F6 lint  {s['lint_cmd'] or '(not set)'}\n", col("text")),
            (f"F7 relay {s['relay_cmd'] or '(not set)'}", col("text"))))
        head, out, jump = self.query_one("#job-head", Static), self.query_one("#job-out", Static), self.query_one("#job-jump", Static)
        if not job:
            head.update(head_text("No jobs yet", "press F5 to run your tests"))
            out.update("")
            jump.update("")
            return
        code = "" if job["code"] is None else f" · exit {job['code']}"
        head.update(head_text(job["cmd"], f"{job['status']}{code}"))
        lines = job["out"]
        if self.errors_only:
            lines = [ln for ln in lines if re.search(r"error|fail|traceback|exception|✖", ln, re.I)]
        t = Text()
        for ln in lines[-400:]:
            bad = re.match(r"^\s*(\w+Error|\w+Exception|FAIL|ERROR)\b", ln)
            t.append(ln + "\n", style=col("red") if bad else col("text"))
        out.update(t)
        self.query_one("#job-scroll").scroll_end(animate=False)
        locs = find_locations("\n".join(job["out"]))
        jt = Text()
        if locs:
            p, ln = locs[self.loc_idx % len(locs)]
            try:
                shown = p.relative_to(Path.cwd())
            except ValueError:
                shown = p
            jt.append("Jumps to: ", style=col("muted"))
            jt.append(f"{shown}:{ln}", style=f"underline {col('accent')}")
            jt.append(f"  ({self.loc_idx % len(locs) + 1}/{len(locs)}) o open", style=col("faint"))
            seen = self._seen_before(job)
            if seen:
                jt.append(f" · seen before in {seen}", style=col("amber"))
        jump.update(jt)

    def _seen_before(self, job) -> str:
        sig = error_signature("\n".join(job["out"]))
        if not sig:
            return ""
        key = sig.split(":")[0].strip().lower()
        try:
            for mid, author, ts, scope, snippet in self.app._searchable_entries():
                if key and key in snippet.lower() and not scope:
                    return "chat history"
        except Exception:
            pass
        return ""

    def refresh_view(self):
        self.render_all()

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted):
        if event.option_list.id == "jobs-list" and event.option_id and str(self.sel) != event.option_id:
            event.stop()
            self.sel = int(event.option_id)
            self.loc_idx = 0
            self.render_all()

    # -- actions
    def action_rerun(self):
        j = self.current_job()
        if j:
            self.start_job(j["name"], j["cmd"])

    def action_stop(self):
        j = self.current_job()
        if j and j["proc"] is not None:
            j["status"] = "stopped"
            try:
                j["proc"].terminate()
            except ProcessLookupError:
                pass

    def action_filter(self):
        self.errors_only = not self.errors_only
        self.app.notify("Showing errors only" if self.errors_only else "Showing full output")
        self.render_all()

    def action_next_error(self):
        self.loc_idx += 1
        self.render_all()

    def action_copy(self):
        j = self.current_job()
        if j:
            self.app.copy_to_clipboard("\n".join(j["out"]))
            self.app.notify("Output copied")

    def action_open_editor(self):
        j = self.current_job()
        locs = find_locations("\n".join(j["out"])) if j else []
        if locs:
            p, ln = locs[self.loc_idx % len(locs)]
            self.app.open_in_editor(p, ln)

    def action_share(self):
        j = self.current_job()
        if not j:
            return
        tail = "\n".join(j["out"][-MAX_SHARE_LINES:])
        body = f"$ {j['cmd']}\n{tail}"
        app = self.app
        badge = {"passed": "✔ PASSED", "failed": f"✖ FAILED (exit {j['code']})", "running": "● RUNNING", "stopped": "■ STOPPED"}[j["status"]]

        def done(res):
            if not res or res.get("copy_only"):
                return
            msg = f"{badge} `{j['name']}` in {j['dur']:.1f}s\n```bash\n{res['text']}\n```"
            if res["attach"]:
                msg += f"\n[{app.ws_state.project['branch']} @ {git('rev-parse', '--short', 'HEAD').strip()}]"
            app.run_worker(app.share_to_room(msg, res["ttl"]), group="net")
        app.push_screen(ShareScreen(f"Share this to #{app.current_room}?", body, max(0, len(app.online) - 1),
                                    mask=app.ws_state.settings["mask_secrets"]), done)

    def action_ask_ai(self):
        j = self.current_job()
        app = self.app
        contexts = []
        if j:
            tb = "\n".join(j["out"][-4:])
            contexts.append((f"Traceback from last job ({min(4, len(j['out']))} lines)", f"Job output:\n{tb}"))
            locs = find_locations("\n".join(j["out"]))
            if locs:
                p, ln = locs[self.loc_idx % len(locs)]
                try:
                    src = p.read_text(encoding="utf-8", errors="replace").splitlines()
                    lo = max(0, ln - 3)
                    snippet = "\n".join(f"{i + 1} {src[i]}" for i in range(lo, min(len(src), ln + 2)))
                    contexts.append((f"{p.name}:{lo + 1}-{min(len(src), ln + 2)}", f"{p.name}:\n{snippet}"))
                except OSError:
                    pass
        recent = []
        for s in app.items[-40:]:
            d = s.get("d") if s.get("k") == "chat" else None
            if isinstance(d, dict) and not d.get("deleted"):
                try:
                    recent.append(f"{d['name']}: {app.read_group(d)[0]}")
                except Exception:
                    pass
        if recent:
            contexts.append((f"Recent messages in #{app.current_room}", "Chat:\n" + "\n".join(recent[-8:])))
        backends = [("local", "Local Ollama (stays on this computer)")]
        if os.environ.get("GEMINI_API_KEY"):
            backends.append(("gemini", "Gemini API (sent to Google)"))
        if os.environ.get("OPENAI_API_KEY"):
            backends.append(("openai", "OpenAI API (sent to OpenAI)"))
        sig = error_signature("\n".join(j["out"])) if j else ""
        question = f"Why: {sig}" if sig else "What went wrong?"

        def done(res):
            if res:
                app.run_worker(app.ask_ai_private(res["question"], res["context"], res["backend"], self), group="ai")
        app.push_screen(AskAIScreen(question, contexts, backends, app.ws_state.settings["ai_backend"]), done)

    def show_ai_answer(self, answer: str):
        out = self.query_one("#job-out", Static)
        t = Text()
        t.append("AI (only you see this)\n", style=f"bold {col('violet')}")
        t.append(answer + "\n", style=col("text"))
        out.update(t)

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        {"job-rerun": self.action_rerun, "job-share": self.action_share, "job-ai": self.action_ask_ai}.get(event.button.id or "", lambda: None)()


# --------------------------------------------------------------------------- Tasks
COLS = ["TODO", "DOING", "DONE"]


class TasksView(Vertical):
    BINDINGS = [Binding("n", "new", "New"), Binding("left", "move(-1)", "Move left", show=False),
                Binding("right", "move(1)", "Move right", show=False), Binding("a", "assign", "Assign"),
                Binding("d", "delete", "Delete"), Binding("i", "incident", "Incident mode"),
                Binding("s", "standup", "Standup draft")]

    def compose(self):
        yield Static(id="incident-bar")
        with Horizontal(id="kanban"):
            for i, name in enumerate(COLS):
                yield OptionList(id=f"col-{i}", classes="kcol")
        yield Static(id="standup-box")
        yield hint("n new · ← → move card · a assign · d delete · Enter edit · i incident mode · s send standup · tasks are saved on this computer")

    def on_mount(self):
        self.set_interval(1.0, self._tick)

    def _tick(self):
        if self.app.ws_state.incident and self.app.current_view == "tasks":
            self._render_incident()

    def _render_incident(self):
        inc = self.app.ws_state.incident
        bar = self.query_one("#incident-bar", Static)
        bar.display = bool(inc)
        if inc:
            bar.update(Text.assemble(("INCIDENT MODE", f"bold {col('red')}"),
                                     (f" · {inc['title']} · lead {inc['lead']} · {fmt_elapsed(time.time() - inc['start'])}"
                                      f" · timeline records pinned messages and job results ({len(inc['timeline'])})", col("text"))))

    def refresh_view(self, focus_id: int | None = None):
        ws = self.app.ws_state
        self._render_incident()
        for ci in range(3):
            ol = self.query_one(f"#col-{ci}", OptionList)
            cards = [t for t in ws.tasks if t["col"] == ci]
            ol.border_title = f"{COLS[ci]} · {len(cards)}"
            ol.clear_options()
            for t in cards:
                sub = " · ".join(x for x in (t.get("owner", ""), due_label(t.get("due", ""))) if x)
                label = Text.assemble((f"#{t['id']} {t['title']}\n", col("text")), (sub, col("faint")))
                if t.get("thread"):
                    label.append(f"\nfrom {t['thread']}", style=col("accent"))
                ol.add_option(Option(label, id=str(t["id"])))
            if focus_id is not None:
                for idx, t in enumerate(cards):
                    if t["id"] == focus_id:
                        ol.highlighted = idx
                        ol.focus()
        self.query_one("#standup-box", Static).update(Text.assemble(
            ("Standup draft\n", f"bold {col('text')}"), ("Built from your commits and tasks · edit before sending\n", col("faint")),
            (self.standup_text(), col("text"))))

    def standup_text(self) -> str:
        ws = self.app.ws_state
        me = ws.user
        done = [t["title"] for t in ws.tasks if t["col"] == 2 and t.get("owner") == me]
        name = git("config", "user.name").strip()
        commits = git("log", "--since=yesterday", f"--author={name}", "--pretty=%s", "-n", "5").splitlines() if name else []
        doing = [t["title"] for t in ws.tasks if t["col"] == 1 and t.get("owner") == me]
        todo = [t["title"] for t in ws.tasks if t["col"] == 0 and t.get("owner") == me and t.get("due") and t["due"] <= date.today().isoformat()]
        d = done + [c for c in commits if c not in done]
        return f"Done: {' · '.join(d) or '—'}\nDoing: {' · '.join(doing + todo) or '—'}\nBlocked: none"

    def _selected(self) -> tuple[dict | None, int]:
        for ci in range(3):
            ol = self.query_one(f"#col-{ci}", OptionList)
            if ol.has_focus and ol.highlighted is not None:
                opt = ol.get_option_at_index(ol.highlighted)
                return self.app.ws_state.task(int(opt.id)), ci
        return None, 0

    def action_new(self):
        ws = self.app.ws_state

        def done(raw):
            if raw:
                p = parse_task_text(raw)
                if p["title"]:
                    t = ws.add_task(p["title"], p["owner"], p["due"])
                    self.refresh_view(t["id"])
        self.app.push_screen(PromptScreen("New task", "title  [@owner]  [due:today|tomorrow|YYYY-MM-DD]"), done)

    def action_move(self, delta: int):
        t, _ = self._selected()
        if t:
            new = min(2, max(0, t["col"] + delta))
            if new != t["col"]:
                t["col"] = new
                self.app.ws_state.log_incident(f"task #{t['id']} → {COLS[new].lower()}: {t['title']}")
                self.app.ws_state.save_tasks()
                self.refresh_view(t["id"])

    def action_assign(self):
        t, _ = self._selected()
        if not t:
            return

        def done(name):
            if name:
                t["owner"] = name.lstrip("@").lower()
                self.app.ws_state.save_tasks()
                self.refresh_view(t["id"])
        self.app.push_screen(PromptScreen(f"Assign #{t['id']}", f"People online: {', '.join(sorted(self.app.online)) or 'nobody'}", t.get("owner", "")), done)

    def action_edit(self):
        t, _ = self._selected()
        if not t:
            return

        def done(raw):
            if raw:
                p = parse_task_text(raw)
                if p["title"]:
                    t["title"] = p["title"]
                    t["owner"] = p["owner"] or t["owner"]
                    t["due"] = p["due"] or t.get("due", "")
                    self.app.ws_state.save_tasks()
                    self.refresh_view(t["id"])
        raw = f"{t['title']} @{t['owner']}" + (f" due:{t['due']}" if t.get("due") else "")
        self.app.push_screen(PromptScreen(f"Edit #{t['id']}", "title  [@owner]  [due:…]", raw), done)

    def action_delete(self):
        t, _ = self._selected()
        if not t:
            return

        def done(ok):
            if ok:
                self.app.ws_state.tasks.remove(t)
                self.app.ws_state.save_tasks()
                self.refresh_view()
        self.app.push_screen(PromptScreen(f"Delete #{t['id']} {t['title']}?", "", confirm_only=True), done)

    def action_incident(self):
        ws = self.app.ws_state
        if ws.incident:
            inc = ws.incident

            def end(ok):
                if ok:
                    lines = [[(f"{time.strftime('%H:%M:%S', time.localtime(ts))}  {txt}", "text")] for ts, txt in inc["timeline"]]
                    self.app.add_info(f"INCIDENT ENDED · {inc['title']} · {fmt_elapsed(time.time() - inc['start'])}",
                                      lines or [[("No events recorded.", "muted")]])
                    ws.incident = None
                    ws.save_tasks()
                    self.refresh_view()
            self.app.push_screen(PromptScreen(f"End incident '{inc['title']}'?", "The timeline is shown in chat (only you see it).", confirm_only=True), end)
            return

        def start(raw):
            if raw:
                p = parse_task_text(raw)
                ws.incident = {"title": p["title"] or raw, "lead": p["owner"] or ws.user, "start": time.time(), "timeline": []}
                ws.log_incident("incident started")
                self.refresh_view()
        self.app.push_screen(PromptScreen("Start incident mode", "title  [@lead]  — lead defaults to you"), start)

    def action_standup(self):
        self.app.standup_draft()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected):
        event.stop()
        self.action_edit()


# --------------------------------------------------------------------------- Setup
class SetupView(Vertical):
    def compose(self):
        yield Static("Setup", classes="view-head")
        yield OptionList(id="setup-list")
        yield hint("↑↓ choose · Enter change · settings are saved on this computer")

    def refresh_view(self):
        app, ws = self.app, self.app.ws_state
        s = ws.settings
        ol = self.query_one("#setup-list", OptionList)
        keep = ol.highlighted
        ol.clear_options()

        def sec(title):
            ol.add_option(Option(Text(title, style=f"bold {col('muted')}"), disabled=True))

        def row(oid, label, value):
            ol.add_option(Option(Text.assemble((f"{label:<22}", col("text")), (str(value), col("accent"))), id=oid))

        def info(label, value, color="faint"):
            ol.add_option(Option(Text.assemble((f"{label:<22}", col("text")), (str(value), col(color))), disabled=True))

        sec("KEYBINDINGS")
        info("palette", "Ctrl+P")
        info("search", "Ctrl+K")
        info("channels", "F3 or Ctrl+B")
        info("voice", "F8 or Ctrl+R")
        info("files", "F9 or Ctrl+F")
        info("views", "1-6 (outside the message box)")
        sec("APPEARANCE")
        row("theme", "theme", app.theme_name)
        row("density", "density", s["density"])
        sec("NOTIFICATIONS")
        row("alert_failed_jobs", "failed job alerts", "on" if s["alert_failed_jobs"] else "off")
        sec("SECURITY")
        for peer in sorted(app.keys):
            if peer == app.username:
                continue
            if peer in app.pending_keys:
                ol.add_option(Option(Text.assemble((f"{peer:<22}", col("text")), ("key changed · messages held", col("amber"))), id=f"peer:{peer}"))
            else:
                ol.add_option(Option(Text.assemble((f"{peer:<22}", col("text")), ("key known · F2 to verify", col("green"))), id=f"peer:{peer}"))
        sec("DEVELOPER")
        row("editor", "editor", s["editor"])
        row("test_cmd", "test command", s["test_cmd"] or "(not set)")
        row("lint_cmd", "lint command", s["lint_cmd"])
        row("relay_cmd", "relay command", s["relay_cmd"])
        row("mask_secrets", "mask secrets", "on" if s["mask_secrets"] else "off")
        row("ai_backend", "AI backend", s["ai_backend"])
        if keep is not None and keep < ol.option_count:
            ol.highlighted = keep

    def on_option_list_option_selected(self, event: OptionList.OptionSelected):
        event.stop()
        oid, app = event.option_id or "", self.app
        ws = app.ws_state
        s = ws.settings
        if oid == "theme":
            app.action_theme_picker()
        elif oid.startswith("peer:"):
            app.action_keys()
        elif oid in ("mask_secrets", "alert_failed_jobs"):
            s[oid] = not s[oid]
            self._saved()
        elif oid == "density":
            s["density"] = "compact" if s["density"] == "comfortable" else "comfortable"
            app.apply_density()
            self._saved()
        elif oid == "ai_backend":
            opts = ["local"] + (["gemini"] if os.environ.get("GEMINI_API_KEY") else []) + (["openai"] if os.environ.get("OPENAI_API_KEY") else [])
            s[oid] = opts[(opts.index(s[oid]) + 1) % len(opts)] if s[oid] in opts else "local"
            self._saved()
        elif oid in ("editor", "test_cmd", "lint_cmd", "relay_cmd"):
            def done(v, key=oid):
                if v is not None:
                    s[key] = v
                    self._saved()
            hints = {"editor": "e.g. code -g · or use {file} and {line}: vim +{line} {file}"}
            app.push_screen(PromptScreen(f"Set {oid.replace('_', ' ')}", hints.get(oid, "Runs in your project folder."), s[oid]), done)

    def _saved(self):
        self.app.ws_state.save_settings()
        self.refresh_view()


# --------------------------------------------------------------------------- CSS
VIEWS_CSS = """
#body { height: 1fr; }
NavRail { width: 14; height: 100%; background: $tc-panel; border-right: solid $tc-edge; padding: 1 0; }
.nav-btn { width: 100%; height: 1; margin-bottom: 1; text-align: left; content-align: left middle; border: none;
           padding: 0 1; background: transparent; color: $tc-muted; min-width: 4; }
.nav-btn:hover { background: $tc-accent 18%; color: $tc-text; }
.nav-btn.active { background: $tc-accent; color: $tc-bg; text-style: bold; }
#views { width: 1fr; height: 100%; }
#v-chat { height: 100%; }
TodayView, ReviewView, JobsView, TasksView, SetupView { height: 100%; background: $tc-bg; padding: 0 1; }
.view-head { height: 1; padding: 0 1; background: $tc-panel; margin-bottom: 1; }
.view-hint { dock: bottom; height: 1; color: $tc-muted; padding: 0 1; background: $tc-panel; }
.sec-title { color: $tc-muted; text-style: bold; padding: 0 1; height: 1; }
.panel { border: round $tc-edge; padding: 0 1; height: 100%; background: $tc-bg; }
.panel:focus { border: round $tc-accent; }
#today-grid { grid-size: 2 2; grid-gutter: 1; height: 1fr; margin-bottom: 1; }
#rv-body, #jobs-body { height: 1fr; margin-bottom: 1; }
#rv-left, #jobs-left { width: 34; border-right: solid $tc-edge; padding-right: 1; }
#rv-files, #jobs-list { height: 1fr; background: $tc-bg; border: none; }
#rv-reviewers, #jobs-recipes { height: auto; padding: 1; border-top: solid $tc-edge; }
#rv-right, #jobs-right { width: 1fr; padding-left: 1; }
#job-scroll { height: 1fr; background: $tc-code; border: round $tc-edge; padding: 0 1; }
#rv-diff { height: 1fr; background: $tc-code; border: round $tc-edge; }
#job-jump { height: 1; margin: 0 0 1 0; }
#rv-btns, #job-btns { height: 3; margin-top: 1; }
#rv-btns Button, #job-btns Button { margin-right: 1; min-width: 12; background: $tc-panel; color: $tc-text; border: none; }
#rv-approve { background: $tc-green; color: $tc-bg; text-style: bold; }
#job-rerun { background: $tc-accent; color: $tc-bg; text-style: bold; }
#incident-bar { height: 1; background: $tc-red 20%; color: $tc-text; padding: 0 1; margin-bottom: 1; display: none; }
#kanban { height: 1fr; }
.kcol { width: 1fr; height: 100%; border: round $tc-edge; margin-right: 1; background: $tc-bg; }
.kcol:focus { border: round $tc-accent; }
#standup-box { height: auto; border: round $tc-edge; padding: 0 1; margin: 1 0 2 0; }
#setup-list { height: 1fr; background: $tc-bg; border: round $tc-edge; margin-bottom: 1; }
.density-compact .b { margin-bottom: 0; }
"""
