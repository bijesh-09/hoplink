from datetime import UTC, datetime
from urllib.parse import urlsplit

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Link
from app.services.code import generate_code, validate_alias_or_code


class AliasTaken(Exception):
    pass

class CodeGenerationFailed(Exception):
    pass


def _is_code_unique_violation(exc: IntegrityError) -> bool:
    """True only for a UNIQUE violation on links.code (SQLSTATE 23505).

    With the asyncpg dialect exc.orig is an emulated DBAPI class
    (AsyncAdapt_asyncpg_dbapi.UniqueViolationError), NOT the raw
    asyncpg.exceptions.UniqueViolationError. The SQLSTATE lives on the
    adapted error, while constraint_name lives on the raw driver error
    one level deeper (exc.orig.orig).
    """
    orig = exc.orig
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    driver_exc = getattr(orig, "orig", orig)
    constraint = getattr(driver_exc, "constraint_name", None)
    if constraint is None:
        constraint = getattr(getattr(driver_exc, "diag", None), "constraint_name", None)
    return sqlstate == "23505" and constraint == "uq_links_code"

# isolating the db logic from the endpoint route http concerns. this helps later on tests, reuse, and its ez to change the service than every route later on when using redis
async def create_link(
    session: AsyncSession,
    *,
    target_url: str, 
    code: str,
    is_custom: bool = False,
    expires_at: datetime | None = None,
    owner_id: int | None = None
) -> Link:

    # --- check against none-http caller, since create_link() is a reusable fn ----
    if is_custom:
        validate_alias_or_code(code)
    if expires_at is not None:
        if expires_at.tzinfo is None:
            raise ValueError("expires_at must include a timezone")
        if expires_at <= datetime.now(tz=UTC):
            raise ValueError("expires_at must be in future")
    # -----------------------------------------------------------------------------
        
    
    host = (urlsplit(target_url).hostname or "").lower()
    attempts = 1 if is_custom else 5

    for _ in range(attempts):
        link = Link(
            code=code,
            target_url=target_url,
            target_host=host,
            is_custom=is_custom,
            expires_at=expires_at,
            owner_id=owner_id,
            updated_at=func.now()
        )

        session.add(link)

        try:
            await session.commit()
            await session.refresh(link)
            return link
        except IntegrityError as e:
            await session.rollback()
            if not _is_code_unique_violation(e):
                raise  # not a code conflict -> let it bubble up
            if is_custom:
                raise AliasTaken from e
            code = generate_code()  # regenerate for the next attempt

    raise CodeGenerationFailed


