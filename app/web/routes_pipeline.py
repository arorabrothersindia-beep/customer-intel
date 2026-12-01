"""ERP pipeline API (step 10): read one customer's research, report and pitch as JSON.

GET  /customer/{id}/report   one customer's research, report and pitch (JSON)

Research runs in the background worker.
"""

import uuid
from typing import Any

from fastapi import APIRouter

from app.web.deps import Auth, Db
from app.web.routes_api import research_result

router = APIRouter()


@router.get("/customer/{customer_id}/report")
def customer_report(customer_id: uuid.UUID, db: Db, ctx: Auth) -> dict[str, Any]:
    return research_result(customer_id, db)
