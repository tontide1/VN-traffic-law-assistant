"""Băm và xác minh mật khẩu Argon2id; tầng API gọi qua threadpool (ADR-0008)."""

from __future__ import annotations

from argon2 import PasswordHasher as Argon2PasswordHasher
from argon2.exceptions import InvalidHashError, UnsupportedParametersError, VerificationError

_DUMMY_PASSWORD = "mat-khau-gia-can-bang-thoi-gian"


class PasswordHasher:
    """Bọc `argon2.PasswordHasher` để test tiêm hasher nhẹ, production giữ mặc định Argon2id."""

    def __init__(self, hasher: Argon2PasswordHasher | None = None) -> None:
        self._hasher = hasher or Argon2PasswordHasher()
        self._dummy_hash: str | None = None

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
