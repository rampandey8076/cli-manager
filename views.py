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
         ("jobs", "Testing"), ("tasks", "Tasks"), ("setup", "Setup")]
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


def collect_diff(base: str = "HEAD") -> dict:
    """Changes vs `base` (HEAD for working tree, or main...HEAD for PR/branch): files with +/- counts and patches."""
    info = {"files": [], "patches": {}, "branch": "-", "commit": "", "base": base}
    proj = detect_project()
    info["branch"], info["commit"] = proj["branch"], proj["commit"]
    stat = git("diff", base, "--numstat")
    for ln in stat.splitlines()[:40]:
        parts = ln.split("\t")
        if len(parts) == 3:
            a = int(parts[0]) if parts[0].isdigit() else 0
            d = int(parts[1]) if parts[1].isdigit() else 0
            info["files"].append((parts[2], a, d))
            info["patches"][parts[2]] = git("diff", base, "--no-color", "-U3", "--", parts[2])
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


def comment_for_file_line(path: str, line_no: int, text: str, end_line: int | None = None, context: int = 2) -> str:
    """Format a review comment for a file line or line range (e.g. 1..10) as a chat code block."""
    p = Path(path)
    lang = LANG_BY_EXT.get(p.suffix.lower(), "text")
    lines: list[str] = []
    if p.is_file():
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
    if lines:
        start = max(1, min(line_no, len(lines)))
        if end_line is not None and end_line >= start:
            lo = start
            hi = min(len(lines), end_line)
            label = f"lines {lo}-{hi}" if hi != lo else f"line {lo}"
        else:
            lo = max(1, start - context)
            hi = min(len(lines), start + context)
            label = f"line {start}"
        body = "\n".join(lines[lo - 1: hi])
        span = f"{path}:{lo}-{hi}" if hi != lo else f"{path}:{lo}"
        return f"💬 {span} · {lang}\n```{lang}:{lo}\n{body}\n```\n→ {label}: {text}"
    if end_line is not None and end_line >= line_no:
        return f"💬 {path}:{line_no}-{end_line} · {lang}\n→ lines {line_no}-{end_line}: {text}"
    return f"💬 {path}:{line_no} · {lang}\n→ line {line_no}: {text}"


def first_changed_line(patch: str) -> int:
    m = re.search(r"^@@ -\d+(?:,\d+)? \+(\d+)", patch, re.M)
    return int(m.group(1)) if m else 1


USER_PALETTE = [
    ("Cyan", "#38bdf8"),
    ("Emerald", "#34d399"),
    ("Amber", "#fbbf24"),
    ("Violet", "#a78bfa"),
    ("Rose", "#fb7185"),
    ("Sky", "#60a5fa"),
    ("Lime", "#a3e635"),
    ("Orange", "#fb923c"),
]


def user_color_for(user: str, kind: str = "task", custom: dict | None = None) -> str:
    """Return custom chat/task color for a contributor, or a deterministic distinct color."""
    key = (user or "").strip().lower()
    if custom and isinstance(custom.get(key), dict) and custom[key].get(kind):
        return custom[key][kind]
    palette = T.get("users") or [c for _, c in USER_PALETTE]
    if not key:
        return palette[0]
    offset = 1 if kind == "task" else 0
    return palette[(sum(map(ord, key)) + offset) % len(palette)]


