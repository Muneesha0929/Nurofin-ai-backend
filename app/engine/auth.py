"""Signing in to Chief of Staff 2.0.

  * every token names a row in cos_auth_session, so "sign out", "sign out everywhere" and a password
    change really end a sign-in (an old-style token can't be taken back once issued);
  * 5 wrong passwords for one email in 15 minutes (or 30 from one address) locks sign-in for a while;
  * a wrong email and a wrong password take the same time and give the same answer;
  * a director can reset a teammate's password: a temporary one is shown ONCE and must be changed
    at the next sign-in.
"""
from __future__ import annotations

import logging
import secrets
from datetime import timedelta

import bcrypt
import sqlalchemy as sa
from jose import JWTError, jwt
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.engine import clock
from app.engine.errors import Forbidden, Invalid, NotFound, SignedOut, TooMany
from app.engine.policy import Actor

log = logging.getLogger("cos.auth")

TOKEN_TYPE = "cos2"
WINDOW = timedelta(minutes=15)
MAX_FAILS_PER_EMAIL = 5
MAX_FAILS_PER_IP = 30
TOUCH_EVERY = timedelta(minutes=5)
MIN_PASSWORD = 8
DEFAULT_SECRET = "a-very-secret-key-change-me-in-production"
_DUMMY_HASH = bcrypt.hashpw(b"not-a-real-password", bcrypt.gensalt()).decode()


def secret_is_default() -> bool:
    return settings.SECRET_KEY == DEFAULT_SECRET


def _check(password: str, hashed: str | None) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), (hashed or _DUMMY_HASH).encode())
    except ValueError:
        return False


