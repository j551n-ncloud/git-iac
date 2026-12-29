"""Unit tests for the rendered restic-sqlite-dump and restic-backup-notify.

Render first: ansible-playbook -i ci-test, -c local tests/render_restic.yml
The scripts have fixed paths (/tmp/restic-ci/DATA, /etc/restic/notify.env,
/var/lib/restic-backup), so the tests run as root in a throwaway container
(the CI job). Elsewhere they are skipped.
"""
import http.server
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import unittest

RENDER = os.environ.get("RENDER_DIR", "/tmp/restic-ci/rendered")
DATA = "/tmp/restic-ci/DATA"
OUT = DATA + "/.sqlite-dumps"
DUMP = os.path.join(RENDER, "restic-sqlite-dump.py")
NOTIFY = os.path.join(RENDER, "restic-backup-notify.py")
IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


def make_db(path, rows, wal=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t (v TEXT)")
    con.executemany("INSERT INTO t VALUES (?)", [(r,) for r in rows])
    con.commit()
    return con


def rows(path):
    con = sqlite3.connect(path)
    try:
        return [r[0] for r in con.execute("SELECT v FROM t ORDER BY rowid")]
    finally:
        con.close()


@unittest.skipUnless(IS_ROOT and os.path.exists(DUMP), "needs root and the rendered scripts")
class SqliteDump(unittest.TestCase):
    def setUp(self):
        shutil.rmtree("/tmp/restic-ci/DATA", ignore_errors=True)
        os.makedirs(DATA)

    def run_dump(self, *excludes):
        return subprocess.run([sys.executable, DUMP, *excludes], capture_output=True, text=True)

    def test_copies_a_database(self):
        make_db(DATA + "/app/app.db", ["a", "b"]).close()
        r = self.run_dump()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1 copied, 0 failed", r.stdout)
        self.assertEqual(rows(OUT + DATA + "/app/app.db"), ["a", "b"])

    def test_copy_includes_wal_data_of_an_open_database(self):
        con = make_db(DATA + "/app/live.sqlite", ["x"], wal=True)
        con.execute("INSERT INTO t VALUES ('y')")
        con.commit()  # in the -wal file, not checkpointed while con is open
        try:
            r = self.run_dump()
        finally:
            con.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(rows(OUT + DATA + "/app/live.sqlite"), ["x", "y"])

    def test_skips_files_that_are_not_sqlite(self):
        os.makedirs(DATA + "/app")
        with open(DATA + "/app/notes.db", "w") as f:
            f.write("not a database")
        r = self.run_dump()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("0 copied", r.stdout)
        self.assertFalse(os.path.exists(OUT + DATA + "/app/notes.db"))

    def test_skips_excluded_paths(self):
        make_db(DATA + "/cache/c.db", ["c"]).close()
        make_db(DATA + "/keep/k.db", ["k"]).close()
        with tempfile.NamedTemporaryFile("w", suffix=".excl", delete=False) as f:
            f.write("# comment\n" + DATA + "/cache\n")
        try:
            r = self.run_dump(f.name, "/does/not/exist")
        finally:
            os.remove(f.name)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(OUT + DATA + "/cache/c.db"))
        self.assertTrue(os.path.exists(OUT + DATA + "/keep/k.db"))

    def test_removes_copies_of_deleted_databases(self):
        make_db(DATA + "/app/old.db", ["o"]).close()
        self.run_dump()
        os.remove(DATA + "/app/old.db")
        r = self.run_dump()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(OUT + DATA + "/app/old.db"))

    def test_a_damaged_header_fails_and_keeps_the_last_copy(self):
        make_db(DATA + "/app/a.db", ["a"]).close()
        self.run_dump()
        with open(DATA + "/app/a.db", "r+b") as f:
            f.write(b"\x00" * 100)
        r = self.run_dump()
        self.assertEqual(r.returncode, 1)
        self.assertIn("no longer a SQLite file", r.stderr)
        self.assertEqual(rows(OUT + DATA + "/app/a.db"), ["a"])

    def test_unreadable_file_and_folder_fail_and_keep_the_last_copies(self):
        # root reads everything, so the errors are injected
        make_db(DATA + "/app/a.db", ["a"]).close()
        make_db(DATA + "/dir/sub/b.db", ["b"]).close()
        make_db(DATA + "/gone/c.db", ["c"]).close()
        self.run_dump()
        shutil.rmtree(DATA + "/gone")
        wrapper = (
            "import builtins, os, runpy, sys\n"
            "o, s = builtins.open, os.scandir\n"
            "def bad(p): raise OSError(5, 'Input/output error', p)\n"
            f"builtins.open = lambda p, *a, **k: bad(p) if p == {DATA + '/app/a.db'!r} else o(p, *a, **k)\n"
            f"os.scandir = lambda p='.': bad(p) if p == {DATA + '/dir'!r} else s(p)\n"
            "sys.argv = sys.argv[1:]\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n")
        r = subprocess.run([sys.executable, "-c", wrapper, DUMP], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("0 copied, 2 failed", r.stdout)
        self.assertEqual(rows(OUT + DATA + "/app/a.db"), ["a"])
        self.assertEqual(rows(OUT + DATA + "/dir/sub/b.db"), ["b"])
        self.assertFalse(os.path.exists(OUT + DATA + "/gone/c.db"))

    def test_does_not_copy_its_own_output(self):
        make_db(DATA + "/app/a.db", ["a"]).close()
        self.run_dump()
        r = self.run_dump()
        self.assertIn("1 copied", r.stdout)
        self.assertFalse(os.path.exists(OUT + OUT))

    def test_a_broken_database_fails_and_leaves_no_temp_file(self):
        os.makedirs(DATA + "/app")
        with open(DATA + "/app/broken.db", "wb") as f:
            f.write(b"SQLite format 3\x00" + os.urandom(4096))
        make_db(DATA + "/app/good.db", ["g"]).close()
        r = self.run_dump()
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAILED", r.stderr)
        self.assertEqual(rows(OUT + DATA + "/app/good.db"), ["g"])
        self.assertFalse(os.path.exists(OUT + DATA + "/app/broken.db.tmp"))


class FakeGitLab(http.server.BaseHTTPRequestHandler):
    issues = []        # open issues the search returns
    requests = []      # (method, path, body)
    fail = False

    def _reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        FakeGitLab.requests.append((self.command, self.path, body))
        if FakeGitLab.fail:
            return self._reply(500, {"message": "boom"})
        if self.command == "GET":
            return self._reply(200, FakeGitLab.issues)
        return self._reply(201 if self.command == "POST" else 200, {"iid": 1})

    do_GET = do_POST = do_PUT = _handle

    def log_message(self, *a):
        pass


@unittest.skipUnless(IS_ROOT and os.path.exists(NOTIFY), "needs root and the rendered scripts")
class Notify(unittest.TestCase):
    TITLE = "Backup failed: ci-test"

    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.HTTPServer(("127.0.0.1", 0), FakeGitLab)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.bin = tempfile.mkdtemp()
        jc = os.path.join(cls.bin, "journalctl")
        with open(jc, "w") as f:
            f.write("#!/bin/sh\necho 'restic-backup: backup exit 1'\n")
        os.chmod(jc, os.stat(jc).st_mode | stat.S_IEXEC)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        shutil.rmtree(cls.bin)

    def setUp(self):
        FakeGitLab.issues, FakeGitLab.requests, FakeGitLab.fail = [], [], False
        os.makedirs("/etc/restic", exist_ok=True)
        with open("/etc/restic/notify.env", "w") as f:
            f.write(f"GITLAB_URL=http://127.0.0.1:{self.srv.server_port}/\n"
                    "GITLAB_PROJECT=group/infra\nGITLAB_TOKEN=test-token\n")
        os.makedirs("/var/lib/restic-backup", exist_ok=True)
        with open("/var/lib/restic-backup/status.json", "w") as f:
            json.dump({"rc": 1, "snapshot": {"id": "abc123"}}, f)

    def run_notify(self, mode):
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"])
        return subprocess.run([sys.executable, NOTIFY, mode], capture_output=True, text=True, env=env)

    def writes(self):
        return [(m, p, b) for m, p, b in FakeGitLab.requests if m != "GET"]

    def test_fail_opens_an_issue(self):
        r = self.run_notify("fail")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (method, path, body), = self.writes()
        self.assertEqual((method, path), ("POST", "/api/v4/projects/group%2Finfra/issues"))
        self.assertEqual(body["title"], self.TITLE)
        self.assertIn("snapshot abc123, rc 1", body["description"])
        self.assertIn("backup exit 1", body["description"])

    def test_fail_comments_on_the_open_issue(self):
        FakeGitLab.issues = [{"iid": 7, "title": self.TITLE}]
        self.run_notify("fail")
        (method, path, body), = self.writes()
        self.assertEqual((method, path), ("POST", "/api/v4/projects/group%2Finfra/issues/7/notes"))
        self.assertTrue(body["body"].startswith("Failed again."))

    def test_similar_title_is_not_the_same_issue(self):
        FakeGitLab.issues = [{"iid": 8, "title": self.TITLE + "2"}]
        self.run_notify("fail")
        (method, path, _), = self.writes()
        self.assertEqual(path, "/api/v4/projects/group%2Finfra/issues")

    def test_ok_comments_and_closes_the_open_issue(self):
        FakeGitLab.issues = [{"iid": 7, "title": self.TITLE}]
        self.run_notify("ok")
        w = self.writes()
        self.assertEqual([(m, p) for m, p, _ in w], [
            ("POST", "/api/v4/projects/group%2Finfra/issues/7/notes"),
            ("PUT", "/api/v4/projects/group%2Finfra/issues/7")])
        self.assertEqual(w[1][2], {"state_event": "close"})

    def test_ok_without_an_open_issue_writes_nothing(self):
        self.run_notify("ok")
        self.assertEqual(self.writes(), [])

    def test_without_notify_env_it_does_nothing(self):
        os.remove("/etc/restic/notify.env")
        r = self.run_notify("fail")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(FakeGitLab.requests, [])

    def test_a_gitlab_error_never_fails_the_backup(self):
        FakeGitLab.fail = True
        r = self.run_notify("fail")
        self.assertEqual(r.returncode, 0)
        self.assertIn("GitLab not reachable or refused", r.stdout)


if __name__ == "__main__":
    unittest.main()
