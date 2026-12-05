import tempfile
import unittest
from datetime import date
from pathlib import Path

import views


class PureHelpers(unittest.TestCase):
    def test_mask_env_and_tokens(self):
        txt = "TERMCHAT_ADMIN_KEY=abc123\nTERMCHAT_DATA=/Users/x/.termchat\nAuthorization: Bearer abcdefghijklmnop1234\nsk-abcdefghijklmnopqrstu"
        out, n = views.mask_secrets(txt)
        self.assertEqual(n, 3)
        self.assertNotIn("abc123", out)
        self.assertIn("TERMCHAT_DATA=/Users/x/.termchat", out)
        self.assertNotIn("sk-abcdefghij", out)

    def test_mask_is_idempotent(self):
        once, _ = views.mask_secrets("API_TOKEN=hunter2")
        twice, n = views.mask_secrets(once)
        self.assertEqual(once, twice)
        self.assertEqual(n, 0)

    def test_find_locations(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "server.py"
            f.write_text("x\n")
            out = f'Traceback\n  File "{f}", line 214, in keepalive\nNameError: boom'
            self.assertEqual(views.find_locations(out), [(f, 214)])
            self.assertEqual(views.find_locations('File "nope.py", line 1'), [])

    def test_error_signature(self):
        self.assertEqual(views.error_signature("a\nNameError: x is not defined\n"), "NameError: x is not defined")
        self.assertEqual(views.error_signature("all good"), "")

    def test_parse_task_text(self):
        p = views.parse_task_text("fix relay @Ram due:today")
        self.assertEqual((p["title"], p["owner"], p["due"]), ("fix relay", "ram", date.today().isoformat()))

    def test_due_label_and_elapsed(self):
        self.assertEqual(views.due_label(date.today().isoformat()), "due today")
        self.assertEqual(views.due_label("2000-01-01"), "overdue")
        self.assertEqual(views.fmt_elapsed(18), "00:18")
        self.assertEqual(views.fmt_elapsed(3725), "1:02:05")

    def test_first_changed_line(self):
        self.assertEqual(views.first_changed_line("@@ -212,4 +214,5 @@ def f():"), 214)


PATCH = """diff --git a/server.py b/server.py
--- a/server.py
+++ b/server.py
@@ -212,4 +212,5 @@ async def keepalive(ws):
 async def keepalive(ws):
     while True:
-        await asyncio.sleep(45)
+        await asyncio.sleep(PING_SECONDS)
         await ws.ping()
"""


class ReviewLines(unittest.TestCase):
    def test_rows_have_real_line_numbers(self):
        rows = views.parse_diff_rows(PATCH)
        self.assertEqual(rows[0]["kind"], "hunk")
        d = next(r for r in rows if r["kind"] == "del")
        a = next(r for r in rows if r["kind"] == "add")
        self.assertEqual((d["old"], d["new"]), (214, None))
        self.assertEqual((a["old"], a["new"]), (None, 214))
        self.assertEqual(views.row_line(a), 214)

    def test_comment_is_code_block_with_line_number(self):
        rows = views.parse_diff_rows(PATCH)
        idx = next(i for i, r in enumerate(rows) if r["kind"] == "add")
        msg = views.comment_message("server.py", rows, idx, "where is PING_SECONDS defined?")
        self.assertIn("```python:212\n", msg)
        self.assertIn("server.py:212-215", msg)
        self.assertIn("→ line 214: where is PING_SECONDS defined?", msg)
        self.assertIn("sleep(PING_SECONDS)", msg)
        self.assertNotIn("sleep(45)", msg)

    def test_comment_on_removed_line_uses_old_numbers(self):
        rows = views.parse_diff_rows(PATCH)
        idx = next(i for i, r in enumerate(rows) if r["kind"] == "del")
        msg = views.comment_message("server.py", rows, idx, "why 45?")
        self.assertIn("sleep(45)", msg)
        self.assertIn("→ line 214:", msg)


class PythonFix(unittest.TestCase):
    def test_python_missing_uses_current_interpreter(self):
        import sys
        from unittest import mock
        with mock.patch("views.shutil.which", return_value=None):
            out = views.fix_python("python -m unittest")
        self.assertTrue(out.endswith(" -m unittest"))
        self.assertIn(sys.executable.replace("\\", ""), out.replace("'", "").replace("\\", ""))
        with mock.patch("views.shutil.which", return_value="/usr/bin/python"):
            self.assertEqual(views.fix_python("python -m unittest"), "python -m unittest")
        self.assertEqual(views.fix_python("ruff check ."), "ruff check .")


class WorkspaceState(unittest.TestCase):
    def test_tasks_persist_and_due(self):
        with tempfile.TemporaryDirectory() as d:
            old = views.IDENTITY_DIR
            views.IDENTITY_DIR = Path(d)
            try:
                ws = views.Workspace("aaradhya")
                t = ws.add_task("update README", due="2000-01-01")
                self.assertEqual(t["id"], 1)
                self.assertEqual(len(ws.due_for_me()), 1)
                ws.log_incident("ignored: no incident")
                ws.incident = {"title": "relay", "lead": "ram", "start": 0, "timeline": []}
                ws.log_incident("job test failed")
                ws.save_tasks()
                ws2 = views.Workspace("aaradhya")
                self.assertEqual(ws2.next_id, 2)
                self.assertEqual(len(ws2.incident["timeline"]), 1)
                self.assertEqual(ws2.tasks[0]["title"], "update README")
            finally:
                views.IDENTITY_DIR = old


if __name__ == "__main__":
    unittest.main()
