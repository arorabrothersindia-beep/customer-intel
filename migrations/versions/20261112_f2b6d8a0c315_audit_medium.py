"""audit medium fixes (D99)

Revision ID: f2b6d8a0c315
Revises: e5a1c7b9d204
Create Date: 2026-11-12 14:00:00.000000

- chat_messages.claimed_at: a stale answer is judged by when it was claimed, not asked (M4).
- Indexes on the foreign keys erasure and retention follow (M12), and on each customer's
  calls by time for the call queue (M5).
- customer_pii.retention_until dropped: never set or enforced (M7).
- llm_batch_items.sent_at: when a request was marked as being sent (M8).
- customers.edited_fields: fields a lead corrected; a re-import never blanks them (M11).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f2b6d8a0c315"
down_revision: str | None = "e5a1c7b9d204"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("chat_messages", sa.Column("claimed_at", sa.DateTime(timezone=True)))
    # Never set or enforced: contact data lives until erasure, as the privacy page says (M7).
    op.drop_column("customer_pii", "retention_until")
    # When a batched request was marked as being sent: a lost send fails over live (M8).
    op.add_column("llm_batch_items", sa.Column("sent_at", sa.DateTime(timezone=True)))
    # Fields a lead corrected by hand: a re-import never blanks them (M11).
    op.add_column(
        "customers",
        sa.Column(
            "edited_fields",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
    )
    op.create_index("ix_customers_merged_into_id", "customers", ["merged_into_id"])
    op.create_index(
        "ix_duplicate_candidates_customer_b_id", "duplicate_candidates", ["customer_b_id"]
    )
    op.create_index("ix_research_runs_customer_id", "research_runs", ["customer_id"])
    op.create_index("ix_sources_customer_id", "sources", ["customer_id"])
    op.create_index("ix_sources_run_id", "sources", ["run_id"])
    op.create_index("ix_social_accounts_run_id", "social_accounts", ["run_id"])
    op.create_index("ix_provider_calls_customer_id", "provider_calls", ["customer_id"])
    op.create_index("ix_provider_calls_run_id", "provider_calls", ["run_id"])
    op.create_index("ix_claims_customer_id", "claims", ["customer_id"])
    op.create_index("ix_llm_calls_customer_id", "llm_calls", ["customer_id"])
    op.create_index("ix_llm_calls_run_id", "llm_calls", ["run_id"])
    op.create_index("ix_evidence_page_id", "evidence", ["page_id"])
    op.create_index("ix_evidence_post_id", "evidence", ["post_id"])
    op.create_index("ix_reports_run_id", "reports", ["run_id"])
    op.create_index("ix_opportunity_claims_claim_id", "opportunity_claims", ["claim_id"])
    op.create_index("ix_deletion_requests_customer_id", "deletion_requests", ["customer_id"])
    op.create_index("ix_feedback_customer_id", "feedback", ["customer_id"])
    op.create_index("ix_feedback_claim_id", "feedback", ["claim_id"])
    op.create_index("ix_feedback_account_id", "feedback", ["account_id"])
    op.create_index("ix_run_steps_customer_id", "run_steps", ["customer_id"])
    op.create_index("ix_llm_batch_items_customer_id", "llm_batch_items", ["customer_id"])
    op.create_index("ix_chat_threads_customer_id", "chat_threads", ["customer_id"])
    op.create_index("ix_call_logs_customer_created", "call_logs", ["customer_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_customers_merged_into_id", table_name="customers")
    op.drop_index("ix_duplicate_candidates_customer_b_id", table_name="duplicate_candidates")
    op.drop_index("ix_research_runs_customer_id", table_name="research_runs")
    op.drop_index("ix_sources_customer_id", table_name="sources")
    op.drop_index("ix_sources_run_id", table_name="sources")
    op.drop_index("ix_social_accounts_run_id", table_name="social_accounts")
    op.drop_index("ix_provider_calls_customer_id", table_name="provider_calls")
    op.drop_index("ix_provider_calls_run_id", table_name="provider_calls")
    op.drop_index("ix_claims_customer_id", table_name="claims")
    op.drop_index("ix_llm_calls_customer_id", table_name="llm_calls")
    op.drop_index("ix_llm_calls_run_id", table_name="llm_calls")
    op.drop_index("ix_evidence_page_id", table_name="evidence")
    op.drop_index("ix_evidence_post_id", table_name="evidence")
    op.drop_index("ix_reports_run_id", table_name="reports")
    op.drop_index("ix_opportunity_claims_claim_id", table_name="opportunity_claims")
    op.drop_index("ix_deletion_requests_customer_id", table_name="deletion_requests")
    op.drop_index("ix_feedback_customer_id", table_name="feedback")
    op.drop_index("ix_feedback_claim_id", table_name="feedback")
    op.drop_index("ix_feedback_account_id", table_name="feedback")
    op.drop_index("ix_run_steps_customer_id", table_name="run_steps")
    op.drop_index("ix_llm_batch_items_customer_id", table_name="llm_batch_items")
    op.drop_index("ix_chat_threads_customer_id", table_name="chat_threads")
    op.drop_index("ix_call_logs_customer_created", table_name="call_logs")
    op.drop_column("customers", "edited_fields")
    op.drop_column("llm_batch_items", "sent_at")
    op.add_column("customer_pii", sa.Column("retention_until", sa.DateTime(timezone=True)))
    op.drop_column("chat_messages", "claimed_at")
