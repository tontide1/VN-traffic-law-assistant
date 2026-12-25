"""Fixture dùng chung: database test thật, app FastAPI với pool riêng, dữ liệu mẫu."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from alembic import command
from argon2 import PasswordHasher as Argon2PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support import (
    DOC_WITH_TITLE,
    DOC_WITHOUT_TITLE,
    MIGRATION_TEST_SUFFIX,
    FakeClock,
    alembic_config,
    drop_database,
    recreate_database,
    resolve_test_database,
    vector_literal,
    with_dbname,
)
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import DEFAULT_CORPUS_DIR, Settings
from traffic_law_chatbot.corpus.integrity import CorpusDataset, dataset_version_of, load_dataset, manifest_file_sha256
from traffic_law_chatbot.security.passwords import PasswordHasher
from traffic_law_chatbot.security.rate_limit import RateLimiter

APP_TABLES_TRUNCATE = (
    "TRUNCATE feedback, citation_reports, budget_reservations, budget_days, turns, traces, mcp_calls, "
    "oauth_tokens, oauth_codes, oauth_consent_requests, oauth_grants, oauth_clients, conversations, sessions, "
    "accounts, copilot_cases, copilot_approved_excerpts, copilot_runs, copilot_run_steps, copilot_run_events, "
    "copilot_evidences, copilot_approvals, copilot_approval_evidences, copilot_feedback_resolutions, "
    "copilot_budget_months, copilot_budget_reservations RESTART IDENTITY CASCADE"
)


@pytest.fixture(scope="session")
def corpus_v3_dir() -> Path:
    root = DEFAULT_CORPUS_DIR.parent / "corpus_v3"
    if not (root / "data" / "chunks.jsonl").is_file():
        if os.environ.get("REQUIRE_CORPUS_V3") == "1":
            pytest.fail(f"REQUIRE_CORPUS_V3=1 nhưng thiếu dữ liệu tại {root}")
        pytest.skip(f"Chưa có dữ liệu nặng corpus_v3 trên đĩa: {root}")
    return root


@pytest.fixture(scope="session")
def dataset_v3(corpus_v3_dir: Path) -> CorpusDataset:
    return load_dataset(corpus_v3_dir)


@pytest.fixture(scope="session")
def test_database_url() -> Iterator[str]:
    """Database sạch từ TEST_DATABASE_URL, migrate lên head, drop khi hết phiên."""
    url, admin_dsn, dbname = resolve_test_database()
    recreate_database(admin_dsn, dbname)
    command.upgrade(alembic_config(url), "head")
    try:
        yield url
    finally:
        drop_database(admin_dsn, dbname)


@pytest.fixture(scope="session")
def migration_database_url(test_database_url: str) -> Iterator[str]:
    """Database riêng cho test chu trình upgrade → downgrade → upgrade."""
    _, admin_dsn, dbname = resolve_test_database()
    cycle_db = dbname + MIGRATION_TEST_SUFFIX
    recreate_database(admin_dsn, cycle_db)
    try:
        yield with_dbname(test_database_url, cycle_db)
    finally:
        drop_database(admin_dsn, cycle_db)


@pytest.fixture(autouse=True)
def _disable_bootstrap_super_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    """`.env` nguồn có BOOTSTRAP_* khác rỗng: để trống để lifespan không tạo super_admin
    trong DB test; test bootstrap tự truyền email/mật khẩu qua `Settings(...)`."""
    monkeypatch.setenv("BOOTSTRAP_SUPER_ADMIN_EMAIL", "")
    monkeypatch.setenv("BOOTSTRAP_SUPER_ADMIN_PASSWORD", "")


@pytest.fixture(autouse=True)
def clean_app_tables(test_database_url: str) -> Iterator[None]:
    """Dọn bảng nghiệp vụ, cấp tem tạm cho fixture nhỏ không nạp corpus thật."""
    corpus_dir = Settings().resolved_corpus_dir()
    with psycopg.connect(test_database_url) as conn:
        conn.execute(APP_TABLES_TRUNCATE)
        conn.execute(
            "INSERT INTO corpus_meta (dataset_version, manifest_sha256) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (dataset_version_of(corpus_dir), manifest_file_sha256(corpus_dir / "MANIFEST.sha256")),
        )
    try:
        yield
    finally:
        with psycopg.connect(test_database_url) as conn:
            conn.execute("DELETE FROM corpus_meta WHERE built_at IS NULL AND counts = '{}'::jsonb")


@pytest.fixture
def seeded_database(test_database_url: str) -> Iterator[str]:
    with psycopg.connect(test_database_url) as conn:
        conn.execute("TRUNCATE documents CASCADE")
        conn.execute(
            """
            INSERT INTO documents (doc_id, number, type, kind, label, title, issued, effective, status,
                                   status_note, "index", loaded)
            VALUES (%s, %s, 'nghi-dinh', 'Nghị định', %s, %s, '2024-12-26', '2025-01-01', 'in-force',
                    'Có hiệu lực từ 01/01/2025', true, true),
                   (%s, %s, 'nghi-dinh', 'Nghị định', %s, NULL, '2019-11-26', '2020-01-01', 'repealed',
                    'Đã được thay thế', false, false)
            """,
            (
                DOC_WITH_TITLE,
                DOC_WITH_TITLE,
                "Nghị định 168/2024/NĐ-CP",
                "Quy định xử phạt vi phạm hành chính về trật tự, an toàn giao thông đường bộ",
                DOC_WITHOUT_TITLE,
                DOC_WITHOUT_TITLE,
                "Nghị định 100/2019/NĐ-CP",
            ),
        )
        conn.execute(
            """
            INSERT INTO provisions (doc_id, "order", id, kind, address, text, status)
            VALUES (%s, 0, NULL, 'preamble', NULL, 'NGHỊ ĐỊNH', 'con_hieu_luc'),
                   (%s, 1, %s, 'article', 'Điều 6', 'Điều 6. Xử phạt người điều khiển xe', 'con_hieu_luc')
            """,
            (DOC_WITH_TITLE, DOC_WITH_TITLE, f"{DOC_WITH_TITLE}:Điều6"),
        )
        chunk_rows = [
            (
                f"{DOC_WITH_TITLE}:Điều6.Khoản5.Điểmi",
                f"{DOC_WITH_TITLE}:Điều6.Khoản5.Điểmi",
                DOC_WITH_TITLE,
                "item",
                None,
                "Nghị định 168/2024/NĐ-CP\nĐiều 6. Xử phạt người điều khiển xe\n"
                "5. Phạt tiền người điều khiển xe mà trong hơi thở có nồng độ cồn.",
            ),
            (
                f"{DOC_WITH_TITLE}:Điều6.Khoản5.Điểmi#tail",
                f"{DOC_WITH_TITLE}:Điều6.Khoản5.Điểmi",
                DOC_WITH_TITLE,
                "item",
                "tail",
                "Nồng độ cồn vượt quá 0,25 miligam trên một lít khí thở.",
            ),
            (
                f"{DOC_WITHOUT_TITLE}:Điều5",
                f"{DOC_WITHOUT_TITLE}:Điều5",
                DOC_WITHOUT_TITLE,
                "clause",
                None,
                "Quy định cũ về nồng độ cồn đã bị bãi bỏ.",
            ),
        ]
        for chunk_id, provision_id, doc_id, kind, part, text in chunk_rows:
            conn.execute(
                """
                INSERT INTO chunks (chunk_id, provision_id, doc_id, kind, part, header, body, text,
                                    n_tokens, status, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 12, 'con_hieu_luc', %s::vector)
                """,
                (chunk_id, provision_id, doc_id, kind, part, text.splitlines()[0], text, text, vector_literal()),
            )
        conn.commit()
    yield test_database_url


@pytest.fixture
def fake_clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def password_hasher() -> PasswordHasher:
    """Hasher nhẹ cho test; một test riêng khoá tham số Argon2id mặc định."""
    return PasswordHasher(Argon2PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1))


@pytest.fixture
def rate_limiter(fake_clock: FakeClock) -> RateLimiter:
    return RateLimiter(fake_clock)


@pytest.fixture
def app(
    test_database_url: str,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
) -> FastAPI:
    return create_app(
        settings=Settings(
            database_url=test_database_url,
            bootstrap_super_admin_email="",
            bootstrap_super_admin_password="",
        ),
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        clock=fake_clock,
    )


@pytest.fixture
def client(seeded_database: str, app: FastAPI) -> Iterator[TestClient]:
    # Trình duyệt luôn gửi Origin cho POST/PATCH same-origin; client test mô phỏng đúng như vậy.
    with TestClient(app, client=("127.0.0.1", 50000), headers={"Origin": "http://localhost:5173"}) as test_client:
        yield test_client
