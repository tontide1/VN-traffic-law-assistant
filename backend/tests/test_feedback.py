"""Hợp đồng `/api/feedback` và `/api/citation-reports`: quyền ghi trace, upsert, 409, rate limit (P4-06)."""

from __future__ import annotations

import psycopg
import pytest
from fastapi.testclient import TestClient

from tests.support import DOC_WITH_TITLE, DOC_WITHOUT_TITLE
from traffic_law_chatbot.security.client_ip import client_ip_hash

FEEDBACK = "/api/feedback"
REPORTS = "/api/citation-reports"
WRITE_PATHS = (FEEDBACK, REPORTS)
VALID_CHUNK = f"{DOC_WITH_TITLE}:Điều6.Khoản5.Điểmi"
OTHER_CHUNK = f"{DOC_WITHOUT_TITLE}:Điều5"
EMAIL_A = "a@example.com"
EMAIL_B = "b@example.com"
PASSWORD = "matkhau123"
RATE_LIMITED_BODY = {"detail": "Quá nhiều yêu cầu, thử lại sau.", "code": "qua_nhieu_yeu_cau"}
PROMPT = "Nồng độ cồn bị phạt bao nhiêu?"


def _ip_hash(client: TestClient, ip: str = "127.0.0.1") -> str:
    return client_ip_hash(ip, client.app.state.settings)


def _insert_trace(
    database_url: str,
    *,
    account_id: int | None = None,
    ip_hash: str | None = None,
) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            """
            INSERT INTO traces (account_id, client_ip_hash, question, status)
            VALUES (%s, %s, %s, 'answer')
            RETURNING id
            """,
            (account_id, ip_hash, PROMPT),
        ).fetchone()
    return int(row[0])


