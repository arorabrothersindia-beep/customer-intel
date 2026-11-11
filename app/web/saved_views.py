"""Saved views on the customer tables (D80): a person names the filters they use every day
("Lab-grown wholesalers, not called") and opens them in one click; pinned views also sit in
the sidebar. A view stores the page and its query string only, cleaned to the filters the
tables understand, so a stored view can never point anywhere else."""

import re
import uuid
from collections.abc import Sequence
from urllib.parse import parse_qsl, urlencode

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import SavedView

MAX_VIEWS = 20
KEYS = ("q", "show", "sort", "issue", "trade", "owner")
_PATH = re.compile(r"^/(customers|batches/[0-9a-f-]{36})$")


def valid_path(path: str) -> bool:
    return bool(_PATH.match(path))


def looks_like_contact(value: str) -> bool:
    """An email or a phone number, the two things Customers search finds through the vault's
    blind index (D91): they must never be kept in plain text (audit M1)."""
    return "@" in value or len(re.sub(r"\D", "", value)) >= 7


def clean_query(raw: str) -> str:
    """Only the table's own filters, each value short; order kept as given. A search for an
    email or a phone number is dropped: a saved view is stored in plain text."""
    pairs = parse_qsl(raw.lstrip("?"), keep_blank_values=False)
    kept = [
        (k, v[:200]) for k, v in pairs if k in KEYS and not (k == "q" and looks_like_contact(v))
    ]
    return urlencode(kept)[:1000]


def mine(db: Session, user_id: uuid.UUID, path: str | None = None) -> Sequence[SavedView]:
    """This person's views, pinned first, then by name; for one page when `path` is given."""
    query = select(SavedView).where(SavedView.user_id == user_id)
    if path is not None:
        query = query.where(SavedView.path == path)
    return db.scalars(query.order_by(SavedView.pinned.desc(), func.lower(SavedView.name))).all()


def count(db: Session, user_id: uuid.UUID) -> int:
    return db.scalar(select(func.count()).where(SavedView.user_id == user_id)) or 0


def href(view: SavedView) -> str:
    anchor = "" if view.path == "/customers" else "#customers"
    return view.path + (f"?{view.query}" if view.query else "") + anchor
