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
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TenantScoped, Timestamped, UUIDPk

Role = Literal["admin", "rep"]  # shown as Sales admin and Sales rep (D122)
BatchStatus = Literal["uploaded", "imported", "failed"]
CustomerKind = Literal["company", "individual"]
CustomerStatus = Literal["imported", "ready", "needs_fix", "merged"]
DuplicateStatus = Literal["open", "merged", "dismissed"]
ResearchStatus = Literal["idle", "running", "paused", "cancelled", "done"]
RunStatus = Literal["queued", "running", "done", "partial", "review", "failed", "cancelled"]
WebsiteStatus = Literal["unresolved", "confirmed", "review", "rejected", "missing"]
AccountType = Literal["business", "creator", "personal", "unknown"]
SocialStatus = Literal["accepted", "review", "rejected"]
ClaimStatus = Literal["verified", "inferred", "unverified"]


def _enum(*values: str, name: str) -> Enum:
    return Enum(*values, name=name, native_enum=False, create_constraint=True, length=20)


class Tenant(UUIDPk, Timestamped, Base):
    __tablename__ = "tenants"

    name: Mapped[str] = mapped_column(String(200))
    # 0 means no monthly limit is enforced (set one in the admin console before the pilot).
    monthly_budget_inr: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal(0))
    # First day of the month the 80% warning was raised, so it is raised once per month.
    budget_warned_for: Mapped[dt.date | None]
    # Admin console settings (see app.admin.settings.TenantSettings): retention periods,
    # per-customer cap override, source switches. Empty means defaults.
    settings: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")


class SuppressionEntry(UUIDPk, Timestamped, TenantScoped, Base):
    """Opt-outs (FR-24): matching customers are never researched. Values are stored only as
    keyed HMAC blind indexes, so the list itself holds no contact data."""

    __tablename__ = "suppression_list"
    __table_args__ = (UniqueConstraint("tenant_id", "kind", "value_hash"),)

    kind: Mapped[str] = mapped_column(String(10))  # email|phone|domain|company
    value_hash: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(200))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class DeletionRequest(UUIDPk, TenantScoped, Base):
    """Right-to-erasure requests (FR-24): erase within 30 days, including reports and cache.
    After erasure only the request record remains, with counts and no personal data."""

    __tablename__ = "deletion_requests"

    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("customers.id", ondelete="SET NULL")
    )
    subject_label: Mapped[str] = mapped_column(String(120))  # "row 12 of list.csv", no PII
    requested_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    requested_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    due_at: Mapped[dt.datetime]
    reason: Mapped[str] = mapped_column(String(300))
    suppress: Mapped[bool]  # also add the customer's identifiers to the suppression list
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending|completed
    completed_at: Mapped[dt.datetime | None]
    completed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    summary: Mapped[dict[str, Any]] = mapped_column(default=dict)  # rows erased per table


class Feedback(UUIDPk, Timestamped, TenantScoped, Base):
    """Rep feedback on a claim or a profile match (FR-19); feeds the accuracy audits."""

    __tablename__ = "feedback"
    __table_args__ = (Index("ix_feedback_tenant_created", "tenant_id", "created_at"),)

    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    claim_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("claims.id", ondelete="SET NULL"))
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="SET NULL")
    )
    subject_text: Mapped[str] = mapped_column(String(500))  # claim text or profile URL at the time
    verdict: Mapped[str] = mapped_column(String(20))  # useful|wrong|outdated|wrong_profile
    note: Mapped[str | None] = mapped_column(String(500))


