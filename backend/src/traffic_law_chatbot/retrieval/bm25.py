"""Engine BM25F bằng Python thuần (ADR-0006).

Engine chỉ nhận token đã tách sẵn. Unigram và bigram có luồng chấm điểm riêng; trường
`header` được nhân trọng số `w_header` khi tính `tf` và độ dài tài liệu, bigram không ghép
xuyên ranh giới `header`/`body`.
"""

from __future__ import annotations

import math
from array import array
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise

from traffic_law_chatbot.config import Bm25Config
from traffic_law_chatbot.retrieval.text import TokenizedText, fold_vietnamese


@dataclass(frozen=True, slots=True)
class Bm25Params:
    k1: float = 1.5
    b: float = 0.75
    w_bi: float = 0.5
    w_header: float = 1.0
    unaccent_penalty: float = 0.85
    unaccent_oov_ratio: float = 0.30

    @classmethod
    def from_config(cls, config: Bm25Config) -> Bm25Params:
        return cls(
            k1=config.k1,
            b=config.b,
            w_bi=config.w_bi,
            w_header=config.w_header,
            unaccent_penalty=config.unaccent_penalty,
            unaccent_oov_ratio=config.unaccent_oov_ratio,
        )


class _Stream:
    """Một luồng chấm điểm (unigram hoặc bigram) với danh sách nghịch đảo dạng `array`."""

    def __init__(self, params: Bm25Params) -> None:
        self._params = params
        self._postings: dict[object, array] = {}
        self._lengths: list[float] = []
        self._average_length = 0.0

    def add(self, header: Sequence[object], body: Sequence[object]) -> int:
        doc = len(self._lengths)
        header_counts: dict[object, int] = {}
        for term in header:
            header_counts[term] = header_counts.get(term, 0) + 1
        body_counts: dict[object, int] = {}
        for term in body:
            body_counts[term] = body_counts.get(term, 0) + 1
        for term in header_counts.keys() | body_counts.keys():
            self._postings.setdefault(term, array("i")).extend(
                (doc, header_counts.get(term, 0), body_counts.get(term, 0))
            )
        self._lengths.append(self._params.w_header * len(header) + len(body))
        return doc

    def finalize(self) -> None:
        self._average_length = sum(self._lengths) / len(self._lengths) if self._lengths else 0.0

    @property
    def size(self) -> int:
        return len(self._lengths)

    def doc_freq(self, term: object) -> int:
        posting = self._postings.get(term)
        return len(posting) // 3 if posting else 0

    def score(self, weights: Mapping[object, float]) -> list[float]:
        scores = [0.0] * len(self._lengths)
        if not self._lengths or self._average_length <= 0:
            return scores
        k1, b, w_header = self._params.k1, self._params.b, self._params.w_header
        total = len(self._lengths)
        for term, weight in weights.items():
            posting = self._postings.get(term)
            if not posting:
                continue
            doc_freq = len(posting) // 3
            idf = math.log(1 + (total - doc_freq + 0.5) / (doc_freq + 0.5))
            boost = weight * idf * (k1 + 1)
            for position in range(0, len(posting), 3):
                doc = posting[position]
                term_freq = w_header * posting[position + 1] + posting[position + 2]
                normalizer = k1 * (1 - b + b * self._lengths[doc] / self._average_length)
                scores[doc] += boost * term_freq / (term_freq + normalizer)
        return scores


class Bm25Index:
    """Chỉ mục hai luồng (unigram, bigram) của một không gian token."""

    def __init__(self, params: Bm25Params) -> None:
        self._params = params
        self._unigram = _Stream(params)
        self._bigram = _Stream(params)

    def add(self, header: Sequence[str], body: Sequence[str]) -> None:
        self._unigram.add(header, body)
        self._bigram.add(list(pairwise(header)), list(pairwise(body)))

    def finalize(self) -> None:
        self._unigram.finalize()
        self._bigram.finalize()

    def doc_freq(self, unigram: str) -> int:
        return self._unigram.doc_freq(unigram)

    def score(self, phrases: Sequence[tuple[Sequence[str], float]]) -> list[float]:
        unigram_weights: dict[str, float] = {}
        bigram_weights: dict[tuple[str, str], float] = {}
        for phrase, weight in phrases:
            for term in phrase:
                unigram_weights[term] = unigram_weights.get(term, 0.0) + weight
            if self._params.w_bi and len(phrase) >= 2:
                for left, right in pairwise(phrase):
                    key = (left, right)
                    bigram_weights[key] = bigram_weights.get(key, 0.0) + weight
        scores = self._unigram.score(unigram_weights)
        if not self._params.w_bi or not bigram_weights:
            return scores
        for doc, bonus in enumerate(self._bigram.score(bigram_weights)):
            scores[doc] += self._params.w_bi * bonus
        return scores


class Bm25Engine:
    """Cặp chỉ mục chính (giữ dấu) và phụ (bỏ dấu) trên cùng danh sách chunk."""

    def __init__(self, params: Bm25Params) -> None:
        self._params = params
        self._primary = Bm25Index(params)
        self._unaccented = Bm25Index(params)
        self._doc_ids: list[str] = []

    def add(self, doc_id: str, tokens: TokenizedText) -> None:
        self._primary.add(tokens.header, tokens.body)
        self._unaccented.add(tokens.folded_header, tokens.folded_body)
        self._doc_ids.append(doc_id)

    def finalize(self) -> None:
        self._primary.finalize()
        self._unaccented.finalize()

    @property
    def size(self) -> int:
        return len(self._doc_ids)

    def oov_ratio(self, original_tokens: Sequence[str]) -> float:
        """Tỉ lệ unigram gốc của người dùng không có trong chỉ mục chính."""
        distinct = set(original_tokens)
        if not distinct:
            return 0.0
        missing = sum(1 for term in distinct if self._primary.doc_freq(term) == 0)
        return missing / len(distinct)

    def search(
        self,
        original_tokens: Sequence[str],
        phrases: Sequence[tuple[Sequence[str], float]],
        *,
        limit: int,
    ) -> list[tuple[str, float]]:
        if not original_tokens or not phrases:
            return []
        primary = self._primary.score(phrases)
        ranked = [(self._doc_ids[doc], score) for doc, score in enumerate(primary) if score > 0]
        if self.oov_ratio(original_tokens) >= self._params.unaccent_oov_ratio or not ranked:
            folded_phrases = [
                (tuple(fold_vietnamese(term) for term in phrase), weight) for phrase, weight in phrases
            ]
            folded = self._unaccented.score(folded_phrases)
            penalty = self._params.unaccent_penalty
            merged = {doc_id: score for doc_id, score in ranked}
            for doc, score in enumerate(folded):
                if score <= 0:
                    continue
                doc_id = self._doc_ids[doc]
                merged[doc_id] = max(merged.get(doc_id, 0.0), penalty * score)
            ranked = list(merged.items())
        ranked.sort(key=lambda item: (-item[1], item[0]))
        return ranked[:limit]

