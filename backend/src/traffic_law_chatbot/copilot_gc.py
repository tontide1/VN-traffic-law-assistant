"""Điểm chạy GC hằng ngày cho Admin Copilot (Ticket 12).

Chỉ điều phối khóa tiến trình, gọi hàm GC/dọn tệp của Ticket 01 và ghi nhật ký JSON.
Toàn bộ logic xóa dữ liệu và đối soát tệp nằm ở `traffic_law_chatbot.db.copilot_evidence`.
"""

from __future__ import annotations

import argparse
import dataclasses
import fcntl
import inspect
import json
import os
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.db.pool import create_pool
from traffic_law_chatbot.security.clock import Clock, SystemClock

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_EVIDENCE_DIR = REPO_ROOT / ".dev-stack" / "copilot-evidence"
RERUN_COMMAND = "cd backend && uv run python -m traffic_law_chatbot.copilot_gc"
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_SKIPPED_LOCK = 3
LOCK_POLL_SECONDS = 0.2
ERROR_MAX_CHARS = 500

GcRunner = Callable[..., Awaitable[Mapping[str, Any]] | Mapping[str, Any]]


class OpsLockBusy(RuntimeError):
    """Sao lưu/khôi phục hoặc một lượt GC khác đang giữ khóa vận hành."""


class GcBackendUnavailable(RuntimeError):
    """Ticket 01 chưa cung cấp điểm vào GC dùng chung."""


def _state_home() -> Path:
    configured = os.environ.get("XDG_STATE_HOME", "").strip()
    if configured:
        return Path(configured)
    return Path.home() / ".local" / "state"


def default_ops_lock_path() -> Path:
    configured = _dotenv_value("COPILOT_OPS_LOCK")
    if configured:
        return Path(configured)
    return _state_home() / "vn-traffic-law-assistant" / "copilot-ops.lock"


def default_state_dir() -> Path:
    configured = _dotenv_value("COPILOT_STATE_DIR")
    if configured:
        return Path(configured)
    return _state_home() / "vn-traffic-law-assistant"


def default_gc_log_path() -> Path:
    configured = _dotenv_value("COPILOT_GC_LOG")
    if configured:
        return Path(configured)
    return default_state_dir() / "gc-runs.jsonl"


def resolve_evidence_dir() -> Path:
    configured = _dotenv_value("COPILOT_EVIDENCE_DIR")
    if configured:
        return Path(configured)
    return DEFAULT_EVIDENCE_DIR


def _dotenv_value(name: str) -> str:
    """Đọc một khóa từ môi trường; nếu thiếu thì đọc `.env` ở gốc repo (không in giá trị)."""
    value = os.environ.get(name, "").strip()
    if value:
        return value
    env_file = REPO_ROOT / ".env"
    try:
        lines = env_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    prefix = f"{name}="
    for raw_line in lines:
        line = raw_line.strip()
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if not line.startswith(prefix):
            continue
        candidate = line[len(prefix) :].strip()
        if len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in "\"'":
            candidate = candidate[1:-1]
        return candidate.strip()
    return ""


