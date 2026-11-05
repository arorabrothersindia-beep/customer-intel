"""Operator commands.

    uv run python -m app.cli bootstrap --tenant "LGD USA LLC" --email admin@example.com

The admin password is read from the BOOTSTRAP_PASSWORD environment variable, or prompted
for without echo when it is unset.
"""

import argparse
import getpass
import os
import sys
from decimal import Decimal

from sqlalchemy import select

from app.auth import mfa
from app.auth.passwords import WeakPasswordError
from app.auth.service import UserExistsError, create_user, normalize_email, reset_password
from app.db.session import system_session
from app.models import Tenant, User


def bootstrap(tenant_name: str, email: str, budget_inr: Decimal) -> int:
    password = os.environ.get("BOOTSTRAP_PASSWORD") or getpass.getpass("Admin password: ")
    with system_session() as db:
        tenant = db.scalar(select(Tenant).where(Tenant.name == tenant_name))
        if tenant is None:
            tenant = Tenant(name=tenant_name, monthly_budget_inr=budget_inr)
            db.add(tenant)
            db.flush()
        try:
            create_user(
                db,
                tenant_id=tenant.id,
                email=email,
                password=password,
                role="admin",
                created_by=None,
            )
        except (UserExistsError, WeakPasswordError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        db.commit()
        print(f"Tenant {tenant.name} ({tenant.id}) with admin {email.strip().casefold()} ready.")
    return 0


def reset_two_factor(email: str) -> int:
    """Break-glass for a sole admin who lost both phone and recovery codes."""
    with system_session() as db:
        user = db.scalar(select(User).where(User.email == normalize_email(email)))
        if user is None:
            print("error: no such user", file=sys.stderr)
            return 1
        mfa.reset(db, user, changed_by=None, ip=None)
        db.commit()
    print(f"Two-step sign-in removed for {normalize_email(email)}; they set it up at next sign-in.")
    return 0


def reset_user_password(email: str) -> int:
    """Break-glass for a sole admin who forgot their password: prints a temporary one."""
    with system_session() as db:
        user = db.scalar(select(User).where(User.email == normalize_email(email)))
        if user is None:
            print("error: no such user", file=sys.stderr)
            return 1
        temporary = reset_password(db, user=user, changed_by=user.id, ip=None)
        db.commit()
    print(f"Temporary password for {normalize_email(email)}: {temporary}")
    print("They choose their own at next sign-in.")
    return 0


def run_integrity() -> int:
    from app.config import get_settings
    from app.sources.chain import build_chains
    from app.sources.integrity import audit_second_source, spot_check_permalinks
    from app.worker import make_fetcher

    settings = get_settings()
    fetcher = make_fetcher(settings)
    try:
        with system_session() as db:
            print("second-source audit:", audit_second_source(db, settings, build_chains(settings)))
            print("permalink spot-check:", spot_check_permalinks(db, settings, fetcher))
    finally:
        fetcher.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    boot = commands.add_parser("bootstrap", help="Create a tenant and its first admin")
    boot.add_argument("--tenant", required=True)
    boot.add_argument("--email", required=True)
    boot.add_argument("--monthly-budget-inr", type=Decimal, default=Decimal(5000))
    pw = commands.add_parser("reset-password", help="Give a user a temporary password")
    pw.add_argument("--email", required=True)
    reset = commands.add_parser("reset-2fa", help="Remove a user's two-step sign-in")
    reset.add_argument("--email", required=True)
    commands.add_parser("integrity", help="Run the source integrity checks now (SI-4, SI-5)")
    commands.add_parser("retention", help="Apply retention periods now (the worker runs it daily)")
    commands.add_parser(
        "trade-backfill", help="Save trade topics for the customer list filter (D74); free"
    )
    recheck = commands.add_parser(
        "recheck-websites",
        help="Score search-confirmed websites again with today's rules; free (no fetches)",
    )
    recheck.add_argument(
        "--apply", action="store_true", help="Send the ones that fail back to Review"
    )
    args = parser.parse_args(argv)
    if args.command == "bootstrap":
        return bootstrap(args.tenant, args.email, args.monthly_budget_inr)
    if args.command == "reset-password":
        return reset_user_password(args.email)
    if args.command == "reset-2fa":
        return reset_two_factor(args.email)
    if args.command == "integrity":
        return run_integrity()
    if args.command == "retention":
        from app.admin.retention import run_retention

        print(run_retention())
        return 0
    if args.command == "trade-backfill":
        from app.research.priority import backfill_trade

        with system_session() as db:
            changed = backfill_trade(db)
            db.commit()
        print(f"Trade topics saved for {changed} customer(s).")
        return 0
    if args.command == "recheck-websites":
        from app.config import get_settings
        from app.research.website_recheck import recheck_search_websites

        with system_session() as db:
            found = recheck_search_websites(db, get_settings(), apply=args.apply)
            db.commit()
        for item in found:  # company names and sites only, never contact details
            print(f"{item.company or item.customer_id}: {item.website} ({item.confidence:.2f})")
        verb = "sent back to Review" if args.apply else "would go back to Review (use --apply)"
        print(f"{len(found)} website(s) {verb}.")
        return 0
    return 2  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