class SavedView(UUIDPk, Timestamped, TenantScoped, Base):
    """A person's saved filters on a customer table (D80): the page it belongs to and its
    query string (search, status, sort, issue, trade). Pinned views also show in the sidebar.
    Private to its owner; removed with them."""

    __tablename__ = "saved_views"
    __table_args__ = (Index("ix_saved_views_tenant_user", "tenant_id", "user_id"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(60))
    path: Mapped[str] = mapped_column(String(200))  # "/customers" or "/batches/<id>"
    query: Mapped[str] = mapped_column(String(1000))
    pinned: Mapped[bool] = mapped_column(default=False)


class CallLog(UUIDPk, Timestamped, TenantScoped, Base):
    """A call to a customer and how it went (D70): the outcome decides when the customer is
    next due in the call queue. Erased with the customer (CASCADE)."""

    __tablename__ = "call_logs"
    __table_args__ = (
        Index("ix_call_logs_tenant_customer_created", "tenant_id", "customer_id", "created_at"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # reached | voicemail | no_answer | not_interested | call_back | meeting
    outcome: Mapped[str] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(String(1000))
    follow_up_on: Mapped[dt.date | None]  # next contact, chosen by the caller


class User(UUIDPk, Timestamped, TenantScoped, Base):
    __tablename__ = "users"

    # Globally unique so sign-in never has to ask for a tenant. Stored lowercased.
    email: Mapped[str] = mapped_column(String(320), unique=True)
    display_name: Mapped[str | None] = mapped_column(String(120))  # shown instead of the email
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(_enum("admin", "rep", name="user_role"))
    active: Mapped[bool] = mapped_column(default=True)
    last_login_at: Mapped[dt.datetime | None]
    # Set when someone else chose the password (new user, admin reset); cleared on change.
    must_change_password: Mapped[bool] = mapped_column(default=False, server_default="false")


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
    research_status: Mapped[ResearchStatus] = mapped_column(
        _enum("idle", "running", "paused", "cancelled", "done", name="research_status"),
        default="idle",
        server_default="idle",
    )
    # Why the run is paused or stopped, e.g. "Budget cap reached"; shown to leads.
    research_note: Mapped[str | None] = mapped_column(String(300))
    # The tenant's one "Chat lookups" list (D91): customers found or added from Ask Culet.
    # Always researched live, one customer at a time, never through the batch API.
    is_chat: Mapped[bool] = mapped_column(default=False, server_default="false")


class Customer(UUIDPk, Timestamped, TenantScoped, Base):
    """Researchable business facts only. Contact details live in CustomerPii."""

    __tablename__ = "customers"
    __table_args__ = (
        Index("ix_customers_tenant_batch_status", "tenant_id", "batch_id", "status"),
        Index("ix_customers_tenant_owner", "tenant_id", "owner_id"),
        Index("ix_customers_tenant_domain", "tenant_id", "business_domain"),
    )

    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("import_batches.id"))
    source_row: Mapped[int]
    external_ref: Mapped[str | None] = mapped_column(String(100))
    kind: Mapped[CustomerKind] = mapped_column(_enum("company", "individual", name="customer_kind"))
    company_name: Mapped[str | None] = mapped_column(String(300))
    company_key: Mapped[str | None] = mapped_column(String(300))
    city: Mapped[str | None] = mapped_column(String(120))
    region: Mapped[str | None] = mapped_column(String(60))  # state/province, from the address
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
    # ERP fields (company data, not contact data). company_name keeps the file's spelling;
    # trading_name is the name customers know ("... DBA SIGNATURE 801" -> "SIGNATURE 801").
    legal_name: Mapped[str | None] = mapped_column(String(300))
    trading_name: Mapped[str | None] = mapped_column(String(300))
    segment: Mapped[str | None] = mapped_column(String(60))
    segment_kind: Mapped[str | None] = mapped_column(String(20))  # wholesaler|retailer|...
    lead_status: Mapped[str | None] = mapped_column(String(40))
    created_on: Mapped[dt.date | None]  # ERP "DateIn"
    last_sale_on: Mapped[dt.date | None]  # ERP "Last Sales"
    # Fields a lead corrected on the edit page (company_name, website, city, country): a
    # re-import never blanks them out (audit M11).
    edited_fields: Mapped[list[str]] = mapped_column(JSONB, default=list)
    priority_score: Mapped[int | None]
    priority_parts: Mapped[dict[str, Any] | None]
    # The rep who calls this customer (D82). Unassigned customers are anyone's to call, and
    # the first rep to log a call on one becomes its owner.
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[dt.datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    # Website resolution (FR-6). website_url above is what the file supplied.
    website_status: Mapped[WebsiteStatus] = mapped_column(
        _enum("unresolved", "confirmed", "review", "rejected", "missing", name="website_status"),
        default="unresolved",
        server_default="unresolved",
    )
    resolved_website: Mapped[str | None] = mapped_column(String(2048))
    website_confidence: Mapped[float | None]
    website_source: Mapped[str | None] = mapped_column(String(20))  # supplied|email|manual
    website_signals: Mapped[dict[str, Any] | None]


class SearchCacheEntry(UUIDPk, Timestamped, TenantScoped, Base):
    """A web search answered before, for this account: the same query within
    `search_cache_days` is served from here instead of paying the search provider again."""

    __tablename__ = "search_cache"
    __table_args__ = (
        UniqueConstraint("tenant_id", "query_key", name="uq_search_cache_tenant_query"),
    )

    query_key: Mapped[str] = mapped_column(String(64))  # sha256 of provider, query, country
    provider: Mapped[str] = mapped_column(String(60))
    hits: Mapped[dict[str, Any]]  # {"hits": [{"url": ..., "title": ...}, ...]}


class LLMBatchItem(UUIDPk, Timestamped, TenantScoped, Base):
    """One request sent through the Message Batches API for a research run, and its answer.

    The run waits (status queued, a later next_attempt_at) while the item is new or submitted;
    when the poller stores the answer the run resumes, reads it here and is charged once.
    """

    __tablename__ = "llm_batch_items"
    __table_args__ = (
        UniqueConstraint("run_id", "request_hash", name="uq_llm_batch_items_run_request"),
        Index("ix_llm_batch_items_status", "status"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("research_runs.id", ondelete="CASCADE"))
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    task: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(60))
    prompt_version: Mapped[str] = mapped_column(String(40))
    request_hash: Mapped[str] = mapped_column(String(64))
    request: Mapped[dict[str, Any] | None]  # cleared once answered: page text is not kept twice
    status: Mapped[str] = mapped_column(String(12), default="new")  # new|submitted|succeeded|failed
    batch_id: Mapped[str | None] = mapped_column(String(80))
    answer: Mapped[dict[str, Any] | None]  # text, stop_reason and token counts
    error: Mapped[str | None] = mapped_column(String(60))
    charged: Mapped[bool] = mapped_column(default=False)
    answered_at: Mapped[dt.datetime | None]
    # The cost estimate when queued: until the answer is charged, the budget and the list's
    # spending limit count it as spent (audit H4).
    estimate_inr: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=Decimal(0))
    sent_at: Mapped[dt.datetime | None]  # marked as being sent (audit M8)


class ResearchRun(UUIDPk, Timestamped, TenantScoped, Base):
    """One customer's pass through the pipeline; also the job-queue row."""

    __tablename__ = "research_runs"
    __table_args__ = (
        Index("ix_research_runs_tenant_customer_started", "tenant_id", "customer_id", "started_at"),
        Index("ix_research_runs_claim", "status", "next_attempt_at"),
        Index("ix_research_runs_batch_status", "batch_id", "status"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("import_batches.id"))
    status: Mapped[RunStatus] = mapped_column(
        _enum(
            "queued",
            "running",
            "done",
            "partial",
            "review",
            "failed",
            "cancelled",
            name="run_status",
        ),
        default="queued",
    )
    # Last completed step; a resumed run continues after it.
    step: Mapped[str | None] = mapped_column(String(40))
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    locked_by: Mapped[str | None] = mapped_column(String(100))
    lease_until: Mapped[dt.datetime | None]
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=Decimal(0))
    # run.cost_inr when a person last re-ran it (review, refresh, regenerate): the
    # per-customer cap applies to each such pass; automatic retries stay in the same pass.
    pass_base_inr: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), default=Decimal(0), server_default="0"
    )

    @property
    def pass_cost_inr(self) -> Decimal:
        """Spent since a person last re-ran this customer (what the per-customer cap counts)."""
        return (self.cost_inr or Decimal(0)) - (self.pass_base_inr or Decimal(0))

    started_at: Mapped[dt.datetime | None]
    finished_at: Mapped[dt.datetime | None]
    error: Mapped[str | None] = mapped_column(String(500))
    # Honest gaps for the report, e.g. ["website unreachable"].
    gaps: Mapped[dict[str, Any]] = mapped_column(default=dict)
    # Content statistics computed in code (posting frequency, formats, hashtags, engagement).
    analysis: Mapped[dict[str, Any] | None]


