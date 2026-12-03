"""App-weiter Passwortschutz (geteiltes Passwort, Session-Cookie).

Das Passwort wird gehasht (SHA-256 + Salt) in app_settings gespeichert.
Die Session ist ein HMAC-signiertes Cookie (Ablaufzeit konfigurierbar).
Solange kein Passwort gesetzt ist, ist die App offen.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from routers.settings import _get_app_setting, _set_app_setting

router = APIRouter(prefix="/api/auth", tags=["auth"])

COOKIE = "bz_session"
SESSION_SECONDS = 7 * 24 * 3600

_pw_cache: dict[str, Any] = {"val": None, "ts": 0.0}


def _invalidate() -> None:
    _pw_cache["ts"] = 0.0


def _secret() -> str:
    s = _get_app_setting("app_secret", None)
    if not s:
        s = secrets.token_hex(32)
        _set_app_setting("app_secret", s)
    return str(s)


def _hash(pw: str, salt: str) -> str:
    return hashlib.sha256((salt + pw).encode("utf-8")).hexdigest()


def _pw_record() -> dict[str, Any] | None:
    v = _get_app_setting("app_password", None)
    return v if isinstance(v, dict) and v.get("hash") else None


def is_protected() -> bool:
    now = time.time()
    if now - float(_pw_cache["ts"]) < 30:
        return bool(_pw_cache["val"])
    val = _pw_record() is not None
    _pw_cache.update(val=val, ts=now)
    return val


def _sign(exp: int) -> str:
    sig = hmac.new(_secret().encode(), str(exp).encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def _verify(token: str) -> bool:
    try:
        exp_s, sig = (token or "").split(".", 1)
        exp = int(exp_s)
        expected = hmac.new(_secret().encode(), exp_s.encode(), hashlib.sha256).hexdigest()
        return bool(hmac.compare_digest(sig, expected)) and exp > time.time()
    except Exception:  # noqa: BLE001
        return False


def is_authed(request: Request) -> bool:
    if not is_protected():
        return True
    if _token_ok(request_token(request)):
        return True
    return _verify(request.cookies.get(COOKIE, ""))


def _app_token() -> str | None:
    """Statischer App-Token (optional, in app_settings)."""
    v = _get_app_setting("app_token", None)
    return str(v) if v else None


def _env_token() -> str | None:
    """Der Supabase-Secret-Key gilt als App-Token (App ist damit sofort ohne Passwort nutzbar)."""
    import config
    return config.SUPABASE_SECRET_KEY or None


def request_token(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-app-token", "").strip()


def _token_ok(token: str) -> bool:
    if not token:
        return False
    for cand in (_app_token(), _env_token()):
        if cand and hmac.compare_digest(token, str(cand)):
            return True
    return False


def _set_cookie(response: Response, request: Request) -> None:
    token = _sign(int(time.time()) + SESSION_SECONDS)
    secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        samesite="lax", secure=secure, path="/")


class LoginBody(BaseModel):
    password: str = ""


class PasswordBody(BaseModel):
    password: str = ""
    current: str | None = None


@router.get("/status")
def status(request: Request) -> dict[str, Any]:
    return {"protected": is_protected(), "authed": is_authed(request)}


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response) -> dict[str, Any]:
    rec = _pw_record()
    if rec is None:
        return {"ok": True, "protected": False}
    if not hmac.compare_digest(_hash(body.password or "", str(rec.get("salt") or "")),
                               str(rec.get("hash"))):
        return {"ok": False, "error": "Passwort falsch."}
    _set_cookie(response, request)
    return {"ok": True, "protected": True}


@router.get("/app-token")
def app_token_status(request: Request) -> dict[str, Any]:
    """Zeigt den aktuellen App-Token (nur mit gültiger Anmeldung/Token)."""
    if not is_authed(request):
        return {"ok": False, "error": "Nicht angemeldet."}
    return {"ok": True, "token": _app_token() or "", "env_token": bool(_env_token())}


@router.post("/app-token")
def app_token_regenerate(request: Request) -> dict[str, Any]:
    """Erzeugt einen neuen App-Token."""
    if not is_authed(request):
        return {"ok": False, "error": "Nicht angemeldet."}
    tok = secrets.token_hex(24)
    ok = _set_app_setting("app_token", tok)
    return {"ok": ok, "token": tok if ok else ""}


@router.post("/logout")
def logout(response: Response) -> dict[str, Any]:
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.post("/password")
def set_password(body: PasswordBody) -> dict[str, Any]:
    pw = (body.password or "").strip()
    if len(pw) < 4:
        return {"success": False, "error": "Passwort muss mindestens 4 Zeichen haben."}
    rec = _pw_record()
    if rec is not None:
        cur = _hash(body.current or "", str(rec.get("salt") or ""))
        if not hmac.compare_digest(cur, str(rec.get("hash"))):
            return {"success": False, "error": "Aktuelles Passwort falsch."}
    salt = secrets.token_hex(8)
    ok = _set_app_setting("app_password", {"salt": salt, "hash": _hash(pw, salt)})
    _invalidate()
    return {"success": ok}


@router.delete("/password")
def remove_password(body: PasswordBody) -> dict[str, Any]:
    rec = _pw_record()
    if rec is not None:
        cur = _hash(body.current or "", str(rec.get("salt") or ""))
        if not hmac.compare_digest(cur, str(rec.get("hash"))):
            return {"success": False, "error": "Aktuelles Passwort falsch."}
    from db import table
    t = table("app_settings")
    if t is not None:
        try:
            t.delete().eq("key", "app_password").execute()
        except Exception:  # noqa: BLE001
            pass
    _invalidate()
    return {"success": True}