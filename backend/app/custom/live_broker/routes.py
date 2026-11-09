"""实盘扩展 HTTP 端点。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .client import BrokerClient, BrokerError, get_url, normalize_url
from .service import LiveBrokerService
from .settings import load_fees, save_fees, save_url

_ALLOWED_ACCOUNTS = ("normal", "collat")


class SettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=200)


class FeeFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    commission_rate: float | None = None
    min_commission: float | None = None
    stamp_tax_rate: float | None = None
    transfer_fee_rate: float | None = None


class FeesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    credit_enabled: bool = True
    normal: FeeFields = Field(default_factory=FeeFields)
    credit: FeeFields = Field(default_factory=FeeFields)


class SyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accounts: list[str] = Field(default_factory=lambda: list(_ALLOWED_ACCOUNTS))
    exclude_funds: bool = True
    dry_run: bool = False


def _service(request: Request) -> LiveBrokerService:
    repo = getattr(request.app.state, "repo", None)
    if repo is None:
        raise HTTPException(503, "数据仓库未就绪")
    return LiveBrokerService(repo, BrokerClient())


@contextmanager
def _opened(request: Request):
    service = _service(request)
    try:
        yield service
    finally:
        service.client.close()


def _call(request: Request, fn: Callable[[LiveBrokerService], dict]) -> dict:
    try:
        with _opened(request) as service:
            return fn(service)
    except BrokerError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message}) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def build_router() -> APIRouter:
    router = APIRouter(prefix="/api/custom/live-broker", tags=["custom-live-broker"])

    @router.get("/settings")
    def get_settings():
        return {"url": get_url()}

    @router.put("/settings")
    def put_settings(body: SettingsRequest, request: Request):
        try:
            url = normalize_url(body.url)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        save_url(url)
        try:
            with _opened(request) as service:
                status = service.status()
            return {
                "url": url,
                "reachable": status["reachable"],
                "logged_in": status["logged_in"],
                "error": status["error"],
            }
        except Exception:  # noqa: BLE001 — 连通性测试失败只影响返回值
            return {"url": url, "reachable": False, "logged_in": False, "error": "连通性测试失败"}

    @router.get("/settings/fees")
    def get_fees():
        return load_fees()

    @router.put("/settings/fees")
    def put_fees(body: FeesRequest):
        try:
            return save_fees(body.model_dump())
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get("/status")
    def status(request: Request):
        return _call(request, lambda service: service.status())

    @router.get("/overview")
    def overview(request: Request):
        return _call(request, lambda service: service.snapshot())

    @router.get("/positions")
    def positions(request: Request):
        return _call(request, lambda service: service.snapshot(include_deals=False, include_orders=False))

    @router.get("/deals")
    def deals(request: Request):
        return _call(request, lambda service: service.snapshot(include_orders=False))

    @router.get("/orders")
    def orders(request: Request):
        return _call(request, lambda service: service.snapshot(include_deals=False))

    @router.post("/watchlist/sync")
    def sync_watchlist(body: SyncRequest, request: Request):
        accounts = list(dict.fromkeys(body.accounts))
        invalid = [item for item in accounts if item not in _ALLOWED_ACCOUNTS]
        if invalid:
            raise HTTPException(400, f"不支持的账户: {', '.join(invalid)}")
        return _call(
            request,
            lambda service: service.sync_watchlist(
                accounts, exclude_funds=body.exclude_funds, dry_run=body.dry_run
            ),
        )

    @router.get("/health")
    def health(request: Request):
        def run(service: LiveBrokerService) -> dict:
            status = service.status()
            return {
                "configured": status["configured"],
                "reachable": status["reachable"],
                "logged_in": status["logged_in"],
            }

        return _call(request, run)

    return router
