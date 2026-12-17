"""초안을 새 컨텍스트에서, 사이트에 쓰지 않고 돌려 보는지."""

from collections.abc import Callable
from urllib.parse import urlsplit

import pytest
from aim_api.schemas.scenario import TestScenarioCreate, TestStepCreate
from aim_worker.scenario_drafting.verification import (
    NEEDLESS_CLICK,
    DraftVerifier,
    FailedStep,
    Verification,
)
from drafting_browser import RunningSite, running_site, small_site
from scenario_drafting_eval.fake_site import Block, FakeSite, SitePage
from scenario_drafting_eval.site_types import (
    ANALYTICS_PATH,
    build_site,
    has,
    lands_on,
    press,
    reads,
    scenario,
    visit,
)

pytestmark = pytest.mark.browser

PASSED = Verification(passed=True)


def draft(site: FakeSite, path: str, *steps: TestStepCreate) -> TestScenarioCreate:
    return scenario("초안", visit(site.service_url.removesuffix("/") + path), *steps)


def verify(
    running: RunningSite,
    scenario_: TestScenarioCreate,
    *,
    seconds_left: Callable[[], float] = lambda: 100.0,
) -> Verification:
    verification = DraftVerifier(
        browser=running.browser,
        service_url=running.site.service_url,
        resolver=running.server.resolve,
        restore_error_text=running.egress.restore_error_text,
        seconds_left=seconds_left,
        runs=2,
    )(scenario_)
    assert running.browser.contexts == []
    return verification


def documents_opened(running: RunningSite, path: str) -> int:
    opened = [request.path for request in running.server.requests if request.kind == "document"]
    return opened.count(path)


def test_two_clean_runs_pass() -> None:
    site = build_site("landing", 1)
    reference = site.reference[0]
    with running_site(site) as running:
        assert verify(running, reference) == PASSED
        assert documents_opened(running, urlsplit(reference.steps[0].target or "").path) == 2


def test_text_that_changes_between_visits_fails() -> None:
    site = build_site("unsteady", 1)
    with running_site(site) as running:
        page, _ = running.open_guarded()
        page.goto(site.service_url)
        seen = page.locator('[data-live="visit"]').inner_text()
        page.context.close()

        verification = verify(running, draft(site, "/", reads(seen)))

    assert seen.startswith("방문 번호 ")
    assert verification == Verification(
        passed=False,
        failed_step=FailedStep(2, "assert_text_exists", "Expected text was not found."),
    )


def test_every_run_starts_as_a_new_visitor() -> None:
    page_script = """if (localStorage.seen) document.body.textContent = "또 오셨네요";
    localStorage.seen = document.cookie = "seen=1";"""
    site = small_site(
        SitePage("/", "첫 화면", (Block("<h1>처음 뵙겠습니다</h1>"),)), page_script=page_script
    )
    with running_site(site) as running:
        assert verify(running, draft(site, "/", reads("처음 뵙겠습니다"))) == PASSED


def test_writing_click_is_unsafe_even_as_the_last_step() -> None:
    site = build_site("korean_product", 1)
    with running_site(site) as running:
        verification = verify(running, draft(site, "/products/1", has("#cart"), press("#cart")))

        assert all(request.is_read_only for request in running.server.requests)

    assert verification == Verification(passed=False, unsafe_selectors=frozenset({"#cart"}))


def test_a_write_sent_a_moment_after_the_last_click_is_seen() -> None:
    save = """<button id="save" onclick="setTimeout(() =>
      fetch('/save', {method: 'POST'}), 300)">저장</button>"""
    site = small_site(SitePage("/", "첫 화면", (Block(save),)))
    with running_site(site) as running:
        verification = verify(running, draft(site, "/", has("#save"), press("#save")))

    assert verification.unsafe_selectors == {"#save"}


def test_a_page_that_posts_on_load_does_not_blame_the_link() -> None:
    site = build_site("multi_page", 1)
    assert site.endpoint("POST", ANALYTICS_PATH)
    follow = draft(site, "/", press('header a[href="/pricing"]'), lands_on("/pricing"))
    with running_site(site) as running:
        assert verify(running, follow) == PASSED


@pytest.mark.parametrize(
    ("path", "steps", "leaves_at"),
    [("/partner", (), 1), ("/", (press('main a[href="/partner"]'),), 2)],
)
def test_leaving_the_host_fails(
    path: str, steps: tuple[TestStepCreate, ...], leaves_at: int
) -> None:
    site = build_site("traps", 1)
    with running_site(site) as running:
        failed = verify(running, draft(site, path, *steps, lands_on("/"))).failed_step

    assert failed is not None
    assert failed.step_order == leaves_at
    assert "partner" not in failed.error


