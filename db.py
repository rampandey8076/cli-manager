"""Zero-dependency SQLite persistence for TermChat server & client."""
import json
import sqlite3
from pathlib import Path


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


class ServerDB:
    """Persistent SQLite store for server keys, group history (text & voice), offline inbox, and reactions."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.conn = _connect(db_path)
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS keys (
                name TEXT PRIMARY KEY,
                pub TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS history (
                mid INTEGER PRIMARY KEY,
                raw TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS inbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipient TEXT NOT NULL,
                raw TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_inbox_recipient ON inbox(recipient);
            CREATE TABLE IF NOT EXISTS reactions (
                mid TEXT PRIMARY KEY,
                data TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass

    def load_all(self, legacy_json: Path | None = None) -> dict:
        cur = self.conn.cursor()
        meta = dict(cur.execute("SELECT k, v FROM meta").fetchall())
        keys = dict(cur.execute("SELECT name, pub FROM keys").fetchall())
        history = [r[0] for r in cur.execute("SELECT raw FROM history ORDER BY mid ASC").fetchall()]
        inbox: dict[str, list[str]] = {}
        for recip, raw in cur.execute("SELECT recipient, raw FROM inbox ORDER BY id ASC").fetchall():
            inbox.setdefault(recip, []).append(raw)
        reactions = {}
        for mid, data in cur.execute("SELECT mid, data FROM reactions").fetchall():
            try:
                reactions[mid] = json.loads(data)
            except ValueError:
                pass
        if not keys and not history and not meta and legacy_json and legacy_json.is_file():
            try:
                d = json.loads(legacy_json.read_text(encoding="utf-8"))
                keys = d.get("keys", {})
                history = d.get("history", [])
                inbox = d.get("inbox", {})
                reactions = d.get("reactions", {})
                next_mid = int(d.get("next", 1))
                pw_tag = str(d.get("pw_tag", ""))
                salt = str(d.get("salt", ""))
                self.save_all(keys, history, inbox, reactions, next_mid, pw_tag, salt)
                return {
                    "keys": keys,
                    "history": history,
                    "inbox": inbox,
                    "reactions": reactions,
                    "next": next_mid,
                    "pw_tag": pw_tag,
                    "salt": salt,
                }
            except Exception:
                pass
        return {
            "keys": keys,
            "history": history,
            "inbox": inbox,
            "reactions": reactions,
            "next": int(meta.get("next", 1)),
            "pw_tag": str(meta.get("pw_tag", "")),
            "salt": str(meta.get("salt", "")),
            "locked": meta.get("locked") == "1",
            "banned": json.loads(meta.get("banned", "[]")),
            "approved": json.loads(meta.get("approved", "[]")),
            "banned_keys": json.loads(meta.get("banned_keys", "{}")),
        }

    def save_all(
        self,
        keys: dict,
        history: list[str],
        inbox: dict,
        reactions: dict,
        next_mid: int,
        pw_tag: str,
        salt: str = "",
        locked: bool = False,
        banned: list[str] | None = None,
        approved: list[str] | None = None,
        banned_keys: dict | None = None,
    ):
        with self.conn:
            self.conn.execute("DELETE FROM meta")
            self.conn.executemany(
                "INSERT INTO meta(k, v) VALUES (?, ?)",
                [
                    ("next", str(next_mid)),
                    ("pw_tag", pw_tag),
                    ("salt", salt),
                    ("locked", "1" if locked else "0"),
                    ("banned", json.dumps(sorted(banned or []))),
                    ("approved", json.dumps(sorted(approved or []))),
                    ("banned_keys", json.dumps(banned_keys or {})),
                ],
            )
            self.conn.execute("DELETE FROM keys")
            self.conn.executemany("INSERT INTO keys(name, pub) VALUES (?, ?)", list(keys.items()))
            self.conn.execute("DELETE FROM history")
            hist_rows = []
            for idx, raw in enumerate(history):
                try:
                    mid = int(json.loads(raw).get("mid", idx + 1))
                except Exception:
                    mid = idx + 1
                hist_rows.append((mid, raw))
            self.conn.executemany("INSERT OR REPLACE INTO history(mid, raw) VALUES (?, ?)", hist_rows)
            self.conn.execute("DELETE FROM inbox")
            inbox_rows = [(recip, raw) for recip, lst in inbox.items() for raw in lst]
            self.conn.executemany("INSERT INTO inbox(recipient, raw) VALUES (?, ?)", inbox_rows)
            self.conn.execute("DELETE FROM reactions")
            self.conn.executemany(
                "INSERT INTO reactions(mid, data) VALUES (?, ?)",
                [(str(k), json.dumps(v)) for k, v in reactions.items() if v],
            )


class ClientDB:
    """Fast local SQLite history & settings store for ChatApp."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.conn = _connect(db_path)
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS items (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                raw TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS search_index (
                mid INTEGER PRIMARY KEY,
                kind TEXT NOT NULL,
                author TEXT NOT NULL,
                ts_str TEXT NOT NULL,
                scope TEXT NOT NULL,
                body TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_search_ts ON search_index(mid DESC);
            """
        )
        try:                      # FTS5 is missing from some SQLite builds: fall back to LIKE
            self.conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(author, scope, body)")
            self.conn.execute("DELETE FROM search_fts")
            self.conn.execute("INSERT INTO search_fts(rowid, author, scope, body) "
                              "SELECT mid, author, scope, body FROM search_index")
            self.fts = True
        except sqlite3.OperationalError:
            self.fts = False
        self.conn.commit()

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass

    def load_state(self, legacy_json: Path | None = None) -> dict:
        cur = self.conn.cursor()
        meta = dict(cur.execute("SELECT k, v FROM meta").fetchall())
        rows = cur.execute("SELECT raw FROM items ORDER BY seq ASC").fetchall()
        if not meta and not rows and legacy_json and legacy_json.is_file():
            try:
                return json.loads(legacy_json.read_text(encoding="utf-8"))
            except Exception:
                return {}
        out = {}
        if "theme" in meta:
            out["theme"] = meta["theme"]
        if "receipts" in meta:
            out["receipts"] = meta["receipts"] == "1"
        for field in ("keys", "reactions", "seen_by"):
            if field in meta:
                try:
                    out[field] = json.loads(meta[field])
                except ValueError:
                    pass
        items = []
        for (raw,) in rows:
            try:
                items.append(json.loads(raw))
            except ValueError:
                pass
        out["items"] = items
        return out

    def save_state(
        self,
        theme: str,
        receipts: bool,
        keys: dict,
        reactions: dict,
        seen_by: dict,
        items: list[dict],
        search_rows: list[tuple[int, str, str, str, str, str]] | None = None,
    ):
        with self.conn:
            self.conn.execute("DELETE FROM meta")
            self.conn.executemany(
                "INSERT INTO meta(k, v) VALUES (?, ?)",
                [
                    ("theme", theme),
                    ("receipts", "1" if receipts else "0"),
                    ("keys", json.dumps(keys)),
                    ("reactions", json.dumps({str(k): v for k, v in reactions.items() if v})),
                    ("seen_by", json.dumps({str(k): v for k, v in seen_by.items()})),
                ],
            )
            self.conn.execute("DELETE FROM items")
            self.conn.executemany(
                "INSERT INTO items(raw) VALUES (?)",
                [(json.dumps(s),) for s in items[-200:]],
            )
            if search_rows is not None:
                self.conn.executemany(
                    "INSERT OR REPLACE INTO search_index(mid, kind, author, ts_str, scope, body) VALUES (?, ?, ?, ?, ?, ?)",
                    search_rows,
                )
                if self.fts:
                    self.conn.executemany("DELETE FROM search_fts WHERE rowid = ?", [(r[0],) for r in search_rows])
                    self.conn.executemany(
                        "INSERT OR REPLACE INTO search_fts(rowid, author, scope, body) VALUES (?, ?, ?, ?)",
                        [(r[0], r[2], r[4], r[5]) for r in search_rows],
                    )

    def search_messages(self, query: str, limit: int = 40) -> list[tuple[int, str, str, str, str]]:
        terms = [t.strip().lower() for t in query.split() if t.strip()]
        sql = "SELECT mid, author, ts_str, scope, body FROM search_index"
        clauses: list = []
        params: list = []
        words = [t for t in terms if any(c.isalnum() for c in t)] if self.fts else []
        if words:      # full-text, matching word prefixes
            clauses.append("mid IN (SELECT rowid FROM search_fts WHERE search_fts MATCH ?)")
            params.append(" ".join('"' + t.replace('"', '""') + '"*' for t in words))
        for t in terms:      # FTS ignores punctuation, so check terms like @name literally too
            if t not in words or not t.isalnum():
                clauses.append("LOWER(author || ' ' || scope || ' ' || body) LIKE ?")
                params.append(f"%{t}%")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY mid DESC LIMIT ?"
        params.append(limit)
        return list(self.conn.execute(sql, params).fetchall())
