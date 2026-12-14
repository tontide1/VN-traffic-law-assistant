#!/usr/bin/env python3
"""Bổ sung corpus_v2 còn thiếu trong checkout CI từ archive Release đã ghim (P9-03).

Chỉ ghi các tệp có trong ``MANIFEST.sha256`` mà checkout chưa có (archive giữ đúng
danh sách này); tuyệt đối không ghi đè tệp đã theo dõi trong Git. Kiểm SHA-256 của
archive trước khi giải nén và kiểm lại toàn bộ manifest sau khi bổ sung.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath

CHUNK_BYTES = 1024 * 1024


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_manifest(manifest_path: Path) -> dict[str, str]:
    if not manifest_path.is_file():
        raise ValueError(f"không tìm thấy manifest: {manifest_path}")
    entries: dict[str, str] = {}
    for line_number, raw in enumerate(manifest_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        parts = raw.split(None, 1)
        if len(parts) != 2:
            raise ValueError(f"dòng manifest {line_number} không hợp lệ: {raw!r}")
        expected_hash, relative = parts[0].strip(), parts[1].strip()
        path = PurePosixPath(relative)
        if path.is_absolute() or ".." in path.parts or len(expected_hash) != 64:
            raise ValueError(f"dòng manifest {line_number} không an toàn: {raw!r}")
        if relative in entries:
            raise ValueError(f"manifest trùng đường dẫn: {relative}")
        entries[relative] = expected_hash
    return entries


def tracked_paths(repo_root: Path, corpus_dir: Path) -> set[str]:
    """Đường dẫn tương đối trong corpus_v2 đã được Git theo dõi."""
    try:
        relative_dir = corpus_dir.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError as exc:
        raise ValueError("corpus-dir phải nằm trong repo-root để đối chiếu git ls-files") from exc
    completed = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", relative_dir],
        check=True,
        capture_output=True,
        text=True,
    )
    prefix = relative_dir.rstrip("/") + "/"
    return {line[len(prefix) :] for line in completed.stdout.splitlines() if line.startswith(prefix)}


def archive_members(archive: Path) -> list[tuple[str, tarfile.TarInfo]]:
    members: list[tuple[str, tarfile.TarInfo]] = []
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            if not member.isfile() or member.issym() or member.islnk():
                raise ValueError(f"archive chứa mục không phải tệp thường: {member.name}")
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or str(path) != member.name:
                raise ValueError(f"archive chứa đường dẫn không an toàn: {member.name}")
            members.append((member.name, member))
    return members


def restore_archive(archive: Path, corpus_dir: Path, members: list[tuple[str, tarfile.TarInfo]]) -> None:
    with tarfile.open(archive, "r:gz") as tar:
        for name, member in members:
            target = corpus_dir / name
            if target.exists():
                raise ValueError(f"từ chối ghi đè tệp đã có: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise ValueError(f"không đọc được tệp trong archive: {name}")
            with source, target.open("wb") as destination:
                shutil.copyfileobj(source, destination, CHUNK_BYTES)


def verify_manifest(corpus_dir: Path, manifest: dict[str, str]) -> None:
    for relative, expected in sorted(manifest.items()):
        path = corpus_dir / relative
        if not path.is_file():
            raise ValueError(f"thiếu tệp sau khi bổ sung: {relative}")
        actual = sha256_file(path)
        if actual != expected:
            raise ValueError(f"sha256 lệch cho {relative}: nhận {actual}, chờ {expected}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--corpus-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    corpus_dir = (args.corpus_dir or (repo_root / "corpus_v2")).resolve()
    if not args.archive.is_file():
        raise ValueError(f"không tìm thấy archive: {args.archive}")

    actual_archive_hash = sha256_file(args.archive)
    if actual_archive_hash != args.sha256.strip().lower():
        raise ValueError(
            f"sha256 archive lệch: nhận {actual_archive_hash}, chờ {args.sha256.strip().lower()}"
        )

    manifest = read_manifest(corpus_dir / "MANIFEST.sha256")
    tracked = tracked_paths(repo_root, corpus_dir)
    expected_missing = set(manifest) - tracked
    members = archive_members(args.archive)
    names = [name for name, _ in members]
    if len(names) != len(set(names)):
        raise ValueError("archive có đường dẫn trùng lặp")
    archive_set = set(names)
    if archive_set != expected_missing:
        missing_from_archive = sorted(expected_missing - archive_set)
        unexpected = sorted(archive_set - expected_missing)
        raise ValueError(
            "tập tệp trong archive không khớp phần thiếu của manifest: "
            f"thiếu {missing_from_archive[:5]} thừa {unexpected[:5]}"
        )
    for name in names:
        if (corpus_dir / name).exists():
            raise ValueError(f"từ chối ghi đè tệp đã có: {name}")

    restore_archive(args.archive, corpus_dir, members)
    verify_manifest(corpus_dir, manifest)
    print(
        f"OK corpus: {len(manifest)} tệp khớp MANIFEST.sha256 "
        f"(bổ sung {len(names)} tệp, giữ {len(tracked)} tệp Git)"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"FAIL chuẩn bị corpus: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