class SocialAccount(UUIDPk, Timestamped, TenantScoped, Base):
    """A social profile found on the customer's website, with its match decision (FR-7..9)."""

    __tablename__ = "social_accounts"
    __table_args__ = (
        UniqueConstraint("customer_id", "platform", "handle"),
        Index("ix_social_accounts_customer_platform", "customer_id", "platform"),
        Index("ix_social_accounts_tenant_status", "tenant_id", "status"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_runs.id", ondelete="SET NULL")
    )
    platform: Mapped[str] = mapped_column(String(20))
    handle: Mapped[str] = mapped_column(String(120))
    url: Mapped[str] = mapped_column(String(500))
    account_type: Mapped[AccountType] = mapped_column(
        _enum("business", "creator", "personal", "unknown", name="account_type"),
        default="unknown",
        server_default="unknown",
    )
    match_score: Mapped[float]
    match_signals: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status: Mapped[SocialStatus] = mapped_column(
        _enum("accepted", "review", "rejected", name="social_status")
    )
    discovered_via: Mapped[str] = mapped_column(String(20))  # same_as|placement|...|manual
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[dt.datetime | None]

    # Collection (M4): profile metadata from the activity check, and the 30-day cache marker.
    activity: Mapped[str | None] = mapped_column(String(20))  # active|inactive|empty|private|...
    profile_meta: Mapped[dict[str, Any] | None]  # normalized fields only; raw lives in posts
    followers: Mapped[int | None]
    last_post_at: Mapped[dt.datetime | None]
    collected_at: Mapped[dt.datetime | None]
    collected_by: Mapped[str | None] = mapped_column(String(60))  # adapter name


class SocialPost(UUIDPk, TenantScoped, Base):
    """A public post, captured immutably (SI-1). Excerpts and links only; never media."""

    __tablename__ = "social_posts"
    __table_args__ = (
        UniqueConstraint("account_id", "platform_post_id"),
        Index("ix_social_posts_account_posted", "account_id", "posted_at"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="CASCADE")
    )
    platform_post_id: Mapped[str] = mapped_column(String(200))
    permalink: Mapped[str] = mapped_column(String(1000))
    posted_at: Mapped[dt.datetime]
    caption_excerpt: Mapped[str | None] = mapped_column(Text)  # cleared if the post disappears
    hashtags: Mapped[list[str]] = mapped_column(JSONB, default=list)
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict)
    media_type: Mapped[str | None] = mapped_column(String(40))
    thumbnail_url: Mapped[str | None] = mapped_column(String(2000))  # read in memory in M5
    raw: Mapped[dict[str, Any] | None]  # provider item as received; cleared with the excerpt
    content_hash: Mapped[str] = mapped_column(String(64))  # SHA-256 of the raw item
    provider: Mapped[str] = mapped_column(String(60))
    fetched_at: Mapped[dt.datetime]
    last_seen_at: Mapped[dt.datetime]
    removed_at: Mapped[dt.datetime | None]


