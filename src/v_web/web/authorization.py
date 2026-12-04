from fastapi import HTTPException

from v_web.models import IdentityRole
from v_web.sessions import Principal
from v_web.web.security import PRIVATE_HEADERS


def require_owner(principal: Principal) -> None:
    """Allow only the single site-owner identity."""
    if principal.role is not IdentityRole.OWNER:
        raise HTTPException(
            status_code=403,
            detail="Owner access required.",
            headers=PRIVATE_HEADERS,
        )


def require_authenticated(principal: Principal) -> None:
    """Allow any valid authenticated principal."""
    if principal.identity_id <= 0:
        raise HTTPException(
            status_code=401,
            detail="Please sign in.",
            headers=PRIVATE_HEADERS,
        )


def require_client_access(principal: Principal, client_id: int) -> None:
    """Allow an owner or the client whose identity owns this Client record."""
    if principal.role is IdentityRole.OWNER:
        return
    if (
        principal.role is not IdentityRole.CLIENT
        or principal.client_id != client_id
    ):
        raise HTTPException(
            status_code=403,
            detail="Client record access denied.",
            headers=PRIVATE_HEADERS,
        )
