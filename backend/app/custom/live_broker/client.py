"""pyphon 5888 的只读 HTTP 客户端：关闭环境代理，不重试，不做认证（同机假设）。"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from app import secrets_store

DEFAULT_URL = "http://127.0.0.1:5888"


class BrokerError(Exception):
    """面板可映射给前端的 pyphon 错误。"""

    def __init__(self, code: str, message: str, *, status: int = 503) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def get_url() -> str:
    raw = secrets_store.load().get("live_broker_url")
    text = str(raw or "").strip().rstrip("/")
    return text or DEFAULT_URL


def normalize_url(value: str) -> str:
    text = str(value or "").strip().rstrip("/")
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("请填写完整的 http:// 或 https:// 地址")
    if parsed.username or parsed.password:
        raise ValueError("地址不能包含用户名或密码")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("只填写主机和端口，不要带路径或参数")
    return text


class BrokerClient:
    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url or get_url()
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            trust_env=False,
            transport=transport,
        )

    def __enter__(self) -> BrokerClient:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def get(self, path: str, **params: Any) -> dict[str, Any]:
        try:
            response = self._client.get(path, params=params)
        except httpx.ConnectError as exc:
            raise BrokerError("broker_not_running", "无法连接 pyphon，请确认 5888 端口已启动") from exc
        except httpx.TimeoutException as exc:
            raise BrokerError("broker_unreachable", "pyphon 响应超时") from exc
        except httpx.HTTPError as exc:
            raise BrokerError("broker_unreachable", "pyphon 请求失败") from exc

        if response.status_code >= 500:
            raise BrokerError("broker_unreachable", f"pyphon 返回 {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise BrokerError("broker_unreachable", "pyphon 返回了非 JSON 内容") from exc
        if not isinstance(payload, dict):
            raise BrokerError("broker_unreachable", "pyphon 返回格式不正确")
        if payload.get("error"):
            raise BrokerError("broker_error", f"pyphon: {payload['error']}")
        return payload
