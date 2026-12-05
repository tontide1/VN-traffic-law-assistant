"""Kiểm toàn vẹn bộ dữ liệu `corpus_v2` trước khi nạp (P2-01, P2-04).

Mọi sai lệch số đếm, băm hay thứ tự vector đều phải làm bộ nạp dừng lại: corpus là dữ liệu
đóng băng, nạp im lặng một bộ dữ liệu khác sẽ làm sai mọi trích dẫn phía sau.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from traffic_law_chatbot.corpus.npy import NpyArray, read_npy

EXPECTED_DATASET_VERSION = "2.0"
EMBEDDING_DIM = 1024
EMBEDDING_DTYPE = "<f4"
MIN_L2_NORM = 0.999
MAX_L2_NORM = 1.001

# 3 bản sửa lỗi HTML của 168/2024/NĐ-CP phải có mặt trong `provisions.jsonl` (ADR-0002).
ERRATA_PROVISION_IDS = (
    "168/2024/NĐ-CP:Điều16.Khoản2.Điểmd",
    "168/2024/NĐ-CP:Điều40.Khoản3.Điểmd",
    "168/2024/NĐ-CP:Điều40.Khoản3.Điểme",
)
# `repealed_payload` giữ mã provision, không giữ câu chữ (ADR-0006): 9 chunk, 12 mã.
EXPECTED_REPEALED_PAYLOAD_CHUNKS = 9
EXPECTED_REPEALED_PAYLOAD_IDS = 12


class CorpusIntegrityError(RuntimeError):
    """`corpus_v2` không khớp `MANIFEST.sha256`/`dataset.json` hoặc sai bất biến đã kiểm chứng."""


class CorpusVersionMismatchError(RuntimeError):
    """`corpus_meta` trong database khác bộ dữ liệu đang có trên đĩa."""


@dataclass(frozen=True, slots=True)
class CorpusDataset:
    root: Path
    dataset: dict
    documents: tuple[dict, ...]
    provisions: tuple[dict, ...]
    chunks: tuple[dict, ...]
    relations: tuple[dict, ...]
    embeddings: NpyArray
    manifest_sha256: str

    @property
    def dataset_version(self) -> str:
        return str(self.dataset["version"])

    @property
    def counts(self) -> dict[str, int]:
        return dict(self.dataset["counts"])

    def vector_literal(self, row: int) -> str:
        """Vector pgvector dạng text; 9 chữ số có nghĩa đủ round-trip `float32`."""
        return "[" + ",".join(format(value, ".9g") for value in self.embeddings.row(row)) + "]"

    @property
    def provenance_dir(self) -> Path:
        return self.root / "provenance"


def _read_jsonl(path: Path) -> tuple[dict, ...]:
    rows: list[dict] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
    return tuple(rows)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_manifest(root: Path) -> str:
    """Kiểm SHA-256 từng mục của `MANIFEST.sha256`; trả băm của chính manifest."""
    manifest_path = root / "MANIFEST.sha256"
    if not manifest_path.is_file():
        raise CorpusIntegrityError(f"thiếu MANIFEST.sha256 trong {root}")
    raw = manifest_path.read_bytes()
    entries = 0
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        expected, _, relative = line.partition("  ")
        target = root / relative
        if not target.is_file():
            raise CorpusIntegrityError(f"MANIFEST liệt kê tệp không tồn tại: {relative}")
        actual = _sha256_file(target)
        if actual != expected:
            raise CorpusIntegrityError(f"SHA-256 lệch cho {relative}: {actual} != {expected}")
        entries += 1
    if entries == 0:
        raise CorpusIntegrityError("MANIFEST.sha256 rỗng")
    return hashlib.sha256(raw).hexdigest()


def _verify_counts(dataset: dict, root: Path, documents, provisions, chunks, relations) -> None:
    declared = dataset["counts"]
    actual = {
        "documents": len(documents),
        "documents_loaded": sum(1 for row in documents if row["loaded"]),
        "documents_indexed": sum(1 for row in documents if row["index"]),
        "provisions": len(provisions),
        "chunks": len(chunks),
        "relations": len(relations),
        "source_files": sum(1 for path in (root / "sources").iterdir() if path.is_file()),
    }
    for key, value in actual.items():
        if key not in declared:
            raise CorpusIntegrityError(f"dataset.json thiếu số đếm {key!r}")
        if declared[key] != value:
            raise CorpusIntegrityError(f"dataset.json counts.{key}={declared[key]} nhưng dữ liệu có {value}")
    derived = {
        "document_status": Counter(row["status"] for row in documents),
        "document_type": Counter(row["type"] for row in documents),
        "provision_status": Counter(row["status"] for row in provisions),
    }
    for key, counter in derived.items():
        if dict(counter) != dict(dataset[key]):
            raise CorpusIntegrityError(f"dataset.json {key} lệch: {dict(dataset[key])} != {dict(counter)}")


def _verify_embeddings(dataset: dict, chunks, embeddings: NpyArray, chunk_meta_path: Path) -> None:
    declared = dataset["embedding"]
    if embeddings.shape != (len(chunks), EMBEDDING_DIM):
        raise CorpusIntegrityError(f"chunks.npy shape {embeddings.shape} != ({len(chunks)}, {EMBEDDING_DIM})")
    if embeddings.dtype != EMBEDDING_DTYPE:
        raise CorpusIntegrityError(f"chunks.npy dtype {embeddings.dtype} != {EMBEDDING_DTYPE}")
    if declared["rows"] != embeddings.rows or declared["dim"] != embeddings.width:
        raise CorpusIntegrityError("dataset.json embedding.rows/dim không khớp chunks.npy")
    for row in range(embeddings.rows):
        norm = math.sqrt(math.fsum(value * value for value in embeddings.row(row)))
        if not MIN_L2_NORM <= norm <= MAX_L2_NORM:
            raise CorpusIntegrityError(f"vector hàng {row} chưa chuẩn hoá L2 (norm={norm:.6f})")
    meta = _read_jsonl(chunk_meta_path)
    if len(meta) != len(chunks):
        raise CorpusIntegrityError(f"embeddings/chunks.jsonl có {len(meta)} dòng, dữ liệu có {len(chunks)}")
    for row, (chunk, record) in enumerate(zip(chunks, meta, strict=True)):
        if record["vector_row"] != row or record["chunk_id"] != chunk["chunk_id"]:
            raise CorpusIntegrityError(f"thứ tự chunk_id lệch tại hàng {row}: {record['chunk_id']}")


def _verify_errata(provisions) -> None:
    ids = [row["id"] for row in provisions if row["id"]]
    if len(ids) != len(set(ids)):
        duplicates = [key for key, count in Counter(ids).items() if count > 1][:5]
        raise CorpusIntegrityError(f"provision_id trùng: {duplicates}")
    known = set(ids)
    missing = [provision_id for provision_id in ERRATA_PROVISION_IDS if provision_id not in known]
    if missing:
        raise CorpusIntegrityError(f"thiếu provision đã sửa lỗi HTML của 168/2024/NĐ-CP: {missing}")


def _verify_repealed_payload(chunks, provisions) -> None:
    text_by_id = {row["id"]: row["text"] for row in provisions if row["id"]}
    payload_chunks = [chunk for chunk in chunks if chunk["repealed_payload"]]
    payload_ids = [provision_id for chunk in payload_chunks for provision_id in chunk["repealed_payload"]]
    if len(payload_chunks) != EXPECTED_REPEALED_PAYLOAD_CHUNKS or len(payload_ids) != EXPECTED_REPEALED_PAYLOAD_IDS:
        raise CorpusIntegrityError(
            f"repealed_payload: {len(payload_chunks)} chunk / {len(payload_ids)} mã, "
            f"cần {EXPECTED_REPEALED_PAYLOAD_CHUNKS} / {EXPECTED_REPEALED_PAYLOAD_IDS}"
        )
    leaked: list[str] = []
    for chunk in payload_chunks:
        for provision_id in chunk["repealed_payload"]:
            text = text_by_id.get(provision_id, "")
            if not text:
                raise CorpusIntegrityError(f"repealed_payload trỏ tới provision không tồn tại: {provision_id}")
            if text.strip() and text.strip() in chunk["text"]:
                leaked.append(provision_id)
    if leaked:
        raise CorpusIntegrityError(
            f"{len(leaked)}/{len(payload_ids)} đoạn bị bãi bỏ vẫn nằm trong chunk.text: {leaked}"
        )


def load_dataset(root: Path) -> CorpusDataset:
    """Nạp và kiểm tra toàn bộ `corpus_v2`; ném `CorpusIntegrityError` nếu lệch bất kỳ bất biến nào."""
    root = Path(root)
    if not (root / "dataset.json").is_file():
        raise CorpusIntegrityError(f"không tìm thấy corpus tại {root}")
    dataset = json.loads((root / "dataset.json").read_text(encoding="utf-8"))
    if dataset.get("version") != EXPECTED_DATASET_VERSION:
        raise CorpusIntegrityError(
            f"dataset.json version={dataset.get('version')!r}, cần {EXPECTED_DATASET_VERSION!r}"
        )
    manifest_sha256 = verify_manifest(root)
    documents = _read_jsonl(root / "data" / "documents.jsonl")
    provisions = _read_jsonl(root / "data" / "provisions.jsonl")
    chunks = _read_jsonl(root / "data" / "chunks.jsonl")
    relations = _read_jsonl(root / "data" / "relations.jsonl")
    _verify_counts(dataset, root, documents, provisions, chunks, relations)
    embeddings = read_npy(root / "embeddings" / "chunks.npy")
    _verify_embeddings(dataset, chunks, embeddings, root / "embeddings" / "chunks.jsonl")
    _verify_errata(provisions)
    _verify_repealed_payload(chunks, provisions)
    return CorpusDataset(
        root=root,
        dataset=dataset,
        documents=documents,
        provisions=provisions,
        chunks=chunks,
        relations=relations,
        embeddings=embeddings,
        manifest_sha256=manifest_sha256,
    )


def manifest_file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def dataset_version_of(root: Path) -> str:
    declared = json.loads((Path(root) / "dataset.json").read_text(encoding="utf-8"))
    return str(declared.get("version", ""))