def _hash(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def _token(user_id: int, sid: int, expires) -> str:
    return jwt.encode({"sub": str(user_id), "sid": sid, "typ": TOKEN_TYPE, "exp": expires},
                      settings.SECRET_KEY, algorithm="HS256")


async def _attempt(db: AsyncSession, email: str, ip: str | None, ok: bool) -> None:
    await db.execute(sa.text("INSERT INTO cos_login_attempt (email, ip, at, ok) VALUES (:e, :ip, :at, :ok)"),
                     {"e": email, "ip": ip, "at": clock.now(), "ok": ok})


async def _locked_out(db: AsyncSession, email: str, ip: str | None) -> bool:
    since = clock.now() - WINDOW
    row = (await db.execute(sa.text("""
        SELECT
          (SELECT count(*) FROM cos_login_attempt a WHERE a.email = :e AND a.at >= :since AND NOT a.ok
             AND a.at > COALESCE((SELECT max(at) FROM cos_login_attempt s WHERE s.email = :e AND s.ok), '-infinity')),
          (SELECT count(*) FROM cos_login_attempt a WHERE a.ip = :ip AND a.at >= :since AND NOT a.ok)
    """), {"e": email, "ip": ip or "", "since": since})).first()
    return row[0] >= MAX_FAILS_PER_EMAIL or (ip is not None and row[1] >= MAX_FAILS_PER_IP)


async def login(db: AsyncSession, email: str, password: str, *, ip: str | None = None,
                user_agent: str | None = None) -> dict:
    email = (email or "").strip().lower()
    if not email or not password:
        raise Invalid("Enter your email and password.")
    if await _locked_out(db, email, ip):
        await db.commit()
        raise TooMany("Too many wrong passwords. Wait 15 minutes, or ask Sir to reset your password.")
    user = (await db.execute(sa.text("""
        SELECT u.id, u.hashed_password, COALESCE(u.is_active, true) AND NOT COALESCE(u.is_deleted, false) AS active,
               COALESCE(ua.must_change, false) AS must_change
        FROM "user" u LEFT JOIN cos_user_auth ua ON ua.user_id = u.id
        WHERE lower(u.email) = :e ORDER BY u.id LIMIT 1
    """), {"e": email})).mappings().first()
    ok = _check(password, user["hashed_password"] if user else None) and bool(user) and user["active"]
    await _attempt(db, email, ip, ok)
    if not ok:
        await db.commit()
        raise SignedOut("That email and password don't match.")
    now = clock.now()
    expires = now + timedelta(days=settings.COS_SESSION_DAYS)
    sid = (await db.execute(sa.text("""
        INSERT INTO cos_auth_session (user_id, created_at, last_seen_at, expires_at, ip, user_agent)
        VALUES (:u, :now, :now, :exp, :ip, :ua) RETURNING id
    """), {"u": user["id"], "now": now, "exp": expires, "ip": ip, "ua": (user_agent or "")[:300]})).scalar()
    await db.commit()
    return {"access_token": _token(user["id"], sid, expires), "token_type": "bearer",
            "expires_at": expires.isoformat(), "must_change_password": user["must_change"]}


async def identify(db: AsyncSession, token: str | None) -> tuple[int, int | None, bool]:
    """Token -> (user id, session id or None for an old-style token, must change password)."""
    if not token:
        raise SignedOut("Please sign in.")
    try:
        claims = jwt.decode(token, settings.SECRET_KEY, algorithms=["HS256"])
        user_id = int(claims.get("sub"))
    except (JWTError, TypeError, ValueError):
        raise SignedOut("Your sign-in has expired. Please sign in again.")
    sid = claims.get("sid")
    if claims.get("typ") == "cos_stream":
        raise SignedOut("That is a live-updates ticket, not a sign-in.")
    if sid is None:
        if not settings.COS_ACCEPT_V1_TOKENS:
            raise SignedOut("Please sign in again.")
        must = (await db.execute(sa.text("SELECT must_change FROM cos_user_auth WHERE user_id = :u"),
                                 {"u": user_id})).scalar()
        return user_id, None, bool(must)
    now = clock.now()
    row = (await db.execute(sa.text("""
        SELECT s.user_id, s.last_seen_at, COALESCE(ua.must_change, false) AS must_change
        FROM cos_auth_session s LEFT JOIN cos_user_auth ua ON ua.user_id = s.user_id
        WHERE s.id = :sid AND s.revoked_at IS NULL AND s.expires_at > :now
    """), {"sid": int(sid), "now": now})).mappings().first()
    if not row or row["user_id"] != user_id:
        raise SignedOut("You were signed out. Please sign in again.")
    if now - row["last_seen_at"] > TOUCH_EVERY:
        await db.execute(sa.text("UPDATE cos_auth_session SET last_seen_at = :now WHERE id = :sid"),
                         {"now": now, "sid": int(sid)})
        await db.commit()
    return user_id, int(sid), bool(row["must_change"])


async def logout(db: AsyncSession, actor: Actor, sid: int | None, everywhere: bool = False) -> dict:
    now = clock.now()
    if everywhere:
        n = (await db.execute(sa.text(
            "UPDATE cos_auth_session SET revoked_at = :now WHERE user_id = :u AND revoked_at IS NULL"),
            {"now": now, "u": actor.id})).rowcount
    elif sid is not None:
        n = (await db.execute(sa.text(
            "UPDATE cos_auth_session SET revoked_at = :now WHERE id = :sid AND revoked_at IS NULL"),
            {"now": now, "sid": sid})).rowcount
    else:
        n = 0
    await db.commit()
    return {"signed_out": n}


def _validate_new(password: str, email: str) -> None:
    if len(password or "") < MIN_PASSWORD:
        raise Invalid(f"Use at least {MIN_PASSWORD} characters.", field="new_password")
    if password.strip().lower() == email.lower():
        raise Invalid("Don't use your email as your password.", field="new_password")


async def change_password(db: AsyncSession, actor: Actor, sid: int | None, current: str, new: str) -> dict:
    hashed = (await db.execute(sa.text('SELECT hashed_password FROM "user" WHERE id = :u'), {"u": actor.id})).scalar()
    if not _check(current or "", hashed):
        raise Invalid("Your current password isn't right.", field="current_password")
    _validate_new(new, actor.email)
    if new == current:
        raise Invalid("Pick a password you haven't just used.", field="new_password")
    now = clock.now()
    await db.execute(sa.text('UPDATE "user" SET hashed_password = :h WHERE id = :u'), {"h": _hash(new), "u": actor.id})
    await db.execute(sa.text("""
        INSERT INTO cos_user_auth (user_id, must_change, password_changed_at) VALUES (:u, false, :now)
        ON CONFLICT (user_id) DO UPDATE SET must_change = false, password_changed_at = :now
    """), {"u": actor.id, "now": now})
    # every other sign-in ends; this one carries on
    await db.execute(sa.text(
        "UPDATE cos_auth_session SET revoked_at = :now WHERE user_id = :u AND revoked_at IS NULL AND id IS DISTINCT FROM :sid"
    ), {"now": now, "u": actor.id, "sid": sid})
    await db.commit()
    return {"changed": True}


async def reset_password(db: AsyncSession, actor: Actor, user_id: int) -> dict:
    """A director gives a teammate a temporary password (shown once). It must be changed at sign-in."""
    if not actor.is_director:
        raise Forbidden("Only Sir can reset someone's password.")
    exists = (await db.execute(sa.text(
        'SELECT 1 FROM "user" WHERE id = :u AND NOT COALESCE(is_deleted, false)'), {"u": user_id})).first()
    if not exists:
        raise NotFound("No such person.")
    temp = "-".join(secrets.token_hex(2) for _ in range(3))
    now = clock.now()
    await db.execute(sa.text('UPDATE "user" SET hashed_password = :h WHERE id = :u'), {"h": _hash(temp), "u": user_id})
    await db.execute(sa.text("""
        INSERT INTO cos_user_auth (user_id, must_change, password_changed_at) VALUES (:u, true, :now)
        ON CONFLICT (user_id) DO UPDATE SET must_change = true, password_changed_at = :now
    """), {"u": user_id, "now": now})
    await db.execute(sa.text(
        "UPDATE cos_auth_session SET revoked_at = :now WHERE user_id = :u AND revoked_at IS NULL"),
        {"now": now, "u": user_id})
    await db.commit()
    log.info("password reset for user %s by %s", user_id, actor.id)
    return {"temporary_password": temp, "must_change": True}
