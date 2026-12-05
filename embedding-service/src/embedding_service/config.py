"""Cấu hình dịch vụ embedding: chỉ đọc env hạ tầng/model, không đọc `.env` của repo."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Biến môi trường khớp `.env.example` (ADR-0009).

    `extra="ignore"` để dùng chung tệp env của repo mà không nạp bí mật của backend.
    """

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    embedding_model: str = "AITeamVN/Vietnamese_Embedding"
    embedding_model_dir: str = ""
    onnx_intra_op_threads: int = Field(default=4, ge=1)
    onnx_inter_op_threads: int = Field(default=1, ge=1)
