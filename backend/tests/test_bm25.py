"""Tokenizer pháp lý, BM25F hai luồng và mở rộng truy vấn (P2-05, ADR-0006)."""

from __future__ import annotations

import pytest

from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.retrieval.bm25 import Bm25Engine, Bm25Index, Bm25Params
from traffic_law_chatbot.retrieval.expansion import expand_query, load_expansion_rules
from traffic_law_chatbot.retrieval.text import TokenizedText, fold_vietnamese, tokenize, tokenize_fields

QUERY_NORMALIZATION = Settings().resolved_corpus_dir() / "provenance" / "query_normalization.toml"


def _score_once(tokens: TokenizedText, params: Bm25Params, phrases: list[tuple[list[str], float]]) -> float:
    index = Bm25Index(params)
    index.add(tokens.header, tokens.body)
    index.finalize()
    return index.score(phrases)[0]


def test_tokenizer_keeps_legal_numbers_and_vietnamese_function_words() -> None:
    tokens = tokenize("Nghị định 168/2024/NĐ-CP, Điều 6: xe máy không đội mũ bảo hiểm")
    assert "168/2024/nđ-cp" in tokens
    assert {"điều", "6", "không", "đội"} <= set(tokens)
    # `nd-cp` là cách gõ ASCII của `nđ-cp` trong số hiệu.
    assert "168/2024/nđ-cp" in tokenize("168/2024/nd-cp")
    assert tokenize("QCVN 41:2024/BGTVT") == ["qcvn", "41:2024/bgtvt"]
    assert "49/vbhn-vpqh@2026-03-17" in tokenize("VBHN 49/VBHN-VPQH@2026-03-17")


def test_folding_keeps_diacritics_branch_distinct_from_unaccented_branch() -> None:
    assert fold_vietnamese("Điểm đ") == fold_vietnamese("Điểm d") == "diem d"
    # Chỉ mục chính phân biệt `đ` với `d`; chỉ mục phụ mới gập dấu.
    assert tokenize("Điểm đ") == ["điểm", "đ"]
    assert tokenize("Điểm d") == ["điểm", "d"]
    assert fold_vietnamese("  NỒNG   ĐỘ CỒN ") == "nong do con"


def test_bm25f_gives_header_terms_extra_weight() -> None:
    params = Bm25Params(w_header=3.0, w_bi=0.0)
    terms = [(["nồng", "độ", "cồn"], 1.0)]
    in_header = _score_once(tokenize_fields("Điều 6 nồng độ cồn", "quy định chung"), params, terms)
    in_body = _score_once(tokenize_fields("Điều 6", "nồng độ cồn khi lái xe"), params, terms)
    assert in_header > in_body > 0


def test_bigram_stream_never_crosses_header_body_boundary() -> None:
    params_no_bigram = Bm25Params(w_bi=0.0)
    params_bigram = Bm25Params(w_bi=5.0)
    terms = [(["máy", "đội"], 1.0)]
    # `máy` kết thúc header, `đội` mở đầu body → không được coi là bigram.
    split = tokenize_fields("xe máy", "đội mũ bảo hiểm")
    # Cùng hai tiếng nhưng liền nhau trong header → có bigram.
    adjacent = tokenize_fields("xe máy đội", "mũ bảo hiểm")

    assert _score_once(split, params_bigram, terms) == pytest.approx(_score_once(split, params_no_bigram, terms))
    assert _score_once(adjacent, params_bigram, terms) > _score_once(adjacent, params_no_bigram, terms)


def test_engine_ranks_chunks_matching_more_legal_terms_first() -> None:
    engine = Bm25Engine(Bm25Params())
    engine.add("ca-hai", tokenize_fields("Điều 6. Nồng độ cồn", "xử phạt người điều khiển xe"))
    engine.add("mot-tu", tokenize_fields("Điều 7. Nồng độ cồn", "mức phạt chung"))
    engine.add("khong-khop", tokenize_fields("Điều 8", "tốc độ tối đa"))
    engine.finalize()

    terms = ["người", "điều", "khiển"]
    ranked = engine.search(terms, [(terms, 1.0)], limit=3)
    assert ranked[0][0] == "ca-hai"
    assert ranked[0][1] > ranked[1][1] > 0


