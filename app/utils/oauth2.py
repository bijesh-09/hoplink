import jwt
from jwt.exceptions import InvalidTokenError
from datetime import datetime, timedelta, timezone
from app.schemas.auth import TokenData
from app import models
from app.database import get_async_db
from fastapi import Depends, status, HTTPException
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.config import settings
from typing import Annotated

def create_access_token(data: dict):
    to_encode = data.copy()

    # VVI NOTE: MAKE SURE TO USE AN AWARE UTC TIMESTAMP, else it would cause problem making issued_at into the future or at past with hrs of difference
    now = datetime.now(timezone.utc)
    
    to_encode.update({"iat": now})
    to_encode.update({"exp": now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)})

    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)

    return encoded_jwt


def verify_access_token(token: str, credentials_exception):

    try:
        token_payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        id: str = token_payload.get("sub")

        if id is None:
            raise credentials_exception
        else:
            token_data = TokenData(id=id)
            return token_data
    except InvalidTokenError as e:
        raise credentials_exception from e


# auto_error=False -> a missing Authorization header yields None (public create).
oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/api/v1/auth/login", auto_error=False
)


async def _user_from_token(token: str, session: AsyncSession) -> models.User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    token_data = verify_access_token(
        token=token, credentials_exception=credentials_exception
    )

    try:
        user_id = int(token_data.id)
    except (TypeError, ValueError) as exc:
        raise credentials_exception from exc

    user = await session.scalar(
        select(models.User).where(models.User.id == user_id)
    )
    if user is None:
        raise credentials_exception

    return user


async def get_optional_user(
    token: Annotated[str | None, Depends(oauth2_scheme)],
    session: Annotated[AsyncSession, Depends(get_async_db)],
) -> models.User | None:
    if token is None:
        return None
    return await _user_from_token(token, session)


async def get_current_user(
    token: Annotated[str | None, Depends(oauth2_scheme)],
    session: Annotated[AsyncSession, Depends(get_async_db)],
) -> models.User:
    if token is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await _user_from_token(token, session)

