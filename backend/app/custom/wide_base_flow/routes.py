"""宽基动向 HTTP 端点。GET 纯读, POST 才取数。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from .service import get_service

router = APIRouter(prefix="/api/custom/wide-base", tags=["wide-base"])


@router.get("/overview")
def overview(request: Request) -> dict:
    return get_service(request.app.state.repo).snapshot()


@router.post("/refresh")
def refresh(request: Request) -> dict:
    return get_service(request.app.state.repo).refresh("manual")


def build_router() -> APIRouter:
    return router
