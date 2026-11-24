import io
import uuid
from dataclasses import dataclass

from PIL import Image

from app.auth.service import create_user
from app.crawl.fetcher import FetchResult
from app.db.session import system_session
from app.models import Customer, ImportBatch, Role, Tenant

PASSWORD = "correct horse battery"


@dataclass(frozen=True)
class Seed:
    tenant_id: uuid.UUID
    admin_id: uuid.UUID
    admin_email: str


def seed_tenant(name: str, admin_email: str) -> Seed:
    with system_session() as db:
        tenant = Tenant(name=name)
        db.add(tenant)
        db.flush()
        admin = create_user(
            db,
            tenant_id=tenant.id,
            email=admin_email,
            password=PASSWORD,
            role="admin",
            created_by=None,
        )
        db.commit()
        return Seed(tenant.id, admin.id, admin.email)


def add_user(seed: Seed, email: str, role: Role) -> uuid.UUID:
    with system_session() as db:
        user = create_user(
            db, tenant_id=seed.tenant_id, email=email, password=PASSWORD, role=role, created_by=None
        )
        db.commit()
        return user.id


def add_customer(seed: Seed, company: str) -> uuid.UUID:
    with system_session() as db:
        batch = ImportBatch(
            tenant_id=seed.tenant_id, uploaded_by=seed.admin_id, file_name="x.csv", row_count=1
        )
        db.add(batch)
        db.flush()
        customer = Customer(
            tenant_id=seed.tenant_id,
            batch_id=batch.id,
            source_row=2,
            kind="company",
            company_name=company,
            quality_score=50,
        )
        db.add(customer)
        db.commit()
        return customer.id


class ImageFetcher:
    """A crawler for pipeline tests that has no pages: every address answers with one small
    picture, so the image step can read post images inline (D109)."""

    def __init__(self) -> None:
        out = io.BytesIO()
        Image.new("RGB", (64, 64), (210, 190, 60)).save(out, "PNG")
        self.body = out.getvalue()
        self.asked: list[str] = []

    def fetch(self, url: str, *, accept: tuple[str, ...] = ()) -> FetchResult:
        self.asked.append(url)
        return FetchResult(url=url, final_url=url, status=200, content_type="image/png",
                           body=self.body, truncated=False)  # fmt: skip
