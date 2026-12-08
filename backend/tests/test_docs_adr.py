"""Trạng thái ADR trong `docs/adr/`: mọi ADR hết hiệu lực phải trỏ tới ADR thay thế nó."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ADR_DIR = REPO_ROOT / "docs" / "adr"
STATUSES = {"active", "superseded", "withdrawn"}
HEADER_KEYS = ("Status", "Supersedes", "Superseded-by")
NONE = "-"

ADR_ID = re.compile(r"\bADR-(\d{4})\b")

# Chỉ kiểm code/config đang chạy; tài liệu lịch sử (HANDOFF, ROADMAP) được phép nhắc ADR đã xoá.
REFERENCE_ROOTS = (
    "backend/src",
    "backend/tests",
    "backend/config",
    "backend/migrations",
    "embedding-service/src",
    "embedding-service/tests",
    "frontend/src",
)
REFERENCE_FILES = (".env.example",)
REFERENCE_SUFFIXES = {".py", ".toml", ".ts", ".tsx", ".mjs", ".json", ".sql", ".md", ".example", ".yml", ".yaml"}


def _adr_files() -> dict[str, Path]:
    files: dict[str, Path] = {}
    for path in sorted(ADR_DIR.glob("*.md")):
        match = re.fullmatch(r"(\d{4})-[a-z0-9-]+\.md", path.name)
        assert match, f"{path.name}: tên ADR phải có dạng <4 chữ số>-<slug>.md"
        files[match.group(1)] = path
    return files


def _parse_header(adr_id: str, path: Path) -> dict[str, str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines and lines[0].startswith("# "), f"ADR-{adr_id}: dòng đầu phải là tiêu đề H1"
    assert len(lines) > 1 and not lines[1].strip(), f"ADR-{adr_id}: cần một dòng trống ngay sau tiêu đề"

    header: dict[str, str] = {}
    for line in lines[2:]:
        if not line.strip():
            break
        match = re.fullmatch(r"([A-Za-z-]+):\s*(.*)", line)
        assert match, f"ADR-{adr_id}: header sai định dạng ở dòng {line!r}"
        header[match.group(1)] = match.group(2).strip()

    assert tuple(header) == HEADER_KEYS, f"ADR-{adr_id}: header phải đúng thứ tự {HEADER_KEYS}, đang có {tuple(header)}"
    return header


def _supersedes(header: dict[str, str], adr_id: str) -> list[str]:
    value = header["Supersedes"]
    if value == NONE:
        return []

    targets: list[str] = []
    for item in value.split(","):
        match = ADR_ID.fullmatch(item.strip())
        assert match, f"ADR-{adr_id}: Supersedes phải là 'ADR-xxxx, ADR-yyyy' hoặc '-', đang có {value!r}"
        targets.append(match.group(1))
    return targets


def _successor(header: dict[str, str], adr_id: str) -> str | None:
    value = header["Superseded-by"]
    if value == NONE:
        return None

    match = ADR_ID.fullmatch(value)
    assert match, f"ADR-{adr_id}: Superseded-by phải là 'ADR-xxxx' hoặc '-', đang có {value!r}"
    return match.group(1)


def _reference_files() -> Iterator[Path]:
    for root in REFERENCE_ROOTS:
        for path in sorted((REPO_ROOT / root).rglob("*")):
            if path.is_file() and path.suffix in REFERENCE_SUFFIXES:
                yield path
    for name in REFERENCE_FILES:
        path = REPO_ROOT / name
        if path.is_file():
            yield path


def test_every_adr_declares_valid_status() -> None:
    files = _adr_files()
    assert len(files) >= 9, f"Chỉ thấy {len(files)} ADR trong docs/adr"

    for adr_id, path in files.items():
        header = _parse_header(adr_id, path)
        assert header["Status"] in STATUSES, f"ADR-{adr_id}: Status không hợp lệ: {header['Status']!r}"
        _supersedes(header, adr_id)
        _successor(header, adr_id)
        if header["Status"] == "active":
            assert header["Superseded-by"] == NONE, f"ADR-{adr_id}: ADR còn hiệu lực không được có Superseded-by"


def test_supersede_chain_is_symmetric_and_ends_at_effective_adr() -> None:
    headers = {adr_id: _parse_header(adr_id, path) for adr_id, path in _adr_files().items()}

    for adr_id, header in headers.items():
        for target in _supersedes(header, adr_id):
            assert target in headers, f"ADR-{adr_id}: Supersedes ADR-{target} không tồn tại"
            assert headers[target]["Status"] == "superseded", (
                f"ADR-{target}: ADR-{adr_id} thay thế nó nên Status phải là 'superseded'"
            )
            assert headers[target]["Superseded-by"] == f"ADR-{adr_id}", (
                f"ADR-{target}: phải khai Superseded-by: ADR-{adr_id} để chuỗi đối xứng"
            )

        target = _successor(header, adr_id)
        if target is None:
            continue
        assert target in headers, f"ADR-{adr_id}: Superseded-by ADR-{target} không tồn tại"
        assert header["Status"] == "superseded", f"ADR-{adr_id}: chỉ ADR 'superseded' mới khai Superseded-by"
        assert adr_id in _supersedes(headers[target], target), (
            f"ADR-{target}: thiếu ADR-{adr_id} trong Supersedes"
        )

    for adr_id in headers:
        seen = [adr_id]
        current = adr_id
        while (successor := _successor(headers[current], current)) is not None:
            assert successor not in seen, f"Chuỗi thay thế có chu trình: {' -> '.join([*seen, successor])}"
            seen.append(successor)
            current = successor
        assert headers[current]["Status"] in {"active", "withdrawn"}, (
            f"ADR-{adr_id}: cuối chuỗi thay thế phải là 'active' hoặc 'withdrawn', "
            f"đang là {headers[current]['Status']!r}"
        )


def test_adr_references_in_code_point_to_existing_adr() -> None:
    files = _adr_files()
    dangling: list[str] = []
    for path in _reference_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        for number in ADR_ID.findall(text):
            if number not in files:
                dangling.append(f"{path.relative_to(REPO_ROOT)}: ADR-{number}")

    assert not dangling, "Tham chiếu tới ADR không tồn tại:\n" + "\n".join(sorted(dangling))
