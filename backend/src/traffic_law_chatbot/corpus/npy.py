"""Đọc `.npy` bằng `stdlib` cho `embeddings/chunks.npy` (không thêm numpy vào backend)."""

from __future__ import annotations

import ast
import sys
from array import array
from dataclasses import dataclass
from pathlib import Path

NPY_MAGIC = b"\x93NUMPY"
_DTYPE_CODES = {"<f4": "f", "<f8": "d"}


class NpyFormatError(ValueError):
    """Tệp không phải `.npy` float32 little-endian đúng lược đồ corpus."""


@dataclass(frozen=True, slots=True)
class NpyArray:
    shape: tuple[int, ...]
    dtype: str
    values: array

    @property
    def rows(self) -> int:
        return self.shape[0]

    @property
    def width(self) -> int:
        return self.shape[1]

    def row(self, index: int) -> list[float]:
        start = index * self.width
        return self.values[start : start + self.width].tolist()


def read_npy(path: Path) -> NpyArray:
    raw = path.read_bytes()
    if raw[:6] != NPY_MAGIC:
        raise NpyFormatError(f"{path}: thiếu magic của .npy")
    major = raw[6]
    if major == 1:
        header_len = int.from_bytes(raw[8:10], "little")
        offset = 10
    elif major in (2, 3):
        header_len = int.from_bytes(raw[8:12], "little")
        offset = 12
    else:
        raise NpyFormatError(f"{path}: phiên bản .npy không hỗ trợ ({major})")
    header = ast.literal_eval(raw[offset : offset + header_len].decode("latin-1"))
    if not isinstance(header, dict) or "descr" not in header:
        raise NpyFormatError(f"{path}: header .npy không hợp lệ")
    dtype = header["descr"]
    if dtype not in _DTYPE_CODES:
        raise NpyFormatError(f"{path}: dtype {dtype!r} không phải float32/float64 little-endian")
    if header.get("fortran_order"):
        raise NpyFormatError(f"{path}: .npy phải ở thứ tự C")
    shape = tuple(int(dim) for dim in header["shape"])
    body = raw[offset + header_len :]
    values = array(_DTYPE_CODES[dtype])
    expected = 1
    for dim in shape:
        expected *= dim
    if len(body) != expected * values.itemsize:
        raise NpyFormatError(f"{path}: kích thước dữ liệu không khớp shape {shape}")
    values.frombytes(body)
    if sys.byteorder == "big":
        values.byteswap()
    return NpyArray(shape=shape, dtype=dtype, values=values)
