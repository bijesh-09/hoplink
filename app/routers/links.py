from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_async_db
from app.schemas import links
from app.services.code import generate_code
from app.services.links import AliasTaken, CodeGenerationFailed, create_link

router = APIRouter(prefix="/api/v1", tags=["links"])

@router.post("/links", status_code=status.HTTP_201_CREATED, response_model=links.LinkResponse)
async def create(
    payload: links.LinkCreate,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_async_db)],
):

    is_custom = payload.custom_alias is not None
    code = payload.custom_alias or generate_code()

    try:
        link = await create_link(
            session=session,
            target_url=str(payload.url),
            code=code,
            is_custom=is_custom,
            expires_at=payload.expires_at
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(e)
        )
    except AliasTaken:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="alias already taken"
        )
    except CodeGenerationFailed:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not allocate a unique code. Try again"
        )
    # other unhandled errors are handled by global handler in app/
    
    # Location response header specifies a target URI for redirection or identifies the canonical URL of a newly created resource.
    # response.headers["Location"] = f"/api/v1/links/{link.code}" # TO-DO: uncomment it once the /api/v1/links/{link.code} endpoint is created

    return link