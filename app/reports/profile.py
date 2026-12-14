"""Product profile (FR-23): versioned description of what the tenant sells."""

import re
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.models import ProductProfile

_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,29}$")
MAX_PRODUCTS = 40


class ProfileError(ValueError):
    pass


def latest_profile(db: Session) -> ProductProfile | None:
    return db.scalar(select(ProductProfile).order_by(ProductProfile.version.desc()).limit(1))


def parse_products(text: str) -> list[dict[str, Any]]:
    """One product per line: REF | Name | Description | Price tier (tier optional)."""
    products: list[dict[str, Any]] = []
    seen: set[str] = set()
    first = True
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("|")]
        # A column header copied from a spreadsheet ("REF | Name | Description | Price tier")
        # is not a product; Finn's version 3 saved one as product "REF".
        if first and len(parts) >= 2 and _is_header(parts[0], parts[1]):
            first = False
            continue
        first = False
        if len(parts) < 3:
            raise ProfileError(f"Line {number}: use REF | Name | Description | Price tier")
        ref, name, description = parts[0].upper(), parts[1], parts[2]
        if not _REF.match(ref):
            raise ProfileError(f"Line {number}: product code must be 2-30 letters, digits, - or _")
        if ref in seen:
            raise ProfileError(f"Line {number}: product code {ref} is used twice")
        if not name or not description:
            raise ProfileError(f"Line {number}: name and description are required")
        seen.add(ref)
        products.append(
            {
                "ref": ref,
                "name": name[:120],
                "description": description[:600],
                "tier": (parts[3] if len(parts) > 3 else "")[:60],
            }
        )
    if not products:
        raise ProfileError("Add at least one product")
    if len(products) > MAX_PRODUCTS:
        raise ProfileError(f"At most {MAX_PRODUCTS} products")
    return products


_HEADER_CODES = {"ref", "code", "sku", "product code", "item code", "id"}
_HEADER_NAMES = {"name", "product", "product name", "title"}


def _is_header(code: str, name: str) -> bool:
    return code.lower() in _HEADER_CODES and name.lower() in _HEADER_NAMES


def format_products(products: list[dict[str, Any]]) -> str:
    return "\n".join(
        " | ".join(p for p in (str(x.get("ref", "")), str(x.get("name", "")),
                               str(x.get("description", "")), str(x.get("tier", ""))) if p)
        for x in products
    )  # fmt: skip


def save_profile(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    offering: str,
    segments: str,
    proof_points: str,
    products_text: str,
    user_id: uuid.UUID,
    ip: str | None,
) -> ProductProfile:
    # Browsers send a line break as two characters; the limits count it once, as typed.
    offering, segments, proof_points, products_text = (
        s.replace("\r\n", "\n").strip() for s in (offering, segments, proof_points, products_text)
    )
    if not offering or not segments:
        raise ProfileError("Describe what you sell and who you sell to")
    for label, value, limit in (
        ("What you sell", offering, 5000),
        ("Who you sell to", segments, 3000),
        ("Why customers buy from you", proof_points, 3000),
        ("The product list", products_text, 30000),
    ):
        if len(value) > limit:
            raise ProfileError(f"{label} is too long: {len(value)} characters, at most {limit}")
    products = parse_products(products_text)
    version = (db.scalar(select(func.max(ProductProfile.version))) or 0) + 1
    profile = ProductProfile(
        tenant_id=tenant_id,
        version=version,
        offering=offering,
        segments=segments,
        proof_points=proof_points,
        products=products,
        created_by=user_id,
    )
    db.add(profile)
    db.flush()
    audit.record(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="product_profile.saved",
        target=str(profile.id),
        ip=ip,
        details={"version": version, "products": len(products)},
    )
    return profile