def _blend_hex(fg_hex: str, bg_hex: str, factor: float = 0.22) -> str:
    """Blend two #rrggbb hex colors for readable background color-coding."""
    try:
        fg = tuple(int(fg_hex.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
        bg = tuple(int(bg_hex.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
        r, g, b = (int(bg[i] + (fg[i] - bg[i]) * factor) for i in range(3))
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:
        return bg_hex


def _contrast_fg(hex_col: str) -> str:
    """Return high-contrast dark or light foreground hex for a given background color."""
    try:
        r, g, b = (int(hex_col.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
        lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
        return "#0b1018" if lum > 0.55 else "#ffffff"
    except Exception:
        return "#ffffff"


def detect_project_languages(root: Path | None = None) -> list[str]:
    """Detect programming languages used in the current project directory."""
    base = root or Path.cwd()
    langs: list[str] = []
    skip = {".git", "venv", ".venv", "node_modules", "__pycache__", "dist", "build", ".idea"}
    exts: set[str] = set()
    try:
        for p in base.iterdir():
            if p.name in skip:
                continue
            if p.is_file():
                exts.add(p.suffix.lower())
            elif p.is_dir():
                for sub in list(p.iterdir())[:40]:
                    if sub.is_file():
                        exts.add(sub.suffix.lower())
    except OSError:
        pass
    if ".py" in exts or (base / "pyproject.toml").exists() or (base / "requirements.txt").exists():
        langs.append("Python")
    if ".js" in exts or ".ts" in exts or (base / "package.json").exists():
        langs.append("JavaScript")
    if ".java" in exts or (base / "pom.xml").exists() or (base / "build.gradle").exists():
        langs.append("Java")
    if ".go" in exts or (base / "go.mod").exists():
        langs.append("Go")
    if ".rs" in exts or (base / "Cargo.toml").exists():
        langs.append("Rust")
    return langs or ["Unknown"]


def detect_test_suites(root: Path | None = None) -> list[dict]:
    """Detect available Python, Java, and JavaScript test commands in the project."""
    base = root or Path.cwd()
    suites: list[dict] = []

    # Python
    py_files = (base / "tests").exists() or any(base.glob("test_*.py")) or any(base.glob("*_test.py"))
    has_pytest = (base / "pytest.ini").exists() or (base / "conftest.py").exists()
    if not has_pytest and (base / "pyproject.toml").exists():
        try:
            has_pytest = "pytest" in (base / "pyproject.toml").read_text(encoding="utf-8", errors="ignore").lower()
        except OSError:
            pass
    if has_pytest:
        suites.append({"lang": "python", "label": "Python (pytest)", "cmd": f"{shlex.quote(sys.executable)} -m pytest -q"})
    elif py_files:
        target = "-s tests -v" if (base / "tests").is_dir() else "-v"
        suites.append({"lang": "python", "label": "Python (unittest)", "cmd": f"{shlex.quote(sys.executable)} -m unittest discover {target}"})

    # Java
    if (base / "pom.xml").exists():
        suites.append({"lang": "java", "label": "Java (Maven)", "cmd": "mvn test"})
    elif (base / "build.gradle").exists() or (base / "build.gradle.kts").exists():
        gradle = "./gradlew" if (base / "gradlew").exists() else "gradle"
        suites.append({"lang": "java", "label": "Java (Gradle)", "cmd": f"{gradle} test"})
    else:
        java_tests = list(base.glob("*Test.java")) + list(base.glob("src/test/**/*.java"))
        if java_tests:
            files = " ".join(shlex.quote(str(p.relative_to(base))) for p in java_tests[:10])
            suites.append({"lang": "java", "label": "Java (javac)", "cmd": f"javac {files}"})

    # JavaScript
    pkg_json = base / "package.json"
    if pkg_json.exists():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8", errors="ignore"))
            scripts = pkg.get("scripts") or {}
            if "test" in scripts and "no test specified" not in str(scripts["test"]).lower():
                suites.append({"lang": "javascript", "label": "JavaScript (npm test)", "cmd": "npm test"})
        except Exception:
            pass
    if not any(s["lang"] == "javascript" for s in suites):
        js_tests = (
            list(base.glob("*.test.js"))
            + list(base.glob("*.spec.js"))
            + list(base.glob("*.test.mjs"))
            + list(base.glob("tests/*.test.js"))
        )
        if js_tests:
            files = " ".join(shlex.quote(str(p.relative_to(base))) for p in js_tests[:20])
            suites.append({"lang": "javascript", "label": "JavaScript (node --test)", "cmd": f"node --test {files}"})

    return suites


def summarize_test_output(lang: str, output: str, exit_code: int | None) -> dict:
    """Parse test runner output into passed/failed/skipped counts and overall status."""
    passed = failed = skipped = 0
    if exit_code is None:
        return {"passed": 0, "failed": 0, "skipped": 0, "all_passed": False, "summary": "● Running tests…"}

    # unittest: "Ran 41 tests in 18.8s" + "OK" or "FAILED (failures=1, errors=2)"
    m_uni = re.search(r"Ran\s+(\d+)\s+tests?\s+in\s+[\d.]+s", output)
    if m_uni:
        total = int(m_uni.group(1))
        m_fail = re.search(r"failures=(\d+)", output)
        m_err = re.search(r"errors=(\d+)", output)
        m_skip = re.search(r"skipped=(\d+)", output)
        failed = (int(m_fail.group(1)) if m_fail else 0) + (int(m_err.group(1)) if m_err else 0)
        skipped = int(m_skip.group(1)) if m_skip else 0
        passed = max(0, total - failed - skipped)
    else:
        # pytest / jest / vitest / node --test / maven
        m_mvn = re.search(r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+)(?:,\s*Skipped:\s*(\d+))?", output)
        if m_mvn:
            total = int(m_mvn.group(1))
            failed = int(m_mvn.group(2)) + int(m_mvn.group(3))
            skipped = int(m_mvn.group(4) or 0)
            passed = max(0, total - failed - skipped)
        else:
            m_p = re.search(r"(\d+)\s+passed", output, re.I) or re.search(r"(?:^|\s)pass\s+(\d+)", output, re.M | re.I)
            m_f = re.search(r"(\d+)\s+failed", output, re.I) or re.search(r"(?:^|\s)fail\s+(\d+)", output, re.M | re.I)
            m_s = re.search(r"(\d+)\s+skipped", output, re.I)
            if m_p:
                passed = int(m_p.group(1))
            if m_f:
                failed = int(m_f.group(1))
            if m_s:
                skipped = int(m_s.group(1))

    all_ok = (exit_code == 0) and (failed == 0)
    counts = []
    if passed:
        counts.append(f"{passed} passed")
    if failed:
        counts.append(f"{failed} failed")
    if skipped:
        counts.append(f"{skipped} skipped")
    detail = ", ".join(counts) if counts else (f"exit {exit_code}")
    prefix = "✔ ALL TESTS PASSED" if all_ok else "✖ TESTS FAILED"
    return {"passed": passed, "failed": failed, "skipped": skipped, "all_passed": all_ok, "summary": f"{prefix} ({detail})"}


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
                         "ai_backend": "local", "user_colors": {}}
        self.settings = {**self.defaults, **self._load("workspace_settings.json", {})}
        safe = re.sub(r"[^a-z0-9_-]", "_", user.lower())
        self._tasks_file = f"workspace_tasks_{safe}.json"
        data = self._load(self._tasks_file, {})
        self.tasks: list[dict] = data.get("items", [])
        self._merge_project_task_file()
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
        dot_task = Path.cwd() / ".task"
        if dot_task.exists():
            try:
                dot_task.write_text(json.dumps({"items": self.tasks}, indent=2), encoding="utf-8")
            except OSError:
                pass

    def _merge_project_task_file(self):
        """Load shared tasks from project-local `.task` (JSON or `@owner | title` lines) if present."""
        dot_task = Path.cwd() / ".task"
        if not dot_task.is_file():
            return
        try:
            raw = dot_task.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            return
        if not raw:
            return
        seen = {(t.get("owner", ""), t.get("title", "")) for t in self.tasks}
        next_id = 1 + max([t.get("id", 0) for t in self.tasks] or [0])
        if raw.startswith("{") or raw.startswith("["):
            try:
                parsed = json.loads(raw)
                items = parsed.get("items", []) if isinstance(parsed, dict) else parsed
                for it in items:
                    if isinstance(it, dict) and it.get("title"):
                        key = (it.get("owner", self.user), it["title"])
                        if key not in seen:
                            seen.add(key)
                            self.tasks.append({
                                "id": int(it.get("id") or next_id),
                                "title": str(it["title"]),
                                "owner": str(it.get("owner") or self.user).lower(),
                                "due": str(it.get("due") or ""),
                                "col": int(it.get("col", 0)),
                                "thread": str(it.get("thread") or ""),
                            })
                            next_id += 1
                return
            except Exception:
                pass
        for ln in raw.splitlines():
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            p = parse_task_text(ln)
            if p["title"]:
                owner = (p["owner"] or self.user).lower()
                if (owner, p["title"]) not in seen:
                    seen.add((owner, p["title"]))
                    self.tasks.append({"id": next_id, "title": p["title"], "owner": owner,
                                       "due": p["due"], "col": 0, "thread": ""})
                    next_id += 1

    def get_user_color(self, user: str, kind: str = "task") -> str:
        return user_color_for(user, kind, self.settings.get("user_colors"))

    def set_user_color(self, user: str, chat_color: str = "", task_color: str = ""):
        key = (user or self.user).strip().lower()
        colors = dict(self.settings.get("user_colors") or {})
        entry = dict(colors.get(key) or {})
        if chat_color:
            entry["chat"] = chat_color
        if task_color:
            entry["task"] = task_color
        colors[key] = entry
        self.settings["user_colors"] = colors
        self.save_settings()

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


class ColorAssignScreen(ModalScreen):
    """Assign custom Chat Box and Task Box colors for yourself or any contributor."""
    BINDINGS = [Binding("escape", "cancel", "Close")]
    CSS = """
    ColorAssignScreen { align: center middle; background: black 70%; }
    #col-card { width: 64; max-width: 94%; height: auto; padding: 1 2; background: $tc-panel; border: round $tc-accent; }
    #col-title { text-style: bold; color: $tc-accent; margin-bottom: 1; }
    #col-user, #col-chat, #col-task { margin-bottom: 1; background: $tc-bg; color: $tc-text; border: round $tc-edge; }
    #col-swatches { height: 3; margin-bottom: 1; }
    .col-swatch { min-width: 7; width: auto; height: 3; margin-right: 1; border: none;
                  border-top: tall #ffffff 25%; border-bottom: tall #000000 40%; text-style: bold; }
    #col-mode { height: 3; margin-bottom: 1; background: #1f2226; color: $tc-text; border: none;
                border-top: tall #ffffff 18%; border-bottom: tall #000000 40%; text-style: bold; }
    #col-btns { height: 3; }
    #col-btns Button { margin-right: 1; min-width: 14; height: 3; border: none;
                      border-top: tall #ffffff 18%; border-bottom: tall #000000 40%;
                      background: #1f2226; color: $tc-text; text-style: bold; }
    #col-btns Button:hover { background: #2c3138; }
    #col-save { background: #0178d4; color: #ffffff; border-top: tall #60b8ff; border-bottom: tall #004578; }
    #col-save:hover { background: #1a88e0; }
    """

    def __init__(self, target_user: str, chat_hex: str, task_hex: str):
        super().__init__()
        self.target_user = target_user
        self.chat_hex = chat_hex
        self.task_hex = task_hex
        self.active_target = "chat"

    def compose(self):
        with Vertical(id="col-card"):
            yield Static("🎨 ASSIGN CHAT & TASK BACKGROUND COLORS", id="col-title")
            yield Static("Contributor username:", classes="sec-title")
            yield Input(value=self.target_user, placeholder="username", id="col-user")
            yield Button("Swatch Target: Chat Background (click to switch)", id="col-mode", compact=True)
            with Horizontal(id="col-swatches"):
                for idx, (name, hx) in enumerate(USER_PALETTE):
                    btn = Button(name, id=f"sw-{idx}", classes="col-swatch", compact=True)
                    btn.styles.background = hx
                    btn.styles.color = _contrast_fg(hx)
                    yield btn
            yield Static("Chat background color (hex, e.g. #38bdf8):", classes="sec-title")
            yield Input(value=self.chat_hex, placeholder="#38bdf8", id="col-chat")
            yield Static("Task background color (hex, e.g. #34d399):", classes="sec-title")
            yield Input(value=self.task_hex, placeholder="#34d399", id="col-task")
            with Horizontal(id="col-btns"):
                yield Button("Save Colors", id="col-save", variant="primary")
                yield Button("Cancel", id="col-cancel")

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        bid = event.button.id or ""
        if bid == "col-mode":
            self.active_target = "task" if self.active_target == "chat" else "chat"
            lbl = "Chat Background" if self.active_target == "chat" else "Task Background"
            self.query_one("#col-mode", Button).label = f"Swatch Target: {lbl} (click to switch)"
        elif bid.startswith("sw-"):
            _, hx = USER_PALETTE[int(bid[3:])]
            target_id = "#col-chat" if self.active_target == "chat" else "#col-task"
            self.query_one(target_id, Input).value = hx
        elif bid == "col-save":
            user = self.query_one("#col-user", Input).value.strip().lstrip("@").lower() or self.target_user
            chat_c = self.query_one("#col-chat", Input).value.strip()
            task_c = self.query_one("#col-task", Input).value.strip()
            self.dismiss((user, chat_c, task_c))
        else:
            self.dismiss(None)

    def action_cancel(self):
        self.dismiss(None)


class ReviewLineScreen(ModalScreen):
    """Pick a file + line number and send a code review comment directly to chat."""
    BINDINGS = [Binding("escape", "cancel", "Cancel")]
    CSS = """
    ReviewLineScreen { align: center middle; background: black 70%; }
    #rvl-card { width: 72; max-width: 94%; height: auto; padding: 1 2; background: $tc-panel; border: round $tc-accent; }
    #rvl-title { text-style: bold; color: $tc-accent; margin-bottom: 1; }
    #rvl-file, #rvl-line, #rvl-end, #rvl-msg { margin-bottom: 1; background: $tc-bg; color: $tc-text; border: round $tc-edge; }
    #rvl-range { height: auto; margin-bottom: 0; }
    .rvl-col { width: 1fr; margin-right: 1; }
    #rvl-btns { height: 3; }
    #rvl-btns Button { margin-right: 1; min-width: 14; height: 3; border: none;
                       border-top: tall #ffffff 18%; border-bottom: tall #000000 40%;
                       background: #1f2226; color: $tc-text; text-style: bold; }
    #rvl-btns Button:hover { background: #2c3138; }
    #rvl-send { background: #0178d4; color: #ffffff; border-top: tall #60b8ff; border-bottom: tall #004578; }
    #rvl-send:hover { background: #1a88e0; }
    """

    def __init__(self, path: str, line_no: int = 1, end_line: int | None = None):
        super().__init__()
        self.path = path
        self.line_no = line_no
        self.end_line = end_line

    def compose(self):
        with Vertical(id="rvl-card"):
            yield Static("💬 REVIEW LINE / RANGE → SEND TO CHAT", id="rvl-title")
            yield Static("File path:", classes="sec-title")
            yield Input(value=self.path, placeholder="e.g. ui_client.py", id="rvl-file")
            with Horizontal(id="rvl-range"):
                with Vertical(classes="rvl-col"):
                    yield Static("From line (or range e.g. 1-10):", classes="sec-title")
                    yield Input(value=str(self.line_no), placeholder="1", id="rvl-line")
                with Vertical(classes="rvl-col"):
                    yield Static("To line (optional):", classes="sec-title")
                    yield Input(value=str(self.end_line) if self.end_line else "", placeholder="10", id="rvl-end")
            yield Static("Review comment:", classes="sec-title")
            yield Input(placeholder="What should change or be checked on these lines?", id="rvl-msg")
            with Horizontal(id="rvl-btns"):
                yield Button("Send to Chat", id="rvl-send", variant="primary")
                yield Button("Cancel", id="rvl-cancel")

    def on_mount(self):
        self.query_one("#rvl-msg", Input).focus()

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        if event.button.id == "rvl-send":
            self._submit()
        else:
            self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        self._submit()

    def _submit(self):
        path = self.query_one("#rvl-file", Input).value.strip()
        raw_start = self.query_one("#rvl-line", Input).value.strip()
        raw_end = self.query_one("#rvl-end", Input).value.strip()
        msg = self.query_one("#rvl-msg", Input).value.strip()
        m_range = re.match(r"^(\d+)\s*[-:]\s*(\d+)$", raw_start)
        if m_range:
            start_no, end_no = int(m_range.group(1)), int(m_range.group(2))
        elif raw_start.isdigit():
            start_no = int(raw_start)
            if raw_end:
                if not raw_end.isdigit() or int(raw_end) < start_no:
                    self.app.notify("End line must be >= start line.", severity="warning")
                    return
                end_no = int(raw_end)
            else:
                end_no = None
        else:
            self.app.notify("Enter a valid start line (e.g. 1) or range (e.g. 1-10).", severity="warning")
            return
        if not path or start_no < 1:
            self.app.notify("Enter a valid file path and positive line number.", severity="warning")
            return
        if not msg:
            self.app.notify("Enter a review comment.", severity="warning")
            self.query_one("#rvl-msg", Input).focus()
            return
        self.dismiss((path, start_no, end_no, msg))

    def action_cancel(self):
        self.dismiss(None)


class TestSetupScreen(ModalScreen):
    """Ask which programming language is used and how the project should be tested (e.g. npm run test)."""
    BINDINGS = [Binding("escape", "cancel", "Cancel")]
    CSS = """
    TestSetupScreen { align: center middle; background: black 70%; }
    #ts-card { width: 76; max-width: 94%; height: auto; padding: 1 2; background: $tc-panel; border: round $tc-accent; }
    #ts-title { text-style: bold; color: $tc-accent; margin-bottom: 1; }
    #ts-detected { color: $tc-muted; margin-bottom: 1; }
    #ts-langs { height: 3; margin-bottom: 1; }
    .ts-lang { min-width: 12; width: auto; height: 3; margin-right: 1; border: none;
               border-top: tall #ffffff 18%; border-bottom: tall #000000 40%;
               background: #1f2226; color: $tc-text; text-style: bold; }
    .ts-lang.active { background: #0178d4; color: #ffffff; border-top: tall #60b8ff; border-bottom: tall #004578; }
    #ts-cmd { margin-bottom: 1; background: $tc-bg; color: $tc-text; border: round $tc-edge; }
    #ts-btns { height: 3; }
    #ts-btns Button { margin-right: 1; min-width: 14; height: 3; border: none;
                      border-top: tall #ffffff 18%; border-bottom: tall #000000 40%;
                      background: #1f2226; color: $tc-text; text-style: bold; }
    #ts-btns Button:hover { background: #2c3138; }
    #ts-run { background: #0178d4; color: #ffffff; border-top: tall #60b8ff; border-bottom: tall #004578; }
    #ts-run:hover { background: #1a88e0; }
    """
    PRESETS = {
        "python": "python -m unittest discover -s tests -v",
        "javascript": "npm run test",
        "java": "mvn test",
        "go": "go test ./...",
    }

    def __init__(self, detected_langs: list[str], current_cmd: str = ""):
        super().__init__()
        self.detected_langs = detected_langs
        self.selected_lang = (detected_langs[0].lower() if detected_langs and detected_langs[0].lower() in self.PRESETS else "python")
        self.current_cmd = current_cmd or self.PRESETS.get(self.selected_lang, "npm run test")

    def compose(self):
        with Vertical(id="ts-card"):
            yield Static("🧪 CONFIGURE PROJECT TESTING", id="ts-title")
            yield Static(f"Detected in project: {', '.join(self.detected_langs)}", id="ts-detected")
            yield Static("Which programming language do you use in this project?", classes="sec-title")
            with Horizontal(id="ts-langs"):
                for key, label in (("python", "Python"), ("javascript", "JavaScript"), ("java", "Java"), ("go", "Go")):
                    cls = "ts-lang active" if key == self.selected_lang else "ts-lang"
                    yield Button(label, id=f"tsl-{key}", classes=cls, compact=True)
            yield Static("How should it be tested? (e.g. `npm run test`, `pytest`, `mvn test`)", classes="sec-title")
            yield Input(value=self.current_cmd, placeholder="npm run test", id="ts-cmd")
            with Horizontal(id="ts-btns"):
                yield Button("Save & Run Tests", id="ts-run", variant="primary")
                yield Button("Cancel", id="ts-cancel")

    def on_mount(self):
        self.query_one("#ts-cmd", Input).focus()

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        bid = event.button.id or ""
        if bid.startswith("tsl-"):
            lang = bid[4:]
            self.selected_lang = lang
            for k in ("python", "javascript", "java", "go"):
                self.query_one(f"#tsl-{k}", Button).set_classes("ts-lang active" if k == lang else "ts-lang")
            self.query_one("#ts-cmd", Input).value = self.PRESETS.get(lang, "")
        elif bid == "ts-run":
            self._submit()
        else:
            self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        self._submit()

    def _submit(self):
        cmd = self.query_one("#ts-cmd", Input).value.strip()
        if not cmd:
            self.app.notify("Enter a test command (e.g. npm run test).", severity="warning")
            return
        self.dismiss((self.selected_lang, cmd))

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
                Binding("b", "toggle_base", "Toggle base"),
                Binding("o", "open_editor", "Open in editor"), Binding("right_square_bracket", "next_file", "Next"),
                Binding("left_square_bracket", "prev_file", "Prev")]

    def __init__(self, **kw):
        super().__init__(**kw)
        self.current: str | None = None
        self.rows: list[dict] = []
        self.diff_base: str = "HEAD"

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
                    yield Button("m Review Line → Chat", id="rv-line", compact=True)
                    yield Button("b Base: HEAD", id="rv-base", compact=True)
                    yield Button("q Request changes", id="rv-changes", compact=True)
                    yield Button("y Copy patch", id="rv-copy", compact=True)
        yield hint("Enter open file · ↑↓ pick a line · m comment on that line · ] next file · [ previous · o open in editor")

    async def refresh_view(self):
        ws = self.app.ws_state
        ws.diff = await asyncio.to_thread(collect_diff, self.diff_base)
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
            self.query_one("#rv-head", Static).update(head_text(f"No changes vs {self.diff_base}", ws.diff["branch"]))
            self.rows = []
            dl = self.query_one("#rv-diff", OptionList)
            dl.clear_options()
            dl.add_option(Option(Text("Nothing to review. Edit something, or press b to switch Base (HEAD / Branch).", style=col("muted")), disabled=True))
        self.render_reviewers()

    def render_reviewers(self):
        ws = self.app.ws_state
        rv_txt = Text()
        rv_txt.append("REVIEWERS & ACTIVITY\n", style=f"bold {col('muted')}")
        rv_txt.append(f"● you · {ws.review_state}", style=col("text"))
        if self.current:
            rv_txt.append(f" · {self.current}", style=col("faint"))
        rv_txt.append("\n")
        for peer, info in sorted(getattr(self.app, "peer_reviews", {}).items()):
            f_lbl = f" · reviewing {info['file']}" if info.get("file") else ""
            st_lbl = info.get("state") or "active"
            p_col = ws.get_user_color(peer, "chat")
            rv_txt.append("● ", style=f"bold {p_col}")
            rv_txt.append(f"{peer} · {st_lbl}{f_lbl}\n", style=col("text"))
        self.query_one("#rv-reviewers", Static).update(rv_txt)

    def show_file(self, path: str):
        ws = self.app.ws_state
        self.current = path
        patch = ws.diff["patches"].get(path, "")
        self.query_one("#rv-head", Static).update(head_text(path, f"{ws.diff['branch']} @ {ws.diff['commit']} · base {self.diff_base}"))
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
        self.render_reviewers()
        if hasattr(self.app, "sync_review_to_room"):
            self.app.sync_review_to_room(path, ws.review_state)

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

    def action_review_line(self):
        idx = self._cursor_row()
        default_path = self.current or ""
        default_line = (row_line(self.rows[idx]) if idx is not None else None) or 1

        def done(res):
            if not res:
                return
            path, start_no, end_no, text = res
            if path == self.current and (end_no is None or end_no == start_no):
                matched = next((i for i, r in enumerate(self.rows) if row_line(r) == start_no), None)
                if matched is not None:
                    self.app.post_to_room(comment_message(path, self.rows, matched, text))
                    return
            self.app.post_to_room(comment_for_file_line(path, start_no, text, end_line=end_no))

        self.app.push_screen(ReviewLineScreen(default_path, default_line), done)

    def action_toggle_base(self):
        if self.diff_base == "HEAD":
            has_origin_main = bool(git("rev-parse", "--verify", "origin/main").strip())
            self.diff_base = "origin/main...HEAD" if has_origin_main else "main...HEAD"
            self.query_one("#rv-base", Button).label = "b Base: Branch"
        else:
            self.diff_base = "HEAD"
            self.query_one("#rv-base", Button).label = "b Base: HEAD"
        self.run_worker(self.refresh_view(), exclusive=True, group="rv")

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        {"rv-approve": self.action_approve, "rv-line": self.action_review_line,
         "rv-base": self.action_toggle_base, "rv-changes": self.action_changes,
         "rv-copy": self.action_copy_patch}.get(event.button.id or "", lambda: None)()


# --------------------------------------------------------------------------- Jobs
class JobsView(Vertical):
    BINDINGS = [Binding("r", "rerun", "Rerun"), Binding("t", "configure_test", "Set test cmd"),
                Binding("s", "share", "Share"), Binding("i", "ask_ai", "Ask AI"),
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
                yield Static("Testing · Language & Runner", classes="sec-title")
                yield Static(id="jobs-langs")
                yield Button("⚙ Set Language / Test Cmd…", id="test-configure", compact=True)
                yield OptionList(id="jobs-list")
                yield Static(id="jobs-recipes")
            with Vertical(id="jobs-right"):
                yield Static(id="job-head", classes="view-head")
                with Horizontal(id="test-lang-bar"):
                    yield Button("▶ All Tests", id="test-all", compact=True)
                yield Static(id="job-summary")
                with VerticalScroll(id="job-scroll"):
                    yield Static(id="job-out")
                yield Static(id="job-jump")
                with Horizontal(id="job-btns"):
                    yield Button("r Rerun", id="job-rerun", compact=True)
                    yield Button("s Share…", id="job-share", compact=True)
                    yield Button("i Ask AI…", id="job-ai", compact=True)
        yield hint("▶ Run All / Python / Java / JS · r rerun · s share · x stop · f errors · n next error · F5 test")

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
        langs = detect_project_languages()
        self.query_one("#jobs-langs", Static).update(Text.assemble(
            ("Languages: ", f"bold {col('muted')}"), (", ".join(langs), f"bold {col('accent')}")))
        self.query_one("#jobs-recipes", Static).update(Text.assemble(
            ("SAVED RECIPES\n", f"bold {col('muted')}"),
            (f"F5 test  {s['test_cmd'] or '(not set)'}\n", col("text")),
            (f"F6 lint  {s['lint_cmd'] or '(not set)'}\n", col("text")),
            (f"F7 relay {s['relay_cmd'] or '(not set)'}", col("text"))))
        head, out, jump = self.query_one("#job-head", Static), self.query_one("#job-out", Static), self.query_one("#job-jump", Static)
        summary_w = self.query_one("#job-summary", Static)
        if not job:
            head.update(head_text("No test runs yet", "click Python / Java / JS / All Tests or press F5"))
            summary_w.update(Text("Ready to verify Python, Java, and JavaScript test suites.", style=col("faint")))
            out.update("")
            jump.update("")
            return
        code = "" if job["code"] is None else f" · exit {job['code']}"
        head.update(head_text(job["cmd"], f"{job['status']}{code}"))
        s_info = summarize_test_output(job.get("name", ""), "\n".join(job["out"]), job["code"])
        s_col = col("amber") if job["code"] is None else (col("green") if s_info["all_passed"] else col("red"))
        summary_w.update(Text(s_info["summary"], style=f"bold {s_col}"))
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

    def run_all_tests(self):
        suites = detect_test_suites()
        if not suites:
            cmd = self.app.ws_state.settings.get("test_cmd")
            if cmd:
                self.start_job("test", cmd)
            else:
                self.app.notify("No Python, Java, or JavaScript test suite detected.", severity="warning")
            return
        for s in suites:
            self.start_job(s["label"], s["cmd"])

    def action_configure_test(self):
        langs = detect_project_languages()
        cur = self.app.ws_state.settings.get("test_cmd", "")

        def done(res):
            if not res:
                return
            lang, cmd = res
            self.app.ws_state.settings["test_cmd"] = cmd
            self.app.ws_state.save_settings()
            self.start_job(f"{lang}-test", cmd)

        self.app.push_screen(TestSetupScreen(langs, cur), done)

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        bid = event.button.id or ""
        if bid == "test-configure":
            self.action_configure_test()
        elif bid == "test-all":
            self.run_all_tests()
        else:
            {"job-rerun": self.action_rerun, "job-share": self.action_share, "job-ai": self.action_ask_ai}.get(bid, lambda: None)()


# --------------------------------------------------------------------------- Tasks
COLS = ["TODO", "DOING", "DONE"]


class TasksView(Vertical):
    BINDINGS = [Binding("n", "new", "New"), Binding("left", "move(-1)", "Move left", show=False),
                Binding("right", "move(1)", "Move right", show=False), Binding("a", "assign", "Assign"),
                Binding("c", "colors", "Colors"), Binding("d", "delete", "Delete"),
                Binding("i", "incident", "Incident mode"), Binding("s", "standup", "Standup draft")]

    def compose(self):
        yield Static(id="incident-bar")
        with Horizontal(id="kanban"):
            for i, name in enumerate(COLS):
                yield OptionList(id=f"col-{i}", classes="kcol")
        yield Static(id="standup-box")
        yield hint("n new · ← → move · a assign · c colors (chat/task) · d delete · Enter edit · s standup · syncs .task")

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
                owner = t.get("owner", "") or ws.user
                owner_col = ws.get_user_color(owner, "task")
                bg_tint = _blend_hex(owner_col, col("bg", "#0d1117"), 0.34)
                badge_fg = _contrast_fg(owner_col)
                due_txt = due_label(t.get("due", ""))
                label = Text.assemble(
                    (f" {owner} ", f"bold {badge_fg} on {owner_col}"),
                    (f" #{t['id']} {t['title']} ", f"bold {col('text')} on {bg_tint}"),
                )
                if due_txt:
                    label.append(f"\n {due_txt} ", style=f"{col('faint')} on {bg_tint}")
                if t.get("thread"):
                    label.append(f"\n from {t['thread']} ", style=f"{col('accent')} on {bg_tint}")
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
                    self.app.sync_tasks_to_room()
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
                self.app.sync_tasks_to_room()
                self.refresh_view(t["id"])

    def action_assign(self):
        t, _ = self._selected()
        if not t:
            return

        def done(name):
            if name:
                t["owner"] = name.lstrip("@").lower()
                self.app.ws_state.save_tasks()
                self.app.sync_tasks_to_room()
                self.refresh_view(t["id"])
        self.app.push_screen(PromptScreen(f"Assign #{t['id']}", f"People online: {', '.join(sorted(self.app.online)) or 'nobody'}", t.get("owner", "")), done)

    def action_colors(self):
        self.app.action_assign_colors()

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
#jobs-langs { height: auto; padding: 0 1; margin-bottom: 1; }
#test-configure { width: 100%; height: 3; margin-bottom: 1; background: #0178d4; color: #ffffff;
                  border: none; border-top: tall #60b8ff; border-bottom: tall #004578; text-style: bold; }
#test-configure:hover { background: #1a88e0; }
#rv-files, #jobs-list { height: 1fr; background: $tc-bg; border: none; }
#rv-reviewers, #jobs-recipes { height: auto; padding: 1; border-top: solid $tc-edge; }
#rv-right, #jobs-right { width: 1fr; padding-left: 1; }
#job-scroll { height: 1fr; background: $tc-code; border: round $tc-edge; padding: 0 1; }
#test-lang-bar { height: 3; margin-bottom: 1; }
#test-lang-bar Button { margin-right: 1; min-width: 11; height: 3; background: #1f2226; color: $tc-text;
                        border: none; border-top: tall #ffffff 18%; border-bottom: tall #000000 40%; text-style: bold; }
#test-lang-bar Button:hover { background: #0178d4; color: #ffffff; border-top: tall #60b8ff; border-bottom: tall #004578; }
#job-summary { height: 1; padding: 0 1; margin-bottom: 1; }
#rv-diff { height: 1fr; background: $tc-code; border: round $tc-edge; }
#job-jump { height: 1; margin: 0 0 1 0; }
#rv-btns, #job-btns { height: 3; margin-top: 1; }
#rv-btns Button, #job-btns Button { margin-right: 1; min-width: 12; height: 3; background: #1f2226; color: $tc-text;
                                    border: none; border-top: tall #ffffff 18%; border-bottom: tall #000000 40%; text-style: bold; }
#rv-btns Button:hover, #job-btns Button:hover { background: #2c3138; }
#rv-approve, #job-rerun { background: #0178d4; color: #ffffff; border-top: tall #60b8ff; border-bottom: tall #004578; }
#rv-approve:hover, #job-rerun:hover { background: #1a88e0; }
#incident-bar { height: 1; background: $tc-red 20%; color: $tc-text; padding: 0 1; margin-bottom: 1; display: none; }
#kanban { height: 1fr; }
.kcol { width: 1fr; height: 100%; border: round $tc-edge; margin-right: 1; background: $tc-bg; }
.kcol:focus { border: round $tc-accent; }
#standup-box { height: auto; border: round $tc-edge; padding: 0 1; margin: 1 0 2 0; }
#setup-list { height: 1fr; background: $tc-bg; border: round $tc-edge; margin-bottom: 1; }
#sh-btns Button, #ai-btns Button { height: 3; background: #1f2226; color: $tc-text; border: none;
                                   border-top: tall #ffffff 18%; border-bottom: tall #000000 40%; text-style: bold; }
#sh-btns Button:hover, #ai-btns Button:hover { background: #2c3138; }
#sh-send, #ai-go { background: #0178d4; color: #ffffff; border-top: tall #60b8ff; border-bottom: tall #004578; }
#sh-send:hover, #ai-go:hover { background: #1a88e0; }
.density-compact .b { margin-bottom: 0; }
"""