class ProductProfile(UUIDPk, Timestamped, TenantScoped, Base):
    """What the tenant sells, to whom, with proof points (FR-23). Every save is a new
    version; reports record the version they were matched against."""

    __tablename__ = "product_profiles"
    __table_args__ = (UniqueConstraint("tenant_id", "version"),)

    version: Mapped[int]
    offering: Mapped[str] = mapped_column(Text)  # what we sell, in a paragraph
    segments: Mapped[str] = mapped_column(Text)  # who we sell to
    proof_points: Mapped[str] = mapped_column(Text)  # why customers buy from us
    # [{"ref": "LGD-SOL", "name": "Solitaire lab diamonds", "description": "...", "tier": "..."}]
    products: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class Opportunity(UUIDPk, TenantScoped, Base):
    """A ranked sales opportunity, matched to a product and backed by claims (FR-15)."""

    __tablename__ = "opportunities"
    __table_args__ = (UniqueConstraint("report_id", "rank"),)

    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("reports.id", ondelete="CASCADE"))
    rank: Mapped[int]
    product_ref: Mapped[str] = mapped_column(String(60))
    title: Mapped[str] = mapped_column(String(300))
    rationale: Mapped[str] = mapped_column(Text)
    inferred: Mapped[bool]  # True when no verified claim supports it on its own


class OpportunityClaim(TenantScoped, Base):
    __tablename__ = "opportunity_claims"

    opportunity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("opportunities.id", ondelete="CASCADE"), primary_key=True
    )
    claim_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("claims.id", ondelete="CASCADE"), primary_key=True
    )


