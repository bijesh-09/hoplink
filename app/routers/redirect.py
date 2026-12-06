from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import cache
from app.database import get_async_db
from app.models import Link
from app.services.code import validate_alias_or_code

router = APIRouter(tags=["redirect"])

@router.get("/{code}")
async def redirect(code: str, session: Annotated[AsyncSession, Depends(get_async_db)]):

    try:
        validate_alias_or_code(code)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e)
        ) from e

    # serve from redis on cache hit, fallback to postgres on cache miss
    link = await cache.resolve_link(session, code)

    if link is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Link not found"
        )
    if link.status != 'active':
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Link is disabled"
        )

    if link.expires_at is not None and link.expires_at <= datetime.now(UTC):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Link has expired"
        )

    # Redirect Response has no body, cuz its status code is 3xx, it auto sets the "Location" header in res based on the url we provide to it
    return RedirectResponse(
        url=link.target_url,
        status_code=status.HTTP_302_FOUND,
        headers={"Cache-Control": "no-store"} # guarantees no cache by telling browser not to cache the redirects unlike 
                                                # in 301 where browser aggresively cache and stops asking server
                                                    # it is needed cuz, 302 if cached would keep on redirecting even if the link is disabled
    )                                               
    