@contextmanager
def ops_lock(path: Path, *, wait_seconds: float = 0.0):
    """Khóa loại trừ với `deploy/backup-copilot-hdd.sh` qua cùng tệp `flock`."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    with suppress(OSError):
        os.fchmod(fd, 0o600)
    deadline = time.monotonic() + max(0.0, wait_seconds)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise OpsLockBusy(str(path)) from exc
                time.sleep(LOCK_POLL_SECONDS)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


async def _default_gc_runner(
    pool: AsyncConnectionPool,
    *,
    now: datetime,
    evidence_dir: Path,
) -> Mapping[str, Any]:
    """Gọi hai hàm GC/đối soát của Ticket 01 và gộp báo cáo (không tự viết lại logic xóa)."""
    module_name = "traffic_law_chatbot.db.copilot_evidence"
    try:
        module = __import__(
            module_name,
            fromlist=["purge_expired_cases", "reconcile_orphan_files"],
        )
    except ImportError as exc:
        raise GcBackendUnavailable(f"không nạp được {module_name}: {exc}") from exc
    purge = getattr(module, "purge_expired_cases", None)
    reconcile = getattr(module, "reconcile_orphan_files", None)
    if not callable(purge) or not callable(reconcile):
        raise GcBackendUnavailable(
            f"{module_name} phải cung cấp purge_expired_cases và reconcile_orphan_files (Ticket 01)"
        )
    purge_report = purge(pool, evidence_dir=evidence_dir, now=now)
    if inspect.isawaitable(purge_report):
        purge_report = await purge_report
    reconcile_report = reconcile(pool, evidence_dir=evidence_dir, now=now)
    if inspect.isawaitable(reconcile_report):
        reconcile_report = await reconcile_report
    return {
        "deleted": {
            "evidences": int(getattr(purge_report, "deleted_evidences", 0)),
            "files": len(getattr(purge_report, "deleted_files", ())),
            "orphan_files": len(getattr(reconcile_report, "deleted", ())),
        },
        "skipped": {
            "orphan_kept": len(getattr(reconcile_report, "kept", ())),
        },
        "scanned": {
            "expired_cases": len(getattr(purge_report, "expired_case_ids", ())),
        },
        "errors": [
            *[str(item) for item in getattr(purge_report, "errors", ())],
            *[str(item) for item in getattr(reconcile_report, "errors", ())],
        ],
    }


def _normalize_gc_result(result: Any) -> tuple[dict[str, int], dict[str, int], dict[str, int], list[str]]:
    if isinstance(result, Mapping):
        data = dict(result)
    elif dataclasses.is_dataclass(result) and not isinstance(result, type):
        data = dataclasses.asdict(result)
    elif callable(getattr(result, "as_dict", None)):
        data = dict(result.as_dict())
    else:
        raise TypeError(f"kết quả GC phải là mapping/dataclass, nhận {type(result).__name__}")

    deleted = _count_mapping(data.get("deleted"), "deleted")
    skipped = _count_mapping(data.get("skipped"), "skipped")
    scanned = _count_mapping(data.get("scanned"), "scanned")
    raw_errors = data.get("errors") or []
    if isinstance(raw_errors, str):
        raw_errors = [raw_errors]
    errors = [str(item)[:ERROR_MAX_CHARS] for item in raw_errors]
    return deleted, skipped, scanned, errors


def _count_mapping(raw: Any, field: str) -> dict[str, int]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise TypeError(f"trường {field} của kết quả GC phải là mapping")
    counts: dict[str, int] = {}
    for key, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{field}.{key} phải là số nguyên")
        counts[str(key)] = value
    return counts


def _sanitize_error(exc: BaseException, settings: Settings | None) -> str:
    message = f"{type(exc).__name__}: {exc}"
    if settings is not None and settings.database_url:
        message = message.replace(settings.database_url, "<DATABASE_URL>")
    return message[:ERROR_MAX_CHARS]


def _append_log(path: Path, summary: Mapping[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    line = (json.dumps(summary, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    with suppress(OSError):
        os.fchmod(fd, 0o600)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def _summary(
    *,
    status: str,
    started_at: datetime,
    started_monotonic: float,
    deleted: dict[str, int] | None = None,
    skipped: dict[str, int] | None = None,
    scanned: dict[str, int] | None = None,
    errors: list[str] | None = None,
) -> dict[str, Any]:
    finished = datetime.now(UTC)
    return {
        "status": status,
        "started_at": started_at.isoformat(),
        "finished_at": finished.isoformat(),
        "duration_ms": int((time.monotonic() - started_monotonic) * 1000),
        "deleted": deleted or {},
        "skipped": skipped or {},
        "scanned": scanned or {},
        "errors": errors or [],
        "rerun": RERUN_COMMAND,
    }


async def _run_gc_locked(
    *,
    runner: GcRunner | None,
    clock: Clock | None,
    settings: Settings | None,
    started_at: datetime,
    started_monotonic: float,
) -> dict[str, Any]:
    resolved_settings: Settings | None = settings
    deleted: dict[str, int] = {}
    skipped: dict[str, int] = {}
    scanned: dict[str, int] = {}
    errors: list[str] = []
    status = "ok"
    try:
        resolved_settings = settings or Settings()
        evidence_dir = resolve_evidence_dir()
        pool = create_pool(resolved_settings.database_url)
        try:
            await pool.open(wait=True, timeout=10)
            active_runner = runner or _default_gc_runner
            active_clock = clock or SystemClock()
            raw_result = active_runner(pool, now=active_clock.now(), evidence_dir=evidence_dir)
            if inspect.isawaitable(raw_result):
                raw_result = await raw_result
            deleted, skipped, scanned, errors = _normalize_gc_result(raw_result)
            if errors:
                status = "error"
        finally:
            await pool.close()
    except Exception as exc:
        status = "error"
        errors = [*errors, _sanitize_error(exc, resolved_settings)]
    return _summary(
        status=status,
        started_at=started_at,
        started_monotonic=started_monotonic,
        deleted=deleted,
        skipped=skipped,
        scanned=scanned,
        errors=errors,
    )


async def run_daily_gc(
    *,
    runner: GcRunner | None = None,
    wait_seconds: float = 0.0,
    log_path: Path | None = None,
    lock_path: Path | None = None,
    clock: Clock | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    started_at = datetime.now(UTC)
    started_monotonic = time.monotonic()
    resolved_log = log_path or default_gc_log_path()
    resolved_lock = lock_path or default_ops_lock_path()

    try:
        with ops_lock(resolved_lock, wait_seconds=wait_seconds):
            summary = await _run_gc_locked(
                runner=runner,
                clock=clock,
                settings=settings,
                started_at=started_at,
                started_monotonic=started_monotonic,
            )
    except OpsLockBusy:
        summary = _summary(
            status="skipped_lock",
            started_at=started_at,
            started_monotonic=started_monotonic,
            skipped={"lock_busy": 1},
        )
    _append_log(resolved_log, summary)
    return summary


def summary_exit_code(summary: Mapping[str, Any]) -> int:
    status = summary.get("status")
    if status == "ok":
        return EXIT_OK
    if status == "skipped_lock":
        return EXIT_SKIPPED_LOCK
    return EXIT_ERROR


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m traffic_law_chatbot.copilot_gc",
        description="Chạy GC hằng ngày cho Admin Copilot (dọn dữ liệu tạm 90 ngày và đối soát tệp mồ côi)",
    )
    parser.add_argument(
        "--wait-seconds",
        type=float,
        default=0.0,
        help="Chờ khóa vận hành tối đa bao nhiêu giây (mặc định 0: bỏ qua nếu đang sao lưu/khôi phục)",
    )
    parser.add_argument("--log", default="", help="Đường dẫn tệp JSONL ghi kết quả (mặc định theo COPILOT_GC_LOG)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    log_path = Path(args.log) if args.log else None
    import asyncio

    summary = asyncio.run(run_daily_gc(wait_seconds=args.wait_seconds, log_path=log_path))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary_exit_code(summary)


if __name__ == "__main__":
    raise SystemExit(main())
