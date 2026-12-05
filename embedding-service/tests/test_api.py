"""Hợp đồng HTTP: readiness `/healthz` và `/v1/embeddings` chuẩn OpenAI (ADR-0001)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from embedding_service.api import MAX_INPUTS, create_app
from embedding_service.config import Settings

from .support import FakeEncoder


def _client(encoder: FakeEncoder) -> TestClient:
    return TestClient(create_app(settings=Settings(), encoder=encoder))


def test_healthz_is_503_until_lifespan_warms_up(fake_encoder: FakeEncoder) -> None:
    app = create_app(settings=Settings(), encoder=fake_encoder)
    closed = TestClient(app)

    assert closed.get("/healthz").status_code == 503

    with TestClient(app) as ready:
        response = ready.get("/healthz")
        body = response.json()

    assert response.status_code == 200
    assert body["ready"] is True
    assert body["dim"] == fake_encoder.dim
    assert fake_encoder.warmup_calls == 1


def test_embeddings_returns_openai_payload(fake_encoder: FakeEncoder) -> None:
    with _client(fake_encoder) as client:
        single = client.post("/v1/embeddings", json={"model": "custom-name", "input": "xe máy"})
        multi = client.post("/v1/embeddings", json={"input": ["xe máy", "ô tô", "xe đạp"]})

    assert single.status_code == 200
    assert single.json()["object"] == "list"
    assert single.json()["model"] == "custom-name"
    assert len(single.json()["data"]) == 1
    assert len(single.json()["data"][0]["embedding"]) == fake_encoder.dim

    payload = multi.json()
    assert [item["index"] for item in payload["data"]] == [0, 1, 2]
    assert all(item["object"] == "embedding" for item in payload["data"])
    assert payload["usage"] == {"prompt_tokens": 6, "total_tokens": 6}
    assert fake_encoder.seen[-1] == ["xe máy", "ô tô", "xe đạp"]


@pytest.mark.parametrize(
    "payload",
    [
        {"input": []},
        {"input": ""},
        {"input": ["xe máy", "  "]},
        {"input": ["xe máy"] * (MAX_INPUTS + 1)},
        {"input": "xe máy", "encoding_format": "base64"},
    ],
)
def test_embeddings_rejects_invalid_input(fake_encoder: FakeEncoder, payload: dict) -> None:
    with _client(fake_encoder) as client:
        response = client.post("/v1/embeddings", json=payload)

    assert response.status_code == 422
    assert fake_encoder.seen == [], "input không hợp lệ không được chạm tới encoder"
