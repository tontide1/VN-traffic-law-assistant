"""Vị ngữ tất định của kiểm trích dẫn phân tầng (ADR-0003) và offset UTF-16."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from traffic_law_chatbot.pipeline.citation_check import (
    SENTINEL,
    check_citations,
    extract_legal_numbers,
    sanitize_answer_text,
)
from traffic_law_chatbot.pipeline.types import EvidenceChunk

FIXTURE = Path(__file__).parent / "fixtures" / "citation_golden.json"


def chunk(
    n: int,
    text: str = "",
    *,
    hieu_luc: str = "con_hieu_luc",
    chunk_id: str | None = None,
) -> EvidenceChunk:
    return EvidenceChunk(
        n=n,
        chunk_id=chunk_id or f"chunk-{n}",
        dia_chi=f"Điều {n}",
        noi_dung=text,
        doc_id=f"doc-{n}",
        check_text=text,
        hieu_luc=hieu_luc,  # type: ignore[arg-type]
    )


def kinds(errors) -> list[str]:
    return [error.kind for error in errors]


@pytest.mark.parametrize(
    "case", json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"], ids=lambda case: case["name"]
)
def test_golden_offsets_slice_exactly_matches_error_text(case: dict[str, object]) -> None:
    texts = case["check_texts"]
    chunks = [chunk(index, text) for index, text in enumerate(texts, start=1)]
    outcome = check_citations(str(case["text"]), chunks)

    assert outcome.normalized_text == case["text"]
    for field in ("hard", "soft"):
        errors = outcome.hard_errors if field == "hard" else outcome.soft_errors
        expected = case[field]
        assert [
            {"kind": error.kind, "sentence": error.sentence, "start": error.start, "end": error.end, "text": error.text}
            for error in errors
        ] == expected
        for error in errors:
            # Hợp đồng với frontend: warnRanges tô đúng `error.text` trên văn bản đã chuẩn hoá.
            assert outcome.normalized_text[error.start : error.end] == error.text


def test_sanitize_removes_markdown_and_non_bmp_before_offsets() -> None:
    raw = "**Kết luận:** 🚗 Mức phạt [1].\r\n## Chi tiết:\n- `Căn cứ` __điều__ [1]."
    normalized = sanitize_answer_text(raw)

    assert normalized == "Kết luận:  Mức phạt [1].\nChi tiết:\n- Căn cứ điều [1]."
    # Không còn ký tự ngoài BMP nên độ dài Python bằng độ dài UTF-16 của JavaScript.
    assert len(normalized) == len(normalized.encode("utf-16-le")) // 2

    outcome = check_citations(raw, [chunk(1, "Mức phạt 400.000 đồng.")])
    assert outcome.normalized_text == normalized
    assert outcome.cited_numbers == (1,)


def test_external_citation_is_hard() -> None:
    outcome = check_citations("Kết luận: Mức phạt [99].", [chunk(1, "Mức phạt 400.000 đồng.")])

    assert "trich_dan_ngoai_bang_chung" in kinds(outcome.hard_errors)
    external = next(error for error in outcome.hard_errors if error.kind == "trich_dan_ngoai_bang_chung")
    assert outcome.normalized_text[external.start : external.end] == "[99]"


def test_repealed_citation_is_hard_unless_whitelisted() -> None:
    evidence = [chunk(1, "Quy định cũ.", hieu_luc="bi_bai_bo", chunk_id="49:Điều83")]

    blocked = check_citations("Kết luận: Mức phạt [1].", evidence)
    allowed = check_citations("Kết luận: Mức phạt [1].", evidence, allowed_repealed_chunk_ids={"49:Điều83"})

    assert "trich_dan_dieu_khoan_bai_bo" in kinds(blocked.hard_errors)
    assert blocked.hard_errors[0].text == "[1]"
    assert allowed.hard_errors == ()


def test_sentence_without_citation_is_hard_and_whole_answer_without_citation_is_hard() -> None:
    no_cite_line = check_citations("Kết luận: Mức phạt 400.000 đồng.", [chunk(1, "Mức phạt 400.000 đồng.")])
    no_valid_at_all = check_citations("Kết luận: Mức phạt [0].", [chunk(1, "Mức phạt 400.000 đồng.")])

    assert kinds(no_cite_line.hard_errors) == ["cau_khong_trich_dan"]
    assert no_cite_line.hard_errors[0].text == "Mức phạt 400.000 đồng."
    assert "cau_khong_trich_dan" in kinds(no_valid_at_all.hard_errors)
    assert no_valid_at_all.cited_numbers == ()


def test_sentence_after_last_citation_without_number_is_hard() -> None:
    outcome = check_citations(
        "Kết luận: Mức phạt 400.000 đồng [1]. Người vi phạm còn bị tước giấy phép.",
        [chunk(1, "Mức phạt 400.000 đồng.")],
    )

    assert kinds(outcome.hard_errors) == ["cau_khong_trich_dan"]
    assert outcome.hard_errors[0].text == "Người vi phạm còn bị tước giấy phép."
    assert outcome.hard_errors[0].sentence == 2


def test_number_after_last_citation_in_same_sentence_matching_is_clean() -> None:
    outcome = check_citations(
        "Kết luận: Căn cứ [1], mức phạt 400.000-600.000 đồng.",
        [chunk(1, "Phạt tiền từ 400.000 đồng đến 600.000 đồng.")],
    )

    assert outcome.hard_errors == ()
    assert outcome.soft_errors == ()
    assert outcome.status == "answer"


def test_number_after_last_citation_in_same_sentence_mismatch_is_soft() -> None:
    outcome = check_citations(
        "Kết luận: Căn cứ [1], mức phạt 400.000 đồng.",
        [chunk(1, "Mức phạt 600.000 đồng.")],
    )

    assert outcome.hard_errors == ()
    assert kinds(outcome.soft_errors) == ["con_so_khong_khop"]
    assert outcome.soft_errors[0].text == "400.000"


def test_number_in_sentence_after_last_citation_is_uncovered() -> None:
    outcome = check_citations(
        "Kết luận: Căn cứ [1]. Mức phạt 400.000 đồng.",
        [chunk(1, "Căn cứ Điều 6.")],
    )

    assert outcome.hard_errors == ()
    assert kinds(outcome.soft_errors) == ["con_so_khong_trich_dan"]
    assert outcome.soft_errors[0].text == "400.000"


def test_line_starting_with_citation_treats_later_number_as_covered() -> None:
    outcome = check_citations("[1] Mức phạt 400.000 đồng.", [chunk(1, "Mức phạt 400.000 đồng.")])

    assert outcome.hard_errors == ()
    assert outcome.soft_errors == ()


def test_same_value_different_unit_group_mismatches() -> None:
    outcome = check_citations("Kết luận: Thời hạn 24 tháng [1].", [chunk(1, "Thời hạn 24 giờ.")])

    assert outcome.hard_errors == ()
    assert kinds(outcome.soft_errors) == ["con_so_khong_khop"]
    assert outcome.soft_errors[0].text == "24"


def test_ranges_match_both_ends_with_unit_group() -> None:
    evidence = [chunk(1, "Phạt tiền từ 4.000.000 đồng đến 6.000.000 đồng.")]

    outcome = check_citations("Kết luận: Phạt từ 4 đến 6 triệu đồng [1].", evidence)

    assert outcome.hard_errors == ()
    assert outcome.soft_errors == ()


def test_document_numbers_dates_and_addresses_are_ignored() -> None:
    evidence = [chunk(1, "Theo Điều 6, ngày 01/01/2025, mức phạt 400.000 đồng.")]

    outcome = check_citations(
        "Kết luận: Theo Điều 6, ngày 01/01/2025 và Nghị định 168/2024/NĐ-CP, mức phạt 400.000 đồng [1].",
        evidence,
    )

    assert outcome.hard_errors == ()
    assert outcome.soft_errors == ()


def test_extract_legal_numbers_normalizes_vietnamese_and_english_notation() -> None:
    numbers = extract_legal_numbers("4.000.000 đồng, 0,25 miligam, 50 km/h, 12%, 24 tháng")

    assert [(number.value, number.group) for number in numbers] == [
        (4_000_000.0, "money"),
        (0.25, "alcohol"),
        (50.0, "speed"),
        (12.0, "percent"),
        (24.0, "month"),
    ]


def test_metadata_only_is_exempt_from_citation_but_rejects_citation_markers() -> None:
    outcome = check_citations("Kết luận: Văn bản chỉ có metadata.", [], check_mode="metadata_only")

    assert outcome.status == "answer"
    assert outcome.check_mode == "metadata_only"
    assert outcome.hard_errors == ()
    assert outcome.soft_errors == ()

    with pytest.raises(ValueError, match="metadata_only"):
        check_citations("Kết luận: Xem [1].", [], check_mode="metadata_only")


def test_sentinel_abstains_without_citation_errors() -> None:
    outcome = check_citations(SENTINEL, [chunk(1, "Không liên quan.")])

    assert outcome.status == "refusal"
    assert outcome.abstained is True
    assert outcome.hard_errors == ()


def test_length_units_do_not_match_across_groups_or_auto_convert() -> None:
    mm_evidence = [chunk(1, "Chiều cao chữ 33 mm.")]
    meter_evidence = [chunk(1, "Khoảng cách 1 m.")]

    wrong_unit = check_citations("Kết luận: Chiều cao chữ 33 cm [1].", mm_evidence)
    no_auto_convert = check_citations("Kết luận: Khoảng cách 100 cm [1].", meter_evidence)
    exact_match = check_citations("Kết luận: Chiều cao chữ 33 mm [1].", mm_evidence)

    assert wrong_unit.status == "answer_warning"
    assert [(e.kind, e.text) for e in wrong_unit.soft_errors] == [("con_so_khong_khop", "33")]
    assert no_auto_convert.status == "answer_warning"
    assert [(e.kind, e.text) for e in no_auto_convert.soft_errors] == [("con_so_khong_khop", "100")]
    assert exact_match.status == "answer"
    assert exact_match.hard_errors == ()
    assert exact_match.soft_errors == ()


def test_attached_length_units_are_checked_and_avoid_non_length_collisions() -> None:
    evidence = [chunk(1, "- Nếu B ≤ 30cm thì a = 10cm.")]
    outcome = check_citations("Kết luận: Nếu B ≤ 31cm thì a = 11cm [1].", evidence)

    assert outcome.status == "answer_warning"
    assert [(e.kind, e.text) for e in outcome.soft_errors] == [
        ("con_so_khong_khop", "31"),
        ("con_so_khong_khop", "11"),
    ]
    for error in outcome.soft_errors:
        assert outcome.normalized_text[error.start : error.end] == error.text

    parsed = extract_legal_numbers("30cm, 50mm, 3m, 100 ml, 25 mg, 5 mA, 12 m2, 4.000.000 đồng, 1.500 m")
    assert [(n.value, n.group) for n in parsed] == [
        (30.0, "length_cm"),
        (50.0, "length_mm"),
        (3.0, "length_m"),
        (25.0, "alcohol"),
        (5.0, None),
        (12.0, None),
        (4_000_000.0, "money"),
        (1500.0, "length_m"),
    ]


@pytest.mark.parametrize(
    ("quantity", "number", "length"),
    [
        ("30mm/s", "30", "mm"),
        ("30mm / s", "30", "mm"),
        ("15m/s", "15", "m"),
        ("1.5m/s", "1.5", "m"),
        ("1,5m\t/ s", "1,5", "m"),
    ],
)
def test_compound_units_do_not_supply_lengths_or_formula_coefficients(
    quantity: str, number: str, length: str
) -> None:
    assert extract_legal_numbers(quantity) == []
    answer = f"Kết luận: {quantity} [1]."
    for source in (number, f"{number} {length}", f"{number} {length}/phút", f"99 {length}/s"):
        result = check_citations(answer, [chunk(1, source)])
        assert result.status == "answer_warning"
        assert [(e.kind, e.text) for e in result.soft_errors] == [("con_so_khong_khop", number)]
    assert check_citations(answer, [chunk(1, f"{number} {length} / s")]).status == "answer"


@pytest.mark.parametrize(
    ("source", "correct", "wrong", "number"),
    [
        ("Biển R.412m", "Biển R.412m", "Dài 412 m", "412"),
        ("Ø40 - Ø50", "Ø 50", "Ø999", "999"),
        ("Ø40 - Ø50", "Ø40-50", "Ø40-51", "51"),
        ("Đường kính 40 mm và 50 mm", "Đường kính Ø40-50 mm", "Đường kính Ø41-50 mm", "41"),
        ("Đường kính Ø40-50 mm", "Đường kính 40-50 mm", "Đường kính 40 cm", "40"),
        ("L = V²W / 155", "L = V²W/155", "L = V²W/999", "999"),
        ("0.50mg/l", "0,5 mg/l", "0.25mg/l", "0.25"),
        ("1.5km/h", "1,5 km/h", "1.6km/h", "1.6"),
        ("1,5 m²", "1.5m²", "1,7m²", "1,7"),
        ("10 mm/s và 20 mm/s", "10-20 milimét/s", "11-20 mm/s", "11"),
        ("Bề rộng 10 và vận tốc 20 mm/s", "20 mm/s", "10-20 mm/s", "10"),
        ("50 mm / 100 m", "50mm/100m", "50mm/101m", "101"),
        ("3.500 kg đến 7.500 kg", "3.500 đến 7.500 kg", "3.501 đến 7.500 kg", "3.501"),
        ("4.000 m2 và 20.000 m2", "4.000 đến 20.000 m²", "4.001 đến 20.000 m²", "4.001"),
        ("trang 4; trang 5; trang 6", "trang 4, 5 và 6", "trang 4, 5 và 7", "7"),
        ("QCVN 41:2024/BGTVT", "Theo QCVN 41:2024", "Độ dài 2024", "2024"),
        ("Tuyến ĐT.830", "Tuyến ĐT.830", "Hệ số 830", "830"),
        ("QCVN 07-4:2023/BXD", "Theo QCVN 07-4:2023", "Gồm 4 phần", "4"),
    ],
)
def test_quantity_boundaries_and_offsets(source: str, correct: str, wrong: str, number: str) -> None:
    evidence = [chunk(1, source)]
    assert check_citations(f"{correct} [1].", evidence).status == "answer"
    result = check_citations(f"{wrong} [1].", evidence)
    assert result.status == "answer_warning"
    assert [(e.kind, e.text) for e in result.soft_errors] == [("con_so_khong_khop", number)]
    error = result.soft_errors[0]
    assert result.normalized_text[error.start : error.end] == number


def test_visual_table_title_is_not_geometry() -> None:
    evidence = [replace(chunk(1, "Bảng 3 — Biểu tượng, trang PDF 18"), visual_only=True)]
    assert check_citations("Bảng 3 (trang 18) [1].", evidence).status == "answer"
    for claim in ("Bảng 18", "Tọa độ 3", "Chiều dài 3 m"):
        assert check_citations(f"{claim} [1].", evidence).status == "answer_warning"


def test_non_length_tokens_cannot_supply_bare_numbers() -> None:
    assert extract_legal_numbers("R.412m, R.413m, ĐT.830, QCVN 07-4:2023/BXD và Hình I.444m") == []
    assert extract_legal_numbers("10-20 mm/s") == []
    assert [(n.value, n.group) for n in extract_legal_numbers("50 mm / 100 m")] == [
        (50, "length_mm"),
        (100, "length_m"),
    ]
    for quantity in ("1,5m²", "1.5m2", "1.5kg"):
        assert check_citations(f"{quantity} [1].", [chunk(1, "1 và 1,5")]).status == "answer_warning"


def test_decimal_zero_prefix_and_formula_coefficients() -> None:
    formula_line = "hoặc L = 0.625V.W (khi V > 60 km/h) (2)"
    parsed = extract_legal_numbers(formula_line)
    assert [(n.value, n.group) for n in parsed] == [
        (0.625, None),
        (60.0, "speed"),
        (2.0, None),
    ]
    assert [(n.value, n.group) for n in extract_legal_numbers("0.625, 0.5a, 1.25x")] == [
        (0.625, None),
        (0.5, None),
        (1.25, None),
    ]

    mismatch = check_citations("Kết luận: L = 0.999V.W [1].", [chunk(1, formula_line)])
    prefix_mismatch = check_citations("Kết luận: Hệ số 0.999V.W [1].", [chunk(1, formula_line)])
    exact = check_citations("Kết luận: L = 0.625V.W [1].", [chunk(1, formula_line)])

    assert mismatch.status == "answer_warning"
    assert [(e.kind, e.text) for e in mismatch.soft_errors] == [("con_so_khong_khop", "0.999")]
    assert mismatch.normalized_text[mismatch.soft_errors[0].start : mismatch.soft_errors[0].end] == "0.999"
    assert prefix_mismatch.status == "answer_warning"
    assert [(e.kind, e.text) for e in prefix_mismatch.soft_errors] == [("con_so_khong_khop", "0.999")]
    assert exact.status == "answer"
    assert exact.soft_errors == ()
    assert exact.hard_errors == ()


def test_leading_zero_thousands_and_multilevel_headings_do_not_crash_or_misparse() -> None:
    money_exact = check_citations("Kết luận: 04.000.000 đồng [1].", [chunk(1, "4.000.000 đồng")])
    money_decimal_comma = check_citations("Kết luận: 1.200.000,5 đồng [1].", [chunk(1, "1200000,5 đồng")])
    money_decimal_wrong = check_citations("Kết luận: 1.200.000,5 đồng [1].", [chunk(1, "1200000 đồng")])
    money_small = check_citations("Kết luận: 04.000 đồng [1].", [chunk(1, "4.000 đồng")])
    money_wrong = check_citations("Kết luận: 04.000 đồng [1].", [chunk(1, "4 đồng")])
    heading_chunk = chunk(1, "4.1.1. Hiệu lệnh của người điều khiển.\nVạch 1.2.3a.")
    heading_answer = check_citations("Kết luận: Vạch 1.2.3a và 30cm [1].", [heading_chunk, chunk(2, "30 cm")])
    heading_list = check_citations("Kết luận: Tại 4.1.1,4.1.2 [1].", [heading_chunk])
    width_list = check_citations("Kết luận: Khoảng bề rộng 10,20,30cm [1].", [chunk(1, "Rộng 15 cm.")])
    width_list_match = check_citations("Kết luận: Bề rộng 10,20,30cm [1].", [chunk(1, "Rộng 10 cm, 20 cm, 30 cm.")])

    assert money_exact.status == "answer"
    assert money_decimal_comma.status == "answer"
    assert [(e.kind, e.text) for e in money_decimal_wrong.soft_errors] == [("con_so_khong_khop", "1.200.000,5")]
    assert money_small.status == "answer"
    assert money_wrong.status == "answer_warning"
    assert [(e.kind, e.text) for e in money_wrong.soft_errors] == [("con_so_khong_khop", "04.000")]
    assert heading_answer.status == "answer_warning"
    assert [(e.kind, e.text) for e in heading_answer.soft_errors] == [("con_so_khong_khop", "30")]
    assert heading_list.status == "answer"
    assert width_list.status == "answer_warning"
    assert [(e.kind, e.text) for e in width_list.soft_errors] == [
        ("con_so_khong_khop", "10"),
        ("con_so_khong_khop", "20"),
        ("con_so_khong_khop", "30"),
    ]
    assert width_list_match.status == "answer"


def test_marking_codes_do_not_fabricate_decimal_evidence() -> None:
    marking_code_evidence = [chunk(1, "Vạch 3.1a là vạch đơn; Vạch 3.1b là vạch đôi. Tỷ lệ L1/L2 = 1:1.")]
    ratio_mismatch = check_citations("Kết luận: Tỷ lệ L1/L2 = 3,1 [1].", marking_code_evidence)
    listed_codes = check_citations("Kết luận: Vạch 3.1a và 3.1b [1].", marking_code_evidence)
    comma_codes = check_citations("Kết luận: Vạch 3.1a, 3.1b; 3.1a [1].", marking_code_evidence)
    width_evidence = [chunk(1, "Vạch 2.2 là vạch đơn, liền nét, màu trắng, bề rộng vạch 15 cm.")]
    width_wrong_spaced = check_citations("Kết luận: Bề rộng vạch 25 cm [1].", width_evidence)
    width_wrong_attached = check_citations("Kết luận: Bề rộng vạch 25cm [1].", width_evidence)
    width_exact = check_citations("Kết luận: Vạch rộng 15 cm [1].", width_evidence)
    single_30 = [
        chunk(
            1,
            "Hình G.12 - Minh họa.\n"
            "Vạch 2.3 là vạch đơn, màu trắng, bề rộng vạch 30 cm. Tỷ lệ L1/L2 = 1:1.",
        )
    ]
    spaced_list = check_citations("Kết luận: Bề rộng vạch 1, 12, 30cm [1].", single_30)
    and_list = check_citations("Kết luận: Bề rộng vạch 1, 12 và 30 cm [1].", single_30)
    decimal_list = check_citations("Kết luận: Bề rộng vạch 10.5, 20.5, 30 cm [1].", single_30)
    range_evidence = [chunk(1, "Bề rộng vạch 15 cm \u2013 20 cm. Tỷ lệ L1/L2 = 1:1.")]
    range_wrong = check_citations("Kết luận: Bề rộng vạch 10\u201320 cm [1].", range_evidence)
    range_wrong_word = check_citations("Kết luận: Bề rộng vạch 10 đến 20 cm [1].", range_evidence)
    range_exact = check_citations("Kết luận: Bề rộng vạch 15\u201320 cm [1].", range_evidence)
    and_pair_exact = check_citations("Kết luận: Bề rộng vạch 15 và 20 cm [1].", range_evidence)
    and_list_ratio = check_citations("Kết luận: Bề rộng vạch 1, 15 và 20 cm [1].", range_evidence)
    ratio_wrong_and_width = check_citations(
        "Kết luận: Tỷ lệ L1/L2 và bề rộng vạch lần lượt là 1:15 và 20 cm [1].",
        range_evidence,
    )
    ratio_wrong_spaced = check_citations(
        "Kết luận: Tỷ lệ L1/L2 và bề rộng vạch lần lượt là 1 : 15 và 20 cm [1].",
        range_evidence,
    )
    ratio_wrong_nbsp = check_citations(
        "Kết luận: Tỷ lệ L1/L2 và bề rộng vạch lần lượt là 1:\u00a015 và 20 cm [1].",
        range_evidence,
    )
    ratio_exact_and_width = check_citations(
        "Kết luận: Tỷ lệ L1/L2 và bề rộng vạch lần lượt là 1:1 và 20 cm [1].",
        range_evidence,
    )
    ratio_exact_nbsp = check_citations(
        "Kết luận: Tỷ lệ L1/L2 và bề rộng vạch lần lượt là 1:\u00a01 và 20 cm [1].",
        range_evidence,
    )
    ratio_comma_source = check_citations(
        "Kết luận: Bề rộng vạch 1 cm [1].",
        [chunk(1, "Tỷ lệ L1/L2 = 1:1, 20 cm là bề rộng vạch.")],
    )
    ratio_nbsp_source = check_citations(
        "Kết luận: Bề rộng vạch 1 cm [1].",
        [chunk(1, "Tỷ lệ L1/L2 = 1:\u00a01, 20 cm là bề rộng vạch.")],
    )
    figure_code_and_width = check_citations(
        "Kết luận: Bề rộng vạch 12 cm [1].",
        [chunk(1, "Hình G.12 và 30 cm là bề rộng vạch.")],
    )
    figure_num_and_width = check_citations(
        "Kết luận: Bề rộng vạch 12 cm [1].",
        [chunk(1, "Hình 12 và 30 cm là bề rộng vạch.")],
    )
    label_colon_vach_dash = check_citations("Kết luận: Bề rộng vạch 2.3: 12\u201330 cm [1].", single_30)
    label_colon_vach_word = check_citations("Kết luận: Vạch 2.3: 12 đến 30 cm [1].", single_30)
    label_colon_figure_code = check_citations("Kết luận: Hình G.12: 12\u201330 cm [1].", single_30)
    label_colon_figure_num = check_citations("Kết luận: Hình 12: 12\u201330 cm [1].", single_30)
    label_colon_source_match = check_citations(
        "Kết luận: Bề rộng vạch 15 cm [1].",
        [chunk(1, "Vạch 2.3: 15\u201320 cm.")],
    )
    of_vach_range_dash = check_citations("Kết luận: Bề rộng của vạch 10.5\u201320 cm [1].", range_evidence)
    of_vach_range_word = check_citations("Kết luận: Bề rộng của vạch 10.5 đến 20 cm [1].", range_evidence)
    label_dash_evidence = [chunk(1, "Vạch 4.2: bề rộng vạch 20 cm.")]
    label_dash = check_citations("Kết luận: Vạch 4.2 \u2013 20 cm [1].", label_dash_evidence)
    width_dash_range = check_citations("Kết luận: Bề rộng vạch 4.2\u201320 cm [1].", label_dash_evidence)
    mixed_units = check_citations("Kết luận: 10 mm, 20 cm [1].", [chunk(1, "10 cm, 20 cm.")])
    code_list_before_len = check_citations("Kết luận: Vạch 4.1, 4.2 và 20 cm [1].", label_dash_evidence)

    assert ratio_mismatch.status == "answer_warning"
    assert [(e.kind, e.text) for e in ratio_mismatch.soft_errors] == [("con_so_khong_khop", "3,1")]
    assert listed_codes.status == "answer"
    assert comma_codes.status == "answer"
    assert width_wrong_spaced.status == "answer_warning"
    assert [(e.kind, e.text) for e in width_wrong_spaced.soft_errors] == [("con_so_khong_khop", "25")]
    assert width_wrong_attached.status == "answer_warning"
    assert [(e.kind, e.text) for e in width_wrong_attached.soft_errors] == [("con_so_khong_khop", "25")]
    assert width_exact.status == "answer"
    assert spaced_list.status == "answer_warning"
    assert [(e.kind, e.text) for e in spaced_list.soft_errors] == [
        ("con_so_khong_khop", "1"),
        ("con_so_khong_khop", "12"),
    ]
    for error in spaced_list.soft_errors:
        assert spaced_list.normalized_text[error.start : error.end] == error.text
    assert and_list.status == "answer_warning"
    assert [(e.kind, e.text) for e in and_list.soft_errors] == [
        ("con_so_khong_khop", "1"),
        ("con_so_khong_khop", "12"),
    ]
    assert decimal_list.status == "answer_warning"
    assert [(e.kind, e.text) for e in decimal_list.soft_errors] == [
        ("con_so_khong_khop", "10.5"),
        ("con_so_khong_khop", "20.5"),
    ]
    assert [(e.kind, e.text) for e in range_wrong.soft_errors] == [("con_so_khong_khop", "10")]
    assert [(e.kind, e.text) for e in range_wrong_word.soft_errors] == [("con_so_khong_khop", "10")]
    assert range_exact.status == "answer"
    assert and_pair_exact.status == "answer"
    assert and_list_ratio.status == "answer_warning"
    assert [(e.kind, e.text) for e in and_list_ratio.soft_errors] == [("con_so_khong_khop", "1")]
    assert ratio_wrong_and_width.status == "answer_warning"
    assert [(e.kind, e.text) for e in ratio_wrong_and_width.soft_errors] == [("con_so_khong_khop", "15")]
    assert ratio_wrong_spaced.status == "answer_warning"
    assert [(e.kind, e.text) for e in ratio_wrong_spaced.soft_errors] == [("con_so_khong_khop", "15")]
    assert ratio_wrong_nbsp.status == "answer_warning"
    assert [(e.kind, e.text) for e in ratio_wrong_nbsp.soft_errors] == [("con_so_khong_khop", "15")]
    assert ratio_exact_and_width.status == "answer"
    assert ratio_exact_nbsp.status == "answer"
    assert ratio_comma_source.status == "answer_warning"
    assert [(e.kind, e.text) for e in ratio_comma_source.soft_errors] == [("con_so_khong_khop", "1")]
    assert ratio_nbsp_source.status == "answer_warning"
    assert [(e.kind, e.text) for e in ratio_nbsp_source.soft_errors] == [("con_so_khong_khop", "1")]
    assert figure_code_and_width.status == "answer_warning"
    assert [(e.kind, e.text) for e in figure_code_and_width.soft_errors] == [("con_so_khong_khop", "12")]
    assert figure_num_and_width.status == "answer_warning"
    assert [(e.kind, e.text) for e in figure_num_and_width.soft_errors] == [("con_so_khong_khop", "12")]
    assert label_colon_vach_dash.status == "answer_warning"
    assert [(e.kind, e.text) for e in label_colon_vach_dash.soft_errors] == [("con_so_khong_khop", "12")]
    assert label_colon_vach_word.status == "answer_warning"
    assert [(e.kind, e.text) for e in label_colon_vach_word.soft_errors] == [("con_so_khong_khop", "12")]
    assert label_colon_figure_code.status == "answer_warning"
    assert [(e.kind, e.text) for e in label_colon_figure_code.soft_errors] == [("con_so_khong_khop", "12")]
    assert label_colon_figure_num.status == "answer_warning"
    assert [(e.kind, e.text) for e in label_colon_figure_num.soft_errors] == [("con_so_khong_khop", "12")]
    second_12_start = label_colon_figure_num.normalized_text.rindex("12")
    assert label_colon_figure_num.soft_errors[0].start == second_12_start
    assert label_colon_figure_num.soft_errors[0].end == second_12_start + 2
    assert label_colon_source_match.status == "answer"
    assert of_vach_range_dash.status == "answer_warning"
    assert [(e.kind, e.text) for e in of_vach_range_dash.soft_errors] == [("con_so_khong_khop", "10.5")]
    assert of_vach_range_word.status == "answer_warning"
    assert [(e.kind, e.text) for e in of_vach_range_word.soft_errors] == [("con_so_khong_khop", "10.5")]
    assert label_dash.status == "answer"
    assert width_dash_range.status == "answer_warning"
    assert [(e.kind, e.text) for e in width_dash_range.soft_errors] == [("con_so_khong_khop", "4.2")]
    assert mixed_units.status == "answer_warning"
    assert [(e.kind, e.text) for e in mixed_units.soft_errors] == [("con_so_khong_khop", "10")]
    assert code_list_before_len.status == "answer"


def test_length_units_do_not_cross_newlines_compound_units_or_untyped_values() -> None:
    ocr_split = [chunk(1, "B\n50\nm\na\nt")]
    wrong_m = check_citations("Kết luận: Chiều rộng 50 m [1].", ocr_split)
    wrong_mm = check_citations("Kết luận: Chiều rộng 50 mm [1].", ocr_split)
    compound = check_citations("Kết luận: 10 mm / s [1].", [chunk(1, "10 mm")])
    compound_attached = check_citations("Kết luận: 10mm / s [1].", [chunk(1, "10 mm")])
    long_name_match = check_citations("Kết luận: Rộng 30cm [1].", [chunk(1, "Rộng 30 xentimét.")])
    untyped_to_m = check_citations("Kết luận: Dài 3 m [1].", [chunk(1, "Dài 3.")])
    m_to_untyped = check_citations("Kết luận: Dài 3 [1].", [chunk(1, "Dài 3 m.")])
    param_prefix = check_citations("Kết luận: Thông  số 31cm [1].", [chunk(1, "B ≤ 30cm")])
    coeff_double_space = check_citations(
        "Kết luận: Hệ  số 0.999V.W [1].",
        [chunk(1, "hoặc L = 0.625V.W (khi V > 60 km/h) (2)")],
    )
    dotless_i_answer = check_citations(
        "Kết luận: Bề rộng vạch 15 đến 20 xent\u0131m\u00e9t [1].",
        [chunk(1, "Bề rộng vạch 15 cm \u2013 20 cm.")],
    )
    dotted_i_evidence = check_citations(
        "Kết luận: Rộng 15\u201320 mm [1].",
        [chunk(1, "Rộng 15\u201320 M\u0130L\u0130M\u00c9T.")],
    )
    compound_list = check_citations("Kết luận: 10, 20 mm / s [1].", [chunk(1, "10 mm")])
    comma_newline_split = check_citations("Kết luận: Bề rộng vạch 10 cm [1].", [chunk(1, "10,\n20 cm")])

    assert wrong_m.status == "answer_warning"
    assert wrong_mm.status == "answer_warning"
    assert compound.status == "answer_warning"
    assert compound_attached.status == "answer_warning"
    assert long_name_match.status == "answer"
    assert untyped_to_m.status == "answer_warning"
    assert m_to_untyped.status == "answer_warning"
    assert [(e.kind, e.text) for e in param_prefix.soft_errors] == [("con_so_khong_khop", "31")]
    assert [(e.kind, e.text) for e in coeff_double_space.soft_errors] == [("con_so_khong_khop", "0.999")]
    assert dotless_i_answer.status == "answer"
    assert dotted_i_evidence.status == "answer"
    assert [(e.kind, e.text) for e in compound_list.soft_errors] == [
        ("con_so_khong_khop", "10"),
        ("con_so_khong_khop", "20"),
    ]
    assert comma_newline_split.status == "answer_warning"
    assert [(e.kind, e.text) for e in comma_newline_split.soft_errors] == [("con_so_khong_khop", "10")]
