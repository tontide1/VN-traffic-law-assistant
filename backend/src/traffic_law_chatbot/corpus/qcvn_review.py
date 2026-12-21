"""Đối chiếu thủ công theo order của bản đóng băng và số trang PDF (không phải số trang in)."""

import hashlib
import tomllib
from itertools import batched
from pathlib import Path

PART5_SHA256 = "dbcbc88a366ca522ddd40b414df1adf191cfb047407275344e03a780177a1c8e"
PART5_URL = "https://congbao.chinhphu.vn/van-ban/thong-tu-so-51-2024-tt-bgtvt-43387/53152.htm"

# (phần, trang đầu, trang cuối, mục, nhãn tra cứu). M.2 và P.7 vắt qua hai số Công báo.
SECTIONS = (
    (3, 44, 66, "M.1", "Biển báo cấm"),
    (3, 67, 94, "M.2", "Biển báo nguy hiểm và cảnh báo"),
    (4, 1, 1, "M.2", "W.247"),
    (4, 2, 28, "M.3", "Biển hiệu lệnh"),
    (4, 29, 62, "M.4", "Biển chỉ dẫn"),
    (4, 63, 74, "M.5", "Biển phụ"),
    (4, 75, 76, "N", "Mã hiệu đường cao tốc"),
    (4, 77, 77, "O.a", "Đường cao tốc (CT.09)"),
    (4, 78, 78, "O.b", "Quốc lộ (QL.91B)"),
    (4, 79, 79, "O.c", "Đường tỉnh (ĐT.909)"),
    (4, 80, 80, "O.d", "Đường huyện (ĐH.23)"),
    (4, 81, 82, "P.1", "IE.450"),
    (4, 83, 84, "P.2", "IE.451"),
    (4, 85, 86, "P.3", "IE.452"),
    (4, 87, 89, "P.4", "IE.453"),
    (4, 90, 90, "P.5", "IE.454"),
    (4, 91, 92, "P.6", "IE.455"),
    (4, 93, 94, "P.7", "IE.456"),
    (5, 1, 3, "P.7", "IE.456"),
    (5, 4, 4, "P.8", "Nơi đỗ xe trong trạm dừng nghỉ"),
    (5, 5, 10, "P.9", "Biểu tượng dịch vụ công cộng"),
    (5, 11, 11, "P.10", "IE.458"),
    (5, 12, 14, "P.11", "IE.459"),
    (5, 15, 17, "P.12", "IE.461"),
    (5, 18, 22, "P.13", "Biểu tượng khu công nghiệp, dịch vụ công cộng và giải trí"),
    (5, 23, 23, "P.14", "IE.462"),
    (5, 24, 26, "P.15", "IE.463"),
    (5, 27, 29, "P.16", "IE.464"),
    (5, 30, 31, "P.17", "IE.465"),
    (5, 32, 32, "P.18", "IE.466"),
    (5, 33, 35, "P.19", "IE.467"),
    (5, 36, 36, "P.20", "IE.468"),
    (5, 37, 37, "P.21", "Tiêu phản quang"),
    (5, 38, 38, "P.22", "IE.470"),
    (5, 39, 39, "P.23", "IE.471"),
    (5, 40, 43, "P.24", "IE.472"),
    (5, 44, 44, "P.25", "IE.473"),
    (5, 45, 45, "P.26", "IE.474"),
)

# Chỉ sửa đúng dòng đã xem ảnh; nhãn hình lỗi trùng với nhãn Unicode kế bên thì bỏ bản lỗi.
GLYPHS = {
    186: (14, "\uf03e", ">"),
    1413: (71, "\uf0a3", "≤"),
    1417: (71, "\uf0b3", "≥"),
    1607: (82, "\uf0c6", "Ø"),
    2882: (93, "\uf0a3", "≤"),
    3118: (24, "\uf0a3", "≤"),
}
DUPLICATE_LABELS = {
    2653: 78,
    2663: 79,
    2681: 79,
    2700: 80,
    2716: 80,
    2799: 85,
    2809: 86,
    2965: 9,
    2967: 9,
    3266: 27,
    3619: 28,
}


def font_review(rows: dict[int, dict], start: int, end: int) -> dict:
    corrections = []
    lines = []
    for order in range(start, end + 1):
        line = rows[order]["text"]
        if order in DUPLICATE_LABELS:
            corrections.append({"order": order, "page": DUPLICATE_LABELS[order], "replacement": None})
            continue
        if order in GLYPHS:
            page, old, new = GLYPHS[order]
            line = line.replace(old, new)
            corrections.append({"order": order, "page": page, "replacement": line})
        lines.append(line)
    return {"review_text": "\n".join(lines), "corrections": corrections}


def review_tables(rows: dict[int, dict], sources: list[str]) -> list[dict]:
    with Path(__file__).with_name("qcvn_tables.toml").open("rb") as file:
        tables = tomllib.load(file)["tables"]
    for table in tables:
        table["source_pdf"] = sources[table["part"] - 1]
        table["review_status"] = "pending"
        if table["id"] in {"K.1", "K.2"}:
            first, last = table["orders"]
            cells = (rows[i]["text"] for i in range(first + 10, last + 1))
            table["rows"] = list(batched(cells, 4, strict=True))
            table["note"] = rows[last + 1]["text"]
        elif table["id"] == "2":
            # Ô cuối cùng và ghi chú bị dính vào nhau khi trích chữ.
            table["note"] = rows[297]["text"].removeprefix("1 ")
        elif table["id"] == "56.3.2":
            table["note"] = rows[1473]["text"]
    return tables


def review_annex_m(sources: list[str]) -> dict:
    with Path(__file__).with_name("qcvn_annex_m.toml").open("rb") as file:
        data = tomllib.load(file)
    for table in data["tables"]:
        table["occurrences"] = [
            {**occ, "source_pdf": sources[occ["part"] - 1]} for occ in table["occurrences"]
        ]
        table["review_status"] = "pending"
    for sign in data["signs"]:
        sign["source_pdf"] = sources[sign["part"] - 1]
        sign["review_status"] = "pending"
    return data


def review_annex_p(sources: list[str], part5: Path | None) -> list[dict]:
    pdfs = [*sources[:4], part5.name if part5 else None]
    with Path(__file__).with_name("qcvn_annex_p.toml").open("rb") as file:
        tables = tomllib.load(file)["tables"]
    for table in tables:
        table["source_pdf"] = pdfs[table["part"] - 1]
        table["review_status"] = "pending"
    return tables


def annex_review(sources: list[str], part5: Path | None) -> dict:
    if part5 is not None:
        with part5.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != PART5_SHA256:
                raise ValueError("SHA-256 không khớp PDF Công báo 1367 + 1368")
    pdfs = [*sources[:4], part5.name if part5 else None]
    return {
        "part5": {"url": PART5_URL, "issue": "1367 + 1368", "sha256": PART5_SHA256, "verified": part5 is not None},
        "annex_sections": [
            {
                "id": key,
                "label": label,
                "part": part,
                "pages": [first, last],
                "source_pdf": pdfs[part - 1],
                "coverage": "draft_table" if key[0] in {"M", "N", "O", "P"} else "page_reference",
            }
            for part, first, last, key, label in SECTIONS
        ],
    }
