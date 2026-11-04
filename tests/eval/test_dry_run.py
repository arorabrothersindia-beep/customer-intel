"""The eval end to end on the template's three fake companies: fake web, search and model."""

import json
from pathlib import Path

import pytest

from tests.eval.dryrun import FakeModel, FakeSearch, FakeWeb, dry_settings, dry_tools
from tests.eval.golden import load_golden
from tests.eval.run import TEMPLATE, evaluate, main


def test_dry_run_scores_the_template(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--dry-run", "--out", str(tmp_path), "--label", "unit test"]) == 0

    [path] = tmp_path.glob("*-dry-unit-test.json")
    result = json.loads(path.read_text(encoding="utf-8"))
    summary = result["summary"]
    assert result["dry_run"] is True
    assert result["golden"]["companies"] == 3
    assert summary["website_accuracy"] == 1.0
    assert summary["social_precision"] == 1.0
    assert summary["social_recall"] == 0.75  # the YouTube channel is not on the site
    assert summary["fact_recall"] == pytest.approx(8 / 9)  # "sells watches" is not either
    assert summary["json_valid_rate"] == 0.8  # one truncated answer, retried on the fallback
    assert summary["claims_quoted_rate"] < 1  # the invented quote is caught
    assert summary["cost_inr_per_company"] > 0
    assert result["settings"]["llm_routes"]["extract"]["model"] == "claude-haiku-5-5"
    assert result["settings"]["llm_providers"] == ["fake"]
    assert "claim_list" not in result["companies"][0]  # claim text only with --keep-claims

    out = capsys.readouterr().out
    assert "website accuracy       100%" in out
    assert "fake-bellmont-bridal" in out


def test_compare_with_an_earlier_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--dry-run", "--out", str(tmp_path / "a")]) == 0
    [first] = (tmp_path / "a").glob("*.json")
    capsys.readouterr()
    assert main(["--dry-run", "--out", str(tmp_path / "b"), "--compare", str(first)]) == 0
    out = capsys.readouterr().out
    assert "Compared with" in out
    # The same fakes give the same scores; only timings may move between the two runs.
    worse = [line.split()[0] for line in out.splitlines() if line.endswith("WORSE")]
    assert not set(worse) - {"seconds_per_company", "seconds_max", "llm_ms_per_call"}
    assert "website_accuracy" in out


def test_real_run_needs_eval_switch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("EVAL", raising=False)
    assert main(["--out", str(tmp_path)]) == 2
    assert not list(tmp_path.iterdir())


def test_dry_run_stays_off_the_network() -> None:
    settings = dry_settings()
    tools = dry_tools(settings)
    runs = evaluate(load_golden(TEMPLATE), tools, settings, progress=False)

    assert isinstance(tools.fetcher, FakeWeb)
    assert isinstance(tools.search, FakeSearch)
    assert tools.llm is not None
    assert isinstance(tools.llm.provider, FakeModel)
    # Aurora is settled by its email domain; the other two need a search, and Cobalt, which
    # the first search cannot place, a second one without the trade words (D73).
    assert len(tools.search.queries) == 3
    assert tools.search.queries[-1] == "cobalt finch Hong Kong HK"
    assert all(".test" in u or "instagram" in u or "facebook" in u for u in tools.fetcher.fetched)
    assert [r.outcome for r in runs] == ["confirmed", "confirmed", "missing"]
    assert runs[1].social_review == ["https://www.instagram.com/jckmagazine/"]  # press mention
    assert "https://www.instagram.com/pixelforge.studio/" not in runs[0].social  # designer credit