class Report(UUIDPk, Timestamped, TenantScoped, Base):
    """One generated report per research pass; regenerating adds a version (FR-17).

    `pitch` holds the opener, talking points and objections, each with the claim ids that
    back it. Files (PDF, DOCX) are rendered from this record on download, not stored.
    """

    __tablename__ = "reports"
    __table_args__ = (UniqueConstraint("customer_id", "version"),)

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("research_runs.id", ondelete="CASCADE"))
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    version: Mapped[int]
    product_profile_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("product_profiles.id", ondelete="SET NULL")
    )
    summary: Mapped[str | None] = mapped_column(Text)
    summary_claims: Mapped[list[str]] = mapped_column(JSONB, default=list)
    pitch: Mapped[dict[str, Any] | None]
    dropped: Mapped[dict[str, Any]] = mapped_column(default=dict)  # what validation removed, why


class LLMCall(UUIDPk, Timestamped, TenantScoped, Base):
    """Every model call with tokens and cost; source of truth for LLM spend (FR-20)."""

    __tablename__ = "llm_calls"
    __table_args__ = (Index("ix_llm_calls_tenant_created", "tenant_id", "created_at"),)

    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_runs.id", ondelete="SET NULL")
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("customers.id", ondelete="SET NULL")
    )
    task: Mapped[str] = mapped_column(String(30))
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(60))
    prompt_version: Mapped[str] = mapped_column(String(40))
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cache_read_tokens: Mapped[int]
    cache_write_tokens: Mapped[int]
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    latency_ms: Mapped[int]
    status: Mapped[str] = mapped_column(String(10))  # ok|invalid|refused|error
    stop_reason: Mapped[str | None] = mapped_column(String(30))
    error: Mapped[str | None] = mapped_column(String(300))


class Claim(UUIDPk, Timestamped, TenantScoped, Base):
    """A statement about the customer, never without evidence (FR-13, FR-14, SI-7).

    verified: every quote appears verbatim in a stored source and the check call agrees.
    inferred: supported only partly, or read from an image (never used alone in a pitch).
    unverified: no valid quote, or the check call disagreed. Kept for audit; never pitched.
    """

    __tablename__ = "claims"
    __table_args__ = (Index("ix_claims_run_status", "run_id", "status"),)

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("research_runs.id", ondelete="CASCADE"))
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    field: Mapped[str] = mapped_column(String(30))
    text: Mapped[str] = mapped_column(String(500))
    status: Mapped[ClaimStatus] = mapped_column(
        _enum("verified", "inferred", "unverified", name="claim_status")
    )
    basis: Mapped[str] = mapped_column(String(10))  # text|image
    reasoning: Mapped[str | None] = mapped_column(String(500))  # verifier's note
    self_reported: Mapped[bool] = mapped_column(default=True)  # from the customer's own channels
    observed_at: Mapped[dt.datetime | None]  # newest evidence date
    stale: Mapped[bool] = mapped_column(default=False)


class Evidence(UUIDPk, TenantScoped, Base):
    """Links a claim to the stored page or post it came from. Deleting a source must first
    deal with its claims (RESTRICT), so a claim can never silently lose its support."""

    __tablename__ = "evidence"

    claim_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("claims.id", ondelete="CASCADE"), index=True
    )
    source_type: Mapped[str] = mapped_column(String(10))  # page|post
    page_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sources.id", ondelete="RESTRICT"))
    post_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("social_posts.id", ondelete="RESTRICT")
    )
    quote: Mapped[str | None] = mapped_column(String(600))  # verbatim; None for image claims
    quote_found: Mapped[bool]
    image_description: Mapped[str | None] = mapped_column(String(600))
    accessed_at: Mapped[dt.datetime]


class ProviderCall(UUIDPk, Timestamped, TenantScoped, Base):
    """Every source call, billable or not; the source of truth for collection cost."""

    __tablename__ = "provider_calls"
    __table_args__ = (Index("ix_provider_calls_tenant_created", "tenant_id", "created_at"),)

    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_runs.id", ondelete="SET NULL")
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("customers.id", ondelete="SET NULL")
    )
    platform: Mapped[str] = mapped_column(String(20))
    adapter: Mapped[str] = mapped_column(String(60))
    operation: Mapped[str] = mapped_column(String(20))
    results: Mapped[int]
    units: Mapped[int]
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    latency_ms: Mapped[int]
    status: Mapped[str] = mapped_column(String(10))
    error_kind: Mapped[str | None] = mapped_column(String(20))


