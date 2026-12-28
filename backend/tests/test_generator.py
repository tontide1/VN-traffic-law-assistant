"""Prompt Generator (rubric, cảnh báo kho) và nhánh metadata tất định."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from tests.fakes import FakeLLMClient
from traffic_law_chatbot.config import Settings, load_pipeline_config
from traffic_law_chatbot.pipeline.citation_check import check_citations
from traffic_law_chatbot.pipeline.generator import (
    GENERATOR_MAX_TOKENS,
    build_generator_messages,
    build_metadata_only_answer,
    build_retry_messages,
    generate_answer,
)
from traffic_law_chatbot.pipeline.types import CheckErrorData, EvidenceChunk


def chunk(n: int, text: str = "Phạt tiền từ 400.000 đồng đến 600.000 đồng.") -> EvidenceChunk:
    return EvidenceChunk(
        n=n,
        chunk_id=f"168/2024/NĐ-CP:Điều{n}",
        dia_chi=f"Điều {n}",
        noi_dung=text,
        doc_id="168/2024/NĐ-CP",
        check_text=text,
        so_hieu="168/2024/NĐ-CP",
        loai_van_ban="Nghị định",
    )


def unloaded_chunk() -> SimpleNamespace:
    """Bằng chứng kèm metadata `documents.loaded=false` (ticket 05 truyền qua duck-typing)."""
    return SimpleNamespace(
        n=1,
        chunk_id="94/2026/NĐ-CP:Điều41",
        dia_chi="Điều 41",
        noi_dung="Văn bản sửa đổi có hiệu lực.",
        doc_id="94/2026/NĐ-CP",
        check_text="Văn bản sửa đổi có hiệu lực.",
        so_hieu="94/2026/NĐ-CP",
        loai_van_ban="Nghị định",
        hieu_luc="con_hieu_luc",
        ghi_chu=(),
        loaded=False,
        label="82/2024/TT-BCA",
        status="in-force",
        status_note="Có hiệu lực từ 01/01/2025",
    )


def test_generator_messages_contain_rubric_evidence_and_sentinel() -> None:
    messages = build_generator_messages("Mức phạt nồng độ cồn?", [chunk(1)])

    assert [message.role for message in messages] == ["system", "user"]
    assert "Kết luận:" in messages[0].content
    assert "Chi tiết:" in messages[0].content
    assert "KHONG_DU_CAN_CU" in messages[0].content
    assert "Mức phạt nồng độ cồn?" in messages[1].content
    assert "[1] Điều 1" in messages[1].content
    assert "400.000 đồng" in messages[1].content


def test_unloaded_document_guard_is_mandatory_in_prompt() -> None:
    messages = build_generator_messages("Văn bản 82/2024 quy định gì?", [unloaded_chunk()])

    guard = (
        "CẢNH BÁO KHO: 82/2024/TT-BCA không có điều khoản trong kho (in-force; Có hiệu lực từ 01/01/2025). "
        "Chỉ nêu hiệu lực từ đoạn trích; cấm nêu mức phạt, thẩm quyền, thủ tục cũ từ trí nhớ."
    )
    assert guard in messages[1].content


def test_retry_messages_keep_draft_and_point_to_error_positions() -> None:
    errors = (
        CheckErrorData(kind="con_so_khong_khop", sentence=2, start=10, end=12, text="24"),
        CheckErrorData(kind="cau_khong_trich_dan", sentence=3, start=20, end=40, text="Người vi phạm ..."),
    )

    messages = build_retry_messages("Thời hạn tước giấy phép?", [chunk(1)], "Kết luận: ... [1]", errors)

    assert messages[-2].role == "assistant"
    assert messages[-2].content == "Kết luận: ... [1]"
    assert 'số "24" không khớp đoạn trích' in messages[-1].content
    assert "Câu 3" in messages[-1].content


def test_generate_answer_uses_locked_generator_settings() -> None:
    client = FakeLLMClient()
    settings = Settings()
    pipeline = load_pipeline_config()

    result = asyncio.run(
        generate_answer(client, "Mức phạt?", [chunk(1)], settings=settings, pipeline=pipeline, timeout_seconds=3.5)
    )

    assert result.text == client._text
    assert len(client.calls) == 1
    assert client.kwargs_log[0]["model"] == settings.generator_model
    assert client.kwargs_log[0]["reasoning_effort"] == pipeline.generator.reasoning_effort == "none"
    assert client.kwargs_log[0]["max_tokens"] == GENERATOR_MAX_TOKENS == 4096
    assert client.kwargs_log[0]["timeout_seconds"] == 3.5


def test_metadata_only_answer_is_deterministic_and_has_no_citation_marker() -> None:
    answer = build_metadata_only_answer("Có hiệu lực từ 01/01/2025", label="82/2024/TT-BCA")

    assert answer.status == "answer"
    assert answer.check_mode == "metadata_only"
    assert answer.hard_errors == ()
    assert "82/2024/TT-BCA" in answer.normalized_text
    assert "Có hiệu lực từ 01/01/2025" in answer.normalized_text
    assert "[1]" not in answer.normalized_text
    # Cùng vị ngữ với nhánh kiểm trích dẫn: metadata_only miễn kiểm và không có [n].
    assert check_citations(answer.normalized_text, [], check_mode="metadata_only").status == "answer"


def test_metadata_only_answer_rejects_citation_marker_in_status_note() -> None:
    try:
        build_metadata_only_answer("Có hiệu lực [1]")
    except ValueError as error:
        assert "metadata_only" in str(error)
    else:  # pragma: no cover - chỉ chạy khi hàm bỏ assert
        raise AssertionError("phải từ chối status_note chứa [n]")
