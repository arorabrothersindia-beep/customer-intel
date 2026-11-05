"""Help tips (D87): every tipped element has words, the words follow the house rules, and the
pages people use carry them."""

import re
from pathlib import Path

import pytest

from app.web.help import HELP, help_tip
from tests.factories import seed_tenant
from tests.test_calls import briefed, signed_in

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"
USE = re.compile(r"""help_tip\(\s*["']([a-z0-9_.]+)["']\s*[,)]""")
# A key built in a loop, e.g. help_tip("reports." ~ r.key): every HELP key with that prefix counts.
BUILT = re.compile(r"""help_tip\(\s*["']([a-z0-9_.]+)["']\s*~""")
# A key handed to a macro that calls help_tip itself, as the sidebar's item() takes one.
PASSED = re.compile(r"""["']([a-z0-9_]+\.[a-z0-9_]+)["']""")


def _used_keys() -> dict[str, list[str]]:
    used: dict[str, list[str]] = {}
    for path in sorted(TEMPLATES.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        for key in USE.findall(text):
            used.setdefault(key, []).append(path.name)
        for key in set(PASSED.findall(text)) & set(HELP):
            used.setdefault(key, []).append(path.name)
        for prefix in BUILT.findall(text):
            built = [key for key in HELP if key.startswith(prefix)]
            assert built, f"{path.name}: no tips start with {prefix!r}"
            for key in built:
                used.setdefault(key, []).append(path.name)
    return used


def test_every_tip_in_a_template_has_words_and_no_words_go_unused() -> None:
    used = _used_keys()
    assert used, "no template uses help_tip"
    assert sorted(set(used) - set(HELP)) == []  # a typo fails here, not on a live page
    assert sorted(set(HELP) - set(used)) == []  # copy for something no page shows any more


def test_tips_read_alike() -> None:
    for key, (title, body) in HELP.items():
        assert re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", key), key
        assert 1 <= len(title.split()) <= 5, f"{key}: title should name the thing in a few words"
        assert title[0].isupper(), key
        assert not title.endswith("."), key
        assert 20 <= len(body) <= 240, f"{key}: {len(body)} characters"
        assert body.endswith((".", ")")), key
        assert "click here" not in body.lower(), key
        assert "  " not in body, key


def test_attributes_are_escaped_and_a_wrong_key_or_side_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(HELP, "test.quote", ('Say "hi"', "Use <b> & then 'go'."))
    html = str(help_tip("test.quote", place="right"))
    assert 'data-help-title="Say &#34;hi&#34;"' in html
    assert 'data-help="Use &lt;b&gt; &amp; then &#39;go&#39;."' in html
    assert 'data-help-place="right"' in html
    with pytest.raises(KeyError):
        help_tip("test.missing")
    with pytest.raises(ValueError, match="place must be"):
        help_tip("test.quote", place="left")


@pytest.mark.usefixtures("db_clean")
def test_the_pages_people_use_carry_tips_and_the_switch_to_turn_them_off() -> None:
    seed = seed_tenant("Tips Co", "tips-admin@example.com")
    customer_id = briefed(seed, 1)[0]
    client = signed_in(seed.admin_email)
    pages = [
        "/dashboard", "/queue", "/batches", "/customers", f"/customers/{customer_id}/brief",
        "/review/websites", "/reports", "/admin/users", "/admin/settings", "/admin/privacy",
        "/admin/product-profile", "/admin/health", "/admin/quality", "/admin/costs",
        "/account/password",
    ]  # fmt: skip
    for path in pages:
        page = client.get(path)
        assert page.status_code == 200, path
        assert page.text.count("data-help=") >= 1, f"{path} has no help tips"
        assert "help.js" in page.text, path
    assert "data-help-toggle" in client.get("/dashboard").text
