"""Erasures and opt-outs kept outside the database (audit M6).

A restore puts the database back as it was on the night of the snapshot: a customer erased
since, and an opt-out added since, would come back with it. Each erasure and each opt-out is
also appended here, one JSON line, holding only ids and the opt-out's blind-index hash (never a
name, a number or an address). After any restore, `python -m app.cli replay-erasures` applies
the log again: every opt-out is re-added and every listed customer who exists again is erased.

A line is written when the erasure or opt-out runs, before its transaction commits. If that
transaction then fails, the replay can only remove someone an admin set out to remove: the
log errs toward privacy.
"""

import datetime as dt
import json
import logging
import os
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Customer, DeletionRequest
from app.pii.crypto import PiiCipher

if TYPE_CHECKING:
    from app.admin.suppression import Kind

log = logging.getLogger(__name__)


def _path() -> Path:
    return Path(get_settings().erasure_log_path)


def record(
    *,
    tenant_id: uuid.UUID,
    customer_id: uuid.UUID | None = None,
    suppress: Sequence[tuple[str, str]] | None = None,
) -> None:
    """Append one erasure (a customer id) and/or opt-outs ((kind, value hash) pairs)."""
    entry: dict[str, Any] = {
        "at": dt.datetime.now(dt.UTC).isoformat(),
        "tenant_id": str(tenant_id),
        "customer_id": str(customer_id) if customer_id else None,
        "suppress": [[kind, value_hash] for kind, value_hash in suppress or []],
    }
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, separators=(",", ":")) + "\n")
        f.flush()
        os.fsync(f.fileno())


def entries(path: Path | None = None) -> list[dict[str, Any]]:
    path = path or _path()
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:  # a half-written last line after a crash
            log.warning("erasure log line %d is not readable; skipped", n)
    return out


def replay(db: Session, cipher: PiiCipher, path: Path | None = None) -> dict[str, int]:
    """Apply the log to the database as restored: idempotent, safe to run more than once."""
    from app.admin import suppression
    from app.admin.deletion import erase

    counts = {"opt_outs": 0, "erased": 0}
    for entry in entries(path):
        tenant_id = uuid.UUID(entry["tenant_id"])
        pairs = cast("list[list[str]]", entry.get("suppress") or [])
        for kind, value_hash in pairs:
            suppression.add(db, cipher, tenant_id=tenant_id, kind=cast("Kind", kind),
                            value_hash=value_hash,
                            reason="Replayed after a restore", user_id=None, ip=None,
                            log_entry=False)  # fmt: skip
            counts["opt_outs"] += 1
        if not entry.get("customer_id"):
            continue
        customer = db.scalar(select(Customer).where(Customer.id == uuid.UUID(entry["customer_id"])))
        if customer is None:
            continue
        request = DeletionRequest(
            tenant_id=customer.tenant_id, customer_id=customer.id,
            subject_label="replayed after a restore", requested_by=None,
            due_at=dt.datetime.now(dt.UTC), reason="Erased before the restore", suppress=False,
        )  # fmt: skip
        db.add(request)
        db.flush()
        erase(db, cipher, request=request, user_id=None, ip=None, log_entry=False)
        counts["erased"] += 1
    return counts
