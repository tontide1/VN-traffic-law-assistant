"""Ghim artifact ONNX theo revision + kiểm SHA-256 trước khi phục vụ (ADR-0001)."""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .config import Settings

MODEL_REPO = "AITeamVN/Vietnamese_Embedding"
MODEL_REVISION = "dea33aa1ab339f38d66ae0a40e6c40e0a9249568"
# Thư mục con của repo HF chứa artifact ONNX (và cũng là bố cục khi tải bằng `fetch-model`).
ONNX_SUBDIR = "onnx"
PINNED_SHA256: dict[str, str] = {
    "model.onnx": "8abc48c79bda16d715a7ea838f91b21a97bf22c8f80ad1d11d7701f78ecbad1d",
    "model.onnx_data": "f4de2a8bc780de9b4f6dda97e2f403ea93a40b29db05ebee065a92ccf69884bf",
    "tokenizer.json": "8bf8afbfd11306bd872018c53bfdf2e160a56f8edbcf49933324404791c148d3",
}
DEFAULT_DEST = Path("models/vietnamese_embedding")
_CHUNK = 4 * 1024 * 1024
_FIELD_OF = {"model.onnx": "model", "model.onnx_data": "external_data", "tokenizer.json": "tokenizer"}


class ModelStoreError(RuntimeError):
    """Lỗi gốc của kho model."""


class ModelFilesMissingError(ModelStoreError):
    """Không tìm thấy đủ artifact theo revision ghim."""


class ModelIntegrityError(ModelStoreError):
    """SHA-256 của artifact không khớp giá trị ghim."""


@dataclass(frozen=True)
class ModelFiles:
    model: Path
    external_data: Path
    tokenizer: Path

    def as_dict(self) -> dict[str, str]:
        return {
            "model": str(self.model),
            "external_data": str(self.external_data),
            "tokenizer": str(self.tokenizer),
        }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(_CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_sha256(files: ModelFiles) -> None:
    """Đối chiếu cả 3 artifact với `PINNED_SHA256`; lệch một tệp là dừng."""
    mismatches = []
    for name, expected in PINNED_SHA256.items():
        path: Path = getattr(files, _FIELD_OF[name])
        if not path.is_file():
            raise ModelFilesMissingError(f"thiếu artifact {name}: {path}")
        actual = sha256_file(path)
        if actual != expected:
            mismatches.append(f"{name}: mong đợi {expected}, nhận {actual} ({path})")
    if mismatches:
        raise ModelIntegrityError("SHA-256 artifact không khớp ADR-0001 — " + "; ".join(mismatches))


def _layouts(root: Path) -> Iterator[Path]:
    yield root
    yield root / ONNX_SUBDIR


def _files_in(directory: Path) -> ModelFiles | None:
    if all((directory / name).is_file() for name in PINNED_SHA256):
        return ModelFiles(
            model=directory / "model.onnx",
            external_data=directory / "model.onnx_data",
            tokenizer=directory / "tokenizer.json",
        )
    return None


def hf_cache_snapshot_dir() -> Path | None:
    """Đường dẫn snapshot ONNX trong HF cache cục bộ (không gọi mạng)."""
    try:
        from huggingface_hub import snapshot_download
    except ImportError:  # pragma: no cover - huggingface_hub là dependency bắt buộc
        return None
    try:
        path = snapshot_download(
            repo_id=MODEL_REPO,
            revision=MODEL_REVISION,
            allow_patterns=[f"{ONNX_SUBDIR}/*"],
            local_files_only=True,
        )
    except Exception:  # chưa tải sẵn: rơi về thông báo cần chạy fetch-model
        return None
    return Path(path)


def resolve_model_files(settings: Settings | None = None) -> ModelFiles:
    """Tìm artifact theo `EMBEDDING_MODEL_DIR` (phẳng hoặc `onnx/`), rồi HF cache cục bộ."""
    settings = settings or Settings()
    if settings.embedding_model != MODEL_REPO:
        raise ModelStoreError(
            f"EMBEDDING_MODEL={settings.embedding_model!r} không khớp model đã ghim {MODEL_REPO!r} "
            f"ở revision {MODEL_REVISION}; SHA-256 ghim chỉ áp dụng cho model đó"
        )
    roots: list[Path] = []
    if settings.embedding_model_dir:
        roots.append(Path(settings.embedding_model_dir).expanduser())
    else:
        snapshot = hf_cache_snapshot_dir()
        if snapshot is not None:
            roots.append(snapshot)
    tried: list[str] = []
    for root in roots:
        for directory in _layouts(root):
            tried.append(str(directory))
            files = _files_in(directory)
            if files is not None:
                return files
    raise ModelFilesMissingError(
        "không tìm thấy đủ model.onnx/model.onnx_data/tokenizer.json ở "
        + (", ".join(tried) if tried else "(EMBEDDING_MODEL_DIR rỗng và HF cache không có artifact ONNX)")
        + f"; tải bằng `uv run fetch-model --dest <dir>` (revision {MODEL_REVISION})"
    )


def load_model_files(settings: Settings | None = None) -> ModelFiles:
    """Đường dẫn dùng khi phục vụ: tìm artifact rồi **luôn** kiểm SHA-256."""
    files = resolve_model_files(settings)
    verify_sha256(files)
    return files


def main(argv: list[str] | None = None) -> int:
    """`uv run fetch-model`: tải 3 artifact đúng revision ghim và kiểm SHA-256."""
    settings = Settings()
    parser = argparse.ArgumentParser(prog="fetch-model", description=__doc__)
    parser.add_argument(
        "--dest",
        default=settings.embedding_model_dir or str(DEFAULT_DEST),
        help="thư mục đích; artifact nằm ở <dest>/onnx/",
    )
    args = parser.parse_args(argv)
    dest = Path(args.dest).expanduser()

    from huggingface_hub import hf_hub_download

    for name in PINNED_SHA256:
        hf_hub_download(
            repo_id=MODEL_REPO,
            revision=MODEL_REVISION,
            filename=f"{ONNX_SUBDIR}/{name}",
            local_dir=str(dest),
        )
    files = _files_in(dest / ONNX_SUBDIR)
    if files is None:
        print(f"thiếu artifact trong {dest / ONNX_SUBDIR}", file=sys.stderr)
        return 1
    try:
        verify_sha256(files)
    except ModelStoreError as exc:
        print(f"kiểm SHA-256 thất bại: {exc}", file=sys.stderr)
        return 1
    for key, path in files.as_dict().items():
        print(f"{key}: {path}  sha256 OK")
    print(f"model {MODEL_REPO}@{MODEL_REVISION} sẵn sàng trong {dest / ONNX_SUBDIR}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
