"""Social profile accuracy (D73): profile addresses in every form sites use, trade-word handles,
and partner, event and press accounts kept out. Made-up companies and pages; no network."""

from types import SimpleNamespace

from app.social.discovery import Sighting, score_candidates
from app.social.urls import parse_profile
from app.social.verify import confirm_profile


def _seen(url: str, via: str = "placement", page: str = "https://lamden.test/") -> Sighting:
    ref = parse_profile(url)
    assert ref is not None, url
    return Sighting(ref, page, "home", via)  # pyright: ignore[reportArgumentType]


def test_profile_addresses_in_the_forms_sites_use() -> None:
    cases = {
        "https://www.facebook.com/pg/lamdenjewelers/about/": ("facebook", "lamdenjewelers"),
        "https://www.facebook.com/p/Lamden-Jewelers-61550276044764/": (
            "facebook",
            "id:61550276044764",
        ),
        "https://instagram.com/_u/lamdenjewelers": ("instagram", "lamdenjewelers"),
        "https://www.youtube.com/LamdenJewelers": ("youtube", "c/lamdenjewelers"),
    }
    for url, expected in cases.items():
        ref = parse_profile(url)
        assert ref is not None, url
        assert (ref.platform, ref.handle) == expected
    assert parse_profile("https://www.youtube.com/watch?v=abc") is None
    assert parse_profile("https://www.facebook.com/p/no-id-here/") is None


def test_an_event_or_partner_account_beside_the_companys_own_is_rejected() -> None:
    found = score_candidates(
        [
            _seen("https://www.instagram.com/lamdenjewelers/"),
            _seen("https://www.instagram.com/jckevents/"),
        ],
        company_key="lamden jewelers",
        domain="lamden.test",
    )
    by_handle = {c.ref.handle: c for c in found}
    assert by_handle["jckevents"].status == "rejected"
    assert by_handle["jckevents"].signals["unrelated_handle"] is True
    assert by_handle["lamdenjewelers"].status == "review"  # two handles: a person picks


def test_a_lone_profile_unlike_the_name_waits_for_a_person() -> None:
    [found] = score_candidates(
        [_seen("https://www.youtube.com/user/elanschannel", via="same_as")],
        company_key="harbour gems",
        domain="harbourgems.test",
    )
    assert found.status == "review"
    # Its link back to the site alone no longer accepts it at the profile check either.
    meta = SimpleNamespace(raw={"snippet": {"customUrl": "@elanschannel"}}, display_name="Elan",
                           external_url=None, bio="Videos by Elan. harbourgems.test")  # fmt: skip

    def free(*_: object) -> int:
        return 0

    def profile(_target: object) -> tuple[SimpleNamespace, None]:
        return meta, None

    adapter = SimpleNamespace(name="youtube:api", estimate_cost=free, profile=profile)
    checked = confirm_profile(
        [adapter],  # pyright: ignore[reportArgumentType]
        found.ref,  # pyright: ignore[reportArgumentType]
        score=found.score,
        names=("harbour gems",),
        site="https://harbourgems.test/",
    )
    assert checked is not None
    assert checked.signals["links_back"] is True
    assert checked.signals["unlike_name"] is True
    assert not checked.accepted


def test_a_handle_of_trade_words_alone_matches_nobody() -> None:
    [found] = score_candidates(
        [_seen("https://www.instagram.com/finejewelry/")],
        company_key="smith fine jewelry",
        domain="smithjewelry.test",
    )
    assert found.signals["handle_similarity"] == 0.0
    assert found.status != "accepted"


def test_the_companys_own_footer_profile_is_still_accepted() -> None:
    [found] = score_candidates(
        [_seen("https://www.instagram.com/lamdenjewelers/", via="same_as")],
        company_key="lamden jewelers",
        domain="lamden.test",
    )
    assert found.status == "accepted"
