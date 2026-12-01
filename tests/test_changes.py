"""Change detection between research snapshots (D115): meaningful changes only, rated by
sales relevance, and a missing source never blanks out what was known."""

from typing import Any

from app.research.changes import carry_forward, clean_url, detect, headline, same_text


def _snap(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "website": "https://acme-jewels.test/",
        "contacts": ["telephone: +1 512 555 0100"],
        "socials": {"instagram": "https://www.instagram.com/acme/"},
        "bios": {"instagram": "Bridal and fine jewellery in Austin since 1990"},
        "followers": {"instagram": 1200},
        "categories": ["Bridal", "Natural diamonds"],
        "business_types": ["Retail jeweller"],
        "sourcing": [],
        "store_count": 2,
        "price_range": {"low": 500, "typical": 2000, "high": 9000},
        "google": {"rating": 4.7, "count": 100},
        "launches": [{"url": "https://www.instagram.com/p/a/", "day": "2026-09-01"}],
        "description": "Acme Jewels is a family bridal jeweller in Austin.",
        "logo": {"hash": "ffff0000ffff0000"},
    }
    return {**base, **kw}


def test_noise_is_not_a_change() -> None:
    before = _snap()
    after = _snap(
        website="http://acme-jewels.test/?utm_source=x",  # same site, tracking and http
        socials={"instagram": "https://instagram.com/acme?igshid=abc"},
        bios={"instagram": "Bridal and fine jewellery in Austin, since 1990!"},
        followers={"instagram": 1250},  # under the threshold
        google={"rating": 4.8, "count": 104},
        description="Acme Jewels is a family-run bridal jeweller in Austin.",  # reworded
        logo={"hash": "ffff0000ffff0001"},  # one bit: the same logo re-saved
    )
    assert detect(before, after) == []


def test_real_changes_are_found_and_rated() -> None:
    before = _snap()
    after = _snap(
        website="https://acmejewels.test",
        categories=["Bridal", "Natural diamonds", "Lab-grown"],
        sourcing=["Their website has a loose diamond search."],
        store_count=3,
        launches=[{"url": "https://www.instagram.com/p/a/", "day": "2026-09-01"},
                  {"url": "https://www.instagram.com/p/b/", "day": "2026-11-20"}],
        socials={"instagram": "https://www.instagram.com/acme/",
                 "tiktok": "https://www.tiktok.com/@acme"},
        google={"rating": 4.1, "count": 160},
        logo={"hash": "0000ffff0000ffff"},
    )  # fmt: skip
    changes = detect(before, after)
    fields = [(c.field, c.kind, c.relevance) for c in changes]
    assert ("website", "changed", "high") in fields
    assert ("categories", "added", "high") in fields
    assert ("sourcing", "added", "high") in fields
    assert ("store_count", "changed", "high") in fields
    assert ("launches", "added", "high") in fields
    assert ("socials", "added", "medium") in fields
    assert ("google", "changed", "medium") in fields
    assert ("logo", "changed", "low") in fields
    assert [c.relevance for c in changes] == sorted(
        (c.relevance for c in changes), key=["high", "medium", "low"].index
    )
    launch = next(c for c in changes if c.field == "launches")
    assert [p["url"] for p in launch.after] == ["https://www.instagram.com/p/b/"]
    assert headline([c.as_dict() for c in changes]).endswith("high)")


def test_a_failed_source_keeps_the_last_good_values() -> None:
    before = _snap()
    after_blank = _snap(website=None, contacts=[], google={}, bios={}, followers={},
                        description=None, logo={})  # fmt: skip
    merged, stale = carry_forward(before, after_blank)
    assert merged["website"] == before["website"]
    assert merged["google"] == before["google"]
    assert merged["bios"] == before["bios"]
    assert set(stale) >= {"website", "contacts", "google", "bios", "logo", "description"}
    assert detect(before, merged) == []  # nothing reported as removed


def test_a_pass_that_read_nothing_is_not_a_removal() -> None:
    before = _snap(sourcing=["Their website has a loose diamond search."])
    nothing = _snap(categories=[], business_types=[], sourcing=[])
    merged, stale = carry_forward(before, nothing)
    assert set(stale) >= {"categories", "business_types", "sourcing"}
    assert detect(before, merged) == []
    # One item fewer is a real change: the site was read.
    merged, stale = carry_forward(before, _snap(categories=["Bridal"]))
    assert [(c.field, c.kind) for c in detect(before, merged)] == [("categories", "removed")]


def test_clean_url_and_same_text() -> None:
    assert clean_url("WWW.Acme.test/rings/?utm_medium=x&id=4#top") == "https://acme.test/rings?id=4"
    assert clean_url(None) is None
    assert same_text("Lab-grown bridal rings", "Bridal rings, lab grown")
    assert not same_text("Lab-grown bridal rings", "Watch repairs and batteries")
    assert headline([]) == "No changes"
