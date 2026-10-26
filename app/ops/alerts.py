"""Alert rules, evaluated by the worker every minute across all tenants.

A rule fires on repeated failures inside `alert_window_minutes`; with the worker checking
every 60 s, a problem is alerted within about two minutes (PRD: within five). An alert
stays open (one notification) until a check finds the condition gone, then it resolves.
"""

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Alert, IntegrityCheck, LLMCall, ProviderCall, RunStep

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Firing:
    key: str
    message: str
    details: dict[str, Any]


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def check_rules(db: Session, settings: Settings, now: dt.datetime) -> list[Firing]:
    """Conditions firing now. `db` is a system session: it counts across tenants."""
    since = now - dt.timedelta(minutes=settings.alert_window_minutes)
    minimum, ratio = settings.alert_min_failures, settings.alert_error_ratio
    firing: list[Firing] = []

    provider_errors = func.count().filter(ProviderCall.status != "ok")
    for platform, adapter, calls, errors in db.execute(
        select(ProviderCall.platform, ProviderCall.adapter, func.count(), provider_errors)
        .where(ProviderCall.created_at >= since)
        .group_by(ProviderCall.platform, ProviderCall.adapter)
        .execution_options(all_tenants=True)
    ).all():
        if errors >= minimum and errors / calls >= ratio:
            firing.append(
                Firing(
                    f"provider:{platform}:{adapter}",
                    f"Source {adapter} failing for {platform}: {errors} of {calls} calls "
                    f"in {settings.alert_window_minutes} min",
                    {"calls": calls, "errors": errors},
                )
            )

    model_errors = func.count().filter(LLMCall.status == "error")
    for model, calls, errors in db.execute(
        select(LLMCall.model, func.count(), model_errors)
        .where(LLMCall.created_at >= since)
        .group_by(LLMCall.model)
        .execution_options(all_tenants=True)
    ).all():
        if errors >= minimum and errors / calls >= ratio:
            firing.append(
                Firing(
                    f"llm:{model}",
                    f"Model {model} failing: {errors} of {calls} calls "
                    f"in {settings.alert_window_minutes} min",
                    {"calls": calls, "errors": errors},
                )
            )

    for step, failed in db.execute(
        select(RunStep.step, func.count())
        .where(RunStep.outcome == "failed", RunStep.started_at >= since)
        .group_by(RunStep.step)
        .execution_options(all_tenants=True)
    ).all():
        if failed >= minimum:
            firing.append(
                Firing(
                    f"step:{step}",
                    f"Pipeline step {step} failed {failed} times "
                    f"in {settings.alert_window_minutes} min",
                    {"failed": failed},
                )
            )
    # SI-4: any second-source mismatch in the last day is worth a look.
    for adapter, mismatches in db.execute(
        select(IntegrityCheck.primary_adapter, func.count())
        .where(
            IntegrityCheck.kind == "second_source",
            IntegrityCheck.outcome == "mismatch",
            IntegrityCheck.checked_at >= now - dt.timedelta(days=1),
        )
        .group_by(IntegrityCheck.primary_adapter)
        .execution_options(all_tenants=True)
    ).all():
        firing.append(
            Firing(
                f"integrity:{adapter}",
                f"Second-source audit disagrees with {adapter} on {mismatches} "
                "account(s) in 24 h; check the Health page",
                {"mismatches": mismatches},
            )
        )
    return firing


def evaluate(db: Session, settings: Settings, *, notify: bool = True) -> list[Alert]:
    """Open, refresh and resolve alerts. Returns alerts that changed state (for tests)."""
    now = _now()
    firing = {f.key: f for f in check_rules(db, settings, now)}
    open_alerts = {a.key: a for a in db.scalars(select(Alert).where(Alert.resolved_at.is_(None)))}
    changed: list[Alert] = []
    for key, f in firing.items():
        alert = open_alerts.get(key)
        if alert is None:
            alert = Alert(
                key=key,
                message=f.message,
                details=f.details,
                first_seen_at=now,
                last_seen_at=now,
            )
            db.add(alert)
            changed.append(alert)
        else:
            alert.message, alert.details, alert.last_seen_at = f.message, f.details, now
    for key, alert in open_alerts.items():
        if key not in firing:
            alert.resolved_at = now
            changed.append(alert)
    db.commit()
    for alert in changed:
        resolved = alert.resolved_at is not None
        log.log(
            logging.INFO if resolved else logging.ERROR,
            "alert %s: %s",
            "resolved" if resolved else "OPEN",
            alert.message,
        )
        if notify and _post(settings, alert):
            alert.notified_at = now
    db.commit()
    return changed


def _post(settings: Settings, alert: Alert) -> bool:
    if settings.alert_webhook_url is None:
        return False
    prefix = "Resolved" if alert.resolved_at else "ALERT"
    try:
        response = httpx.post(
            settings.alert_webhook_url.get_secret_value(),
            json={"text": f"[Customer Intelligence] {prefix}: {alert.message}"},
            timeout=5.0,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("alert webhook failed: %s", type(exc).__name__)
        return False
    return True
