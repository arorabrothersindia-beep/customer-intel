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

from app.auth.passwords import WeakPasswordError
from app.auth.service import UserExistsError, create_user
from app.db.session import system_session
from app.models import Tenant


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    boot = commands.add_parser("bootstrap", help="Create a tenant and its first admin")
    boot.add_argument("--tenant", required=True)
    boot.add_argument("--email", required=True)
    boot.add_argument("--monthly-budget-inr", type=Decimal, default=Decimal(5000))
    commands.add_parser("retention", help="Apply retention periods now (the worker runs it daily)")
    args = parser.parse_args(argv)
    if args.command == "bootstrap":
        return bootstrap(args.tenant, args.email, args.monthly_budget_inr)
    if args.command == "retention":
        from app.admin.retention import run_retention

        print(run_retention())
        return 0
    return 2  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
