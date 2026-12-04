from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator


class UserBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=15)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("username")
    @classmethod
    def normalise_username(cls, username: str) -> str:
        username = username.lower()
        if any(char.isspace() for char in username):
            raise ValueError("Username cannot contain whitespace")
        return username


class UserCreated(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    role: Literal["user", "admin"]
    created_at: AwareDatetime


class Token(BaseModel):
    access_token: str
    token_type: str


class TokenData(BaseModel):
    id: str
