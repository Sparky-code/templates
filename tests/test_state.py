"""ops/state.sh: SQLite state kept on a git branch (against a local bare repo) or in R2
(against a local S3 stub)."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from conftest import ROOT, run

SCRIPT = ROOT / "shared/ops/state.sh"


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    run(["git", "init", "--quiet", "--bare", str(origin)], cwd=tmp_path)
    run(["git", "init", "--quiet", "-b", "main", str(work)], cwd=tmp_path)
    run(["git", "remote", "add", "origin", str(origin)], cwd=work)
    return work


def state(clone: Path, *args: str) -> str:
    env = dict(os.environ, GITHUB_RUN_ID="7")
    return run(["bash", str(SCRIPT), *args], cwd=clone, env=env)


def log(clone: Path) -> list[str]:
    out = run(["git", "log", "--format=%s", "origin/state"], cwd=clone)
    return out.splitlines()


def test_round_trip(clone: Path) -> None:
    db = clone / "data/app.db"
    assert "no state branch yet" in state(clone, "restore", "data/app.db")
    assert not db.exists()

    db.parent.mkdir()
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE seen (key TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO seen VALUES ('a')")
    conn.commit()
    conn.close()
    assert "saved" in state(clone, "save", "data/app.db")
    assert "state unchanged" in state(clone, "save", "data/app.db")

    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO seen VALUES ('b')")
    conn.commit()
    conn.close()
    state(clone, "save", "data/app.db")
    run(["git", "fetch", "--quiet", "origin", "state"], cwd=clone)
    assert log(clone) == ["chore(state): Update after run 7"] * 2

    db.unlink()
    assert "restored" in state(clone, "restore", "data/app.db")
    rows = sqlite3.connect(db).execute("SELECT key FROM seen ORDER BY key").fetchall()
    assert rows == [("a",), ("b",)]


def test_round_trip_keeps_user_version(clone: Path) -> None:
    # user_version records the applied migrations; losing it re-runs them all
    db = clone / "data/app.db"
    db.parent.mkdir()
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE seen (key TEXT PRIMARY KEY)")
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.close()
    state(clone, "save", "data/app.db")
    db.unlink()
    state(clone, "restore", "data/app.db")
    assert sqlite3.connect(db).execute("PRAGMA user_version").fetchone() == (3,)


def test_save_without_a_database_fails(clone: Path) -> None:
    result = subprocess.run(
        ["bash", str(SCRIPT), "save", "data/missing.db"], cwd=clone, capture_output=True
    )
    assert result.returncode == 1


# ---------------------------------------------------------------- R2 backend

R2_SCRIPT = ROOT / "shared/ops/state-r2.sh"


class _S3Stub(BaseHTTPRequestHandler):
    """Just enough of the S3 API for state-r2.sh: GET, PUT and PUT-copy on one bucket."""

    objects: dict[str, bytes]
    seen_auth: list[str]

    def log_message(self, *args: object) -> None:  # keep test output quiet
        pass

    def _reply(self, code: int, body: bytes = b"") -> None:
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.seen_auth.append(self.headers.get("Authorization", ""))
        if self.path in self.objects:
            self._reply(200, self.objects[self.path])
        else:
            self._reply(404, b"<Error><Code>NoSuchKey</Code></Error>")

    def do_PUT(self) -> None:
        self.seen_auth.append(self.headers.get("Authorization", ""))
        source = self.headers.get("x-amz-copy-source")
        if source:
            if source not in self.objects:
                self._reply(404, b"<Error><Code>NoSuchKey</Code></Error>")
                return
            self.objects[self.path] = self.objects[source]
        else:
            self.objects[self.path] = self.rfile.read(int(self.headers["Content-Length"]))
        self._reply(200)


@pytest.fixture
def r2(tmp_path: Path):
    handler = type("Handler", (_S3Stub,), {"objects": {}, "seen_auth": []})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = dict(
        os.environ,
        R2_ENDPOINT=f"http://127.0.0.1:{server.server_port}",
        R2_BUCKET="bucket",
        R2_ACCESS_KEY_ID="key-id",
        R2_SECRET_ACCESS_KEY="secret",
    )
    yield handler, env, tmp_path
    server.shutdown()


def r2_state(env: dict[str, str], cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(R2_SCRIPT), *args], cwd=cwd, env=env, capture_output=True, text=True
    )


def make_db(path: Path, *keys: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY)")
    conn.executemany("INSERT INTO seen VALUES (?)", [(k,) for k in keys])
    conn.commit()
    conn.close()


def keys_in(path: Path) -> list[str]:
    return [r[0] for r in sqlite3.connect(path).execute("SELECT key FROM seen ORDER BY key")]


def test_r2_round_trip_keeps_a_backup(r2) -> None:
    stub, env, cwd = r2
    db = cwd / "data/app.db"
    first = r2_state(env, cwd, "restore", "data/app.db")
    assert first.returncode == 0 and "starting with an empty database" in first.stderr
    assert "key from the default (R2_STATE_KEY is not set)" in first.stderr
    assert not db.exists()

    make_db(db, "a")
    assert "saved" in r2_state(env, cwd, "save", "data/app.db").stdout
    make_db(db, "b")
    assert "saved" in r2_state(env, cwd, "save", "data/app.db").stdout
    assert set(stub.objects) == {"/bucket/state.db.zst", "/bucket/backup/state.db.zst"}
    assert all(a.startswith("AWS4-HMAC-SHA256") for a in stub.seen_auth)  # SigV4-signed

    db.unlink()
    assert "restored" in r2_state(env, cwd, "restore", "data/app.db").stdout
    assert keys_in(db) == ["a", "b"]
    r2_state(env, cwd, "restore", "data/prev.db", "backup/state.db.zst")
    assert keys_in(cwd / "data/prev.db") == ["a"]  # the version before the last save


def test_r2_key_comes_from_the_environment(r2) -> None:
    stub, env, cwd = r2
    make_db(cwd / "app.db", "a")
    r2_state(dict(env, R2_STATE_KEY="my-job.db.zst"), cwd, "save", "app.db")
    assert "/bucket/my-job.db.zst" in stub.objects


def test_r2_missing_object_warns_with_the_key_source(r2) -> None:
    _, env, cwd = r2
    result = r2_state(dict(env, R2_STATE_KEY="typo.db.zst"), cwd, "restore", "app.db")
    assert result.returncode == 0 and "warning: no r2://bucket/typo.db.zst" in result.stderr
    assert "key from R2_STATE_KEY" in result.stderr and "check R2_STATE_KEY" in result.stderr


def test_r2_require_existing_refuses_to_start_empty(r2) -> None:
    _, env, cwd = r2
    result = r2_state(dict(env, STATE_REQUIRE_EXISTING="1"), cwd, "restore", "app.db")
    assert result.returncode == 1 and "not found" in result.stderr


def test_r2_restore_fails_on_errors_other_than_missing(r2) -> None:
    _, env, cwd = r2
    result = r2_state(dict(env, R2_ENDPOINT="http://127.0.0.1:9"), cwd, "restore", "app.db")
    assert result.returncode != 0  # unreachable endpoint: never start empty
    assert not (cwd / "app.db").exists()


def test_r2_refuses_to_upload_a_corrupt_database(r2) -> None:
    stub, env, cwd = r2
    make_db(cwd / "app.db", *[f"k{i:05}" * 20 for i in range(2000)])
    with open(cwd / "app.db", "r+b") as f:  # damage a page in the middle of the tree
        f.seek(4096 * 5 + 100)
        f.write(b"\xff" * 900)
    result = r2_state(env, cwd, "save", "app.db")
    assert result.returncode == 1 and "quick_check" in result.stderr
    assert stub.objects == {}


def test_r2_needs_its_settings(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("R2_")}
    result = subprocess.run(
        ["bash", str(R2_SCRIPT), "restore", "app.db"],
        cwd=tmp_path, env=env, capture_output=True, text=True,
    )  # fmt: skip
    assert result.returncode != 0 and "R2_ENDPOINT" in result.stderr
