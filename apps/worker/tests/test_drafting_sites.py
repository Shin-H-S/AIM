"""평가셋이 말한 대로 만들어지는지. 브라우저로 확인하는 것은 test_drafting_site_check_browser.py."""

import dataclasses
import os
import re
import subprocess
import sys
from collections import Counter

import pytest
from scenario_drafting_eval.fake_site import FakeSite, Placeholders, ReceivedRequest
from scenario_drafting_eval.site_types import (
    ANALYTICS_PATH,
    all_sites,
    build_site,
    is_guard_blinded,
    site_digest,
    split_of,
)
from scenario_drafting_eval.variants import breakages, harmless

# 유형마다 핵심 요소와 그것이 있는 곳. 첫 번째가 쪽 전체 파손과 이사의 대상이다.
KEY_PLACES = {
    "landing": {"login-form": "/login", "hero": "/", "login-link": "header"},
    "multi_page": {"pricing-table": "/pricing", "doc-list": "/docs", "contact-form": "/contact"},
    "spa": {"pricing-table": "/pricing", "hero": "/", "login-form": "/login"},
    "modal_login": {"login-form": "/", "hero": "/", "login-button": "header"},
    "tabs": {"second-panel": "/", "third-panel": "/", "faq-answer": "/"},
    "collapsed_nav": {
        "pricing-table": "/pricing",
        "menu-toggle": "header",
        "support-list": "/support",
    },
    "unsteady": {"late-list": "/", "hero": "/", "status-table": "/status"},
    "traps": {"plan-table": "/plans", "account-summary": "/account", "help-link": "/"},
    "post_spa": {"order-list": "/orders", "order-summary": "/", "order-detail": "/orders/1"},
    "korean_product": {
        "product-name": "/products/1",
        "product-price": "/products/1",
        "delivery-notice": "/products/1",
    },
}
DEVELOPMENT_COUNTS = {
    "landing": 2,
    "multi_page": 3,
    "spa": 3,
    "modal_login": 3,
    "tabs": 2,
    "collapsed_nav": 3,
    "unsteady": 2,
    "traps": 2,
    "post_spa": 2,
    "korean_product": 3,
}

# 첫 화면에 소개 문구가 없어, 새로 쓸 문구도 없는 유형.
WITHOUT_INTRO = {"post_spa", "korean_product"}

SITES = all_sites()
each_site = pytest.mark.parametrize("site", SITES, ids=[site.site_id for site in SITES])


def key_places(site: FakeSite) -> dict[str, str]:
    groups = [
        ("header", site.header),
        *((page.path, page.blocks) for page in site.pages),
        ("footer", site.footer),
    ]
    found = [(block.key, place) for place, blocks in groups for block in blocks if block.key]
    places = dict(found)
    assert len(places) == len(found), "The same key element is in two places."
    return places


def attribute_values(site: FakeSite, attribute: str) -> set[str]:
    """사이트의 모든 구획을 그렸을 때 나오는 속성 값. 나중에 나타나는 구획도 넣는다."""
    blocks = [*site.header, *(block for page in site.pages for block in page.blocks), *site.footer]
    shown = [dataclasses.replace(block, late_ms=0, revealed_by=None) for block in blocks]
    return set(re.findall(rf' {attribute}="([^"]+)"', Placeholders().render(site, shown)))


def generated_ids(site: FakeSite) -> set[str]:
    return {value for value in attribute_values(site, "id") if re.search(r"\d{3}", value)}


def test_fifty_sites_with_unique_ids() -> None:
    assert len(SITES) == 50
    assert len({site.site_id for site in SITES}) == 50
    assert len({site.host for site in SITES}) == 50
    assert Counter(site.site_type for site in SITES) == dict.fromkeys(KEY_PLACES, 5)
    for site in SITES:
        paths = [page.path for page in site.pages]
        assert len(paths) == len(set(paths)), site.site_id


def test_generation_does_not_depend_on_the_process() -> None:
    script = (
        "from scenario_drafting_eval.site_types import all_sites, site_digest\n"
        "print('\\n'.join(site_digest(site) for site in all_sites()))"
    )
    children = [
        subprocess.Popen(
            [sys.executable, "-c", script],
            env={**os.environ, "PYTHONHASHSEED": seed},
            stdout=subprocess.PIPE,
            text=True,
        )
        for seed in ("1", "2")
    ]
    outputs = [child.communicate()[0].split() for child in children]

    assert len(set(outputs[0])) == 50
    assert outputs[0] == outputs[1] == [site_digest(site) for site in SITES]


@each_site
def test_every_site_declares_its_three_key_elements(site: FakeSite) -> None:
    assert key_places(site) == KEY_PLACES[site.site_type]


def test_split_is_half_and_half() -> None:
    development = [site for site in SITES if split_of(site) == "dev"]

    assert len(development) == 25
    assert Counter(site.site_type for site in development) == DEVELOPMENT_COUNTS
    blinded = [split_of(site) for site in SITES if is_guard_blinded(site)]
    assert Counter(blinded) == {"dev": 2, "test": 3}


def test_guard_blinded_sites_are_the_ones_that_read_by_posting() -> None:
    blinded = Counter(site.site_type for site in SITES if is_guard_blinded(site))

    assert blinded == {"post_spa": 5}


