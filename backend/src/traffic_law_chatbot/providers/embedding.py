"""Adapter HTTP cho `embedding-service` ONNX (ADR-0001)."""

from __future__ import annotations

from collections.abc import Sequence

import httpx

from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.providers.openrouter import ProviderError

EMBEDDING_DIMENSIONS = 1024


class HttpEmbeddingClient:
    """`POST {base}/v1/embeddings`; trả vector đã sắp theo `index` của service."""

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        settings: Settings,
        timeout_seconds: float | None = None,
    ) -> None:
        self._http = http_client
        self._settings = settings
        self._base = settings.embedding_base_url.rstrip("/")
        self._timeout = 5.0 if timeout_seconds is None else timeout_seconds

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        payload = {"model": self._settings.embedding_model, "input": list(texts)}
        try:
            response = await self._http.post(f"{self._base}/v1/embeddings", json=payload, timeout=self._timeout)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError("embedding_khong_kha_dung") from exc

        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list) or len(items) != len(texts):
            raise ProviderError("embedding_khong_kha_dung")
        try:
            ordered = sorted(items, key=lambda item: int(item["index"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError("embedding_khong_kha_dung") from exc

        vectors: list[list[float]] = []
        for item in ordered:
            vector = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(vector, list) or len(vector) != EMBEDDING_DIMENSIONS:
                raise ProviderError("embedding_khong_kha_dung")
            vectors.append([float(value) for value in vector])
        return vectors


__all__ = ["EMBEDDING_DIMENSIONS", "HttpEmbeddingClient"]
