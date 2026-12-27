"""Password hashing, JWT issuing/revocation and bearer authentication."""

from __future__ import annotations

import hashlib
import hmac
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt
from fastapi import Depends, Request
from jwt import ExpiredSignatureError, InvalidTokenError
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.db import get_db
from backend.app.errors import AppError
from backend.app.models import AuthToken, User
from backend.app.utils import utcnow

TOKEN_COOKIE = "twiggy_token"
BCRYPT_ROUNDS = 12


def _bcrypt_input(password: str) -> bytes:
    # Pre-hash so passwords up to 128 characters never hit bcrypt's 72-byte limit.
    return hashlib.sha256(password.encode("utf-8")).hexdigest().encode("ascii")


def hash_password(password: str) -> str:
    if not isinstance(password, str) or not password:
        raise AppError("INVALID_PROFILE", "Password is required")
    if len(password) > settings.password_max_length:
        raise AppError("INVALID_PROFILE", "Password is too long")
    return bcrypt.hashpw(_bcrypt_input(password), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode("ascii")


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password or not password_hash:
        return False
    try:
        return bcrypt.checkpw(_bcrypt_input(password), password_hash.encode("ascii"))
    except (ValueError, TypeError):
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def ttl_minutes_for(kind: str) -> int:
    if kind == "eval":
        return settings.eval_token_minutes
    if kind == "api":
        return settings.api_token_minutes
    return settings.session_token_minutes


def create_access_token(
    db: Session,
    user: User,
    *,
    kind: str = "session",
    name: str | None = None,
    ttl_minutes: int | None = None,
) -> str:
    now = datetime.now(timezone.utc)
    ttl = ttl_minutes if ttl_minutes is not None else ttl_minutes_for(kind)
    expires = now + timedelta(minutes=ttl)
    jti = uuid.uuid4().hex
    payload: dict[str, Any] = {
        "sub": user.id,
        "jti": jti,
        "kind": kind,
        "iss": settings.jwt_issuer,
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    record = AuthToken(
        id=jti,
        user_id=user.id,
        token_hash=token_hash(token),
        kind=kind,
        name=(name or kind)[:120],
        created_at=utcnow(),
        expires_at=expires.astimezone(timezone.utc).replace(tzinfo=None),
    )
    db.add(record)
    db.flush()
    return token


@dataclass
class AuthContext:
    user: User
    token: AuthToken


def _unauthorized(message: str = "A valid bearer token is required") -> AppError:
    return AppError("UNAUTHORIZED", message, status_code=401)


def authenticate_token(db: Session, token: str | None) -> AuthContext:
    if not token or not isinstance(token, str) or len(token) > 4096:
        raise _unauthorized("Missing bearer token")
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "jti", "iss"]},
        )
    except ExpiredSignatureError as exc:
        raise _unauthorized("Token has expired") from exc
    except InvalidTokenError as exc:
        raise _unauthorized("Invalid token") from exc

    jti = payload.get("jti")
    user_id = payload.get("sub")
    if not isinstance(jti, str) or not isinstance(user_id, str):
        raise _unauthorized("Invalid token")
    record = db.get(AuthToken, jti)
    if record is None or record.user_id != user_id:
        raise _unauthorized("Invalid or revoked token")
    if record.revoked_at is not None:
        raise _unauthorized("Token has been revoked")
    if record.expires_at <= utcnow():
        raise _unauthorized("Token has expired")
    if not hmac.compare_digest(record.token_hash, token_hash(token)):
        raise _unauthorized("Invalid token")
    user = db.get(User, record.user_id)
    if user is None:
        raise _unauthorized("Account no longer exists")
    return AuthContext(user=user, token=record)


def parse_bearer_header(header_value: str | None) -> str | None:
    if not header_value:
        return None
    parts = header_value.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise _unauthorized("Authorization header must use the Bearer scheme")
    token = parts[1].strip()
    if not token:
        raise _unauthorized("Missing bearer token")
    return token


def authenticate_bearer_header(db: Session, header_value: str | None) -> AuthContext:
    token = parse_bearer_header(header_value)
    return authenticate_token(db, token)


def _request_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if header:
        return parse_bearer_header(header)
    # Browser convenience: login also sets an HttpOnly cookie. API/MCP callers
    # should always send Authorization explicitly.
    return request.cookies.get(TOKEN_COOKIE)


def get_auth_context(request: Request, db: Session = Depends(get_db)) -> AuthContext:
    token = _request_token(request)
    return authenticate_token(db, token)


def get_current_user(ctx: AuthContext = Depends(get_auth_context)) -> User:
    return ctx.user


def revoke_current_token(db: Session, ctx: AuthContext) -> None:
    if ctx.token.revoked_at is None:
        ctx.token.revoked_at = utcnow()
        db.commit()


def create_eval_user(db: Session, profile: dict[str, Any], email: str | None = None) -> tuple[User, str]:
    from backend.app.services.profiles import create_user, validate_email

    uid = f"usr_{uuid.uuid4().hex}"
    user_email = validate_email(email) if email else f"eval_{uuid.uuid4().hex}@eval.twiggy.local"
    user = create_user(
        db,
        email=user_email,
        user_id=uid,
        password_hash=None,
        profile=profile,
        is_eval=True,
    )
    token = create_access_token(db, user, kind="eval", name="Isolated evaluation profile")
    return user, token
