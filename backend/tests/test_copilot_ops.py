"""Test vận hành Ticket 12: CLI GC (khóa/nhật ký) và backup/restore mã hóa trong sandbox."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import psycopg
import pytest

from tests.support import FakeClock, drop_database, recreate_database, resolve_test_database, with_dbname
from traffic_law_chatbot import copilot_gc
from traffic_law_chatbot.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKUP_SCRIPT = REPO_ROOT / "deploy" / "backup-copilot-hdd.sh"


def _run_script(
    args: list[str], env: dict[str, str], cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    merged = dict(os.environ)
    merged.update(env)
    return subprocess.run(
        ["bash", str(BACKUP_SCRIPT), *args],
        env=merged,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )


def _sandbox_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Chép script sang sandbox riêng để REPO_ROOT/cwd không chạm worktree thật."""
    sandbox = tmp_path / "repo"
    (sandbox / "deploy").mkdir(parents=True)
    script = sandbox / "deploy" / BACKUP_SCRIPT.name
    shutil.copyfile(BACKUP_SCRIPT, script)
    (sandbox / "backend").symlink_to(REPO_ROOT / "backend")
    monkeypatch.setitem(globals(), "BACKUP_SCRIPT", script)
    return script


def test_daily_gc_uses_settings_and_shared_state_lock(tmp_path: Path, test_database_url: str,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPILOT_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("COPILOT_EVIDENCE_DIR", str(tmp_path / "unused"))
    assert copilot_gc.default_ops_lock_path() == tmp_path / "copilot-ops.lock"
    relative = Settings(_env_file=None, copilot_evidence_dir=Path("./.dev-stack/copilot-evidence"))
    assert relative.resolved_copilot_evidence_dir() == BACKUP_SCRIPT.parents[1] / ".dev-stack/copilot-evidence"
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    orphan = evidence / ("a" * 64 + ".txt")
    orphan.write_bytes(b"old")
    os.utime(orphan, (1, 1))
    with psycopg.connect(test_database_url) as conn:
        conn.execute(
            "INSERT INTO copilot_cases (source_kind, schedule_key, status, closed_at) "
            "VALUES ('schedule', 'expired', 'closed', now() - interval '91 days')"
        )
    settings = Settings(database_url=test_database_url, copilot_evidence_dir=evidence)
    summary = asyncio.run(copilot_gc.run_daily_gc(settings=settings))
    assert summary["status"] == "ok"
    assert summary["scanned"]["expired_cases"] == 1
    assert summary["deleted"]["orphan_files"] == 1 and not orphan.exists()


def test_gc_skips_when_ops_lock_busy(tmp_path: Path) -> None:
    lock_path = tmp_path / "state" / "copilot-ops.lock"
    log_path = tmp_path / "state" / "gc-runs.jsonl"
    called = False

    def runner(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("không được gọi runner khi khóa bận")

    with copilot_gc.ops_lock(lock_path):
        summary = asyncio.run(
            copilot_gc.run_daily_gc(
                runner=runner,
                log_path=log_path,
                lock_path=lock_path,
            )
        )

    assert called is False
    assert summary["status"] == "skipped_lock"
    assert summary["skipped"] == {"lock_busy": 1}
    assert summary["rerun"] == copilot_gc.RERUN_COMMAND
    assert copilot_gc.summary_exit_code(summary) == copilot_gc.EXIT_SKIPPED_LOCK
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    logged = json.loads(lines[0])
    assert logged["status"] == "skipped_lock"
    assert log_path.stat().st_mode & 0o777 == 0o600


def test_gc_runs_runner_and_logs_counts(
    tmp_path: Path, test_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    log_path = tmp_path / "state" / "gc-runs.jsonl"
    lock_path = tmp_path / "state" / "copilot-ops.lock"
    monkeypatch.setenv("COPILOT_EVIDENCE_DIR", str(evidence_dir))
    clock = FakeClock()
    captured: dict[str, object] = {}

    async def runner(pool, *, now, evidence_dir: Path):
        captured["now"] = now
        captured["evidence_dir"] = evidence_dir
        return {
            "deleted": {"cases": 2, "steps": 5, "files": 3},
            "skipped": {"locked_files": 1},
            "scanned": {"expired_cases": 2},
            "errors": [],
        }

    summary = asyncio.run(
        copilot_gc.run_daily_gc(
            runner=runner,
            log_path=log_path,
            lock_path=lock_path,
            clock=clock,
            settings=Settings(database_url=test_database_url),
        )
    )

    assert summary["status"] == "ok"
    assert summary["deleted"] == {"cases": 2, "steps": 5, "files": 3}
    assert summary["skipped"] == {"locked_files": 1}
    assert summary["scanned"] == {"expired_cases": 2}
    assert summary["errors"] == []
    assert copilot_gc.summary_exit_code(summary) == copilot_gc.EXIT_OK
    assert captured == {"now": clock.now(), "evidence_dir": evidence_dir}
    logged = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
    assert logged["deleted"] == summary["deleted"]
    assert logged["scanned"] == summary["scanned"]
    assert logged["status"] == "ok"


def test_gc_reports_runner_error_without_leaking_dsn(
    tmp_path: Path, test_database_url: str
) -> None:
    log_path = tmp_path / "state" / "gc-runs.jsonl"
    lock_path = tmp_path / "state" / "copilot-ops.lock"

    async def runner(_pool, *, now, evidence_dir):
        raise RuntimeError(f"lỗi giả lập cho {test_database_url} tại {evidence_dir}")

    summary = asyncio.run(
        copilot_gc.run_daily_gc(
            runner=runner,
            log_path=log_path,
            lock_path=lock_path,
            settings=Settings(database_url=test_database_url),
        )
    )

    assert summary["status"] == "error"
    assert copilot_gc.summary_exit_code(summary) == copilot_gc.EXIT_ERROR
    assert len(summary["errors"]) == 1
    assert "<DATABASE_URL>" in summary["errors"][0]
    assert test_database_url not in summary["errors"][0]
    assert json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])["status"] == "error"


def test_check_flags_overdue_backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _sandbox_script(tmp_path, monkeypatch)
    (script.parents[1] / ".env").write_text("COPILOT_BACKUP_RPO_HOURS='12' # hours\n", encoding="utf-8")
    monkeypatch.delenv("COPILOT_BACKUP_RPO_HOURS", raising=False)
    snapshot = tmp_path / "backups" / "20260101T000000Z"
    snapshot.mkdir(parents=True)
    (snapshot / "manifest.json").write_text(
        json.dumps({"created_at_epoch": int(time.time()) - 13 * 3600}),
        encoding="utf-8",
    )
    result = _run_script(
        ["check"],
        {"COPILOT_BACKUP_ROOT": str(tmp_path / "backups")},
    )
    assert result.returncode == 1
    assert "CẢNH BÁO LỠ LỊCH" in result.stdout


def test_backup_root_tilde_expands_to_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _sandbox_script(tmp_path, monkeypatch)
    home = tmp_path / "home"
    snapshot = home / "backups" / "20260101T000000Z"
    snapshot.mkdir(parents=True)
    (snapshot / "manifest.json").write_text(
        json.dumps({"created_at_epoch": int(time.time())}),
        encoding="utf-8",
    )
    result = _run_script(["check"], {"HOME": str(home), "COPILOT_BACKUP_ROOT": "~/backups"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK: snapshot mới nhất 20260101T000000Z" in result.stdout
    assert not (script.parents[1] / "~").exists()
    assert not (REPO_ROOT / "~").exists()


def _require_backup_tooling(test_database_url: str) -> None:
    missing = [
        tool
        for tool in ("bash", "gpg", "pg_dump", "pg_restore", "psql", "createdb", "dropdb")
        if shutil.which(tool) is None
    ]
    if missing:
        pytest.skip(f"thiếu công cụ backup/restore: {', '.join(missing)}")
    version = subprocess.run(
        ["pg_dump", "--version"], capture_output=True, text=True, timeout=15, check=False
    ).stdout
    match = re.search(r"(\d+)\.", version)
    with psycopg.connect(test_database_url) as conn:
        row = conn.execute("SHOW server_version_num").fetchone()
    server_major = int(row[0]) // 10000 if row else 0
    if match is None or int(match.group(1)) < server_major:
        pytest.skip(f"pg_dump không tương thích server PostgreSQL {server_major}: {version.strip()}")


def test_backup_verify_and_restore_rehearse_in_sandbox(
    tmp_path: Path, test_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _require_backup_tooling(test_database_url)
    script = _sandbox_script(tmp_path, monkeypatch)
    sandbox_root = script.parents[1]
    home = tmp_path / "home"
    home.mkdir()
    _, admin_dsn, base_db = resolve_test_database()
    ops_db = f"{base_db}_copilot_ops"
    recreate_database(admin_dsn, ops_db)
    ops_db_url = with_dbname(test_database_url, ops_db)
    evidence_dir = home / "evidence"
    evidence_dir.mkdir()
    snapshot_text = "bằng chứng kiểm thử ticket 12\n"
    original_name = "seed-evidence.txt"
    seed = evidence_dir / original_name
    seed.write_text(snapshot_text, encoding="utf-8")
    sha = hashlib.sha256(seed.read_bytes()).hexdigest()
    seed.rename(evidence_dir / f"{sha}.txt")
    try:
        with psycopg.connect(ops_db_url) as conn:
            conn.execute("CREATE TABLE copilot_approvals (id integer PRIMARY KEY)")
            conn.execute(
                "CREATE TABLE copilot_evidences ("
                "id integer PRIMARY KEY, sha256 text, storage_relpath text)"
            )
            conn.execute(
                "CREATE TABLE copilot_approval_evidences (approval_id integer NOT NULL, evidence_id integer NOT NULL)"
            )
            conn.execute("INSERT INTO copilot_approvals VALUES (1)")
            conn.execute(
                "INSERT INTO copilot_evidences VALUES (1, %s, %s)",
                (sha, f"{sha}.txt"),
            )
            conn.execute("INSERT INTO copilot_evidences VALUES (2, NULL, NULL)")
            conn.execute("INSERT INTO copilot_approval_evidences VALUES (1, 1), (1, 2)")
            conn.commit()

        key_file = home / "recovery.key"
        key_file.write_text("khoa-kiem-thu-ngoai-git-0123456789abcdef\n", encoding="utf-8")
        key_file.chmod(0o600)
        backup_root = home / "hdd"
        work_dir = home / "work"
        state_dir = home / "state"
        report_dir = home / "reports"
        report_path = tmp_path / "report.json"
        env = {
            "HOME": str(home),
            "DATABASE_URL": ops_db_url,
            "COPILOT_BACKUP_ROOT": "~/hdd",
            "COPILOT_BACKUP_KEY_FILE": "~/recovery.key",
            "COPILOT_EVIDENCE_DIR": "~/evidence",
            "COPILOT_BACKUP_WORK_DIR": "~/work",
            "COPILOT_STATE_DIR": "~/state",
            "COPILOT_OPS_LOCK": "~/state/copilot-ops.lock",
            "COPILOT_BACKUP_REPORT_DIR": "~/reports",
        }

        backup = _run_script(["backup"], env)
        assert backup.returncode == 0, backup.stderr
        assert key_file.read_text(encoding="utf-8").strip() not in (backup.stdout + backup.stderr)
        snapshots = [p for p in backup_root.iterdir() if p.is_dir() and not p.name.startswith(".")]
        assert len(snapshots) == 1
        snapshot = snapshots[0]
        for name in ("postgresql.dump.gpg", "evidence.tar.gpg", "manifest.json", "SHA256SUMS"):
            assert (snapshot / name).is_file()
        for encrypted_name in ("postgresql.dump.gpg", "evidence.tar.gpg"):
            assert snapshot_text.encode() not in (snapshot / encrypted_name).read_bytes()

        verify = _run_script(["verify", snapshot.name], env)
        assert verify.returncode == 0, verify.stderr
        check = _run_script(["check"], env)
        assert check.returncode == 0, check.stdout + check.stderr

        rehearsal = _run_script(["restore-rehearse", snapshot.name, "--report", str(report_path)], env)
        assert rehearsal.returncode == 0, rehearsal.stderr
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert report["status"] == "pass"
        assert report["approval_evidence_total"] == 2
        assert report["approval_evidence_without_snapshot"] == 1
        assert report["approval_evidence_verified"] == 1
        assert report["match_percent"] == 100.0
        assert report["mismatches"] == []
        assert report["rto_ok"] is True
        assert report["rpo_ok"] is True
        assert not list(work_dir.glob("copilot-backup-*"))

        assert backup_root.is_dir() and work_dir.is_dir() and state_dir.is_dir()
        default_rehearsal = _run_script(["restore-rehearse", snapshot.name], env)
        assert default_rehearsal.returncode == 0, default_rehearsal.stderr
        reports = sorted(report_dir.glob(f"restore-{snapshot.name}-*.json"))
        assert len(reports) == 1
        assert json.loads(reports[0].read_text(encoding="utf-8"))["status"] == "pass"

        tilde_report = _run_script(
            ["restore-rehearse", snapshot.name, "--report", "~/custom-rehearsal.json"],
            env,
            cwd=sandbox_root,
        )
        assert tilde_report.returncode == 0, tilde_report.stderr
        tilde_report_path = home / "custom-rehearsal.json"
        assert json.loads(tilde_report_path.read_text(encoding="utf-8"))["status"] == "pass"
        assert not (sandbox_root / "~").exists()
        assert not (home / "~").exists()
        assert not (REPO_ROOT / "~").exists()

        (snapshot / "evidence.tar.gpg").write_bytes(b"tampered")
        tampered = _run_script(["verify", snapshot.name], env)
        assert tampered.returncode != 0
    finally:
        drop_database(admin_dsn, ops_db)
