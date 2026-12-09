from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.engine import auth, policy, runtime
from app.engine.errors import Forbidden, NotReady

# while a temporary password is in use, only these work (so the screen can make you change it)
_ALLOWED_BEFORE_CHANGE = ("/api/v2/me", "/api/v2/auth/password", "/api/v2/auth/logout")


async def get_actor(request: Request, token: str | None = Depends(deps.oauth2_scheme),
                    db: AsyncSession = Depends(deps.get_db)) -> policy.Actor:
    if not runtime.state["ready"]:
        raise NotReady("Chief of Staff 2.0 is starting up or its database changes failed. The old pages still work.")
    user_id, sid, must_change = await auth.identify(db, token)
    actor = await policy.load_actor(db, user_id)
    if actor is None:
        raise Forbidden("This account is not active.")
    if must_change and request.url.path not in _ALLOWED_BEFORE_CHANGE:
        raise Forbidden("Please choose a new password first.", reason="password_change_required")
    request.state.cos_sid = sid
    request.state.cos_must_change = must_change
    return actor
