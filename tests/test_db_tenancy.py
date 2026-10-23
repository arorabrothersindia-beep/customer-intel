import pytest
from sqlalchemy import func, select, update

from app.db.session import system_session, tenant_session
from app.db.tenancy import TenantIsolationError
from app.models import Customer, User
from tests.factories import add_customer, seed_tenant

pytestmark = pytest.mark.usefixtures("db_clean")


def test_select_returns_only_own_tenant_rows() -> None:
    a = seed_tenant("A", "admin@a.test")
    b = seed_tenant("B", "admin@b.test")
    add_customer(a, "Alpha Jewels")
    add_customer(b, "Beta Diamonds")

    with tenant_session(a.tenant_id) as db:
        names = db.scalars(select(Customer.company_name)).all()
        users = db.scalars(select(User.email)).all()

    assert names == ["Alpha Jewels"]
    assert users == ["admin@a.test"]


def test_get_by_id_cannot_reach_other_tenant() -> None:
    a = seed_tenant("A", "admin@a.test")
    b = seed_tenant("B", "admin@b.test")
    b_customer = add_customer(b, "Beta Diamonds")

    with tenant_session(a.tenant_id) as db:
        assert db.get(Customer, b_customer) is None


def test_joins_and_aggregates_are_scoped() -> None:
    a = seed_tenant("A", "admin@a.test")
    b = seed_tenant("B", "admin@b.test")
    add_customer(a, "Alpha")
    add_customer(b, "Beta")
    add_customer(b, "Beta 2")

    with tenant_session(a.tenant_id) as db:
        count = db.scalar(select(func.count()).select_from(Customer))
        joined = db.execute(
            select(Customer.company_name, User.email).join(
                User, User.tenant_id == Customer.tenant_id
            )
        ).all()

    assert count == 1
    assert joined == [("Alpha", "admin@a.test")]


def test_bulk_update_cannot_touch_other_tenant() -> None:
    a = seed_tenant("A", "admin@a.test")
    b = seed_tenant("B", "admin@b.test")
    add_customer(a, "Alpha")
    b_customer = add_customer(b, "Beta")

    with tenant_session(a.tenant_id) as db:
        db.execute(update(Customer).values(company_name="hacked"))
        db.commit()

    with system_session() as db:
        target = db.get(Customer, b_customer)
        assert target is not None
        assert target.company_name == "Beta"


def test_session_without_tenant_fails_closed() -> None:
    seed_tenant("A", "admin@a.test")
    from app.db.session import _factory  # pyright: ignore[reportPrivateUsage]

    with _factory()() as db, pytest.raises(TenantIsolationError):
        db.scalars(select(Customer)).all()


def test_cannot_write_row_for_another_tenant() -> None:
    a = seed_tenant("A", "admin@a.test")
    b = seed_tenant("B", "admin@b.test")

    with tenant_session(a.tenant_id) as db:
        db.add(User(tenant_id=b.tenant_id, email="x@b.test", password_hash="x", role="rep"))
        with pytest.raises(TenantIsolationError):
            db.flush()


def test_new_rows_get_session_tenant() -> None:
    a = seed_tenant("A", "admin@a.test")

    with tenant_session(a.tenant_id) as db:
        user = User(email="rep@a.test", password_hash="x", role="rep")
        db.add(user)
        db.commit()
        assert user.tenant_id == a.tenant_id
