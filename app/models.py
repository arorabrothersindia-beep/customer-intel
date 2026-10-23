"""M1 schema: tenants, users, audit log, imports, customers, contact vault, quality, duplicates."""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import (
    Enum,
    ForeignKey,
    Index,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TenantScoped, Timestamped, UUIDPk

Role = Literal["admin", "lead", "rep"]
BatchStatus = Literal["uploaded", "imported", "failed"]
CustomerKind = Literal["company", "individual"]
CustomerStatus = Literal["imported", "ready", "needs_fix", "merged"]
DuplicateStatus = Literal["open", "merged", "dismissed"]


def _enum(*values: str, name: str) -> Enum:
    return Enum(*values, name=name, native_enum=False, create_constraint=True, length=20)


class Tenant(UUIDPk, Timestamped, Base):
    __tablename__ = "tenants"

    name: Mapped[str] = mapped_column(String(200))
    monthly_budget_inr: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal(0))


class User(UUIDPk, Timestamped, TenantScoped, Base):
    __tablename__ = "users"

    # Globally unique so sign-in never has to ask for a tenant. Stored lowercased.
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(_enum("admin", "lead", "rep", name="user_role"))
    active: Mapped[bool] = mapped_column(default=True)
    last_login_at: Mapped[dt.datetime | None]


class UserSession(Timestamped, TenantScoped, Base):
    __tablename__ = "user_sessions"

    # SHA-256 of the cookie token; the token itself is never stored.
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    csrf_token: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[dt.datetime]
    last_seen_at: Mapped[dt.datetime]
    ip: Mapped[str | None] = mapped_column(String(45))


class LoginAttempt(UUIDPk, Base):
    """Pre-authentication, so no tenant. Used for rate limiting; pruned after a day."""

    __tablename__ = "login_attempts"
    __table_args__ = (
        Index("ix_login_attempts_email_at", "email", "attempted_at"),
        Index("ix_login_attempts_ip_at", "ip", "attempted_at"),
    )

    email: Mapped[str] = mapped_column(String(320))
    ip: Mapped[str | None] = mapped_column(String(45))
    succeeded: Mapped[bool]
    attempted_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())


class AuditLog(UUIDPk, Timestamped, TenantScoped, Base):
    __tablename__ = "audit_log"

    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(64), index=True)
    target: Mapped[str | None] = mapped_column(String(200))
    ip: Mapped[str | None] = mapped_column(String(45))
    # Never contact data; identifiers and counts only.
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)


class MappingTemplate(UUIDPk, Timestamped, TenantScoped, Base):
    __tablename__ = "mapping_templates"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)

    name: Mapped[str] = mapped_column(String(100))
    column_map: Mapped[dict[str, Any]]
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))


class ImportBatch(UUIDPk, Timestamped, TenantScoped, Base):
    __tablename__ = "import_batches"

    uploaded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    file_name: Mapped[str] = mapped_column(String(255))
    row_count: Mapped[int]
    status: Mapped[BatchStatus] = mapped_column(
        _enum("uploaded", "imported", "failed", name="batch_status"), default="uploaded"
    )
    column_map: Mapped[dict[str, Any] | None]
    budget_cap_inr: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    # Uploaded file, encrypted with the vault key until import completes, then cleared.
    file_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    # [{"row": 7, "reason": "..."}]; reasons never contain cell values.
    rejected_rows: Mapped[dict[str, Any]] = mapped_column(default=dict)


class Customer(UUIDPk, Timestamped, TenantScoped, Base):
    """Researchable business facts only. Contact details live in CustomerPii."""

    __tablename__ = "customers"
    __table_args__ = (
        Index("ix_customers_tenant_batch_status", "tenant_id", "batch_id", "status"),
        Index("ix_customers_tenant_domain", "tenant_id", "business_domain"),
    )

    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("import_batches.id"))
    source_row: Mapped[int]
    external_ref: Mapped[str | None] = mapped_column(String(100))
    kind: Mapped[CustomerKind] = mapped_column(_enum("company", "individual", name="customer_kind"))
    company_name: Mapped[str | None] = mapped_column(String(300))
    company_key: Mapped[str | None] = mapped_column(String(300))
    city: Mapped[str | None] = mapped_column(String(120))
    country: Mapped[str | None] = mapped_column(String(2))
    website_url: Mapped[str | None] = mapped_column(String(2048))
    business_domain: Mapped[str | None] = mapped_column(String(253))
    quality_score: Mapped[int]
    status: Mapped[CustomerStatus] = mapped_column(
        _enum("imported", "ready", "needs_fix", "merged", name="customer_status"),
        default="imported",
    )
    suppressed: Mapped[bool] = mapped_column(default=False)
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("customers.id"))
    notes: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[dt.datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class CustomerPii(TenantScoped, Base):
    """Encrypted contact vault. Read only through app.pii.vault, which audits every view."""

    __tablename__ = "customer_pii"
    __table_args__ = (
        Index("ix_customer_pii_tenant_email_bidx", "tenant_id", "email_bidx"),
        Index("ix_customer_pii_tenant_phone_bidx", "tenant_id", "phone_bidx"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customers.id", ondelete="CASCADE"), primary_key=True
    )
    contact_name_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    phone_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    email_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    address_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    email_bidx: Mapped[str | None] = mapped_column(String(64))
    phone_bidx: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(100))
    retention_until: Mapped[dt.datetime | None]


class DataQualityIssue(UUIDPk, TenantScoped, Base):
    __tablename__ = "data_quality_issues"

    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customers.id", ondelete="CASCADE"), index=True
    )
    code: Mapped[str] = mapped_column(String(40))
    field: Mapped[str | None] = mapped_column(String(40))
    severity: Mapped[str] = mapped_column(_enum("blocker", "warning", "info", name="severity"))
    suggestion: Mapped[str] = mapped_column(String(500))
    resolved: Mapped[bool] = mapped_column(default=False)


class DuplicateCandidate(UUIDPk, Timestamped, TenantScoped, Base):
    __tablename__ = "duplicate_candidates"
    __table_args__ = (UniqueConstraint("customer_a_id", "customer_b_id"),)

    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("import_batches.id"), index=True)
    customer_a_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    customer_b_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    reasons: Mapped[str] = mapped_column(String(100))  # comma-separated: email,phone,...
    status: Mapped[DuplicateStatus] = mapped_column(
        _enum("open", "merged", "dismissed", name="duplicate_status"), default="open"
    )
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[dt.datetime | None]
