"""Endpoint `GET /api/documents*` (hợp đồng frontend/src/lib/documents.ts)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from traffic_law_chatbot.db.documents import DocumentRepository
from traffic_law_chatbot.retrieval.ports import DocumentSearch

MIN_SEARCH_CHARS = 2

router = APIRouter(prefix="/documents", tags=["documents"])


class CorpusDocumentOut(BaseModel):
    doc_id: str
    so_hieu: str
    ten: str
    trang_thai: str


class DocumentHeaderOut(BaseModel):
    doc_id: str
    so_hieu: str
    ten: str
    trang_thai: str | None
    ngay_hieu_luc: str | None
    ghi_chu: str | None


class DocumentProvisionOut(BaseModel):
    id: str | None
    address: str | None
    kind: str
    text: str
    status: str | None


class DocumentDetailOut(BaseModel):
    document: DocumentHeaderOut
    provisions: list[DocumentProvisionOut]


class LookupHitOut(BaseModel):
    doc_id: str
    so_hieu: str | None
    ten: str | None
    dia_chi: str
    dieu: str | None
    khoan: str | None
    diem: str | None
    hieu_luc: str | None
    snippet: str
    score: float


def get_repository(request: Request) -> DocumentRepository:
    return request.app.state.document_repository


def get_document_search(request: Request) -> DocumentSearch:
    return request.app.state.document_search


@router.get("", response_model=list[CorpusDocumentOut])
async def list_documents(
    repository: Annotated[DocumentRepository, Depends(get_repository)],
) -> list[CorpusDocumentOut]:
    documents = await repository.list_documents()
    return [
        CorpusDocumentOut(doc_id=item.doc_id, so_hieu=item.number, ten=item.title, trang_thai=item.status)
        for item in documents
    ]


# Phải khai báo trước `/{doc_id:path}`, nếu không `search` bị nuốt thành doc_id.
@router.get("/search", response_model=list[LookupHitOut])
async def search_documents(
    search: Annotated[DocumentSearch, Depends(get_document_search)],
    q: Annotated[str, Query()] = "",
) -> list[LookupHitOut]:
    query = q.strip()
    if len(query) < MIN_SEARCH_CHARS:
        return []
    hits = await search.search(query)
    return [
        LookupHitOut(
            doc_id=hit.doc_id,
            so_hieu=hit.number,
            ten=hit.title,
            dia_chi=hit.address,
            dieu=hit.article,
            khoan=hit.clause,
            diem=hit.point,
            hieu_luc=hit.status,
            snippet=hit.snippet,
            score=hit.score,
        )
        for hit in hits
    ]


@router.get("/{doc_id:path}", response_model=DocumentDetailOut)
async def get_document(
    doc_id: str,
    repository: Annotated[DocumentRepository, Depends(get_repository)],
) -> DocumentDetailOut:
    # `doc_id` chứa `/` đã URL-encode (`168%2F2024%2FN%C4%90-CP`); `:path` giữ nguyên dấu `/`.
    header = await repository.get_document(doc_id)
    if header is None:
        raise HTTPException(status_code=404, detail="khong_tim_thay_van_ban")
    provisions = await repository.list_provisions(doc_id)
    return DocumentDetailOut(
        document=DocumentHeaderOut(
            doc_id=header.doc_id,
            so_hieu=header.number,
            ten=header.title,
            trang_thai=header.status,
            ngay_hieu_luc=header.effective.isoformat() if header.effective else None,
            ghi_chu=header.status_note,
        ),
        provisions=[
            DocumentProvisionOut(
                id=item.id,
                address=item.address,
                kind=item.kind,
                text=item.text,
                status=item.status,
            )
            for item in provisions
        ],
    )
