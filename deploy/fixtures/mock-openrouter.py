#!/usr/bin/env python3
"""Fixture provider giả tương thích OpenRouter để đo SSE chống buffer offline (P8-04).

Chỉ phục vụ đúng hai endpoint backend gọi qua `OPENROUTER_BASE_URL`:

- ``POST .../alpha/decisions`` — Cổng vào + rerank (Jev): trả `answers` sinh theo loại câu
  hỏi (`choice` → `phap_luat`, `noul` → 0.0, `score` → 2), không trễ.
- ``POST .../v1/chat/completions`` — Generator/rewriter: trễ `MOCK_LLM_DELAY_MS` rồi trả
  văn bản có `[1]` hợp lệ; khoảng trễ này tạo khoảng cách giữa frame SSE đầu và frame `done`,
  để `SMOKE_MIN_FRAME_GAP_MS` đo được chứng chỉ chống buffer qua nginx.

Ranh giới của fixture: chỉ tạo độ trễ upstream; mọi frame SSE đều do API thật phát (fixture
không tự dựng stream), token/key thật không cần và không được dùng. Chỉ dùng thư viện chuẩn,
không gọi mạng ra ngoài. Chạy:

    python3 deploy/fixtures/mock-openrouter.py    # MOCK_HOST/MOCK_PORT/MOCK_LLM_DELAY_MS
"""

from __future__ import annotations

import json
import os
import time
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Văn bản trả cho generator: một câu, kết thúc bằng [1], không chứa con số nào ngoài [1]
# (bộ kiểm trích dẫn loại [n] khỏi con số pháp lý nên không sinh lỗi mềm "con số không khớp").
ANSWER = "Kết luận: Nội dung này được quy định trong văn bản thuộc kho dữ liệu hiện hành [1]."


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
            questions = json.loads(body).get("questions") or {}
            self._send_json(
                200,
                {
                    "answers": _answers_for_questions(questions),
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                },
            )
            return
        if path.endswith("/v1/chat/completions"):
            time.sleep(self.llm_delay_ms / 1000)
            self._send_json(
                200,
                {
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": ANSWER},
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
