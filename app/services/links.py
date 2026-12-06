from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Link
from app.services import cache
from app.schemas.links import LinkCreate, LinkListQuery, LinkUpdate
from app.services.code import generate_code
from app.utils.services_helpers import _host_of, decode_cursor, encode_cursor


class AliasTaken(Exception):
    pass

class CodeGenerationFailed(Exception):
    pass

class LinkNotFound(Exception):
    pass


class NotOwner(Exception):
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
    payload: LinkCreate,
    owner_id: int | None = None,
) -> Link:

    is_custom = payload.custom_alias is not None
    code = payload.custom_alias or generate_code()
    target_url = str(payload.url)
    host = _host_of(target_url)
    attempts = 1 if is_custom else 5

    for _ in range(attempts):
        link = Link(
            code=code,
            target_url=target_url,
            target_host=host,
            is_custom=is_custom,
            expires_at=payload.expires_at,
            owner_id=owner_id,
            updated_at=func.now(),
        )

        session.add(link)

        try:
            await session.commit()
            await session.refresh(link)
            await cache.warm(link)
            return link
        except IntegrityError as e:
            await session.rollback()
            if not _is_code_unique_violation(e):
                raise  # not a code conflict -> let it bubble up
            if is_custom:
                raise AliasTaken from e
            code = generate_code()  # regenerate for the next attempt

    raise CodeGenerationFailed


# to get a particular single link
async def get_owned_link(
    session: AsyncSession, *, code: str, owner_id: int
) -> Link:
    """404 if missing/soft-deleted, 403 if it exists but belongs to someone else."""
    link = await session.scalar(
        select(Link).where(Link.code == code, Link.deleted_at.is_(None))
    )
    if link is None:
        raise LinkNotFound
    if link.owner_id != owner_id:
        raise NotOwner
    return link


# to get a list of links:
async def list_links(
    session: AsyncSession,
    *,
    owner_id: int,
    params: LinkListQuery,
) -> tuple[list[Link], str | None]:

    stmt = select(Link).where(Link.owner_id == owner_id, Link.deleted_at.is_(None))

    # our effective bound will be:
    # [from, to) - when no cursor
    # [from, cursor_ts) - when cursor is inside the window
    # [from, to/today) - when cursor is outside the window

    if params.created_from is not None:
        stmt = stmt.where(Link.created_at >= params.created_from)

    if params.created_to is not None:
        stmt = stmt.where(Link.created_at < params.created_to)  # using exclusive range prevents a lot of headaches or same date being included twice type of headache

    if params.cursor is not None:
        created_at, link_id = decode_cursor(
            params.cursor,
            owner_id=owner_id,
            created_from=params.created_from,
            created_to=params.created_to,
        )
        # strictly "after" the last row of the previous page
        stmt = stmt.where(
            or_(
                Link.created_at < created_at,  # since we ve set index based on created_at DESC, id DESC
                and_(Link.created_at == created_at, Link.id < link_id),  # id as tiebreaker
            )
        )

    # one extra row will be fetched due to limit+1 if the db has existing rows more than given limit. this helps to set up the next_cursor
    stmt = stmt.order_by(Link.created_at.desc(), Link.id.desc()).limit(params.limit + 1)

    rows = list((await session.scalars(stmt)).all())

    has_more = len(rows) > params.limit
    items = rows[: params.limit]  # excludes the extra row if has_more is true

    next_cursor = (
        encode_cursor(
            items[-1].created_at,
            items[-1].id,
            owner_id=owner_id,
            created_from=params.created_from,
            created_to=params.created_to,
        )
        if has_more and items
        else None
    )

    return items, next_cursor


async def update_link(
    session: AsyncSession, *, link: Link, changes: LinkUpdate
) -> Link:
    """Apply only the keys the client actually sent."""
    fields = changes.model_fields_set
    # model_fields_set only includes the set() of the fields explicitly provided in the payload. It ignores default values or other values changed later in the process
    # for eg:
    # class ExampleModel(BaseModel):
    #     count: int = 10
    #     label: str = "default"
    # If you call ExampleModel(count=5) then, m.model_fields_set is {"count"}—"label" is not included because you did not pass it.
    # m.model_fields_set would still include {"count"} if u explicitly provide the count field even if u provide null to count
    # i.e. ExampleModel(count=None) then, m.model_fields_set is {"count"}

    if "url" in fields:
        target_url = str(changes.url)
        link.target_url = target_url
        link.target_host = _host_of(target_url)

    if "expires_at" in fields:
        link.expires_at = changes.expires_at

    if "status" in fields:
        link.status = changes.status

    link.updated_at = func.now()
    await session.commit()
    await session.refresh(link)
    await cache.invalidate(link.code)
    return link


async def soft_delete_link(session: AsyncSession, *, link: Link) -> None:
    link.deleted_at = func.now()
    link.updated_at = func.now()
    link.status = "disabled"
    await session.commit()
    await cache.invalidate(link.code)