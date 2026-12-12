"""Công thức 13 độ đo + `Answerability Rate` của P7.

Mọi hàm ở đây là thuần, nhận dữ liệu đã chuẩn hoá và trả `None` khi không đủ dữ liệu để
tính — không bao giờ trả 0 thay cho "chưa đo được". Nhờ vậy báo cáo không thể biến dữ liệu
thiếu/lỗi thành đạt (ROADMAP P7, yêu cầu "dữ liệu lỗi không được tính thành đạt").

Định nghĩa và mẫu số được ghi trong `eval/README.md`; tóm tắt:

* `Recall@10 = |gold ∩ top10| / |gold|` (macro trên ca có nhãn chunk).
* `MRR@10 = 1/rank(gold đầu tiên)`; `nDCG@10` với gain nhị phân và chiết khấu `log2(rank+1)`.
* `Context Precision` = tỉ lệ chunk vàng trong bằng chứng cuối; `Context Recall` = tỉ lệ chunk
  vàng được bằng chứng phủ.
* `Citation Precision` = tỉ lệ trích dẫn trỏ đúng chunk vàng / số trích dẫn; `Citation Recall`
  = tỉ lệ chunk vàng được trích.
* `Abstention (OOD)` = tỉ lệ ca OOD kết thúc bằng `refusal`/`xa_giao` và thật sự từ chối (ADR-0010).
  Lượt `error` do provider/hạ tầng và lượt bị Budget Guard chặn **không** tính là từ chối đúng.
* `Answerability Rate` = tỉ lệ ca trả lời được kết thúc `answer`/`answer_warning`; từ chối nhầm ca
  trả lời được làm giảm chỉ số này.
* Cổng bãi bỏ kiểm mọi Lượt hỏi đã phát, kể cả lượt giữa của ca nhiều lượt.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from statistics import mean

from eval.results import BUDGET_REFUSAL_REASON, CaseRun
from eval.schema import GoldenCase

TOP_K = 10


def _unique(values: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(values))


def recall_at_k(gold: Collection[str], ranked: Sequence[str], k: int = TOP_K) -> float | None:
    if not gold:
        return None
    top = set(ranked[:k])
    return len(set(gold) & top) / len(set(gold))


def rank_of_first(gold: Collection[str], ranked: Sequence[str], k: int = TOP_K) -> int | None:
    gold_set = set(gold)
    for rank, chunk_id in enumerate(ranked[:k], start=1):
        if chunk_id in gold_set:
            return rank
    return None


def reciprocal_rank(gold: Collection[str], ranked: Sequence[str], k: int = TOP_K) -> float | None:
    rank = rank_of_first(gold, ranked, k)
    if rank is None:
        return 0.0 if gold else None
    return 1.0 / rank


def ndcg_at_k(gold: Collection[str], ranked: Sequence[str], k: int = TOP_K) -> float | None:
    gold_set = set(gold)
    if not gold_set:
        return None
    dcg = 0.0
    for rank, chunk_id in enumerate(ranked[:k], start=1):
        if chunk_id in gold_set:
            dcg += 1.0 / math.log2(rank + 1)
    ideal_hits = min(len(gold_set), k)
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    return dcg / idcg if idcg > 0 else None


def precision_at_k(gold: Collection[str], ranked: Sequence[str], k: int = TOP_K) -> float | None:
    top = ranked[:k]
    if not top or not gold:
        return None
    return len(set(gold) & set(top)) / len(top)


def citation_precision(cited: Collection[str], gold: Collection[str]) -> float | None:
    cited_unique = _unique(list(cited))
    if not cited_unique:
        return None
    return len(set(cited_unique) & set(gold)) / len(cited_unique)


def citation_recall(cited: Collection[str], gold: Collection[str]) -> float | None:
    if not gold:
        return None
    return len(set(cited) & set(gold)) / len(set(gold))


def mean_or_none(values: Sequence[float | None]) -> float | None:
    present = [value for value in values if value is not None]
    return mean(present) if present else None


def percentile(values: Sequence[float], quantile: float) -> float | None:
    """Percentile nội suy tuyến tính (cùng cách `numpy.percentile` mặc định)."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def repealed_citation_hits(case: GoldenCase, run: CaseRun) -> list[str]:
    """Chunk đã bãi bỏ bị trích mà ca không cho phép tra cứu lịch sử (cổng 0-tolerance).

    Kiểm trên **mọi** Lượt hỏi đã phát: câu trả lời ở lượt giữa cũng là câu trả lời đã phát
    (ADR-0010), nên vi phạm ở lượt giữa vẫn làm trượt cổng.
    """
    if case.expected.allows_repealed_citation:
        return []
    forbidden = set(case.expected.forbidden_cited_chunk_ids)
    hits: list[str] = []
    for turn in run.turn_views():
        status_by_chunk = {item.chunk_id: item.hieu_luc for item in turn.evidence}
        for chunk_id in turn.cited_chunk_ids:
            if status_by_chunk.get(chunk_id) == "bi_bai_bo" or chunk_id in forbidden:
                hits.append(chunk_id)
    return _unique(hits)


def constraint_violations(case: GoldenCase, run: CaseRun) -> list[str]:
    """Các vi phạm tất định ngoài cổng bãi bỏ: trạng thái sai, chữ cấm, trích bị cấm."""
    problems: list[str] = []
    if run.error:
        return [f"error:{run.error}"]
    expected = case.expected.status
    if expected != "any" and run.status != expected:
        problems.append(f"status:{run.status}!=expected:{expected}")
    lowered = run.answer_text.casefold()
    for substring in case.expected.forbidden_answer_substrings:
        if substring.casefold() in lowered:
            problems.append(f"forbidden_text:{substring}")
    forbidden = set(case.expected.forbidden_cited_chunk_ids)
    problems.extend(f"forbidden_citation:{chunk_id}" for chunk_id in run.cited_chunk_ids if chunk_id in forbidden)
    return _unique(problems)


def answerability(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase]) -> tuple[int, int]:
    """(số ca trả lời được đã trả lời, số ca trả lời được) — bỏ ca lỗi khỏi tử số."""
    answerable = [case for case in cases if case.is_answerable]
    answered = sum(1 for case in answerable if (run := runs.get(case.id)) and run.answered)
    return answered, len(answerable)


def abstention(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase]) -> tuple[int, int]:
    """(số ca OOD từ chối đúng, số ca OOD).

    Chỉ `refusal`/`xa_giao` không phải do ngân sách mới là từ chối đúng; `error` và `budget`
    không được tính (ADR-0010).
    """
    ood = [case for case in cases if case.expected.abstain]
    abstained = sum(
        1
        for case in ood
        if (run := runs.get(case.id)) is not None
        and not run.failed
        and run.is_genuine_refusal
        and run.refusal_reason != BUDGET_REFUSAL_REASON
    )
    return abstained, len(ood)
