from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.database import get_async_db
from app.schemas import auth
from app.utils import oauth2
from app.utils.passwords import hash_pwd, verify_pwd

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=auth.UserCreated)
async def register(
    payload: auth.UserBase,
    session: Annotated[AsyncSession, Depends(get_async_db)]
):
    
    new_user = models.User(
        username = payload.username,
        password_hash = await hash_pwd(password=payload.password) 
    )

    try:
        # check if username already exists
        existing_id = await session.scalar(select(models.User.id).where(models.User.username == payload.username))
        if existing_id is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Username is already taken!"
            )
        
        session.add(new_user)
        await session.flush() # flush returns database created value like "id" without us telling explicitly

        created_user = await session.scalar(
            select(models.User)
            .where(models.User.id == new_user.id)
        )
        await session.commit()
    except IntegrityError as exc: # to handle duplicate-username race
        await session.rollback()

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username is already taken!"
        ) from exc

    return created_user

# Annotated[T, Depends(fn)] means the dependency fn returns the T datatype value
# Annotated[T, Depends()] means the T datatype itself is a dependecy, and its usually a class
@router.post("/login", response_model=auth.Token, status_code=status.HTTP_200_OK)
async def login_for_access_token(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    session: Annotated[AsyncSession, Depends(get_async_db)],
):
    user = await session.scalar(select(models.User).where(models.User.username == form_data.username.lower()))

    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"User with username: {form_data.username} not found")

    # Verify the password
    if not await verify_pwd(form_data.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect password")

    access_token = oauth2.create_access_token(data={"sub": str(user.id)}) # token sends everything in a literal str so typecast int id to str

    return auth.Token(access_token=access_token, token_type="bearer")
