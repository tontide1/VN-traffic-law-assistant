"""Fixture chung; test mặc định không nạp model thật và không gọi mạng."""

from __future__ import annotations

import pytest

from .support import FakeEncoder, RecordingSession


@pytest.fixture
def recording_session() -> RecordingSession:
    return RecordingSession()


@pytest.fixture
def fake_encoder() -> FakeEncoder:
    return FakeEncoder()
