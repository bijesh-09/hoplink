from datetime import UTC, datetime

from pydantic import BaseModel, HttpUrl, computed_field, field_validator

from app.config import settings
from app.services.code import validate_alias_or_code


class LinkCreate(BaseModel):
    url: HttpUrl
    custom_alias: str | None = None
    expires_at: datetime | None = None

    @field_validator("custom_alias")
    @classmethod
    def check_alias(cls, v: str | None ) -> str | None:
        if v is not None:
            return validate_alias_or_code(v)
        return None

    @field_validator("expires_at")
    @classmethod
    def must_be_future(cls, v: datetime | None) -> datetime | None:
        if v is not None:
            if v.tzinfo is None:
                raise ValueError("expires_at must include a timezone")
            if v <= datetime.now(tz=UTC):
                raise ValueError("expires_at must be in future")
            return v
        return None

class LinkResponse(BaseModel):
    code: str
    target_url: str
    expires_at: datetime | None
    created_at: datetime
    # qr_url: str # TO-DO: when the qr endpoint is created
    model_config = {"from_attributes": True} # lets fastapi serialize orm into dict, instead of us manually returning the dict

    @computed_field
    @property
    def short_url(self) -> str:
        return f"{settings.BASE_URL.rstrip('/')}/{self.code}"
        
    