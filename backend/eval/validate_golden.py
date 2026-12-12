"""Đối chiếu Golden Set với `corpus_v2` đã ghim (cần DB) — không đọc output chatbot.

Tách hai phần để kiểm được ngoại tuyến:

- `check_labels`: hàm thuần trên `CorpusFacts` (tập dữ kiện rút từ DB), có test fixture riêng.
- `fetch_corpus_facts`: truy vấn PostgreSQL thật để dựng `CorpusFacts`.

Chạy kiểm thật (sau `docker compose up -d db` và nạp corpus):

    uv run python -m eval.validate_golden
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from eval.schema import GoldenCase, load_golden_set

# Số hiệu văn bản trong câu hỏi, vd `160/2024/NĐ-CP`, `49/VBHN-VPQH`.
DOC_NUMBER = re.compile(r"\b(\d{1,4}/\d{4}/(?:NĐ-CP|QH\d{2}|VBHN-[A-ZĐ]+|TT-[A-ZĐ]+))\b")


def _covers(gold_chunk_id: str, source_id: str) -> bool:
    """Chunk vàng `A:Điều2` phủ `A:Điều2.Khoản2` vì thân chunk chứa khoản đó."""
    return source_id == gold_chunk_id or source_id.startswith(f"{gold_chunk_id}.")


@dataclass(frozen=True, slots=True)
class CorpusFacts:
    """Dữ kiện corpus cần cho việc kiểm nhãn, đã rút gọn thành các tập tra cứu O(1)."""

    chunk_status: Mapping[str, str]
    provision_ids: frozenset[str]
    stub_chunk_ids: frozenset[str]
    amendment_sources: Mapping[str, frozenset[str]]
    metadata_docs: Mapping[str, tuple[str, bool]]


@dataclass(frozen=True, slots=True)
class LabelReport:
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    coverage: Mapping[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors


def _gold_chunks(case: GoldenCase) -> tuple[str, ...]:
    return case.expected.gold_chunk_ids


def check_labels(cases: Sequence[GoldenCase], facts: CorpusFacts) -> LabelReport:
    errors: list[str] = []
    warnings: list[str] = []

    for case in cases:
        for chunk_id in (*_gold_chunks(case), *case.expected.forbidden_cited_chunk_ids):
            if chunk_id not in facts.chunk_status:
                errors.append(f"{case.id}: chunk không có trong corpus: {chunk_id}")
        for provision_id in case.expected.gold_provision_ids:
            if provision_id not in facts.provision_ids:
                errors.append(f"{case.id}: provision không có trong corpus: {provision_id}")

        gold = _gold_chunks(case)
        stubs = tuple(chunk_id for chunk_id in gold if chunk_id in facts.stub_chunk_ids)
        if case.expected.allows_repealed_citation and not stubs:
            errors.append(f"{case.id}: ca tra cứu lịch sử nhưng không nêu chunk bãi bỏ (repeal_spans kind=stub)")
        if stubs and not case.expected.allows_repealed_citation:
            errors.append(f"{case.id}: trích chunk bãi bỏ {list(stubs)} mà không bật `allows_repealed_citation`")

        if case.expected.evidence == "metadata_only":
            numbers = {match.group(1) for match in DOC_NUMBER.finditer(" ".join(case.turns))}
            if not numbers:
                errors.append(f"{case.id}: ca `metadata_only` nhưng câu hỏi không nêu số hiệu văn bản")
            for number in sorted(numbers):
                doc = facts.metadata_docs.get(number)
                if doc is None:
                    errors.append(f"{case.id}: văn bản {number} không có trong corpus")
                elif doc[1]:
                    errors.append(f"{case.id}: văn bản {number} đã `loaded` nên ca phải dùng `evidence=chunks`")

        # Chỉ cảnh báo khi câu trả lời dựa vào chunk đã bị sửa mà không nêu chunk sửa đổi tương ứng:
        # nếu chunk sửa đổi nằm trong gold thì đó chính là nội dung cần trả lời.
        amended = [
            chunk_id
            for chunk_id in gold
            if chunk_id not in facts.stub_chunk_ids
            and (facts.chunk_status.get(chunk_id) == "bi_sua_doi" or chunk_id in facts.amendment_sources)
        ]
        gold_set = set(gold)
        uncovered = [
            chunk_id
            for chunk_id in amended
            if not any(
                _covers(gold_chunk_id, source_id)
                for source_id in facts.amendment_sources.get(chunk_id, frozenset())
                for gold_chunk_id in gold_set
            )
        ]
        if uncovered and not (case.needs_human_review or case.amendment_scope_reviewed):
            warnings.append(
                f"{case.id}: gold chunk bị sửa đổi {uncovered} nhưng chưa đánh dấu "
                "`needs_human_review` hoặc `amendment_scope_reviewed`"
            )

    coverage = {
        "cases": len(cases),
        "turns": sum(len(case.turns) for case in cases),
        "multi_turn_cases": sum(1 for case in cases if len(case.turns) > 1),
        "answerable_cases": sum(1 for case in cases if case.is_answerable),
        "metadata_only_cases": sum(1 for case in cases if case.expected.evidence == "metadata_only"),
        "gold_chunk_ids": len({chunk_id for case in cases for chunk_id in _gold_chunks(case)}),
        "repealed_lookup_cases": sum(1 for case in cases if case.expected.allows_repealed_citation),
        "needs_human_review": sum(1 for case in cases if case.needs_human_review),
        "distinct_docs": len({chunk_id.split(":", 1)[0] for case in cases for chunk_id in _gold_chunks(case)}),
    }
    coverage.update({f"group_{group}": count for group, count in Counter(case.group for case in cases).items()})
    return LabelReport(errors=tuple(errors), warnings=tuple(warnings), coverage=coverage)


async def fetch_corpus_facts(dsn: str, cases: Sequence[GoldenCase]) -> CorpusFacts:
    """Rút dữ kiện corpus cho đúng các định danh Golden Set nhắc tới."""
    import psycopg

    chunk_ids = sorted(
        {chunk_id for case in cases for chunk_id in (*_gold_chunks(case), *case.expected.forbidden_cited_chunk_ids)}
    )
    provision_ids = sorted({pid for case in cases for pid in case.expected.gold_provision_ids})
    numbers = sorted({match.group(1) for case in cases for turn in case.turns for match in DOC_NUMBER.finditer(turn)})

    async with await psycopg.AsyncConnection.connect(dsn) as conn, conn.cursor() as cur:
        await cur.execute("SELECT chunk_id, status FROM chunks WHERE chunk_id = ANY(%s)", (chunk_ids,))
        chunk_status = {row[0]: row[1] for row in await cur.fetchall()}
        await cur.execute("SELECT id FROM provisions WHERE id = ANY(%s)", (provision_ids,))
        provision_rows = {row[0] for row in await cur.fetchall()}
        await cur.execute("SELECT DISTINCT chunk_id FROM repeal_spans WHERE kind = 'stub'")
        stub_chunk_ids = frozenset(row[0] for row in await cur.fetchall())
        await cur.execute("SELECT chunk_id, COALESCE(resolved_chunk_id, source_id) FROM amendment_links")
        sources: dict[str, set[str]] = {}
        for chunk_id, source_id in await cur.fetchall():
            sources.setdefault(chunk_id, set()).add(source_id)
        await cur.execute("SELECT number, status, loaded FROM documents WHERE number = ANY(%s)", (numbers,))
        metadata_docs = {row[0]: (row[1], row[2]) for row in await cur.fetchall()}

    return CorpusFacts(
        chunk_status=chunk_status,
        provision_ids=frozenset(provision_rows),
        stub_chunk_ids=stub_chunk_ids,
        amendment_sources={chunk_id: frozenset(values) for chunk_id, values in sources.items()},
        metadata_docs=metadata_docs,
    )


def _main(argv: Sequence[str] | None = None) -> int:
    from traffic_law_chatbot.config import Settings

    parser = argparse.ArgumentParser(description="Đối chiếu nhãn Golden Set P7 với corpus_v2 đã ghim.")
    parser.add_argument("--golden", help="đường dẫn golden_set.jsonl (mặc định: cạnh module)")
    parser.add_argument("--database-url", help="DSN corpus (mặc định: DATABASE_URL trong Settings)")
    args = parser.parse_args(argv)

    cases = load_golden_set(args.golden)
    dsn = args.database_url or Settings().database_url
    facts = asyncio.run(fetch_corpus_facts(dsn, cases))
    report = check_labels(cases, facts)

    print(f"Golden Set: {len(cases)} ca, {report.coverage['turns']} lượt")
    for key, value in sorted(report.coverage.items()):
        print(f"  {key}: {value}")
    for warning in report.warnings:
        print(f"WARN {warning}")
    for error in report.errors:
        print(f"ERROR {error}")
    print("KẾT LUẬN:", "nhãn khớp corpus" if report.ok else f"{len(report.errors)} lỗi nhãn")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(_main())
