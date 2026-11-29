from sqlalchemy import (
    String,
    BigInteger,
    TIMESTAMP,
    ForeignKey,
    func,
    Identity,
    CheckConstraint,
    PrimaryKeyConstraint,
    Text,
    Index,
    MetaData,
    text,
    Boolean,
    Date
) 
from sqlalchemy.orm import DeclarativeBase, mapped_column, Mapped, relationship
from sqlalchemy.ext.asyncio import AsyncAttrs
from sqlalchemy.dialects.postgresql import UUID
from datetime import datetime, date
from enum import Enum
import uuid

class Role(str, Enum):
    user = "user"
    admin = "admin"

class LinkStatus(str, Enum):
    active = "active"
    disabled = "disabled"

class ReportStatus(str, Enum):
    open = "open"
    actioned = "actioned"
    dismissed = "dismissed"

class Base(AsyncAttrs, DeclarativeBase):
    # NOTE: if additional name is used then the following convention will be prefixed to that additional name
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
        }
    )

class User(Base):
    # treasury and merchant will be seeded in users table
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'admin')", name="valid_roles"),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    username: Mapped[str] = mapped_column(String(15), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(10), default=Role.user, server_default="user") # using Role.user instead of Role.user.value cuz Role is already inherits str class
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), server_default=(func.now()))

    # passive_deletes=True prevents sqlalchemy from loading the user's links into memory when user is deleted. if we let to load it then it'll cause N+1 problem
    # so for setting link's owner NULL we are trusting our db constraint: ForeignKey("users.id", ondelete="SET NULL")
    links: Mapped[list[Link]] = relationship(back_populates="owner", passive_deletes=True, lazy="raise") 

class Link(Base):
    __tablename__ = "links"
    __table_args__ = (
        CheckConstraint("LENGTH(target_url) <= 2048", name="target_url_max_len"), # max length at 2048 chars for older browser compatibility
        CheckConstraint("status IN ('active', 'disabled')", name="status"),
        CheckConstraint("LENGTH(code) >= 3 AND LENGTH(code) <= 32", name="code_len_limit"), # normal code generation would be len 7, but custom_alias would make len 3-32
        
        # owner's newest links first
        Index(
            "ix_links_newest_first_of_owner",
            "owner_id",
            # using keyset pagination for reading rows from exactly the row we got in last result, instead of using naive offset and limit
            text("created_at DESC"), # prebuild Btree on Desc order
            text("id DESC"), 
            postgresql_where=text("deleted_at is NULL")
        ),
        
        # Expiry sweep: only rows that expire
        Index(
            "ix_links_expiry",
            "expires_at",
            postgresql_where=text("expires_at is NOT NULL AND status = 'active'")
        )
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True) 
    target_url: Mapped[str] = mapped_column(Text)
    target_host: Mapped[str] = mapped_column(String(255), index=True) # Index for Abuse sweeps by host
    owner_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    is_custom: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("False"))
    status: Mapped[str] = mapped_column(String(10), default=LinkStatus.active, server_default="active")
    disabled_reason: Mapped[str | None] = mapped_column(Text)
    click_count: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), server_default=(func.now()))
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), server_default=(func.now())) # no onupdate=func.now() here otherwise it would make updated_at meaningless by making link appear as last clicked at instead of last edited at
    expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    owner: Mapped[User | None] = relationship(back_populates="links", lazy="raise")


class ClickEvent(Base):
    __tablename__ = "click_events"
    __table_args__ = (
        Index("idx_clicks_link_time", "link_id", text("clicked_at DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), unique=True)
    link_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("links.id", ondelete="CASCADE"))
    clicked_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True)) # no server_default=(func.now()) cuz the timestamp of request click event could be procssed after few seconds or minutes delay by worker, or worker may crash
    
    # we use only 64bits(i.e. 16hex chars) truncated from sha256 hash, for storage and efficiency. collisions(bdday bound problem) would likely be likely around ~4billion distinct values per days which far exceeds my portfolio project
    visitor_hash: Mapped[str | None] = mapped_column(String(16))
    device_type: Mapped[str | None] = mapped_column(String(20))
    browser: Mapped[str | None] = mapped_column(String(50))
    os: Mapped[str | None] = mapped_column(String(50))
    referrer_host: Mapped[str | None] = mapped_column(String(255))
    country: Mapped[str | None] = mapped_column(String(2))
    is_bot: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("False"))
    
    # No deliberate relationship() betwn links and click_events cuz, there could be millions of links rows, and lazy loading could trigger huge load of clickevents unnecessarily in memory
    # on the top of that link_stats_daily already handles by aggregating click_events, so relationship() is useless here


class LinkStatsDaily(Base):
    __tablename__ = "link_stats_daily"
    __table_args__ = (PrimaryKeyConstraint("link_id", "day"),)

    link_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("links.id", ondelete="CASCADE"))
    day: Mapped[date] = mapped_column(Date)
    clicks: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    human_clicks: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    
    
class BlockedDomain(Base):
    __tablename__ = "blocked_domains"

    domain: Mapped[str] = mapped_column(String(255), primary_key=True)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), server_default=(func.now()))


class AbuseReport(Base):
    __tablename__ = "abuse_reports"
    __table_args__ = (
        CheckConstraint("status IN ('open', 'actioned', 'dismissed')", name="report_status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    link_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("links.id", ondelete="CASCADE"))
    reason: Mapped[str] = mapped_column(Text)
    reporter_hash: Mapped[str | None] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(10), default=ReportStatus.open, server_default="open")
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), server_default=(func.now()))
    
