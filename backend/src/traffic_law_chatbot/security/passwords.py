"""Băm và xác minh mật khẩu Argon2id, giới hạn số lần chạy đồng thời (ADR-0008)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from anyio import CapacityLimiter
from anyio.to_thread import run_sync
from argon2 import PasswordHasher as Argon2PasswordHasher
from argon2.exceptions import InvalidHashError, UnsupportedParametersError, VerificationError

T = TypeVar("T")

# Argon2id mặc định tốn 64 MiB/lần; anyio mặc định cho 40 thread nên phải chặn riêng
# để một IP không thể tạo hàng chục hash song song và làm OOM process.
PASSWORD_HASH_CONCURRENCY = 3

_DUMMY_PASSWORD = "mat-khau-gia-can-bang-thoi-gian"


class PasswordHasher:
    """Bọc `argon2.PasswordHasher` để test tiêm hasher nhẹ, production giữ mặc định Argon2id."""

    def __init__(self, hasher: Argon2PasswordHasher | None = None) -> None:
        self._hasher = hasher or Argon2PasswordHasher()
        self._dummy_hash: str | None = None
        self._limiter = CapacityLimiter(PASSWORD_HASH_CONCURRENCY)

    @property
    def time_cost(self) -> int:
        return self._hasher.time_cost

    @property
    def memory_cost(self) -> int:
        return self._hasher.memory_cost

    @property
    def parallelism(self) -> int:
        return self._hasher.parallelism

    def hash(self, password: str) -> str:
        return self._hasher.hash(password)

    def verify(self, password_hash: str, password: str) -> bool:
        try:
            self._hasher.verify(password_hash, password)
        except (VerificationError, InvalidHashError):
            return False
        return True

    def verify_dummy(self, password: str) -> bool:
        """Tốn thời gian như verify thật khi email không tồn tại; luôn trả `False`.

        Hash giả được tạo lười một lần để không trả giá lúc khởi động ứng dụng.
        """
        if self._dummy_hash is None:
            self._dummy_hash = self._hasher.hash(_DUMMY_PASSWORD)
        return self.verify(self._dummy_hash, password)

    def needs_rehash(self, password_hash: str) -> bool:
        try:
            return self._hasher.check_needs_rehash(password_hash)
        except (InvalidHashError, UnsupportedParametersError):
            return True

    async def _run(self, func: Callable[..., T], *args: object) -> T:
        async with self._limiter:
            return await run_sync(func, *args)

    async def hash_async(self, password: str) -> str:
        return await self._run(self.hash, password)

    async def verify_async(self, password_hash: str, password: str) -> bool:
        return await self._run(self.verify, password_hash, password)

    async def verify_dummy_async(self, password: str) -> bool:
        return await self._run(self.verify_dummy, password)

    async def needs_rehash_async(self, password_hash: str) -> bool:
        return await self._run(self.needs_rehash, password_hash)