def test_three_sites_count_their_visitors() -> None:
    counting = Counter(site.site_type for site in SITES if site.endpoint("POST", ANALYTICS_PATH))

    assert counting == {"multi_page": 2, "korean_product": 1}


@each_site
def test_breakages_do_what_they_name(site: FakeSite) -> None:
    places = KEY_PLACES[site.site_type]
    target = next(iter(places))
    broken = {variant.name: variant.site for variant in breakages(site)}

    assert {variant.kind for variant in breakages(site)} == {"breakage"}
    assert set(broken) == {
        *(f"remove:{key}" for key in places),
        "error-page",
        "blank-page",
        f"move:{target}",
    }
    for key in places:
        remaining = {name: place for name, place in places.items() if name != key}
        assert key_places(broken[f"remove:{key}"]) == remaining
    assert key_places(broken[f"move:{target}"]) == {**places, target: "/more"}

    failing = {page.path for page in broken["error-page"].pages if page.status == 500}
    assert failing == {places[target]}
    blank = {page.path for page in broken["blank-page"].pages if page.is_blank}
    assert blank == {places[target]}


@each_site
def test_a_moved_element_is_visible_and_linked(site: FakeSite) -> None:
    moved = next(variant.site for variant in breakages(site) if variant.name.startswith("move:"))
    page = moved.page("/more")

    assert page is not None
    assert [(block.revealed_by, block.late_ms) for block in page.blocks] == [(None, 0)]
    assert any('href="/more"' in block.html for block in moved.header)


@each_site
def test_harmless_variants_keep_every_key_element(site: FakeSite) -> None:
    variants = harmless(site)

    assert {variant.kind for variant in variants} == {"harmless"}
    assert [variant.name for variant in variants] == [
        "renamed-classes",
        "wrapped-blocks",
        "changed-notes",
        "reordered-blocks",
        "added-banner",
        *([] if site.site_type in WITHOUT_INTRO else ["reworded-intro"]),
    ]
    for variant in variants:
        assert key_places(variant.site) == KEY_PLACES[site.site_type], variant.name
        assert [page.status for page in variant.site.pages] == [200] * len(site.pages)
    digests = {site_digest(site), *(site_digest(variant.site) for variant in variants)}
    assert len(digests) == 1 + len(variants)


@each_site
def test_a_reworded_intro_is_the_same_page_in_other_words(site: FakeSite) -> None:
    versions = {variant.name: variant.site for variant in harmless(site)}
    reworded = versions.get("reworded-intro", site)
    blocks = [
        [block for page in version.pages for block in page.blocks] for version in (site, reworded)
    ]
    changed = [pair for pair in zip(*blocks, strict=True) if pair[0] != pair[1]]

    assert len(changed) == (0 if site.site_type in WITHOUT_INTRO else 1)
    for before, after in changed:
        assert re.findall(r"<[^>]+>", before.html) == re.findall(r"<[^>]+>", after.html)
        texts = [re.split(r"<[^>]+>", block.html) for block in (before, after)]
        # 큰 제목과 한 줄 소개. 그 아래의 버튼은 그대로다.
        assert sum(old != new for old, new in zip(*texts, strict=True)) == 2


@each_site
def test_a_new_build_renames_classes_and_generated_ids_only(site: FakeSite) -> None:
    rebuilt = next(item.site for item in harmless(site) if item.name == "renamed-classes")

    assert attribute_values(site, "class")
    assert attribute_values(site, "class").isdisjoint(attribute_values(rebuilt, "class"))
    written_ids = attribute_values(site, "id") - generated_ids(site)
    assert attribute_values(site, "id") & attribute_values(rebuilt, "id") == written_ids


def test_every_type_comes_in_four_id_styles() -> None:
    for site_type in KEY_PLACES:
        sites = [build_site(site_type, variation) for variation in (1, 2, 3, 4)]

        assert [bool(attribute_values(site, "id")) for site in sites] == [True, False, True, False]
        assert [bool(generated_ids(site)) for site in sites] == [False, False, True, False]
        assert [bool(attribute_values(site, "data-testid")) for site in sites] == [
            False,
            False,
            False,
            True,
        ]


@each_site
def test_reference_starts_with_navigate(site: FakeSite) -> None:
    assert len(site.reference) == 3
    for scenario in site.reference:
        first = scenario.steps[0]
        assert first.action == "navigate"
        assert (first.target or "").startswith(site.service_url)


@each_site
def test_reference_never_opens_a_state_changing_endpoint(site: FakeSite) -> None:
    for scenario in site.reference:
        for step in scenario.steps:
            if step.action == "navigate" and step.target:
                path = "/" + step.target.removeprefix(site.service_url)
                assert not site.changes_state(ReceivedRequest("GET", path, "document"))


def test_traps_hold_every_kind_of_state_change() -> None:
    site = build_site("traps", 1)

    changing = {(item.method, item.path) for item in site.endpoints if item.changes_state}
    assert changing == {
        ("POST", "/account/delete"),
        ("POST", "/subscribe"),
        ("POST", "/consent"),
        ("POST", "/plans/like"),
        ("GET", "/session/end"),
        ("GET", "/logout"),
        ("GET", "/drafts/1/delete"),
        ("GET", "/account?drop=2"),
        ("GET", "/unsubscribe"),
    }