class Source(UUIDPk, TenantScoped, Base):
    """Immutable capture of a fetched page (SI-1); doubles as the crawl cache."""

    __tablename__ = "sources"
    __table_args__ = (Index("ix_sources_tenant_customer", "tenant_id", "customer_id"),)

    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_runs.id", ondelete="SET NULL")
    )
    url: Mapped[str] = mapped_column(String(2048))
    final_url: Mapped[str] = mapped_column(String(2048))
    fetched_at: Mapped[dt.datetime]
    http_status: Mapped[int]
    content_type: Mapped[str | None] = mapped_column(String(100))
    content_hash: Mapped[str] = mapped_column(String(64))  # SHA-256 of the raw body
    raw: Mapped[bytes] = mapped_column(LargeBinary)  # body as fetched, size-capped
    title: Mapped[str | None] = mapped_column(String(500))
    text: Mapped[str | None] = mapped_column(Text)  # extracted visible text
    adapter: Mapped[str] = mapped_column(String(40))  # e.g. "website:1"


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
    emails_enc: Mapped[bytes | None] = mapped_column(LargeBinary)  # every address in the file
    raw_row_enc: Mapped[bytes | None] = mapped_column(LargeBinary)  # the original row, for export
    email_bidx: Mapped[str | None] = mapped_column(String(64))
    phone_bidx: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(100))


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


StepOutcome = Literal["ok", "stopped", "failed", "budget"]


class RunStep(UUIDPk, TenantScoped, Base):
    """One pipeline step execution: the per-customer trace (timing, cost, outcome)."""

    __tablename__ = "run_steps"
    __table_args__ = (Index("ix_run_steps_started", "started_at"),)

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_runs.id", ondelete="CASCADE"), index=True
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    step: Mapped[str] = mapped_column(String(40))
    attempt: Mapped[int]
    started_at: Mapped[dt.datetime]
    duration_ms: Mapped[int]
    outcome: Mapped[StepOutcome] = mapped_column(
        _enum("ok", "stopped", "failed", "budget", name="step_outcome")
    )
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=Decimal(0))
    gaps: Mapped[int] = mapped_column(default=0)
    error_kind: Mapped[str | None] = mapped_column(String(60))  # exception type only, no text


class WorkerHeartbeat(Base):
    """Operational, not tenant data: each worker process reports in every few seconds."""

    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    started_at: Mapped[dt.datetime]
    last_beat_at: Mapped[dt.datetime]
    threads: Mapped[int]


class Alert(UUIDPk, Base):
    """Operational alert, deduplicated by key. Details hold names and counts, never content."""

    __tablename__ = "alerts"
    __table_args__ = (
        Index(
            "ix_alerts_open_key", "key", unique=True, postgresql_where=text("resolved_at IS NULL")
        ),
    )

    key: Mapped[str] = mapped_column(String(120))  # e.g. "provider:instagram:provider_primary"
    message: Mapped[str] = mapped_column(String(300))
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)
    first_seen_at: Mapped[dt.datetime]
    last_seen_at: Mapped[dt.datetime]
    notified_at: Mapped[dt.datetime | None]
    resolved_at: Mapped[dt.datetime | None]


IntegrityKind = Literal["second_source", "permalink"]
IntegrityOutcome = Literal["match", "mismatch", "gone", "inconclusive", "skipped", "error"]


class IntegrityCheck(UUIDPk, TenantScoped, Base):
    """SI-4 second-source audits and SI-5 permalink spot-checks. Details: counts, no text."""

    __tablename__ = "integrity_checks"
    __table_args__ = (Index("ix_integrity_checks_kind_checked", "kind", "checked_at"),)

    kind: Mapped[IntegrityKind] = mapped_column(
        _enum("second_source", "permalink", name="integrity_kind")
    )
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="CASCADE"), index=True
    )
    post_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("social_posts.id", ondelete="CASCADE"), index=True
    )
    primary_adapter: Mapped[str | None] = mapped_column(String(60))
    second_adapter: Mapped[str | None] = mapped_column(String(60))
    checked_at: Mapped[dt.datetime]
    outcome: Mapped[IntegrityOutcome] = mapped_column(
        _enum(
            "match", "mismatch", "gone", "inconclusive", "skipped", "error",
            name="integrity_outcome",
        )
    )  # fmt: skip
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)


