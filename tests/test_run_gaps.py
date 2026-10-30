"""A re-run replaces a step's gaps instead of piling them up (Finn's run kept "Pitch failed"
next to a pitch that a later pass had written)."""

from app.models import ResearchRun
from app.research.queue import _forget_gaps_after, _set_step_gaps  # pyright: ignore[reportPrivateUsage]


def test_a_step_replaces_its_own_gaps() -> None:
    run = ResearchRun(gaps={})
    _set_step_gaps(run, "social", ["Instagram: no data source", "Instagram: no data source"])
    _set_step_gaps(run, "report", ["Pitch failed"])
    assert run.gaps["items"] == ["Instagram: no data source", "Pitch failed"]

    _set_step_gaps(run, "report", [])  # the pitch worked this time
    assert run.gaps["items"] == ["Instagram: no data source"]


def test_a_new_pass_forgets_what_the_redone_steps_said() -> None:
    run = ResearchRun(gaps={})
    _set_step_gaps(run, "website", ["Website found by search"])
    _set_step_gaps(run, "social", ["Facebook: no data source"])
    _set_step_gaps(run, "report", ["Pitch failed"])

    _forget_gaps_after(run, "analyze")  # "rewrite the pitch" redoes report and priority

    assert run.gaps["items"] == ["Website found by search", "Facebook: no data source"]


def test_gaps_from_before_this_change_are_dropped_on_a_new_pass() -> None:
    run = ResearchRun(gaps={"items": ["Pitch failed", "Pitch failed"]})
    _forget_gaps_after(run, "analyze")
    assert run.gaps == {}
