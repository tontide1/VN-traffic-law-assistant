"""Đường e2e của harness: thứ hạng trong trace, hạch toán nhiều lượt, thiếu trace."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
import respx
from eval.cli import main, trace_snapshot
from eval.metrics import repealed_citation_hits
from eval.results import EvidenceRef
from eval.runner import (
    E2eConversation,
    RankingCapture,
    SseTurnResult,
    TraceSnapshot,
    build_case_run,
)
from eval.schema import LEGAL_AS_OF, GoldenCase, parse_case

from tests.support import run_with_pool
from traffic_law_chatbot.db.traces import TraceRepository

GOLD = "doc:Điều6.Khoản3"
REPEALED = "doc:Điều5"


def make_case(case_id: str = "EVAL-MULTI") -> GoldenCase:
    return parse_case(
        {
            "id": case_id,
            "group": "nhieu_luot",
            "turns": ["câu hỏi một?", "câu hỏi hai?"],
            "expected": {
                "status": "answer",
                "abstain": False,
                "evidence": "chunks",
                "answer_points": ["một ý bắt buộc"],
                "gold_chunk_ids": [GOLD],
                "gold_provision_ids": [GOLD],
            },
            "legal_as_of": LEGAL_AS_OF,
        }
    )


class _FakeSseClient:
    """Thay `SseChatClient.turn` bằng kết quả dựng sẵn, không gọi mạng."""

    def __init__(self, results: list[SseTurnResult]) -> None:
        self._results = list(results)
        self.calls: list[tuple[str, tuple[tuple[str, str], ...], int | None]] = []

    async def turn(
        self, *, question: str, history: tuple[tuple[str, str], ...], conversation_id: int | None
    ) -> SseTurnResult:
        self.calls.append((question, tuple(history), conversation_id))
        return self._results.pop(0)


def _reader(snapshots: dict[int, TraceSnapshot | None]):
    async def read(trace_id: int) -> TraceSnapshot | None:
        return snapshots.get(trace_id)

    return read


def test_ranking_capture_distinguishes_missing_from_observed_empty() -> None:
    assert RankingCapture.from_detail({}) is None
    assert RankingCapture.from_detail({"eval_ranking": {"source": "rrf", "chunk_ids": ["a", "b"]}}) == (
        RankingCapture(("a", "b"), "rrf")
    )
    empty = RankingCapture.from_detail({"eval_ranking": {"source": "rrf", "chunk_ids": []}})
    assert empty == RankingCapture((), "rrf")
    assert RankingCapture.from_detail({"eval_ranking": {"source": "", "chunk_ids": []}}) is None
    assert RankingCapture.from_detail({"eval_ranking": {"source": "jev", "chunk_ids": [1]}}) is None


def test_conversation_records_every_turn_cost_and_ranking() -> None:
    outputs = [
        SseTurnResult(
            status="answer",
            answer_text="Theo quy định cũ [1].",
            evidence=(EvidenceRef(chunk_id=REPEALED, n=1, hieu_luc="bi_bai_bo"),),
            conversation_id=7,
            trace_id=1,
            latency_ms=1000,
        ),
        SseTurnResult(
            status="answer_warning",
            answer_text="Theo quy định hiện hành [1].",
            evidence=(EvidenceRef(chunk_id=GOLD, n=1),),
            conversation_id=7,
            trace_id=2,
            latency_ms=2000,
            warnings=("loi:thieu_trich_dan",),
        ),
    ]
    snapshots = {
        1: TraceSnapshot(cost_usd=0.001, ranking=RankingCapture((REPEALED,), "rrf")),
        2: TraceSnapshot(cost_usd=0.002, ranking=RankingCapture((GOLD,), "jev")),
    }
    case = make_case()

    async def scenario() -> tuple:
        conversation = E2eConversation(_FakeSseClient(outputs), _reader(snapshots))
        for question in case.turns:
            await conversation.turn(question)
        return conversation, build_case_run(case, conversation.turns)

    conversation, run = asyncio.run(scenario())
    assert len(run.turns) == 2
    assert run.cost_usd == pytest.approx(0.003)
    # Trường cấp ca là lượt cuối; thứ hạng/nguồn xếp hạng cũng lấy từ lượt cuối.
    assert run.status == "answer_warning"
    assert run.ranked_candidates == (GOLD,)
    assert run.ranking_source == "jev"
    assert run.cited_chunk_ids == (GOLD,)
    assert run.warnings == ("loi:thieu_trich_dan",)
    assert conversation.history == [
        ("câu hỏi một?", "Theo quy định cũ [1]."),
        ("câu hỏi hai?", "Theo quy định hiện hành [1]."),
    ]
    # Cổng bãi bỏ thấy trích dẫn ở lượt giữa, không chỉ lượt cuối.
    assert repealed_citation_hits(case, run) == [REPEALED]


def test_missing_trace_marks_turn_as_incomplete_instead_of_zero() -> None:
    outputs = [
        SseTurnResult(
            status="answer",
            answer_text="Trả lời [1].",
            evidence=(EvidenceRef(chunk_id=GOLD, n=1),),
            conversation_id=1,
            trace_id=9,
            latency_ms=500,
        ),
    ]
    case = make_case()

    async def scenario() -> tuple:
        conversation = E2eConversation(_FakeSseClient(outputs), _reader({9: None}))
        turn = await conversation.turn(case.turns[0])
        return turn, build_case_run(case, conversation.turns)

    turn, run = asyncio.run(scenario())
    assert turn.status == "error"
    assert turn.error == "thieu_trace"
    assert turn.cost_usd is None
    assert turn.ranked_candidates is None
    assert run.failed
    assert not run.answered


def test_http_failure_mid_run_is_incomplete_not_a_crash() -> None:
    class _BrokenClient:
        async def turn(self, *, question: str, history: tuple[tuple[str, str], ...], conversation_id: int | None):
            raise httpx.ConnectError("stack đánh giá không phản hồi")

    case = make_case()

    async def scenario() -> tuple:
        conversation = E2eConversation(_BrokenClient(), _reader({}))
        turn = await conversation.turn(case.turns[0])
        return turn, build_case_run(case, conversation.turns)

    turn, run = asyncio.run(scenario())
    assert turn.status == "error"
    assert turn.cost_usd is None
    assert run.failed
    assert not run.answered


def test_trace_snapshot_reads_only_finalized_cost_from_database(test_database_url: str) -> None:
    def scenario(pool):
        async def run() -> tuple[TraceSnapshot | None, TraceSnapshot | None]:
            traces = TraceRepository(pool)
            pending = await traces.begin_trace(question="câu hỏi chưa chốt sổ")
            final = await traces.begin_trace(question="câu hỏi kiểm thứ hạng")
            await traces.finalize_trace(
                final,
                status="refusal",
                cost_usd=0.0012,
                detail={"chi_phi": {"cost_unknown": False}, "eval_ranking": {"source": "rrf", "chunk_ids": []}},
            )
            return await trace_snapshot(pool, final), await trace_snapshot(pool, pending)

        return run()

    snapshot, pending = run_with_pool(test_database_url, scenario)
    assert snapshot is not None
    assert snapshot.cost_usd == pytest.approx(0.0012)
    assert snapshot.ranking == RankingCapture((), "rrf")
    assert pending is None


def test_cli_keeps_cost_of_invalid_judgment_and_halts_when_chat_cost_unknown(
    test_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DATABASE_URL", test_database_url)
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://p7-provider.invalid/api")
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-key")
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "anthropic/claude-sonnet-4.5")

    def seed(pool):
        async def run() -> list[int]:
            traces = TraceRepository(pool)
            ids = []
            for cost_unknown in (False, False, False, False, True):
                trace_id = await traces.begin_trace(question="câu hỏi kiểm chi phí")
                await traces.finalize_trace(
                    trace_id,
                    status="answer",
                    cost_usd=0.001,
                    detail={
                        "chi_phi": {"cost_unknown": cost_unknown},
                        "eval_ranking": {"source": "jev", "chunk_ids": [GOLD]},
                    },
                )
                ids.append(trace_id)
            return ids

        return run()

    def sse_answer(trace_id: int) -> httpx.Response:
        frames = (
            ("evidence", {"chunks": [{"chunk_id": GOLD, "n": 1, "noi_dung": "Văn bản luật"}]}),
            ("answer", {"text": "Trả lời [1].", "status": "answer"}),
            ("done", {"trace_id": trace_id, "status": "answer"}),
        )
        body = "".join(f"event: {event}\ndata: {json.dumps(payload)}\n\n" for event, payload in frames)
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    ids = run_with_pool(test_database_url, seed)
    cases = tuple(make_case(case_id) for case_id in ("EVAL-UNSELECTED", "EVAL-INVALID", "EVAL-UNKNOWN", "EVAL-JUDGE"))
    monkeypatch.setattr("eval.cli.load_golden_set", lambda _path: cases)
    args = [
        "e2e", "--base-url", "http://p7-stack.invalid", "--allow-paid", "--max-cost-usd", "0.50",
        "--case-id", "EVAL-JUDGE", "--case-id", "EVAL-INVALID", "--case-id", "EVAL-UNKNOWN",
        "--out-dir", str(tmp_path),
    ]
    with respx.mock(assert_all_called=False) as router:
        chat = router.post("http://p7-stack.invalid/api/chat").mock(
            side_effect=[sse_answer(trace_id) for trace_id in ids],
        )
        judge = router.post("https://p7-provider.invalid/api/v1/chat/completions").mock(
            side_effect=[
                httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": {"cost": 0.01}})
                for content in ('{"correctness": 1, "faithfulness": 1, "reason": "Đủ ý"}', "not JSON")
            ],
        )
        assert main(args) == 1
        assert chat.call_count == 5
        assert judge.call_count == 2

    artifact = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert list(artifact["runs"]) == ["EVAL-JUDGE", "EVAL-INVALID", "EVAL-UNKNOWN"]
    assert artifact["report"]["verdict"] == "incomplete"
    assert artifact["report"]["judge_cost_usd"] == pytest.approx(0.02)
    assert artifact["runs"]["EVAL-JUDGE"]["judge"]["correctness"] == 1.0
    assert artifact["report"]["online_cost_usd"] is None
    assert artifact["runs"]["EVAL-JUDGE"]["cost_usd"] == pytest.approx(0.002)
    assert artifact["runs"]["EVAL-UNKNOWN"]["turns"][0]["cost_usd"] is None
