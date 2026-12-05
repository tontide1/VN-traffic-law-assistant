"""Hợp đồng HTTP của `GET /healthz` và `GET /api/documents*` trên PostgreSQL thật."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.support import DOC_WITH_TITLE, DOC_WITHOUT_TITLE


def test_healthz_reports_database(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_list_documents_maps_wire_fields(client: TestClient) -> None:
    response = client.get("/api/documents")
    assert response.status_code == 200
    documents = response.json()

    assert [item["doc_id"] for item in documents] == [DOC_WITHOUT_TITLE, DOC_WITH_TITLE]
    by_id = {item["doc_id"]: item for item in documents}
    assert by_id[DOC_WITH_TITLE] == {
        "doc_id": DOC_WITH_TITLE,
        "so_hieu": DOC_WITH_TITLE,
        "ten": "Quy định xử phạt vi phạm hành chính về trật tự, an toàn giao thông đường bộ",
        "trang_thai": "in-force",
    }
    # `title` NULL thì rơi về `label`, không trả null cho trường bắt buộc.
    assert by_id[DOC_WITHOUT_TITLE]["ten"] == "Nghị định 100/2019/NĐ-CP"
    assert by_id[DOC_WITHOUT_TITLE]["trang_thai"] == "repealed"


def test_search_route_wins_over_path_param_and_parses_address(client: TestClient) -> None:
    response = client.get("/api/documents/search", params={"q": "nồng độ cồn"})
    assert response.status_code == 200
    hits = response.json()
    assert len(hits) == 3

    base_hits = [hit for hit in hits if hit["doc_id"] == DOC_WITH_TITLE]
    assert len(base_hits) == 2
    expected_dia_chi = f"{DOC_WITH_TITLE}, Điều 6, Khoản 5, Điểm i"
    assert all(hit["dia_chi"] == expected_dia_chi for hit in base_hits)
    assert all(hit["dieu"] == "Điều 6" and hit["khoan"] == "Khoản 5" and hit["diem"] == "Điểm i" for hit in base_hits)
    assert all(hit["so_hieu"] == DOC_WITH_TITLE and hit["hieu_luc"] == "con_hieu_luc" for hit in base_hits)
    assert all(hit["score"] > 0 for hit in hits)
    assert any("0,25 miligam" in hit["snippet"] for hit in base_hits)


def test_search_short_query_returns_empty_without_touching_db(client: TestClient) -> None:
    assert client.get("/api/documents/search", params={"q": "n"}).json() == []
    assert client.get("/api/documents/search", params={"q": "   "}).json() == []
    assert client.get("/api/documents/search").json() == []


def test_search_like_wildcards_are_literal(client: TestClient) -> None:
    # `%` phải được escape, nếu không sẽ khớp mọi chunk.
    assert client.get("/api/documents/search", params={"q": "%%"}).json() == []


def test_document_detail_with_encoded_slash(client: TestClient) -> None:
    response = client.get("/api/documents/168%2F2024%2FN%C4%90-CP")
    assert response.status_code == 200
    body = response.json()
    assert body["document"] == {
        "doc_id": DOC_WITH_TITLE,
        "so_hieu": DOC_WITH_TITLE,
        "ten": "Quy định xử phạt vi phạm hành chính về trật tự, an toàn giao thông đường bộ",
        "trang_thai": "in-force",
        "ngay_hieu_luc": "2025-01-01",
        "ghi_chu": "Có hiệu lực từ 01/01/2025",
    }
    assert [item["kind"] for item in body["provisions"]] == ["preamble", "article"]
    assert body["provisions"][0] == {
        "id": None,
        "address": None,
        "kind": "preamble",
        "text": "NGHỊ ĐỊNH",
        "status": "con_hieu_luc",
    }
    assert body["provisions"][1]["id"] == f"{DOC_WITH_TITLE}:Điều6"


def test_document_detail_unknown_returns_404(client: TestClient) -> None:
    response = client.get("/api/documents/khong-ton-tai")
    assert response.status_code == 404
    assert response.json() == {"detail": "khong_tim_thay_van_ban"}
