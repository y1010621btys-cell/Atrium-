"""工作台中控 · 独立运行入口（开源版；主站里是挂在 chat-api 上，用不到这个文件）。

    uvicorn app:app --host 127.0.0.1 --port 8800

页面在 /workbench/，接口在 /api/workbench/…。
- 设了 XW_WORKBENCH_PASSWORD：整站要登录（浏览器弹框，用户名随意，密码就是它）。
- 没设：只接受本机来的请求（127.0.0.1 / ::1），别的一律 403——放公网前一定要设密码，或者前面套一层自己的登录。
- Codex runner / root 执行器的两个接口不走这道门，它们各自用自己的令牌（XW_CODEX_RUNNER_TOKEN、XW_ROOT_RUNNER_TOKEN_<机器>）。
- /api/workbench/dev-auth（开发预览槽的验票口）也不走这道门：反代对每个预览请求来问，它自己验签名票/cookie。
其余配置（状态目录、成员表、bridge 连接信息）见 workbenchmod.py 顶部的 XW_WORKBENCH_* 环境变量。
"""
from __future__ import annotations

import base64
import hmac
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

import workbenchmod

PASSWORD = os.environ.get("XW_WORKBENCH_PASSWORD", "")
FRONT = Path(__file__).resolve().parent / "frontend"
RUNNER_PATHS = ("/api/workbench/collaboration/runner", "/api/workbench/collaboration/root-runner",
                "/api/workbench/dev-auth")   # 开发预览槽：反代来问，自己验票/cookie
LOCAL = {"127.0.0.1", "::1", "localhost"}

app = FastAPI(title="workbench", docs_url=None, redoc_url=None, openapi_url=None)


def _password_ok(header: str) -> bool:
    if not header.startswith("Basic "):
        return False
    try:
        _, _, given = base64.b64decode(header[6:]).decode("utf-8").partition(":")
    except Exception:
        return False
    return hmac.compare_digest(given.encode(), PASSWORD.encode())


@app.middleware("http")
async def gate(request: Request, call_next):
    path = request.url.path
    if path.startswith(RUNNER_PATHS):
        return await call_next(request)          # 执行器自带令牌校验
    if PASSWORD:
        if not _password_ok(request.headers.get("authorization", "")):
            return Response("需要登录", status_code=401, headers={"WWW-Authenticate": 'Basic realm="workbench", charset="UTF-8"'})
    else:
        # 没密码只给本机：前面套了反代（Caddy/nginx）时所有请求都像是本机来的，带转发头的一律不算本机
        forwarded = any(request.headers.get(h) for h in ("x-forwarded-for", "x-real-ip", "forwarded"))
        if forwarded or (request.client.host if request.client else "") not in LOCAL:
            return Response("没设 XW_WORKBENCH_PASSWORD 时只给本机直连用（经反代访问请先设密码）", status_code=403)
    return await call_next(request)


app.include_router(workbenchmod.router)
app.mount("/workbench", StaticFiles(directory=FRONT, html=True), name="ui")


@app.get("/", include_in_schema=False)
def _root():
    return RedirectResponse("/workbench/")
