"""Kiểm toàn vẹn bộ dữ liệu `corpus_v2` / `corpus_v3` trước khi nạp (P2-01, P2-04, ADR-0014).

Mọi sai lệch số đếm, băm hay thứ tự vector đều phải làm bộ nạp dừng lại: corpus là dữ liệu
đóng băng, nạp im lặng một bộ dữ liệu khác sẽ làm sai mọi trích dẫn phía sau.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from traffic_law_chatbot.corpus.npy import NpyArray, read_npy

SUPPORTED_DATASET_VERSIONS = frozenset({"2.0", "3.0"})
EXPECTED_DATASET_VERSION = "3.0"
EMBEDDING_DIM = 1024
EMBEDDING_DTYPE = "<f4"
MIN_L2_NORM = 0.999
MAX_L2_NORM = 1.001

# 3 bản sửa lỗi HTML của 168/2024/NĐ-CP phải có mặt trong `provisions.jsonl` (ADR-0002 / ADR-0014).
ERRATA_PROVISION_IDS = (
    "168/2024/NĐ-CP:Điều16.Khoản2.Điểmd",
    "168/2024/NĐ-CP:Điều40.Khoản3.Điểmd",
    "168/2024/NĐ-CP:Điều40.Khoản3.Điểme",
)
# `repealed_payload` giữ mã provision, không giữ câu chữ (ADR-0006): 9 chunk, 12 mã.
EXPECTED_REPEALED_PAYLOAD_CHUNKS = 9
EXPECTED_REPEALED_PAYLOAD_IDS = 12

# Bất biến phát hành corpus_v3 (ADR-0014).
QCVN_DOC_ID = "51/2024/TT-BGTVT"
QCVN_PART5_REL_PATH = "sources/51-2024-TT-BGTVT.congbao-p5.pdf"
QCVN_PART5_SHA256 = "dbcbc88a366ca522ddd40b414df1adf191cfb047407275344e03a780177a1c8e"
BASE_CORPUS_MANIFEST_SHA256 = "af5044ed1c11a0e125d26995b02b7bcf7eee8020d699b557cb054c4eaf54bc39"
QCVN_SOFT_TOKEN_LIMIT = 512
QCVN_HARD_TOKEN_LIMIT = 768
# 471 mục text QCVN 41 sau lọc; riêng Phụ lục K tách các phần `~1..~N` (tối thiểu 2 phần).
EXPECTED_V3_QCVN_TEXT_ITEMS = 471
QCVN_SPLIT_PROVISION_IDS = (
    f"{QCVN_DOC_ID}:QCVN41:3760",
    f"{QCVN_DOC_ID}:QCVN41:4050",
)
# Bảng 3 (1) + Bảng O (1) + 2 bản vẽ Phụ lục P + 346 hình biển Phụ lục M = 350 mục visual_only.
EXPECTED_V3_VISUAL_ONLY_ITEMS = 350
# SHA-256 của các provision_id visual_only đã duyệt, sắp xếp tăng dần, nối bằng "\n" (UTF-8).
EXPECTED_V3_VISUAL_ONLY_IDS_SHA256 = "47e6476a66baa0d6721b03e74e4ea4a24c33be55397d6ea002dec99aa323c630"
# Khóa cả nội dung truy hồi của 350 mục, theo định dạng _visual_content_digest.
EXPECTED_V3_VISUAL_ONLY_CONTENT_SHA256 = "f84d5cae6181d49994771b61100ac7facefba873a0ce1b70bbe1cc24e0f85c3f"
_QCVN_PRIVATE_GLYPH_RE = re.compile(r"[\ue000-\uf8ff\ufffd§¬Þ¹]")
_QCVN_UNIT_NULL_IDS = (
    "51/2024/TT-BGTVT:QCVN41:P.3.phan-lan-toc-do",
    "51/2024/TT-BGTVT:QCVN41:P.4.IE.453c",
    "51/2024/TT-BGTVT:QCVN41:P.24.IE.472d",
)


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


def _visual_content_digest(chunks: Iterable[dict]) -> str:
    payload = json.dumps(
        [[c["provision_id"], c["text"], c["footnotes"]] for c in sorted(chunks, key=lambda c: c["provision_id"])],
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _verify_v3_qcvn41(dataset: dict, root: Path, documents, chunks) -> None:
    """Kiểm bất biến bắt buộc của `corpus_v3` mở rộng phụ lục QCVN 41:2024/BGTVT (ADR-0014)."""
    meta = dataset.get("qcvn41")
    if not isinstance(meta, dict):
        raise CorpusIntegrityError("dataset.json v3.0 thiếu mục 'qcvn41'")
    if meta.get("doc_id") != QCVN_DOC_ID:
        raise CorpusIntegrityError(f"dataset.json qcvn41.doc_id={meta.get('doc_id')!r}, cần {QCVN_DOC_ID!r}")

    doc_51 = next((d for d in documents if d["doc_id"] == QCVN_DOC_ID), None)
    if doc_51 is None:
        raise CorpusIntegrityError(f"thiếu văn bản {QCVN_DOC_ID} trong documents.jsonl")
    if QCVN_PART5_REL_PATH not in doc_51.get("sources", []):
        raise CorpusIntegrityError(f"documents.jsonl ({QCVN_DOC_ID}) thiếu nguồn {QCVN_PART5_REL_PATH}")
    part5_path = root / QCVN_PART5_REL_PATH
    if not part5_path.is_file():
        raise CorpusIntegrityError(f"thiếu tệp nguồn Công báo phần 5: {QCVN_PART5_REL_PATH}")
    if _sha256_file(part5_path) != QCVN_PART5_SHA256:
        raise CorpusIntegrityError(f"SHA-256 của {QCVN_PART5_REL_PATH} không khớp bản đã duyệt")

    for field, expected in (
        ("part5_source", QCVN_PART5_REL_PATH),
        ("part5_sha256", QCVN_PART5_SHA256),
        ("base_corpus_manifest_sha256", BASE_CORPUS_MANIFEST_SHA256),
    ):
        if meta.get(field) != expected:
            raise CorpusIntegrityError(f"dataset.json qcvn41.{field}={meta.get(field)!r}, cần {expected!r}")

    qcvn_chunks = [c for c in chunks if c["doc_id"] == QCVN_DOC_ID and str(c["kind"]).startswith("qcvn_")]
    if not qcvn_chunks:
        raise CorpusIntegrityError("corpus_v3 không có đoạn trích QCVN 41 mới")
    unexpected_kinds = sorted({str(c["kind"]) for c in qcvn_chunks} - {"qcvn_text", "qcvn_table", "qcvn_visual"})
    if unexpected_kinds:
        raise CorpusIntegrityError(f"corpus_v3 có kind QCVN 41 không hỗ trợ: {unexpected_kinds}")

    text_count = sum(1 for c in qcvn_chunks if c["kind"] == "qcvn_text")
    table_count = sum(1 for c in qcvn_chunks if c["kind"] == "qcvn_table")
    visual_count = sum(1 for c in qcvn_chunks if c["kind"] == "qcvn_visual")
    if (
        meta.get("chunks_total") != len(qcvn_chunks)
        or meta.get("chunks_text") != text_count
        or meta.get("chunks_table") != table_count
        or meta.get("chunks_visual_only") != visual_count
    ):
        raise CorpusIntegrityError(
            f"dataset.json qcvn41 counts lệch: khai báo={meta}, "
            f"thực tế=({len(qcvn_chunks)}, {text_count}, {table_count}, {visual_count})"
        )
    measured_max_tokens = max(c["n_tokens"] for c in qcvn_chunks)
    if meta.get("max_tokens") != measured_max_tokens:
        raise CorpusIntegrityError(
            f"dataset.json qcvn41.max_tokens={meta.get('max_tokens')!r} nhưng thực tế là {measured_max_tokens}"
        )

    by_id: dict[str, dict] = {}
    for chunk in qcvn_chunks:
        cid = chunk["chunk_id"]
        if cid in by_id:
            raise CorpusIntegrityError(f"chunk_id QCVN 41 trùng: {cid}")
        by_id[cid] = chunk
        if not isinstance(chunk.get("visual_only"), bool):
            raise CorpusIntegrityError(f"cờ visual_only phải là bool tại {cid}")
        is_visual = chunk["visual_only"]
        if (chunk["kind"] == "qcvn_visual") != is_visual:
            raise CorpusIntegrityError(f"cờ visual_only không khớp kind tại {cid}")
        if chunk["text"] != f"{chunk['header']}\n{chunk['body']}":
            raise CorpusIntegrityError(f"{cid} có text lệch header/body")
        n_tokens = chunk["n_tokens"]
        if not (0 < n_tokens <= QCVN_HARD_TOKEN_LIMIT):
            raise CorpusIntegrityError(f"{cid} có n_tokens={n_tokens} ngoài giới hạn (1..{QCVN_HARD_TOKEN_LIMIT})")
        if _QCVN_PRIVATE_GLYPH_RE.search(chunk["text"]):
            raise CorpusIntegrityError(f"{cid} còn ký tự lỗi font (encoding)")

    text_chunks = [c for c in qcvn_chunks if c["kind"] == "qcvn_text"]
    text_items = {c["provision_id"] for c in text_chunks}
    if len(text_items) != EXPECTED_V3_QCVN_TEXT_ITEMS:
        raise CorpusIntegrityError(f"số mục text QCVN 41 là {len(text_items)}, cần {EXPECTED_V3_QCVN_TEXT_ITEMS}")
    split_ids = set(QCVN_SPLIT_PROVISION_IDS)
    unexpected_splits = {c["provision_id"] for c in text_chunks if c["part"] == "split"} - split_ids
    if unexpected_splits:
        raise CorpusIntegrityError(f"tách chunk text ngoài Phụ lục K đã duyệt: {sorted(unexpected_splits)}")
    for provision_id in QCVN_SPLIT_PROVISION_IDS:
        parts = [c for c in text_chunks if c["provision_id"] == provision_id]
        if len(parts) < 2:
            raise CorpusIntegrityError(f"mục Phụ lục K {provision_id} phải được tách thành ít nhất 2 phần")
        expected_ids = [f"{provision_id}~{index}" for index in range(1, len(parts) + 1)]
        actual_ids = [c["chunk_id"] for c in parts]
        if actual_ids != expected_ids:
            raise CorpusIntegrityError(f"chunk_id các phần {provision_id} phải tuần tự ~1..~{len(parts)}: {actual_ids}")
        if any(c["part"] != "split" or c["n_tokens"] > QCVN_SOFT_TOKEN_LIMIT for c in parts):
            raise CorpusIntegrityError(
                f"các phần {provision_id} phải có part='split' và ≤ {QCVN_SOFT_TOKEN_LIMIT} token"
            )

    visual_chunks = [c for c in qcvn_chunks if c["kind"] == "qcvn_visual"]
    visual_items = sorted({c["provision_id"] for c in visual_chunks})
    if len(visual_items) != EXPECTED_V3_VISUAL_ONLY_ITEMS:
        raise CorpusIntegrityError(
            f"số mục visual_only QCVN 41 là {len(visual_items)}, cần {EXPECTED_V3_VISUAL_ONLY_ITEMS}"
        )
    visual_ids_digest = hashlib.sha256("\n".join(visual_items).encode("utf-8")).hexdigest()
    if visual_ids_digest != EXPECTED_V3_VISUAL_ONLY_IDS_SHA256:
        raise CorpusIntegrityError(
            f"tập ID visual_only lệch bản đã duyệt: {visual_ids_digest} != {EXPECTED_V3_VISUAL_ONLY_IDS_SHA256}"
        )
    if len(visual_chunks) != len(visual_items):
        raise CorpusIntegrityError(
            f"mỗi mục visual_only phải có đúng 1 chunk: {len(visual_chunks)} chunk cho {len(visual_items)} mục"
        )
    visual_content_digest = _visual_content_digest(visual_chunks)
    if visual_content_digest != EXPECTED_V3_VISUAL_ONLY_CONTENT_SHA256:
        raise CorpusIntegrityError(
            "băm nội dung visual_only lệch bản đã duyệt: "
            f"{visual_content_digest} != {EXPECTED_V3_VISUAL_ONLY_CONTENT_SHA256}"
        )

    formula_chunk = by_id.get(f"{QCVN_DOC_ID}:QCVN41:2866")
    if formula_chunk is None or "L = V²W / 155" not in formula_chunk["text"]:
        raise CorpusIntegrityError("thiếu công thức (1) 'L = V²W / 155' đã phê duyệt tại QCVN41:2866")

    for unit_null_id in _QCVN_UNIT_NULL_IDS:
        item = by_id.get(unit_null_id)
        if item is None:
            raise CorpusIntegrityError(f"thiếu mục Phụ lục P bắt buộc: {unit_null_id}")
        if "Đơn vị theo nguồn: cm" in item["text"] or "Đơn vị theo nguồn: mm" in item["text"]:
            raise CorpusIntegrityError(f"không được tự điền đơn vị cho mục unit=null: {unit_null_id}")


def load_dataset(root: Path) -> CorpusDataset:
    """Nạp và kiểm tra toàn bộ `corpus_v2`/`corpus_v3`; ném `CorpusIntegrityError` nếu lệch bất biến."""
    root = Path(root)
    if not (root / "dataset.json").is_file():
        raise CorpusIntegrityError(f"không tìm thấy corpus tại {root}")
    dataset = json.loads((root / "dataset.json").read_text(encoding="utf-8"))
    version = dataset.get("version")
    if version not in SUPPORTED_DATASET_VERSIONS:
        supported = ", ".join(sorted(SUPPORTED_DATASET_VERSIONS))
        raise CorpusIntegrityError(f"dataset.json version={version!r}, chỉ hỗ trợ: {supported}")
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
    if version == "3.0":
        _verify_v3_qcvn41(dataset, root, documents, chunks)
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
