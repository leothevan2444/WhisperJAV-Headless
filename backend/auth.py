"""Single-user access. Credentials live in SQLite; sessions expire on restart."""

import asyncio
import base64
import hashlib
import hmac
import os
import secrets
import time
from collections import deque

from fastapi import APIRouter, Request, Response
from pydantic import Field, SecretStr

from .schema import Strict, require

PREFIX = "/api/v1/auth"
COOKIE = "wj_session"
TTL = 12 * 3600
router = APIRouter(prefix=PREFIX, tags=["访问控制"])


async def require_admin(request: Request):
    access = request.app.state.access
    if access.record:
        require(
            "authorization" not in request.headers and access.session(request),
            "需要 Web 管理员会话",
            403,
        )


class Password(Strict):
    password: SecretStr = Field(min_length=1, max_length=256)


class Change(Password):
    new_password: SecretStr = Field(min_length=1, max_length=256)


def derive(password, salt):
    return hashlib.scrypt(
        password.get_secret_value().encode(),
        salt=salt,
        n=2**15,
        r=8,
        p=2,
        maxmem=64 * 1024**2,
    )


class Access:
    def __init__(self, store, path):
        self.path = path
        self.store = store
        self.sessions = {}
        self.failures = deque()
        self.lock = asyncio.Lock()
        self.load()

    def load(self):
        self.record = next(
            iter(
                self.store.rows(
                    "SELECT salt,password_hash,key_nonce FROM access_settings"
                )
            ),
            None,
        )

        self.key = None
        if self.record:
            # The database nonce and a separate private seed are both needed.
            seed = self.path.read_bytes()
            if len(seed) != 32:
                raise RuntimeError("Invalid access.secret")
            raw = hmac.digest(seed, self.record[2], "sha256")
            self.key = base64.urlsafe_b64encode(raw).decode().rstrip("=")

    def session(self, req):
        return self.sessions.get(req.cookies.get(COOKIE), 0) > time.monotonic()

    def authorized(self, req):
        if not self.record:
            return True
        auth = req.headers.get("authorization")
        if auth is None:
            return self.session(req)
        scheme, _, token = auth.partition(" ")
        return scheme.lower() == "bearer" and secrets.compare_digest(
            token.encode(), self.key.encode()
        )

    def start(self, req, res):
        now = time.monotonic()
        self.sessions = {k: v for k, v in self.sessions.items() if v > now}
        token = secrets.token_urlsafe(32)
        self.sessions[token] = now + TTL
        res.set_cookie(
            COOKIE,
            token,
            path="/api/v1",
            httponly=True,
            secure=req.url.scheme == "https",
            samesite="strict",
            max_age=TTL,
        )

    async def verify(self, password):
        require(self.record is not None, "未启用鉴权", 409)
        now = time.monotonic()
        while self.failures and now - self.failures[0] > 60:
            self.failures.popleft()
        require(len(self.failures) < 10, "尝试过多，请稍后再试", 429)
        test = await asyncio.to_thread(derive, password, self.record[0])
        if not secrets.compare_digest(test, self.record[1]):
            self.failures.append(now)
            require(False, "Web 密码不正确", 403)
        self.failures.clear()

    async def set_password(self, req, res, password):
        require(password.get_secret_value().strip(), "密码不能为空", 422)
        salt = secrets.token_bytes(16)
        hashed = await asyncio.to_thread(derive, password, salt)
        if not self.record and not self.path.exists():
            with os.fdopen(
                os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
            ) as f:
                f.write(secrets.token_bytes(32))
        nonce = self.record[2] if self.record else secrets.token_bytes(32)
        with self.store.db.begin() as conn:
            conn.exec_driver_sql(
                "INSERT OR REPLACE INTO access_settings VALUES(1,?,?,?)",
                (salt, hashed, nonce),
            )
        self.load()
        self.sessions.clear()
        self.start(req, res)
        return {"changed": True}


@router.get("/status", summary="查询访问控制与当前浏览器会话")
async def status(request: Request):
    a = request.app.state.access
    return dict(
        enabled=bool(a.record),
        authenticated=a.session(request),
        suffix=a.key[-4:] if a.record and a.session(request) else None,
    )


@router.post("/enable", summary="设置 Web 密码并启用鉴权并生成 API Key")
async def enable(request: Request, response: Response, body: Password):
    a = request.app.state.access
    async with a.lock:
        require(not a.record, "鉴权已启用", 409)
        return await a.set_password(request, response, body.password)


@router.post("/login", summary="使用 Web 密码登录")
async def login(request: Request, response: Response, body: Password):
    a = request.app.state.access
    async with a.lock:
        await a.verify(body.password)
        a.start(request, response)
        return {"authenticated": True}


@router.post("/logout", summary="注销当前浏览器会话")
async def logout(request: Request, response: Response):
    request.app.state.access.sessions.pop(request.cookies.get(COOKIE), None)
    response.delete_cookie(COOKIE, path="/api/v1")
    return {"authenticated": False}


@router.post("/password", summary="修改 Web 密码，其他会话失效")
async def password(request: Request, response: Response, body: Change):
    a = request.app.state.access
    async with a.lock:
        await require_admin(request)
        require(a.record, "未启用鉴权", 409)
        await a.verify(body.password)
        return await a.set_password(request, response, body.new_password)


@router.post("/rotate", summary="重新生成 API Key，旧密钥立即失效")
async def rotate(request: Request, body: Password):
    a = request.app.state.access
    async with a.lock:
        await require_admin(request)
        require(a.record, "未启用鉴权", 409)
        await a.verify(body.password)
        nonce = secrets.token_bytes(32)
        with a.store.db.begin() as conn:
            conn.exec_driver_sql(
                "UPDATE access_settings SET key_nonce=? WHERE id=1", (nonce,)
            )
        a.load()
        return {"changed": True}


@router.post("/disable", summary="关闭鉴权，移除密码、密钥与所有会话")
async def disable(request: Request, response: Response, body: Password):
    a = request.app.state.access
    async with a.lock:
        await require_admin(request)
        require(a.record, "未启用鉴权", 409)
        await a.verify(body.password)
        with a.store.db.begin() as conn:
            conn.exec_driver_sql("DELETE FROM access_settings")
        a.load()
        a.sessions.clear()
        response.delete_cookie(COOKIE, path="/api/v1")
        return {"enabled": False}


@router.post("/reveal", summary="通过已登录的 Web 会话查看当前 API Key")
async def reveal(request: Request):
    a = request.app.state.access
    await require_admin(request)
    require(a.record, "未启用鉴权", 409)
    return {"api_key": a.key}
