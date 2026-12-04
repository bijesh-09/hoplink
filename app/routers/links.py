from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_async_db
from app.models import Link, User
from app.schemas import links
from app.services import links as link_service
from app.services.links import (
    AliasTaken,
    CodeGenerationFailed,
    LinkNotFound,
    NotOwner,
)
from app.utils.oauth2 import get_current_user, get_optional_user
from app.utils.services_helpers import InvalidCursor

router = APIRouter(prefix="/api/v1", tags=["links"])


"""HTTP routes specific helper: Shared ownership gate for get/patch/delete."""
async def owned_link(
    code: str,
    session: Annotated[AsyncSession, Depends(get_async_db)],
    user: Annotated[User, Depends(get_current_user)],
) -> Link:
    try:
        return await link_service.get_owned_link(
            session, code=code, owner_id=user.id
        )
    except LinkNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Link not found",
        ) from exc
    except NotOwner as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not own this link",
        ) from exc


# /api/v1/links operations
@router.post("/links", status_code=status.HTTP_201_CREATED, response_model=links.LinkResponse)
async def create(
    payload: links.LinkCreate,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_async_db)],
    user: Annotated[User | None, Depends(get_optional_user)],
):
    try:
        link = await link_service.create_link(
            session=session,
            payload=payload,
            owner_id=user.id if user is not None else None,
        )
    except AliasTaken:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="alias already taken",
        )
    except CodeGenerationFailed:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not allocate a unique code. Try again",
        )
    # other unhandled errors are handled by global handler in app/

    # Location response header specifies a target URI for redirection or identifies the canonical URL of a newly created resource.
    response.headers["Location"] = f"/api/v1/links/{link.code}"

    return link


@router.get(
    "/links",
    response_model=links.LinkPage,
    summary="List my links, newest first (keyset pagination)",
)
async def list_my_links(
    session: Annotated[AsyncSession, Depends(get_async_db)],
    user: Annotated[User, Depends(get_current_user)],
    params: Annotated[links.LinkListQuery, Query()],
):
    try:
        items, next_cursor = await link_service.list_links(
            session, owner_id=user.id, params=params
        )
    except InvalidCursor as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="cursor is not a valid pagination cursor",
        ) from e

    return links.LinkPage(items=items, next_cursor=next_cursor)


# /api/v1/links/{code} operations
@router.get(
    "/links/{code}",
    response_model=links.LinkResponse,
    summary="Get one of my links",
)
async def get_link(link: Annotated[Link, Depends(owned_link)]):
    return link


@router.patch(
    "/links/{code}",
    response_model=links.LinkResponse,
    summary="Change the target, expiry or status of my link",
)
async def update_link(
    payload: links.LinkUpdate,
    link: Annotated[Link, Depends(owned_link)],
    session: Annotated[AsyncSession, Depends(get_async_db)],
):
    return await link_service.update_link(session, link=link, changes=payload)


@router.delete(
    "/links/{code}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete my link",
)
async def delete_link(
    link: Annotated[Link, Depends(owned_link)],
    session: Annotated[AsyncSession, Depends(get_async_db)],
):
    await link_service.soft_delete_link(session, link=link)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
