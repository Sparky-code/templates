"""shared/ops/heartbeat.sh, with a fake curl that records its arguments."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "shared/ops/heartbeat.sh"


@pytest.fixture
def run(tmp_path: Path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "curl.log"
    fake = bin_dir / "curl"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\nexit "${{FAKE_CURL_EXIT:-0}}"\n')
    fake.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()

    def go(*args: str, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str] | None]:
        base = {k: v for k, v in os.environ.items() if not k.startswith(("NTFY_", "DRY_RUN"))}
        base["PATH"] = f"{bin_dir}:{base['PATH']}"
        result = subprocess.run(
            [str(SCRIPT), *args], cwd=work, env={**base, **env}, capture_output=True, text=True
        )
        sent = log.read_text().splitlines() if log.exists() else None
        return result, sent

    go.work = work  # type: ignore[attr-defined]
    return go


def test_off_without_settings(run) -> None:
    result, sent = run("demo", NTFY_URL="https://ntfy.example/t")
    assert result.returncode == 0 and "off" in result.stdout and sent is None


def test_schedules_the_alert_under_a_fixed_sequence_id(run) -> None:
    result, sent = run("my job", NTFY_URL="https://ntfy.example/t/", NTFY_DEADMAN_AFTER="26h")
    assert result.returncode == 0, result.stderr
    assert sent is not None
    assert sent[-1] == "https://ntfy.example/t/my-job-deadman"
    assert "In: 26h" in sent and "Title: my job missed its schedule" in sent
    assert any(a.startswith("No my job run since ") for a in sent)


@pytest.mark.parametrize("how", ["flag", "env"])
def test_dry_run_only_logs(run, how: str) -> None:
    env = {"NTFY_URL": "https://ntfy.example/t", "NTFY_DEADMAN_AFTER": "26h"}
    args = ["--dry-run", "demo"] if how == "flag" else ["demo"]
    if how == "env":
        env["DRY_RUN"] = "true"
    result, sent = run(*args, **env)
    assert result.returncode == 0
    assert "dry run" in result.stdout and "nothing sent" in result.stdout
    assert sent is None


def test_reads_settings_from_dotenv(run) -> None:
    (run.work / ".env").write_text("NTFY_URL=https://ntfy.example/t\nNTFY_DEADMAN_AFTER=26h\n")
    result, sent = run("demo")
    assert result.returncode == 0 and sent is not None
    assert sent[-1] == "https://ntfy.example/t/demo-deadman"


def test_never_fails_the_run(run) -> None:
    result, _ = run(
        "demo", NTFY_URL="https://ntfy.example/t", NTFY_DEADMAN_AFTER="26h", FAKE_CURL_EXIT="22"
    )
    assert result.returncode == 0
    assert "could not re-arm" in result.stderr
