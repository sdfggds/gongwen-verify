"""访问口令保护（云端部署用）。

设置环境变量 APP_PASSWORD 后启用：所有请求需通过 HTTP Basic 认证，
用户名任意、密码须匹配。浏览器会自动弹出原生登录框，前端无需任何改动，
凭据记住后 fetch / SSE 流式请求都会自动携带。
未设置 APP_PASSWORD 时完全不拦截（本地运行零影响）。
"""
import base64
import hmac
import os

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

# 平台健康检查探针不会带凭据，放行
OPEN_PATHS = {"/api/health"}


class BasicAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        password = os.environ.get("APP_PASSWORD", "")
        if not password or request.url.path in OPEN_PATHS:
            return await call_next(request)

        auth = request.headers.get("Authorization", "")
        if auth.startswith("Basic "):
            try:
                decoded = base64.b64decode(auth[6:]).decode("utf-8")
                _, _, supplied = decoded.partition(":")
                if hmac.compare_digest(supplied, password):
                    return await call_next(request)
            except Exception:
                pass
        return Response(
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="GongwenAssistant"'},
        )