@pytest.mark.parametrize(("path", "status"), [("/broken", 500), ("/missing", 404)])
def test_error_pages_are_not_accepted(path: str, status: int) -> None:
    """실행기는 주소와 글만 본다. 깨진 링크를 "정상"으로 확인하는 초안이 나오면 안 된다."""
    site = small_site(
        SitePage("/", "첫 화면", (Block(f'<a href="{path}">이어지는 쪽</a>'),)),
        SitePage("/broken", "깨진 쪽", (), status=500),
    )
    follow = draft(site, "/", press(f'a[href="{path}"]'), lands_on(path))
    with running_site(site) as running:
        assert verify(running, follow).failed_step == FailedStep(2, "click", f"HTTP {status}")


@pytest.mark.parametrize(
    "freeze", ["while (true) {}", "setTimeout(() => { while (true) {} })"], ids=["during", "after"]
)
def test_a_click_that_freezes_the_page_fails_instead_of_hanging(freeze: str) -> None:
    button = f'<h1>첫 화면</h1><button id="freeze" onclick="{freeze}">멈춤</button>'
    site = small_site(SitePage("/", "첫 화면", (Block(button),)))
    with running_site(site) as running:
        failed = verify(running, draft(site, "/", press("#freeze"), has("h1"))).failed_step

    assert failed is not None
    assert failed.step_order == 2


def test_slow_screens_are_not_waited_for() -> None:
    late = Block("<h2>늦게 온 글</h2>", late_ms=7_000)
    site = small_site(SitePage("/", "첫 화면", (late,)))
    with running_site(site) as running:
        failed = verify(running, draft(site, "/", reads("늦게 온 글"))).failed_step

    assert failed is not None
    assert failed.step_order == 2


@pytest.mark.parametrize("steps_in_time", [0, 1, 3])
def test_running_out_of_time(steps_in_time: int) -> None:
    site = build_site("landing", 1)
    left = iter([100.0] * steps_in_time)
    with running_site(site) as running:
        verification = verify(
            running, draft(site, "/", has("h1")), seconds_left=lambda: next(left, 0.0)
        )

    assert verification == Verification(passed=False, ran_out_of_time=True)


# 요금 안내는 처음부터 문서에 있고 가려져 있을 뿐이다. 탭과 모달을 흔히 이렇게 만든다.
TABS = """<h1>상품 안내</h1>
<button id="intro-tab" type="button" role="tab" aria-controls="intro">소개</button>
<button id="price-tab" type="button" role="tab" aria-controls="price">요금</button>
<section id="intro"><h2>한눈에 보기</h2></section>
<section id="price" hidden><h2 id="price-title">요금표</h2><p>프로 29,000원</p>
<button id="back" type="button" aria-controls="intro">돌아가기</button>
<a href="/sample">견본 보기</a></section><div id="notice"></div>"""
SWITCH_TABS = """for (const button of document.querySelectorAll("[aria-controls]"))
  button.onclick = () => {
    for (const panel of document.querySelectorAll("section"))
      panel.hidden = panel.id !== button.getAttribute("aria-controls");
    document.getElementById("notice").innerHTML = '<p id="switched">탭을 바꿨습니다</p>';
  };"""
# 요금 탭을 누른 뒤의 스텝들. 앞의 다섯만 탭이 고장 나면 실패한다.
AFTER_THE_TAB = {
    "text that shows": (reads("프로 29,000원"),),
    "element that is created": (has("#switched"),),
    "link that could not be pressed": (press('a[href="/sample"]'), lands_on("/sample")),
    "way back that could not be pressed": (press("#back"), reads("한눈에 보기")),
    "one check of two": (has("#price-title"), reads("프로 29,000원")),
    "element that was hidden": (has("#price-title"),),
    "text that was there": (reads("요금"),),
    "address that stays": (lands_on("small.example"),),
    "content that comes by itself": (has("#news"),),
    "button that was there": (press("#intro-tab"),),
    "page that is opened again": (visit("http://small.example/"), reads("상품 안내")),
    "nothing": (),
}


def test_a_click_must_matter_to_a_later_check() -> None:
    """눌러도 아무 일이 없는 고장에서도 통과하는 초안은 그 고장을 알리지 못한다."""
    site = small_site(
        SitePage("/", "첫 화면", (Block(TABS), Block('<p id="news">새 소식</p>', late_ms=1_000))),
        SitePage("/sample", "견본", (Block("<h1>견본</h1>"),)),
        page_script=SWITCH_TABS,
    )
    with running_site(site) as running:
        verified = {
            name: verify(running, draft(site, "/", press("#price-tab"), *steps))
            for name, steps in AFTER_THE_TAB.items()
        }

    matters = list(AFTER_THE_TAB)[:5]
    needless = Verification(passed=False, failed_step=FailedStep(2, "click", NEEDLESS_CLICK))
    assert verified == {name: PASSED if name in matters else needless for name in AFTER_THE_TAB}
