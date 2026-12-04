from datetime import UTC, datetime
from typing import Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    computed_field,
    field_validator,
    model_validator,
)

from app.config import settings
from app.services.code import validate_alias_or_code

MAX_URL_LENGTH = 2048


def _check_future(expires_at: datetime | None) -> datetime | None:
    if expires_at is not None and expires_at <= datetime.now(tz=UTC):
        raise ValueError("expires_at must be in future")
    return expires_at


class LinkCreate(BaseModel):

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "url": "https://example.com/some/very/long/path",
                "custom_alias": "spring-sale",
                "expires_at": "2027-01-31T00:00:00Z",
            }
        },
    )

    url: HttpUrl
    custom_alias: str | None = None
    expires_at: AwareDatetime | None = None

    @field_validator("custom_alias")
    @classmethod
    def check_alias(cls, v: str | None) -> str | None:
        if v is not None:
            return validate_alias_or_code(v)
        return None

    @field_validator("url")
    @classmethod
    def check_url(cls, v: HttpUrl) -> HttpUrl:
        if len(str(v)) > MAX_URL_LENGTH:
            raise ValueError(f"url must be at most {MAX_URL_LENGTH} characters")
        return v

    @field_validator("expires_at")
    @classmethod
    def must_be_future(cls, v: datetime | None) -> datetime | None:
        return _check_future(v)


class LinkUpdate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "url": "https://example.com/new-target",
                "expires_at": "2027-06-01T00:00:00Z",
                "status": "disabled",
            }
        },
    )

    url: HttpUrl | None = None
    expires_at: AwareDatetime | None = None
    status: Literal["active", "disabled"] | None = None

    @field_validator("url")
    @classmethod
    def check_url(cls, v: HttpUrl | None) -> HttpUrl | None:
        if v is not None and len(str(v)) > MAX_URL_LENGTH:
            raise ValueError(f"url must be at most {MAX_URL_LENGTH} characters")
        return v

    @field_validator("expires_at")
    @classmethod
    def must_be_future(cls, v: datetime | None) -> datetime | None:
        return _check_future(v)

    @model_validator(mode="after")  # the mode after valdator works only after the LinkUpdate obj is created later on
    def at_least_one_change(self) -> Self:
        if not self.model_fields_set:  # model_fields_set is false when the payload dict is empty
            raise ValueError("provide at least one of: url, expires_at, status")
        if "url" in self.model_fields_set and self.url is None:
            raise ValueError("url cannot be null")
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("status cannot be null")

        return self


class LinkListQuery(BaseModel):
    """Validated query string for GET /api/v1/links.

    Used by both the route and the service, so non-HTTP callers get the same
    checks: aware datetimes, a sane limit, and an ordered time window.
    """

    limit: int = Field(default=30, ge=1, le=100)
    cursor: str | None = None
    created_from: AwareDatetime | None = None
    created_to: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_window(self) -> Self:
        if (
            self.created_from is not None
            and self.created_to is not None
            and self.created_from >= self.created_to
        ):
            raise ValueError("created_from must be before created_to")
        return self


class LinkResponse(BaseModel):
    code: str
    target_url: str
    status: Literal["active", "disabled"]
    expires_at: AwareDatetime | None
    created_at: AwareDatetime
    # qr_url: str # TO-DO: when the qr endpoint is created
    model_config = ConfigDict(from_attributes=True)  # lets fastapi serialize orm into dict, instead of us manually returning the dict

    @computed_field
    @property
    def short_url(self) -> str:
        return f"{settings.BASE_URL.rstrip('/')}/{self.code}"


class LinkPage(BaseModel):
    items: list[LinkResponse]
    next_cursor: str | None = None
