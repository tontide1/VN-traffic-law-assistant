"""Hợp đồng MCP `lookup_legal_address`: cây provisions trước đoạn trích, hiệu lực và alias VBHN (T04)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from tests.mcp_support import (
    INITIALIZE_BODY,
    INITIALIZED_NOTIFICATION,
    call_tool_sync,
    make_mcp_app,
    mcp_call_rows,
    post_rpc_sync,
    structured,
    sync_mcp_client,
    table_count,
    text_content,
)
from tests.support import FakeClock
from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.corpus.loader import load_corpus

DOC_168 = "168/2024/NĐ-CP"
DOC_151 = "151/2024/NĐ-CP"
DOC_VBHN_58 = "58/VBHN-BXD@2026-07-02"
DOC_VBHN_55 = "55/VBHN-VPQH@2026-03-23"


@pytest.fixture(scope="module")
def loaded_corpus(test_database_url: str) -> str:
    result = load_corpus(test_database_url, Settings().resolved_corpus_dir(), force=True)
    assert result.status == "loaded"
    return test_database_url


def _lookup(client, address: str) -> tuple[dict, dict, str]:
    result = call_tool_sync(client, "lookup_legal_address", {"address": address})
    assert result["isError"] is False, text_content(result)
    return result, structured(result), text_content(result)


def test_tools_list_exposes_read_only_lookup_and_validates_address_before_admission(
    loaded_corpus: str,
) -> None:
    app = make_mcp_app(loaded_corpus, auth_mode="none", mcp_ip_hourly_quota=1)
    with sync_mcp_client(app) as client:
        initialized = post_rpc_sync(client, INITIALIZE_BODY)
        assert initialized.status_code == 200, initialized.text
        assert post_rpc_sync(client, INITIALIZED_NOTIFICATION).status_code == 202
        listed = post_rpc_sync(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert listed.status_code == 200, listed.text
        tools = {tool["name"]: tool for tool in listed.json()["result"]["tools"]}

        invalid_empty = call_tool_sync(client, "lookup_legal_address", {"address": ""})
        invalid_blank = call_tool_sync(client, "lookup_legal_address", {"address": "   "})
        invalid_long = call_tool_sync(client, "lookup_legal_address", {"address": "a" * 501})
        valid = call_tool_sync(client, "lookup_legal_address", {"address": f"{DOC_168} Điều 6"})

    assert "lookup_legal_address" in tools
    tool = tools["lookup_legal_address"]
    assert tool["annotations"]["readOnlyHint"] is True
    assert "50" in tool["description"]
    assert "QCVN 41" in tool["description"]
    assert "nguyên văn" in tool["description"]

    for invalid in (invalid_empty, invalid_blank, invalid_long):
        assert invalid["isError"] is True
        error_payload = structured(invalid)
        assert error_payload["ok"] is False
        assert error_payload["error_code"] == "invalid_input"
        assert "Lỗi MCP" in text_content(invalid)
    assert "500" in structured(invalid_long)["message"]

    assert valid["isError"] is False
    rows = mcp_call_rows(loaded_corpus)
    assert len(rows) == 1
    assert rows[0]["tool_name"] == "lookup_legal_address"
    assert rows[0]["status"] == "ok"
    assert table_count(loaded_corpus, "traces") == 0


def test_lookup_resolves_last_point_of_long_article_and_distinguishes_d_and_dd(loaded_corpus: str) -> None:
    app = make_mcp_app(loaded_corpus, auth_mode="none")
    with sync_mcp_client(app) as client:
        _, point_dd, text_dd = _lookup(client, f"{DOC_168} Điều 6 Khoản 5 Điểm đ")
        _, point_d, _ = _lookup(client, f"{DOC_168} Điều 6 Khoản 5 Điểm d")
        _, ascii_point_d, _ = _lookup(client, "nd 168 Dieu 6 Khoan 5 Diem d")

    assert point_dd["status"] == "found"
    assert point_dd["doc_id"] == DOC_168
    assert point_dd["so_hieu"] == DOC_168
    assert point_dd["dia_chi"] == f"{DOC_168}, Điều 6, Khoản 5, Điểm đ"
    assert point_dd["loi_dan"].startswith("Nghị định 168/2024/NĐ-CP\nĐiều 6.")
    assert "5. Phạt tiền từ 4.000.000 đồng" in point_dd["loi_dan"]
    assert point_dd["noi_dung"] == "đ) Điều khiển xe chạy quá tốc độ quy định từ 10 km/h đến 20 km/h;"
    assert [chunk["chunk_id"] for chunk in point_dd["doan_trich"]] == [f"{DOC_168}:Điều6.Khoản5.Điểmđ"]
    assert point_dd["dieu_khoan"]["loai_ghep"] == "exact"
    assert point_dd["hieu_luc"] == "con_hieu_luc"
    assert point_dd["bi_bai_bo"] == {"toan_phan": False, "mot_phan": False, "phan_bi_bai_bo": []}
    assert "Điểm đ" in text_dd

    assert point_d["status"] == "found"
    assert point_d["dia_chi"] == f"{DOC_168}, Điều 6, Khoản 5, Điểm d"
    assert point_d["noi_dung"].startswith("d) Không tuân thủ quy định khi vào hoặc ra đường cao tốc")
    assert [chunk["chunk_id"] for chunk in point_d["doan_trich"]] == [f"{DOC_168}:Điều6.Khoản5.Điểmd"]
    assert point_d["noi_dung"] != point_dd["noi_dung"]

    assert ascii_point_d["status"] == "found"
    assert [chunk["chunk_id"] for chunk in ascii_point_d["doan_trich"]] == [f"{DOC_168}:Điều6.Khoản5.Điểmd"]


def test_lookup_normalizes_vbhn_alias_and_resolves_tree_before_chunks(loaded_corpus: str) -> None:
    app = make_mcp_app(loaded_corpus, auth_mode="none")
    with sync_mcp_client(app) as client:
        _, article, _ = _lookup(client, "158/2024/NĐ-CP Điều 4")
        _, clause, _ = _lookup(client, "58/VBHN-BXD Điều 4 Khoản 1")
        _, missing_clause, _ = _lookup(client, "55/VBHN-VPQH Điều 88 Khoản 99")

    assert article["status"] == "found"
    assert article["doc_id"] == DOC_VBHN_58
    assert article["so_hieu"] == "58/VBHN-BXD"
    assert article["dieu_khoan"]["provision_id"] == f"{DOC_VBHN_58}#p1:Điều4"
    assert article["dieu_khoan"]["loai_ghep"] == "children"
    chunks = article["doan_trich"]
    assert len(chunks) == 8
    assert all(chunk["provision_id"].startswith(f"{DOC_VBHN_58}#p1:Điều4.") for chunk in chunks)
    assert all(chunk["dia_chi"].startswith("58/VBHN-BXD, Điều 4, Khoản ") for chunk in chunks)
    assert article["hieu_luc"] == "bi_sua_doi"

    assert clause["status"] == "found"
    assert clause["doc_id"] == DOC_VBHN_58
    assert clause["dieu_khoan"]["provision_id"] == f"{DOC_VBHN_58}#p1:Điều4.Khoản1"
    assert clause["dieu_khoan"]["loai_ghep"] == "exact"
    assert [chunk["chunk_id"] for chunk in clause["doan_trich"]] == [f"{DOC_VBHN_58}#p1:Điều4.Khoản1"]
    assert "Đơn vị kinh doanh vận tải có Giấy phép kinh doanh vận tải bằng xe ô tô" in clause["noi_dung"]

    assert missing_clause["status"] == "not_found"
    assert missing_clause["ly_do"] == "khong_tim_thay_dieu_khoan"
    assert missing_clause["doc_id"] == DOC_VBHN_55
    assert missing_clause["so_hieu"] == "55/VBHN-VPQH"
    assert missing_clause["doan_trich"] == []
    assert missing_clause["hieu_luc"] is None


def test_lookup_distinguishes_not_found_ambiguous_and_metadata_only(loaded_corpus: str) -> None:
    app = make_mcp_app(loaded_corpus, auth_mode="none")
    with sync_mcp_client(app) as client:
        _, missing_article, _ = _lookup(client, f"{DOC_168} Điều 999")
        _, missing_doc, missing_doc_text = _lookup(client, "999/2024/NĐ-CP Điều 1")
        _, ambiguous_alias, ambiguous_text = _lookup(client, "tt 72 Điều 1")
        _, ambiguous_no_doc, _ = _lookup(client, "Điều 6 Khoản 5 Điểm a")
        _, replaced, _ = _lookup(client, "160/2024/NĐ-CP Điều 1")
        _, amended_not_replaced, _ = _lookup(client, "100/2019/NĐ-CP Điều 7")

    assert missing_article["status"] == "not_found"
    assert missing_article["ly_do"] == "khong_tim_thay_dieu_khoan"
    assert missing_article["doc_id"] == DOC_168
    assert missing_article["so_hieu"] == DOC_168
    assert missing_article["doan_trich"] == []

    assert missing_doc["status"] == "not_found"
    assert missing_doc["ly_do"] == "khong_tim_thay_van_ban"
    assert missing_doc["doc_id"] is None
    assert "trạng thái: not_found" in missing_doc_text.lower()
    assert "không tìm thấy" in missing_doc_text.lower()

    assert ambiguous_alias["status"] == "ambiguous"
    assert ambiguous_alias["ly_do"] == "nhieu_ket_qua_khop"
    assert ambiguous_alias["doan_trich"] == []
    assert ambiguous_alias["hieu_luc"] is None
    candidate_doc_ids = {candidate["doc_id"] for candidate in ambiguous_alias["ung_vien"]}
    assert {"72/2024/TT-BCA", "29/VBHN-BXD@2026-06-12"} <= candidate_doc_ids
    assert any("mơ hồ" in warning for warning in ambiguous_alias["warnings"])
    assert "trạng thái: ambiguous" in ambiguous_text.lower()

    assert ambiguous_no_doc["status"] == "ambiguous"
    assert len(ambiguous_no_doc["ung_vien"]) > 1
    assert all(candidate["dia_chi"].endswith("Điều 6, Khoản 5, Điểm a") for candidate in ambiguous_no_doc["ung_vien"])

    assert replaced["status"] == "metadata_only"
    assert replaced["doc_id"] == "160/2024/NĐ-CP"
    assert replaced["loaded"] is False
    assert replaced["trang_thai"] == "repealed"
    assert replaced["hieu_luc"] is None
    assert replaced["bi_bai_bo"] is None
    assert replaced["doan_trich"] == []
    assert [entry["so_hieu"] for entry in replaced["van_ban_thay_the"]] == ["94/2026/NĐ-CP"]
    assert any(
        relation["loai"] == "repeal" and relation["nguon_so_hieu"] == "94/2026/NĐ-CP"
        for relation in replaced["quan_he"]
    )
    assert any("metadata" in warning for warning in replaced["warnings"])

    assert amended_not_replaced["status"] == "metadata_only"
    assert amended_not_replaced["doc_id"] == "100/2019/NĐ-CP"
    assert amended_not_replaced["van_ban_thay_the"] == []
    assert any("336/2025/NĐ-CP" in relation["nguon_so_hieu"] for relation in amended_not_replaced["quan_he"])


def test_lookup_distinguishes_full_and_partial_repeal(loaded_corpus: str) -> None:
    app = make_mcp_app(loaded_corpus, auth_mode="none")
    with sync_mcp_client(app) as client:
        _, full_stub, _ = _lookup(client, f"{DOC_VBHN_55} Điều 62 Khoản 7")
        _, full_no_chunk, _ = _lookup(client, f"{DOC_151} Điều 8")
        _, partial, _ = _lookup(client, "41/VBHN-BCA Điều 4")
        _, partial_points, _ = _lookup(client, f"{DOC_168} Điều 32 Khoản 17")

    assert full_stub["status"] == "found"
    assert full_stub["trang_thai"] == "in-force"
    assert full_stub["hieu_luc"] == "bi_bai_bo"
    assert full_stub["bi_bai_bo"]["toan_phan"] is True
    assert full_stub["bi_bai_bo"]["mot_phan"] is False
    assert full_stub["dieu_khoan"]["provision_id"] == f"{DOC_VBHN_55}:Điều62.Khoản7"
    assert [chunk["chunk_id"] for chunk in full_stub["doan_trich"]] == [f"{DOC_VBHN_55}:Điều62.Khoản7"]
    assert "(được bãi bỏ)" in full_stub["doan_trich"][0]["noi_dung"].lower()
    assert any("bãi bỏ toàn phần" in warning for warning in full_stub["warnings"])
    assert any("bãi bỏ" in note.lower() for note in full_stub["ghi_chu"])

    assert full_no_chunk["status"] == "found"
    assert full_no_chunk["trang_thai"] == "in-force-amended"
    assert full_no_chunk["hieu_luc"] == "bi_bai_bo"
    assert full_no_chunk["bi_bai_bo"]["toan_phan"] is True
    assert full_no_chunk["bi_bai_bo"]["mot_phan"] is False
    assert full_no_chunk["doan_trich"] == []
    assert full_no_chunk["dieu_khoan"]["loai_ghep"] == "provision_text"
    assert "Trách nhiệm của Bộ Lao động - Thương binh và Xã hội" in full_no_chunk["noi_dung"]
    assert full_no_chunk["van_ban_thay_the"] == []
    assert any(
        relation["loai"] == "bai_bo" and relation["nguon_so_hieu"] == "184/2025/NĐ-CP"
        for relation in full_no_chunk["quan_he"]
    )

    assert partial["status"] == "found"
    assert partial["doc_id"] == "41/VBHN-BCA@2025-09-11"
    assert partial["trang_thai"] == "in-force-amended"
    assert partial["hieu_luc"] == "bi_sua_doi"
    assert partial["bi_bai_bo"]["toan_phan"] is False
    assert partial["bi_bai_bo"]["mot_phan"] is True
    assert any(
        entry["loai"] == "phrase" and "(được bãi bỏ)" in entry["doan_van"].lower()
        for entry in partial["bi_bai_bo"]["phan_bi_bai_bo"]
    )
    assert any("Có phần bị bãi bỏ" in note for note in partial["ghi_chu"])
    assert any("Sửa đổi đã hợp nhất" in note for note in partial["ghi_chu"])
    assert any("bãi bỏ một phần" in warning for warning in partial["warnings"])

    assert partial_points["status"] == "found"
    assert partial_points["hieu_luc"] == "bi_sua_doi"
    assert partial_points["bi_bai_bo"]["toan_phan"] is False
    assert partial_points["bi_bai_bo"]["mot_phan"] is True
    repealed_points = {
        entry["provision_id"]
        for entry in partial_points["bi_bai_bo"]["phan_bi_bai_bo"]
        if entry["loai"] == "provision"
    }
    assert f"{DOC_168}:Điều32.Khoản17.Điểmd" in repealed_points
    assert f"{DOC_168}:Điều32.Khoản17.Điểmđ" in repealed_points


def test_lookup_returns_amendment_links_and_future_effectivity_by_business_date(loaded_corpus: str) -> None:
    fake_clock = FakeClock(datetime(2027, 12, 31, 16, 30, tzinfo=UTC))
    app = make_mcp_app(loaded_corpus, auth_mode="none", clock=fake_clock)
    with sync_mcp_client(app) as client:
        _, amended, amended_text = _lookup(client, f"{DOC_151} Điều 7")
        _, before_effective, _ = _lookup(client, f"{DOC_VBHN_55} Điều 88 Khoản 2a")
        fake_clock.set(datetime(2027, 12, 31, 17, 30, tzinfo=UTC))
        _, after_effective, _ = _lookup(client, f"{DOC_VBHN_55} Điều 88 Khoản 2a")

    assert amended["status"] == "found"
    assert amended["trang_thai"] == "in-force-amended"
    assert amended["hieu_luc"] == "bi_sua_doi"
    links = amended["lien_ket_sua_doi"]
    assert len(links) == 2
    assert {link["nguon_so_hieu"] for link in links} == {"184/2025/NĐ-CP"}
    assert {link["nguon_id"] for link in links} == {
        "184/2025/NĐ-CP:Điều27.Khoản1",
        "184/2025/NĐ-CP:Điều27.Khoản2",
    }
    assert all(link["loai"] == "active" and link["resolved_chunk_id"] for link in links)
    assert any("Sửa đổi, bổ sung tên Điều 7" in link["resolved_noi_dung"] for link in links)
    assert any("Sửa đổi bởi 184/2025/NĐ-CP" in note for note in amended["ghi_chu"])
    assert "Liên kết sửa đổi:" in amended_text

    assert before_effective["status"] == "found"
    assert before_effective["doc_id"] == DOC_VBHN_55
    assert before_effective["dieu_khoan"]["provision_id"] == f"{DOC_VBHN_55}:Điều88.Khoản2a"
    assert before_effective["dieu_khoan"]["loai_ghep"] == "parent"
    assert before_effective["ngay_ap_dung"] == "2028-01-01"
    assert before_effective["con_hieu_luc_tuong_lai"] is True
    assert before_effective["moc_hieu_luc"]
    assert all(row["effective_from"] == "2028-01-01" for row in before_effective["moc_hieu_luc"])
    assert all(row["con_tuong_lai"] is True for row in before_effective["moc_hieu_luc"])
    assert any("Hiệu lực từ 01/01/2028" in note for note in before_effective["ghi_chu"])
    assert any("hiệu lực tương lai" in warning.lower() for warning in before_effective["warnings"])

    # 23:30 UTC ngày 31/12/2027 vẫn là 31/12 giờ Việt Nam; 00:30 UTC ngày 01/01/2028 đã sang ngày áp dụng.
    assert after_effective["status"] == "found"
    assert after_effective["con_hieu_luc_tuong_lai"] is False
    assert all(row["con_tuong_lai"] is False for row in after_effective["moc_hieu_luc"])
    assert not any("Hiệu lực từ 01/01/2028" in note for note in after_effective["ghi_chu"])
    assert not any("hiệu lực tương lai" in warning.lower() for warning in after_effective["warnings"])
    assert after_effective["ghi_chu"] != before_effective["ghi_chu"]
    assert after_effective["warnings"] != before_effective["warnings"]

    rows = mcp_call_rows(loaded_corpus)
    assert len(rows) == 3
    assert all(row["tool_name"] == "lookup_legal_address" and row["status"] == "ok" for row in rows)
    assert table_count(loaded_corpus, "traces") == 0


def test_lookup_preserves_vbhn_footnote_repeal_basis_for_repealed_clause(loaded_corpus: str) -> None:
    app = make_mcp_app(loaded_corpus, auth_mode="none")
    with sync_mcp_client(app) as client:
        _, clause, text = _lookup(client, "Luật 36/2024/QH15 khoản 7 Điều 62")

    assert clause["status"] == "found"
    assert clause["doc_id"] == DOC_VBHN_55
    assert clause["dieu_khoan"]["provision_id"] == f"{DOC_VBHN_55}:Điều62.Khoản7"
    assert clause["hieu_luc"] == "bi_bai_bo"
    assert clause["bi_bai_bo"]["toan_phan"] is True
    assert any("118/2025/QH15" in note and "khoản 23 Điều 7" in note for note in clause["ghi_chu"])
    assert any("118/2025/QH15" in note for note in clause["doan_trich"][0]["ghi_chu"])
    assert "118/2025/QH15" in text
    assert "khoản 23 Điều 7" in text
