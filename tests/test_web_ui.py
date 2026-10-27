import re
import uuid
from collections import Counter
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.factories import PASSWORD, seed_tenant
from tests.test_research_queue import counting_steps, drain_steps, make_batch, start_batch

pytestmark = pytest.mark.usefixtures("db_clean")


def _signed_in(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


def test_progress_endpoint_reports_live_counts_per_tenant() -> None:
    seed = seed_tenant("A", "a@a.test")
    other = seed_tenant("B", "b@b.test")
    batch_id = make_batch(seed, 3)
    start_batch(seed, batch_id)
    client = _signed_in(seed.admin_email)

    before = client.get(f"/batches/{batch_id}/progress").json()
    assert before == {"status": "running", "finished": 0, "total": 3, "review": 0, "spent": "0.00"}
    page = client.get(f"/batches/{batch_id}")
    assert f'data-progress-url="/batches/{batch_id}/progress"' in page.text

    drain_steps(counting_steps(Counter(), cost=Decimal("0.5")))
    after = client.get(f"/batches/{batch_id}/progress").json()
    assert (after["status"], after["finished"], after["spent"]) == (
        "done",
        3,
        "3.00",
    )  # 2 steps x Rs 0.50 x 3 customers

    assert _signed_in(other.admin_email).get(f"/batches/{batch_id}/progress").status_code == 404


def test_saving_shows_a_confirmation() -> None:
    seed = seed_tenant("A", "a@a.test")
    client = _signed_in(seed.admin_email)
    page = client.get("/admin/product-profile")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert token
    saved = client.post(
        "/admin/product-profile",
        data={"csrf_token": token.group(1), "offering": "Lab-grown diamonds.",
              "segments": "Jewellers.", "proof_points": "",
              "products": "LGD-SOL | Solitaires | Round stones | mid"},
    )  # fmt: skip
    assert saved.headers["location"] == "/admin/product-profile?done=products_saved"
    assert "Products saved as a new version." in client.get(saved.headers["location"]).text
    assert "Products saved" not in client.get("/admin/product-profile?done=<script>").text


def test_static_assets_are_versioned_and_cached() -> None:
    seed = seed_tenant("A", "a@a.test")
    page = _signed_in(seed.admin_email).get("/batches")
    css = re.search(r'href="(/static/app\.css\?v=[0-9a-f]{10})"', page.text)
    assert css
    response = TestClient(create_app()).get(css.group(1))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert "--canvas" in response.text


def test_errors_render_a_page_with_a_way_back() -> None:
    seed = seed_tenant("A", "a@a.test")
    from tests.factories import add_user

    add_user(seed, "rep@a.test", "rep")
    rep = _signed_in("rep@a.test")

    denied = rep.get("/review/websites", headers={"accept": "text/html"})
    assert denied.status_code == 403
    assert "This page is for admins and sales leads." in denied.text
    assert 'href="/batches">Back to your lists' in denied.text
    assert '"detail"' not in denied.text

    missing = rep.get(f"/customers/{uuid.uuid4()}/report", headers={"accept": "text/html"})
    assert missing.status_code == 404
    assert "find that" in missing.text

    unknown = TestClient(create_app()).get("/no-such-page", headers={"accept": "text/html"})
    assert unknown.status_code == 404
    assert 'href="/login">Sign in' in unknown.text  # signed-out visitor


def test_machine_callers_still_get_json() -> None:
    seed = seed_tenant("A", "a@a.test")
    client = _signed_in(seed.admin_email)
    response = client.get(
        f"/batches/{uuid.uuid4()}/progress", headers={"accept": "application/json"}
    )
    assert response.status_code == 404
    assert response.json()["detail"]


def test_unexpected_errors_get_a_friendly_page(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.web.routes_batches as routes

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("database fell over with secret detail")

    monkeypatch.setattr(routes, "_lists_page", boom)
    seed = seed_tenant("A", "a@a.test")
    client = TestClient(create_app(), follow_redirects=False, raise_server_exceptions=False)
    client.post("/login", data={"email": seed.admin_email, "password": PASSWORD})
    response = client.get("/batches", headers={"accept": "text/html"})
    assert response.status_code == 500
    assert "Something went wrong on our side" in response.text
    assert "secret detail" not in response.text