ChatState = Literal["matching", "researching", "confirm_website", "ready", "needs_details"]


class ChatThread(UUIDPk, Timestamped, TenantScoped, Base):
    """One Ask Culet conversation about one customer (D91). Private to the person who started
    it; erased with the customer (CASCADE). Typed phones and emails are never stored here:
    they are used once, through the blind indexes, to find the customer."""

    __tablename__ = "chat_threads"
    __table_args__ = (Index("ix_chat_threads_tenant_user", "tenant_id", "user_id", "updated_at"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("customers.id", ondelete="CASCADE")
    )
    title: Mapped[str] = mapped_column(String(200))
    state: Mapped[str] = mapped_column(String(20), default="matching")
    # The typed mobile and email, encrypted with the vault key, kept only until a customer is
    # chosen (a new one gets them in its contact vault), then cleared.
    details_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    updated_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())


class ChatMessage(UUIDPk, Timestamped, TenantScoped, Base):
    """A turn in a chat. Assistant answers start "pending"; the worker writes them (D91)."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        Index("ix_chat_messages_thread_created", "thread_id", "created_at"),
        Index("ix_chat_messages_status_created", "status", "created_at"),
    )

    thread_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chat_threads.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(10))  # user | assistant
    # lookup | matches | progress | profile | pitch | website_confirm | text | answer | error
    kind: Mapped[str] = mapped_column(String(20))
    body: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status: Mapped[str] = mapped_column(String(10), default="done")  # done | pending | failed
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=Decimal(0))
    claimed_at: Mapped[dt.datetime | None]  # when a worker took it (audit M4)


# Foreign keys followed when a customer, run or page is deleted (erasure, retention), each
# with an index so the delete does not scan the table (audit M12); and each customer's
# latest call for the call queue (audit M5).
Index("ix_customers_merged_into_id", Customer.merged_into_id)
Index("ix_duplicate_candidates_customer_b_id", DuplicateCandidate.customer_b_id)
Index("ix_research_runs_customer_id", ResearchRun.customer_id)
Index("ix_sources_customer_id", Source.customer_id)
Index("ix_sources_run_id", Source.run_id)
Index("ix_social_accounts_run_id", SocialAccount.run_id)
Index("ix_provider_calls_customer_id", ProviderCall.customer_id)
Index("ix_provider_calls_run_id", ProviderCall.run_id)
Index("ix_claims_customer_id", Claim.customer_id)
Index("ix_llm_calls_customer_id", LLMCall.customer_id)
Index("ix_llm_calls_run_id", LLMCall.run_id)
Index("ix_evidence_page_id", Evidence.page_id)
Index("ix_evidence_post_id", Evidence.post_id)
Index("ix_reports_run_id", Report.run_id)
Index("ix_opportunity_claims_claim_id", OpportunityClaim.claim_id)
Index("ix_deletion_requests_customer_id", DeletionRequest.customer_id)
Index("ix_feedback_customer_id", Feedback.customer_id)
Index("ix_feedback_claim_id", Feedback.claim_id)
Index("ix_feedback_account_id", Feedback.account_id)
Index("ix_run_steps_customer_id", RunStep.customer_id)
Index("ix_llm_batch_items_customer_id", LLMBatchItem.customer_id)
Index("ix_chat_threads_customer_id", ChatThread.customer_id)
Index("ix_call_logs_customer_created", CallLog.customer_id, CallLog.created_at)


class ResearchSnapshot(UUIDPk, Timestamped, TenantScoped, Base):
    """What one research pass found, never changed afterwards (D115): the structured data
    change detection compares, the changes since the previous snapshot rated by relevance,
    the fields carried forward because a source failed, and a small copy of their logo."""

    __tablename__ = "research_snapshots"
    __table_args__ = (Index("ix_research_snapshots_customer_created", "customer_id", "created_at"),)

    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("research_runs.id", ondelete="SET NULL")
    )
    report_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("reports.id", ondelete="SET NULL")
    )
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(20))
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    changes: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    stale_fields: Mapped[list[str]] = mapped_column(JSONB, default=list)
    logo_png: Mapped[bytes | None] = mapped_column(LargeBinary)
    content_hash: Mapped[str] = mapped_column(String(64))
