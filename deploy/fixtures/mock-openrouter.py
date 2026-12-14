#!/usr/bin/env python3
"""Fixture provider giả tương thích OpenRouter để đo SSE chống buffer offline (P8-04).

Chỉ phục vụ đúng hai endpoint backend gọi qua `OPENROUTER_BASE_URL`:

- ``POST .../alpha/decisions`` — Cổng vào + rerank (Jev): trả `answers` sinh theo loại câu
  hỏi (`choice` → `phap_luat`, `noul` → 0.0, `score` → 2), không trễ.
- ``POST .../v1/chat/completions`` — Generator/rewriter: trễ `MOCK_LLM_DELAY_MS` rồi trả
  văn bản có `[1]` hợp lệ; khoảng trễ này tạo khoảng cách giữa frame SSE đầu và frame `done`,
  để `SMOKE_MIN_FRAME_GAP_MS` đo được chứng chỉ chống buffer qua nginx.

Ranh giới của fixture: chỉ tạo độ trễ upstream và (tuỳ chọn) tiêm lỗi có kiểm soát để
kiểm thử P9-02; mọi frame SSE đều do API thật phát (fixture không tự dựng stream), token/key
thật không cần và không được dùng. Chỉ dùng thư viện chuẩn, không gọi mạng ra ngoài. Chạy:

    python3 deploy/fixtures/mock-openrouter.py    # MOCK_HOST/MOCK_PORT/MOCK_LLM_DELAY_MS

`MOCK_CONTROL_FILE` (tuỳ chọn) trỏ tệp chứa chế độ đọc lại mỗi request:
`normal` (mặc định), `fail_rerank` (lỗi `/alpha/decisions` khi mọi question là `score`),
`fail_gate` (lỗi câu hỏi có khoá `gate`), `fail_all` (lỗi mọi endpoint), `fail_completions`
(lỗi `/v1/chat/completions`). Khi có `response_format` JSON schema cho Cổng vào/rewriter,
fixture trả JSON hợp lệ thay cho `ANSWER`.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Văn bản trả cho generator: một câu, kết thúc bằng [1], không chứa con số nào ngoài [1]
# (bộ kiểm trích dẫn loại [n] khỏi con số pháp lý nên không sinh lỗi mềm "con số không khớp").
ANSWER = "Kết luận: Nội dung này được quy định trong văn bản thuộc kho dữ liệu hiện hành [1]."


def _control_mode() -> str:
    path = os.environ.get("MOCK_CONTROL_FILE", "").strip()
    if not path:
        return "normal"
    try:
        return Path(path).read_text(encoding="utf-8").strip() or "normal"
    except OSError:
        return "normal"


def _is_rerank(questions: dict[str, object]) -> bool:
    return bool(questions) and all(
        isinstance(question, dict) and question.get("type") == "score" for question in questions.values()
    )


def _answers_for_questions(questions: dict[str, object]) -> dict[str, object]:
    answers: dict[str, object] = {}
    for key, question in questions.items():
        kind = question.get("type") if isinstance(question, dict) else None
        if kind == "noul":
            answers[key] = {"type": "noul", "noul": 0.0}
        elif kind == "score":
            answers[key] = {"type": "score", "score": 2}
        else:
            answers[key] = {"type": "choice", "choice": "phap_luat"}
    return answers


class MockOpenRouterHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    llm_delay_ms = 2500

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.rstrip("/") == "/healthz":
            self._send_json(200, {"status": "ok"})
            return
        self._send_json(404, {"detail": "không có endpoint này"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        path = self.path.split("?", 1)[0]
        if path.endswith("/alpha/decisions"):
            payload = json.loads(body)
            questions = payload.get("questions") or {}
            mode = _control_mode()
            if (
                mode == "fail_all"
                or (mode == "fail_rerank" and _is_rerank(questions))
                or (mode == "fail_gate" and "gate" in questions)
            ):
                self._send_json(500, {"error": {"message": "mock failure injected"}})
                return
            self._send_json(
                200,
                {
                    "answers": _answers_for_questions(questions),
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                },
            )
            return
        if path.endswith("/v1/chat/completions"):
            if _control_mode() in {"fail_all", "fail_completions"}:
                self._send_json(500, {"error": {"message": "mock failure injected"}})
                return
            time.sleep(self.llm_delay_ms / 1000)
            payload = json.loads(body)
            content = ANSWER
            response_format = payload.get("response_format") or {}
            schema = ((response_format.get("json_schema") or {}).get("schema") or {})
            properties = schema.get("properties") if isinstance(schema, dict) else None
            if isinstance(properties, dict) and "intent" in properties:
                content = json.dumps({"intent": "phap_luat"}, ensure_ascii=False)
            elif isinstance(properties, dict) and "queries" in properties:
                messages = payload.get("messages") or []
                last_user = next(
                    (
                        message.get("content")
                        for message in reversed(messages)
                        if isinstance(message, dict)
                        and message.get("role") == "user"
                        and isinstance(message.get("content"), str)
                    ),
                    "luật giao thông đường bộ",
                )
                content = json.dumps({"queries": [last_user]}, ensure_ascii=False)
            self._send_json(
                200,
                {
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": content},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 15},
                },
            )
            return
        self._send_json(404, {"detail": "không có endpoint này"})

    # Ghi một dòng đủ để theo dõi, không in Authorization/body (tránh lộ câu hỏi/khoá).
    def log_message(self, format: str, *args: object) -> None:
        print(f"[mock-openrouter] {self.address_string()} {format % args}", flush=True)


def main() -> None:
    host = os.environ.get("MOCK_HOST", "127.0.0.1")
    port = int(os.environ.get("MOCK_PORT", "9101"))
    MockOpenRouterHandler.llm_delay_ms = int(os.environ.get("MOCK_LLM_DELAY_MS", "2500"))
    server = ThreadingHTTPServer((host, port), MockOpenRouterHandler)
    print(
        f"[mock-openrouter] nghe tại http://{host}:{port} (trễ completions {MockOpenRouterHandler.llm_delay_ms} ms)",
        flush=True,
    )
    with suppress(KeyboardInterrupt):
        server.serve_forever()


if __name__ == "__main__":
    main()
