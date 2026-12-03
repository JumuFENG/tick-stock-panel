"""「宽基动向」扩展: 34 只宽基 ETF 的份额 / 净值 / 一级净申购。"""

from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar

EXTENSION_ID = "official.wide-base-flow"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION


def setup(registrar: BackendExtensionRegistrar) -> None:
    from .routes import build_router

    registrar.include_router(build_router())


def startup(context) -> None:
    from .schedule import start_scheduler
    from .service import WideBaseService, set_service

    service = set_service(WideBaseService(context.data_dir, context.repository))
    start_scheduler(service)