def _register(client: TestClient, database_url: str, email: str) -> int:
    response = client.post("/api/auth/register", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    with psycopg.connect(database_url) as conn:
        return int(conn.execute("SELECT id FROM accounts WHERE email = %s", (email,)).fetchone()[0])


def _feedback(client: TestClient, trace_id: int, rating: int = 1, note: str | None = None):
    return client.post(FEEDBACK, json={"trace_id": trace_id, "rating": rating, "note": note})


def _report(
    client: TestClient,
    trace_id: int,
    chunk_id: str = VALID_CHUNK,
    reason: str = "sai_so_hieu",
    note: str | None = None,
):
    return client.post(
        REPORTS,
        json={"trace_id": trace_id, "chunk_id": chunk_id, "reason": reason, "note": note},
    )


def _rows(database_url: str, query: str, params: tuple[object, ...] = ()) -> list[tuple]:
    with psycopg.connect(database_url) as conn:
        return conn.execute(query, params).fetchall()


def test_feedback_upserts_one_row_and_allows_empty_note(
    client: TestClient, test_database_url: str
) -> None:
    trace_id = _insert_trace(test_database_url, ip_hash=_ip_hash(client))

    first = _feedback(client, trace_id, rating=1, note="  ghi chú  ")
    assert first.status_code == 204
    assert first.content == b""

    # Đổi rating và gửi note rỗng: vẫn một dòng, note rỗng lưu thành NULL.
    assert _feedback(client, trace_id, rating=-1, note="   ").status_code == 204

    rows = _rows(test_database_url, "SELECT trace_id, account_id, rating, note FROM feedback")
    assert rows == [(trace_id, None, -1, None)]


def test_feedback_accepts_guest_trace_with_session_cookie(
    client: TestClient, test_database_url: str
) -> None:
    # Trace khách cùng IP hash vẫn ghi được khi request nay có phiên hợp lệ.
    trace_id = _insert_trace(test_database_url, ip_hash=_ip_hash(client))
    account_id = _register(client, test_database_url, EMAIL_A)

    assert _feedback(client, trace_id, rating=1, note="hữu ích").status_code == 204
    rows = _rows(test_database_url, "SELECT account_id FROM feedback")
    assert rows == [(account_id,)]


@pytest.mark.parametrize("path", WRITE_PATHS)
def test_write_unknown_trace_returns_404(client: TestClient, path: str) -> None:
    response = client.post(path, json={"trace_id": 999_999, "rating": 1} if path == FEEDBACK else {
        "trace_id": 999_999,
        "chunk_id": VALID_CHUNK,
        "reason": "noi_dung_lech",
    })
    assert response.status_code == 404
    assert response.json() == {"detail": "trace_khong_ton_tai"}


@pytest.mark.parametrize("path", WRITE_PATHS)
@pytest.mark.parametrize("case", ["chen_cheo_account", "khac_ip", "thieu_hash"])
def test_write_rejects_trace_of_another_principal(
    client: TestClient, test_database_url: str, path: str, case: str
) -> None:
    if case == "chen_cheo_account":
        trace_id = _insert_trace(
            test_database_url, account_id=_register(client, test_database_url, EMAIL_A)
        )
        # Phiên hiện tại là account khác hẳn chủ trace.
        _register(client, test_database_url, EMAIL_B)
    elif case == "khac_ip":
        trace_id = _insert_trace(test_database_url, ip_hash=_ip_hash(client, "203.0.113.9"))
    else:
        trace_id = _insert_trace(test_database_url)

    body = (
        {"trace_id": trace_id, "rating": 1}
        if path == FEEDBACK
        else {"trace_id": trace_id, "chunk_id": VALID_CHUNK, "reason": "het_hieu_luc"}
    )
    response = client.post(path, json=body)
    assert response.status_code == 403
    assert response.json() == {"detail": "khong_co_quyen"}


@pytest.mark.parametrize("path", WRITE_PATHS)
def test_write_from_foreign_origin_returns_403(client: TestClient, test_database_url: str, path: str) -> None:
    trace_id = _insert_trace(test_database_url, ip_hash=_ip_hash(client))
    body = (
        {"trace_id": trace_id, "rating": 1}
        if path == FEEDBACK
        else {"trace_id": trace_id, "chunk_id": VALID_CHUNK, "reason": "noi_dung_lech"}
    )
    response = client.post(path, json=body, headers={"Origin": "http://evil.example"})
    assert response.status_code == 403
    assert response.json() == {"detail": "origin_khong_hop_le"}


def test_citation_report_duplicate_triplet_returns_409(
    client: TestClient, test_database_url: str
) -> None:
    trace_id = _insert_trace(test_database_url, ip_hash=_ip_hash(client))

    assert _report(client, trace_id, VALID_CHUNK, "sai_so_hieu").status_code == 204
    duplicate = _report(client, trace_id, VALID_CHUNK, "sai_so_hieu")
    assert duplicate.status_code == 409
    assert duplicate.json() == {"detail": "da_bao_loi"}
    # Khác reason hoặc khác chunk là báo lỗi khác, không bị coi là trùng.
    assert _report(client, trace_id, VALID_CHUNK, "sai_dieu_khoan").status_code == 204
    assert _report(client, trace_id, OTHER_CHUNK, "sai_so_hieu").status_code == 204

    rows = _rows(
        test_database_url,
        "SELECT chunk_id, reason FROM citation_reports ORDER BY id",
    )
    assert rows == [
        (VALID_CHUNK, "sai_so_hieu"),
        (VALID_CHUNK, "sai_dieu_khoan"),
        (OTHER_CHUNK, "sai_so_hieu"),
    ]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (FEEDBACK, {"trace_id": 1, "rating": 0}),
        (FEEDBACK, {"trace_id": 1, "rating": True}),
        (FEEDBACK, {"trace_id": 1, "rating": 1.0}),
        (FEEDBACK, {"trace_id": True, "rating": 1}),
        (FEEDBACK, {"rating": 1}),
        (FEEDBACK, {"trace_id": 1, "rating": 1, "note": "x" * 1001}),
        (REPORTS, {"trace_id": "1", "chunk_id": VALID_CHUNK, "reason": "sai_so_hieu"}),
        (REPORTS, {"trace_id": 1, "chunk_id": "", "reason": "sai_so_hieu"}),
        (REPORTS, {"trace_id": 1, "chunk_id": "x" * 201, "reason": "sai_so_hieu"}),
        (REPORTS, {"trace_id": 1, "chunk_id": VALID_CHUNK, "reason": "khong_hop_le"}),
        (REPORTS, {"trace_id": 1, "chunk_id": VALID_CHUNK, "reason": "sai_so_hieu", "note": "x" * 1001}),
        (REPORTS, {"trace_id": 1, "chunk_id": "168/2024/NĐ-CP:Điều99", "reason": "het_hieu_luc"}),
    ],
)
def test_write_invalid_input_returns_422(
    client: TestClient, test_database_url: str, path: str, body: dict[str, object]
) -> None:
    # Thay ID mẫu bằng ID fixture, giữ nguyên ca sai kiểu và ca thiếu ID.
    trace_id = _insert_trace(test_database_url, ip_hash=_ip_hash(client))
    if type(body.get("trace_id")) is int:
        body = {**body, "trace_id": trace_id}
    assert client.post(path, json=body).status_code == 422


def test_write_share_rate_limit_across_both_endpoints(
    client: TestClient, test_database_url: str
) -> None:
    trace_id = _insert_trace(test_database_url, ip_hash=_ip_hash(client))

    for _ in range(30):
        assert _feedback(client, trace_id, rating=1).status_code == 204

    blocked = _feedback(client, trace_id, rating=1)
    assert blocked.status_code == 429
    assert blocked.json() == RATE_LIMITED_BODY
    # Cùng principal nên lượt đã dùng ở endpoint feedback cũng chặn citation report.
    assert _report(client, trace_id).status_code == 429

    rows = _rows(test_database_url, "SELECT COUNT(*) FROM citation_reports")
    assert rows == [(0,)]
