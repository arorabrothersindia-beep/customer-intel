"""Reports page (D81): three ready-made reports a sales lead sends upward, each a table on the
page and the same rows as an Excel download. Built on demand from data the tool keeps; no
report is stored. Company and team figures only: no contact person, phone or email."""

import datetime as dt
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app import calls
from app.fmt import local
from app.models import (
    CallLog,
    Customer,
    ImportBatch,
    LLMCall,
    ProviderCall,
    Report,
    ResearchRun,
)
from app.research.queue import TERMINAL
from app.web.customer_table import status_filter
from app.web.deps import user_labels

PERIODS = (7, 30, 90)
SPOKE = ("reached", "meeting")
FIT_BANDS = (
    (80, 100, "80 to 100"),
    (60, 79, "60 to 79"),
    (40, 59, "40 to 59"),
    (0, 39, "Under 40"),
)


@dataclass(frozen=True)
class TeamReport:
    key: str
    title: str
    about: str
    header: list[str]
    rows: list[list[Any]]
    total: list[Any] | None = None  # a totals row, when adding up makes sense

    @property
    def sheet(self) -> list[list[Any]]:
        return self.rows + ([self.total] if self.total else [])


def _pct(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else ""


def _money(value: object) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def _failed(db: Session, batch_id: object) -> int:
    """Customers whose latest research failed (a failure later retried is not counted)."""
    latest = status_filter("failed")
    if latest is None:
        return 0
    return (
        db.scalar(
            select(func.count())
            .select_from(Customer)
            .where(Customer.batch_id == batch_id, Customer.status != "merged", latest)
        )
        or 0
    )


def calls_by_rep(db: Session, since: dt.datetime) -> TeamReport:
    outcomes = list(calls.OUTCOMES)
    counts: dict[Any, Counter[str]] = defaultdict(Counter)
    for user_id, outcome, n in db.execute(
        select(CallLog.user_id, CallLog.outcome, func.count())
        .where(CallLog.created_at >= since)
        .group_by(CallLog.user_id, CallLog.outcome)
    ).all():
        counts[user_id][outcome] += n
    names = user_labels(db)
    rows: list[list[Any]] = []
    for user_id, by in sorted(counts.items(), key=lambda kv: -sum(kv[1].values())):
        total = sum(by.values())
        spoke = sum(by[o] for o in SPOKE)
        name = names.get(user_id, "Removed user") if user_id else "Removed user"
        rows.append([name, total, *(by[o] for o in outcomes), _pct(spoke, total)])
    all_calls = sum(r[1] for r in rows)
    all_spoke = sum(sum(c[o] for o in SPOKE) for c in counts.values())
    total_row = (
        ["Everyone", all_calls, *(sum(c[o] for c in counts.values()) for o in outcomes),
         _pct(all_spoke, all_calls)]
        if rows else None
    )  # fmt: skip
    return TeamReport(
        "calls", "Calls by rep",
        "Every logged call by the person who logged it, by outcome. Reached counts Spoke with "
        "them and Meeting booked.",
        ["Rep", "Calls", *(calls.OUTCOMES[o].label for o in outcomes), "Reached"],
        rows, total_row,
    )  # fmt: skip


def research_by_list(db: Session, since: dt.datetime) -> TeamReport:
    rows: list[list[Any]] = []
    counts = [0, 0, 0, 0]  # customers, researched, ready, failed
    spent = [Decimal(0), Decimal(0)]  # in the period, in total
    for batch in db.scalars(select(ImportBatch).order_by(ImportBatch.created_at.desc())):
        customers = (
            db.scalar(
                select(func.count())
                .select_from(Customer)
                .where(Customer.batch_id == batch.id, Customer.status != "merged")
            )
            or 0
        )
        # Customers, not runs: a customer researched twice counts once (D81), under the list
        # it belongs to now (a re-upload moves customers, their runs keep the old list).
        researched = (
            db.scalar(
                select(func.count())
                .select_from(Customer)
                .where(
                    Customer.batch_id == batch.id,
                    Customer.status != "merged",
                    exists().where(
                        ResearchRun.customer_id == Customer.id, ResearchRun.status.in_(TERMINAL)
                    ),
                )
            )
            or 0
        )
        failed = _failed(db, batch.id)
        ready = (
            db.scalar(
                select(func.count())
                .select_from(Customer)
                .where(
                    Customer.batch_id == batch.id,
                    Customer.status != "merged",
                    exists().where(Report.customer_id == Customer.id),
                )
            )
            or 0
        )
        spent_all = _money(
            db.scalar(
                select(func.coalesce(func.sum(ResearchRun.cost_inr), 0)).where(
                    ResearchRun.batch_id == batch.id
                )
            )
            or 0
        )
        # Spend inside the period from the ledger, as the dashboard and budget count it (a
        # run reused by a refresh this week carries its whole lifetime cost in cost_inr).
        spent_now = _money(
            sum(
                (
                    Decimal(
                        db.scalar(
                            select(func.coalesce(func.sum(table.cost_inr), 0))
                            .join(ResearchRun, ResearchRun.id == table.run_id)
                            .where(ResearchRun.batch_id == batch.id, table.created_at >= since)
                        )
                        or 0
                    )
                    for table in (LLMCall, ProviderCall)
                ),
                Decimal(0),
            )
        )
        if not customers:
            continue
        per = (spent_all / researched).quantize(Decimal("0.01")) if researched else ""
        uploaded = (local(batch.created_at) or batch.created_at).date()  # as other pages show it
        rows.append([batch.file_name, uploaded, customers, researched, ready,
                     failed, spent_now, spent_all, per])  # fmt: skip
        for i, value in enumerate((customers, researched, ready, failed)):
            counts[i] += value
        spent[0] += spent_now
        spent[1] += spent_all
    average = (spent[1] / counts[1]).quantize(Decimal("0.01")) if counts[1] else ""
    total_row: list[Any] | None = (
        ["All lists", "", *counts, spent[0], spent[1], average] if rows else None
    )
    return TeamReport(
        "research", "Research by list",
        "Customers researched, briefings ready and failures for each list, with what research "
        "cost in this period and in total, in rupees.",
        ["List", "Uploaded", "Customers", "Researched", "Briefings ready", "Failed",
         "Spent in period (INR)", "Spent in total (INR)", "Per customer (INR)"],
        rows, total_row,
    )  # fmt: skip


def pipeline_by_fit(db: Session, since: dt.datetime) -> TeamReport:
    live = Customer.status != "merged"
    briefed = db.execute(
        select(Customer.id, Customer.priority_score).where(
            live, exists().where(Report.customer_id == Customer.id)
        )
    ).all()
    outcomes: dict[Any, set[str]] = defaultdict(set)
    for customer_id, outcome in db.execute(
        select(CallLog.customer_id, CallLog.outcome).where(CallLog.created_at >= since)
    ).all():
        outcomes[customer_id].add(outcome)
    rows: list[list[Any]] = []
    for low, high, label in FIT_BANDS:
        ids = [cid for cid, score in briefed if score is not None and low <= score <= high]
        called = [cid for cid in ids if outcomes.get(cid)]
        spoke = [cid for cid in called if outcomes[cid] & set(SPOKE)]
        meetings = [cid for cid in called if "meeting" in outcomes[cid]]
        rows.append([label, len(ids), len(called), len(spoke), len(meetings),
                     _pct(len(called), len(ids)), _pct(len(meetings), len(called))])  # fmt: skip
    totals = [sum(r[i] for r in rows) for i in range(1, 5)]
    total_row = ["All fits", *totals, _pct(totals[1], totals[0]), _pct(totals[3], totals[1])]
    return TeamReport(
        "pipeline", "Pipeline by fit",
        "Customers with a briefing, by fit score, and how many were called, reached and booked "
        "a meeting in this period. Shows whether the best fits get called first.",
        ["Fit", "With a briefing", "Called", "Reached", "Meetings", "Called share",
         "Meetings per called"],
        rows, total_row,
    )  # fmt: skip


BUILDERS = {"calls": calls_by_rep, "research": research_by_list, "pipeline": pipeline_by_fit}


def build(db: Session, days: int, *, now: dt.datetime | None = None) -> list[TeamReport]:
    since = (now or dt.datetime.now(dt.UTC)) - dt.timedelta(days=days)
    return [make(db, since) for make in BUILDERS.values()]