def test_unaccent_branch_activates_for_high_oov_query() -> None:
    engine = Bm25Engine(Bm25Params(unaccent_oov_ratio=0.30, unaccent_penalty=0.85))
    engine.add("co-dau", tokenize_fields("Điều 6. Nồng độ cồn", "xử phạt người điều khiển xe"))
    engine.add("khac", tokenize_fields("Điều 8", "tốc độ tối đa"))
    engine.finalize()

    accented = ["nồng", "độ", "cồn"]
    unaccented = ["nong", "do", "con"]
    assert engine.oov_ratio(accented) == 0.0
    assert engine.oov_ratio(unaccented) == 1.0
    assert engine.search(unaccented, [(unaccented, 1.0)], limit=3)[0][0] == "co-dau"


def test_query_expansion_only_uses_approved_rows_and_weights_ambiguity() -> None:
    rules = load_expansion_rules(QUERY_NORMALIZATION, ambiguous_weight=0.5)

    approved = expand_query("gplx của tôi", rules)
    assert approved.original == ("gplx", "của", "tôi")
    assert (("giấy", "phép", "lái", "xe"), 1.0) in approved.phrases

    ambiguous = expand_query("vượt đèn đỏ", rules)
    assert ambiguous.original == ("vượt", "đèn", "đỏ")
    assert (("đèn", "tín", "hiệu", "giao", "thông"), 0.5) in ambiguous.phrases

    # Dòng `status = "loại"` (xe đạp điện) không được nạp.
    rejected = expand_query("xe đạp điện", rules)
    assert rejected.phrases == ((("xe", "đạp", "điện"), 1.0),)


def test_xe_may_expansion_skips_xe_may_chuyen_dung() -> None:
    rules = load_expansion_rules(QUERY_NORMALIZATION, ambiguous_weight=0.5)
    expanded = expand_query("xe máy", rules)
    assert (("xe", "mô", "tô"), 1.0) in expanded.phrases
    assert (("xe", "gắn", "máy"), 1.0) in expanded.phrases
    assert expand_query("xe máy chuyên dùng", rules).phrases == ((("xe", "máy", "chuyên", "dùng"), 1.0),)


def test_expansion_does_not_create_phantom_bigrams_or_dilute_oov() -> None:
    rules = load_expansion_rules(QUERY_NORMALIZATION, ambiguous_weight=0.5)
    expanded = expand_query("vuot den do phat bao nhieu", rules)

    engine = Bm25Engine(Bm25Params(unaccent_oov_ratio=0.30, unaccent_penalty=0.85, w_bi=5.0))
    engine.add("muc-phat", tokenize_fields("Điều 6", "xử phạt người điều khiển xe"))
    engine.add("chi-co-den", tokenize_fields("Điều 4", "lắp đặt đèn tín hiệu giao thông"))
    engine.finalize()

    # OOV chỉ tính trên token gốc của người dùng (không bị 5 token có dấu mở rộng kéo xuống).
    assert engine.oov_ratio(expanded.original) >= 0.30
    ranked = dict(engine.search(expanded.original, expanded.phrases, limit=5))
    assert "muc-phat" in ranked

    # Bigram ma `("tô", "xe")` giữa 2 cụm `"xe mô tô, xe gắn máy"` không được chấm thưởng.
    xe_may = expand_query("xe máy", rules)
    phantom_score = _score_once(tokenize_fields("Điều 1", "tô xe"), Bm25Params(w_bi=5.0), list(xe_may.phrases))
    real_score = _score_once(tokenize_fields("Điều 1", "mô tô"), Bm25Params(w_bi=5.0), list(xe_may.phrases))
    assert real_score > phantom_score
