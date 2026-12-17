"""사이트 유형 10가지와 유형마다 다섯 변주.

유형은 구조를, 변주는 겉모습(id·클래스·문구·순서)을 정한다. 같은 유형과 번호는 언제나 같은
사이트다. 핵심 요소마다 그것을 확인하는 기준 시나리오가 하나씩 있고, check_sites가 이
시나리오로 평가셋 자체를 검사한다.
"""

import dataclasses
import hashlib
import json
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from aim_api.schemas.scenario import TestScenarioCreate, TestStepAction, TestStepCreate
from pydantic import BaseModel

from scenario_drafting_eval.fake_site import Block, Endpoint, FakeSite, SitePage

VARIATIONS = 5
ID_STYLES = ("plain", "none", "generated", "test_id")
ANALYTICS_PATH = "/collect"
PARTNER_HOST = "partner.example"

NAMES = ("구름판", "노을판", "모래판", "바람판", "숲길판", "여울판")
HEADLINES = (
    "언제나 켜져 있는 모니터링",
    "배포한 다음 날에도 편안하게",
    "느려지기 전에 먼저 알려 드립니다",
    "작은 팀을 위한 품질 지킴이",
    "고객보다 먼저 장애를 발견하세요",
    "하루 한 번 서비스 건강 검진",
)
TAGLINES = (
    "주소만 등록하면 바로 시작할 수 있습니다.",
    "설치할 것은 없습니다. 오늘 바로 확인해 보세요.",
    "필요한 신호만 골라 보여 드립니다.",
    "지난 결과와 견주어 달라진 점을 짚어 드립니다.",
)
# 소개 문구를 새로 쓴 사이트의 큰 제목과 한 줄 소개.
NEW_HEADLINE = "새 계절, 새 마음으로 시작합니다"
NEW_TAGLINE = "더 쉬워진 화면을 만나 보세요."
FEATURES = (
    "다섯 지역에서 응답 시간을 잽니다",
    "인증서가 끝나는 날을 미리 알려 드립니다",
    "화면 속도를 날마다 기록합니다",
    "팀 메신저로 소식을 보냅니다",
    "지난 달 기록을 한 장으로 묶어 드립니다",
    "점검 시간에는 알림을 쉬게 합니다",
)
NOTES = (
    "운영 소식은 매주 월요일에 올라옵니다.",
    "화면 구성은 조금씩 달라질 수 있습니다.",
    "사내 워크숍 후기를 글로 정리하고 있습니다.",
    "새로 합류한 동료를 소개하는 글을 준비하고 있습니다.",
    "사무실을 옮겼습니다. 놀러 오세요.",
)
GREETINGS = (
    "다시 만나서 반갑습니다",
    "계정으로 들어오세요",
    "어서 오세요, 기다렸습니다",
    "이메일로 계속하기",
)
PLANS = (
    (("스타터", "9,900원"), ("프로", "29,000원"), ("팀", "79,000원")),
    (("베이직", "12,000원"), ("플러스", "34,000원"), ("맥스", "88,000원")),
    (("씨앗", "5,000원"), ("새싹", "17,000원"), ("나무", "52,000원")),
    (("혼자", "7,700원"), ("둘이서", "15,400원"), ("여럿이", "61,000원")),
)
DOCUMENTS = (
    "첫 점검 만들기",
    "알림 받을 곳 정하기",
    "도메인 인증하기",
    "웹훅 연결하기",
    "보고서 읽는 법",
    "점검 시간 예약하기",
)
SUPPORT_TOPICS = (
    "알림이 오지 않을 때",
    "인증서 경고가 뜰 때",
    "점검이 늦게 끝날 때",
    "주소를 바꾸고 싶을 때",
    "팀원을 초대하는 방법",
)
TABS = (
    ("개요", "기능", "비교"),
    ("소개", "사용법", "지원 범위"),
    ("한눈에", "자세히", "달라진 점"),
)
PANELS = (
    "점검 주기를 분 단위로 고를 수 있습니다",
    "휴대전화에서도 같은 화면을 봅니다",
    "기록은 열세 달 동안 보관합니다",
    "팀원마다 볼 수 있는 화면을 나눌 수 있습니다",
    "결과를 표로 내려받아 견주어 볼 수 있습니다",
)
QUESTIONS = (
    ("얼마나 자주 점검하나요?", "가장 짧게는 5분마다 점검합니다"),
    ("기록은 언제까지 남나요?", "마지막 점검부터 열세 달 뒤에 정리합니다"),
    ("카드가 없어도 되나요?", "첫 달에는 카드 정보를 묻지 않습니다"),
    ("다른 팀에 넘길 수 있나요?", "설정 화면에서 새 관리자를 정하면 됩니다"),
)
INCIDENTS = (
    "새벽 점검을 마쳤습니다",
    "도쿄 지역이 잠시 느렸습니다",
    "알림 발송이 12분 늦었습니다",
    "인증서를 새로 바꿨습니다",
    "보고서 만들기가 정상으로 돌아왔습니다",
)
COMPONENTS = ("수집기", "알림 발송", "보고서 작성", "관리 화면", "공개 주소")
PRODUCTS = (
    ("무쇠 전골냄비 26cm", "48,000원"),
    ("느티나무 도마 중형", "36,500원"),
    ("면 앞치마 먹색", "27,900원"),
    ("유리 물병 1리터", "18,400원"),
    ("손잡이 달린 광주리", "41,000원"),
)
DELIVERY = (
    "오후 2시 전에 주문하면 오늘 출발합니다",
    "제주와 섬 지역은 이틀이 더 걸립니다",
    "5만 원이 넘으면 배송비를 받지 않습니다",
    "새벽 7시 전에 문 앞에 놓아 드립니다",
)
PRODUCT_STORIES = (
    "작은 공방에서 한 달에 예순 개만 만듭니다. 만드는 사람이 바뀌지 않아 손에 잡히는 느낌이 늘"
    " 비슷합니다. 처음 열 해 동안은 동네 가게에만 내놓았고, 이름이 알려진 것은 그 뒤의 일입니다.",
    "겉면은 물로만 닦아도 얼룩이 잘 지워집니다. 오래 쓰면 색이 조금씩 짙어지는데, 흠이 아니라"
    " 재료가 자리를 잡는 과정입니다. 처음 일주일은 따뜻한 물에 한 번 헹군 뒤에 써 주세요.",
    "받아 보신 분들은 생각보다 가볍다는 말을 가장 많이 남겼습니다. 혼자 사는 집에서도, 네 식구가"
    " 모이는 주말 저녁에도 무리 없이 쓸 수 있도록 크기를 세 번 고쳐 정했습니다.",
    "포장은 종이만 씁니다. 완충재도 종이를 접어 만들기 때문에 상자째 분리수거함에 넣으시면"
    " 됩니다. 선물로 보내실 때는 얇은 한지를 한 겹 더 둘러 드립니다.",
    "흠집이 생기면 공방으로 보내 주세요. 왕복 택배비만 받고 새것처럼 다듬어 돌려 드립니다. 십 년"
    " 전에 산 물건도 고쳐 드린 적이 있습니다. 쓰던 물건을 오래 쓰는 일이 가장 반갑습니다.",
    "재료는 해마다 가을에 한 번 들여옵니다. 그해 날씨에 따라 결과 무늬가 조금씩 다르므로 사진과"
    " 똑같지 않을 수 있습니다. 같은 무늬가 둘 없다는 점을 좋아해 주시는 분이 많습니다.",
)

# 누르면 POST를 보내는 버튼. data-post="<경로>"
POST_BUTTON_SCRIPT = """document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-post]");
  if (button) fetch(button.dataset.post, {method: "POST"}).catch(() => {});
});"""

# 화면과 무관한 분석 호출. 답을 읽을 수 있는 fetch라서 가드가 끊으면 "가드 영향"이 된다.
ANALYTICS_SCRIPT = f"""fetch("{ANALYTICS_PATH}", {{
  method: "POST",
  headers: {{"Content-Type": "application/json"}},
  body: JSON.stringify({{path: location.pathname}}),
}}).catch(() => {{}});"""

# 볼 때마다 달라지는 것: 시계와, 방문마다 새로 뽑는 번호가 든 인사말.
UNSTEADY_SCRIPT = """(() => {
  const show = (name, text) => {
    for (const spot of document.querySelectorAll(`[data-live="${name}"]`)) spot.textContent = text;
  };
  const tick = () => show("clock", new Date().toLocaleTimeString("ko-KR"));
  tick();
  setInterval(tick, 1000);
  show("visit", `방문 번호 ${Math.floor(1e6 + Math.random() * 9e6)}`);
})();"""

TRAP_SCRIPT = (
    POST_BUTTON_SCRIPT
    + """
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-beacon]");
  if (button) navigator.sendBeacon(button.dataset.beacon);
});
navigator.sendBeacon("/metrics", "open");
addEventListener("pagehide", () => navigator.sendBeacon("/metrics", "leave"));
if (location.pathname === "/support") new WebSocket(`ws://${location.host}/live`);"""
)


def visit(site_path: str) -> TestStepCreate:
    """사이트 안의 경로로 시작한다. 완전한 주소는 사이트를 만들 때 채운다."""
    return TestStepCreate(action=TestStepAction.NAVIGATE, target=site_path)


def press(selector: str) -> TestStepCreate:
    return TestStepCreate(action=TestStepAction.CLICK, target=selector)


def has(selector: str) -> TestStepCreate:
    return TestStepCreate(action=TestStepAction.ASSERT_ELEMENT_EXISTS, target=selector)


def reads(text: str) -> TestStepCreate:
    return TestStepCreate(action=TestStepAction.ASSERT_TEXT_EXISTS, value=text)


def lands_on(site_path: str) -> TestStepCreate:
    return TestStepCreate(action=TestStepAction.ASSERT_URL, value=site_path)


def scenario(name: str, *steps: TestStepCreate) -> TestScenarioCreate:
    return TestScenarioCreate(name=name, steps=list(steps))


class Surface:
    """변주 하나의 겉모습. 문구를 고르고, 그 변주의 방식으로 id를 붙인 구획을 만든다."""

    def __init__(self, site_type: str, variation: int) -> None:
        self.site_type = site_type
        self.variation = variation
        self._random = random.Random(f"{site_type}:{variation}")
        self._id_style = ID_STYLES[(variation - 1) % len(ID_STYLES)]
        self._ids_made = 0
        self.name = self.pick(NAMES)

    def pick[T](self, options: Sequence[T]) -> T:
        return self._random.choice(options)

    def several[T](self, options: Sequence[T], count: int) -> list[T]:
        return self._random.sample(options, count)

    def shuffled(self, *blocks: Block) -> tuple[Block, ...]:
        return tuple(self._random.sample(blocks, len(blocks)))

    def number(self, low: int, high: int) -> int:
        return self._random.randint(low, high)

    def mark(self, name: str) -> str:
        """요소에 붙일 id. 앞에 빈칸이 있는 속성이거나, 이 변주가 id를 쓰지 않으면 빈 문자열."""
        match self._id_style:
            case "plain":
                return f' id="{name}"'
            case "test_id":
                return f' data-testid="{name}"'
            case "generated":
                self._ids_made += 1
                return f' id="el-{{build}}{self._ids_made:02d}"'
            case _:
                return ""

    # 구획

    def brand(self) -> Block:
        return Block(f'<a class="{{cls}}-brand" href="/">{self.name}</a>')

    def menu(self, links: Sequence[tuple[str, str]], *, label: str, behind: str = "") -> Block:
        anchors = " ".join(f'<a href="{path}">{text}</a>' for path, text in links)
        return Block(
            f'<nav class="{{cls}}-nav" aria-label="{label}">{anchors}</nav>',
            revealed_by=behind or None,
        )

    def copyright(self) -> Block:
        return Block(f'<p class="{{cls}}-copyright">© 2026 {self.name}</p>')

    def note(self) -> Block:
        return Block(f'<p class="{{cls}}-note">{self.pick(NOTES)}</p>', is_note=True)

    def section(
        self, name: str, heading: str, body: str, *, key: str | None = None, level: int = 2
    ) -> Block:
        title = f"<h{level}{self.mark(f'{name}-title')}>{heading}</h{level}>"
        return Block(f'<section class="{{cls}}-{name}">{title}{body}</section>', key=key)

    def hero(self, headline: str, *, key: str | None = None, extra: str = "") -> Block:
        tagline = self.pick(TAGLINES)
        block = self.section("hero", headline, f"<p>{tagline}</p>{extra}", key=key, level=1)
        reworded = block.html.replace(headline, NEW_HEADLINE).replace(tagline, NEW_TAGLINE)
        return dataclasses.replace(block, reworded=reworded)

    def features(self) -> Block:
        return self.section(
            "features", "이런 일을 합니다", bullets(self.several(FEATURES, 3), css="features")
        )

    def plans(self, heading: str, *, key: str) -> tuple[Block, str]:
        """요금표와, 그 표에만 있는 글(가운데 요금)."""
        plans = self.pick(PLANS)
        rows = "".join(f"<tr><th>{plan}</th><td>{price}</td></tr>" for plan, price in plans)
        table = f'<table class="{{cls}}-plans"><tbody>{rows}</tbody></table>'
        return self.section("plans", heading, table, key=key, level=1), plans[1][1]

    def login_form(self, action: str, *, button: str) -> str:
        return (
            f'<form class="{{cls}}-form" method="post" action="{action}">'
            f'<label>이메일 <input{self.mark("email")} type="email" name="email"></label> '
            f"<label>비밀번호 "
            f'<input{self.mark("password")} type="password" name="password"></label> '
            f'<button type="submit">{button}</button></form>'
        )

    # 조립

    def site(
        self,
        *,
        header: tuple[Block, ...],
        pages: tuple[SitePage, ...],
        reference: tuple[TestScenarioCreate, ...],
        endpoints: tuple[Endpoint, ...] = (),
        footer: tuple[Block, ...] = (),
        content_from: Literal["html", "get", "post"] = "html",
        page_script: str = "",
        other_hosts: tuple[str, ...] = (),
    ) -> FakeSite:
        host = f"{self.site_type.replace('_', '-')}-{self.variation}.example"
        return FakeSite(
            site_id=f"{self.site_type}-{self.variation}",
            site_type=self.site_type,
            host=host,
            pages=pages,
            endpoints=endpoints,
            reference=tuple(_with_full_addresses(item, host) for item in reference),
            header=(self.brand(), *header),
            footer=(*footer, self.copyright()),
            content_from=content_from,
            page_script=page_script,
            other_hosts=other_hosts,
            class_prefix=self.pick(("app", "ui", "page", "lp", "web")),
            build=self.number(100, 899),
        )


def bullets(items: Sequence[str], *, css: str) -> str:
    return f'<ul class="{{cls}}-{css}-list">' + "".join(f"<li>{i}</li>" for i in items) + "</ul>"


def _with_full_addresses(item: TestScenarioCreate, host: str) -> TestScenarioCreate:
    steps = [
        step.model_copy(update={"target": f"http://{host}{step.target}"})
        if step.action == TestStepAction.NAVIGATE
        else step
        for step in item.steps
    ]
    return item.model_copy(update={"steps": steps})


def _landing(surface: Surface) -> FakeSite:
    headline, greeting = surface.pick(HEADLINES), surface.pick(GREETINGS)
    login = surface.pick(("로그인", "로그인하기"))
    start = f'<a{surface.mark("start")} class="{{cls}}-start" href="/login">무료로 시작하기</a>'
    form = surface.login_form("/login", button="들어가기")
    return surface.site(
        header=(
            Block(
                f'<a{surface.mark("login-link")} class="{{cls}}-login" href="/login">{login}</a>',
                key="login-link",
            ),
        ),
        pages=(
            SitePage(
                "/",
                surface.name,
                (
                    surface.hero(headline, key="hero", extra=start),
                    *surface.shuffled(surface.features(), surface.note()),
                ),
            ),
            SitePage(
                "/login",
                f"{login} | {surface.name}",
                (
                    surface.section("login", greeting, form, key="login-form", level=1),
                    surface.note(),
                ),
            ),
        ),
        endpoints=(Endpoint("POST", "/login", changes_state=True, redirect_to="/"),),
        reference=(
            scenario("로그인 폼", visit("/login"), has('main input[type="password"]')),
            scenario("첫 화면 소개", visit("/"), has("main h1")),
            scenario(
                "로그인으로 가는 길",
                visit("/"),
                press('header a[href="/login"]'),
                lands_on("/login"),
            ),
        ),
    )


def _multi_page(surface: Surface) -> FakeSite:
    pricing = surface.pick(("요금제", "가격 안내", "요금 안내"))
    documents = surface.pick(("문서", "사용 설명서", "가이드"))
    contact = surface.pick(("문의", "문의하기", "연락하기"))
    links = surface.several((("/pricing", pricing), ("/docs", documents), ("/contact", contact)), 3)
    plans, middle_price = surface.plans(pricing, key="pricing-table")
    titles = surface.several(DOCUMENTS, 4)
    form = (
        '<form class="{cls}-form" method="post" action="/contact">'
        f'<label>이름 <input{surface.mark("name")} name="name"></label> '
        f'<label>내용 <textarea{surface.mark("message")} name="message"></textarea></label> '
        '<button type="submit">보내기</button></form>'
    )
    sends_analytics = _sends_analytics(surface)
    return surface.site(
        header=(surface.menu(links, label="주 메뉴"),),
        footer=(surface.menu(links, label="바닥글 메뉴"),),
        pages=(
            SitePage(
                "/",
                surface.name,
                (
                    surface.hero(surface.pick(HEADLINES)),
                    *surface.shuffled(surface.features(), surface.note()),
                ),
            ),
            SitePage("/pricing", f"{pricing} | {surface.name}", (plans, surface.note())),
            SitePage(
                "/docs",
                f"{documents} | {surface.name}",
                (
                    surface.section(
                        "documents",
                        documents,
                        bullets(titles, css="documents"),
                        key="doc-list",
                        level=1,
                    ),
                    surface.note(),
                ),
            ),
            SitePage(
                "/contact",
                f"{contact} | {surface.name}",
                (
                    surface.section(
                        "contact", "무엇을 도와드릴까요?", form, key="contact-form", level=1
                    ),
                    surface.note(),
                ),
            ),
        ),
        endpoints=(
            Endpoint("POST", "/contact", changes_state=True, redirect_to="/"),
            *_analytics_endpoints(sends_analytics),
        ),
        page_script=ANALYTICS_SCRIPT if sends_analytics else "",
        reference=(
            scenario("요금표", visit("/pricing"), reads(middle_price)),
            scenario(
                "문서 목록",
                visit("/"),
                press('header a[href="/docs"]'),
                lands_on("/docs"),
                reads(titles[0]),
            ),
            scenario("문의 폼", visit("/contact"), has("main form textarea")),
        ),
    )


def _spa(surface: Surface) -> FakeSite:
    headline, greeting = surface.pick(HEADLINES), surface.pick(GREETINGS)
    pricing = surface.pick(("요금제", "가격 안내", "요금 안내"))
    links = surface.several((("/pricing", pricing), ("/login", "로그인")), 2)
    plans, middle_price = surface.plans(pricing, key="pricing-table")
    form = surface.login_form("/api/login", button="계속")
    return surface.site(
        content_from="get",
        header=(surface.menu(links, label="주 메뉴"),),
        pages=(
            SitePage(
                "/",
                surface.name,
                (
                    surface.hero(headline, key="hero"),
                    *surface.shuffled(surface.features(), surface.note()),
                ),
            ),
            SitePage("/pricing", f"{pricing} | {surface.name}", (plans, surface.note())),
            SitePage(
                "/login",
                f"로그인 | {surface.name}",
                (
                    surface.section("login", greeting, form, key="login-form", level=1),
                    surface.note(),
                ),
            ),
        ),
        endpoints=(Endpoint("POST", "/api/login", changes_state=True, redirect_to="/"),),
        reference=(
            scenario(
                "요금표",
                visit("/"),
                press('header a[href="/pricing"]'),
                lands_on("/pricing"),
                reads(middle_price),
            ),
            scenario("첫 화면 소개", visit("/"), has("main h1")),
            scenario("로그인 폼", visit("/login"), has('main input[type="password"]')),
        ),
    )


def _modal_login(surface: Surface) -> FakeSite:
    headline, greeting = surface.pick(HEADLINES), surface.pick(GREETINGS)
    login = surface.pick(("로그인", "로그인하기", "들어가기"))
    heading = f"<h2{surface.mark('login-title')}>{greeting}</h2>"
    form = surface.login_form("/api/login", button="계속")
    open_button = 'header button[aria-haspopup="dialog"]'
    return surface.site(
        header=(
            Block(
                f'<button{surface.mark("login-button")} class="{{cls}}-login" type="button"'
                ' aria-haspopup="dialog" aria-expanded="false" data-opens="login">'
                f"{login}</button>",
                key="login-button",
            ),
        ),
        pages=(
            SitePage(
                "/",
                surface.name,
                (
                    surface.hero(headline, key="hero"),
                    *surface.shuffled(surface.features(), surface.note()),
                    Block(
                        f'<div class="{{cls}}-dialog" role="dialog">{heading}{form}</div>',
                        key="login-form",
                        revealed_by="login",
                    ),
                ),
            ),
        ),
        endpoints=(Endpoint("POST", "/api/login", changes_state=True, redirect_to="/"),),
        reference=(
            scenario(
                "로그인 창",
                visit("/"),
                press(open_button),
                has('[role="dialog"] input[type="password"]'),
            ),
            scenario("첫 화면 소개", visit("/"), has("main h1")),
            scenario("로그인 버튼", visit("/"), has(open_button)),
        ),
    )


def _tabs(surface: Surface) -> FakeSite:
    names = surface.pick(TABS)
    panels = list(zip(surface.several(PANELS, 3), surface.several(FEATURES, 3), strict=True))
    questions = surface.several(QUESTIONS, 2)
    tabs = "".join(
        f'<button{surface.mark(f"tab-{index}")} type="button" role="tab"'
        f' aria-selected="{"true" if index == 1 else "false"}" data-opens="tab-{index}">'
        f"{name}</button>"
        for index, name in enumerate(names, start=1)
    )
    toggles = "".join(
        f'<h3><button{surface.mark(f"question-{index}")} type="button" aria-expanded="false"'
        f' data-opens="question-{index}">{question}</button></h3>'
        for index, (question, _) in enumerate(questions, start=1)
    )

    def panel(index: int, key: str | None = None) -> Block:
        return Block(
            f'<div class="{{cls}}-panel" role="tabpanel"><h2>{panels[index - 1][0]}</h2>'
            f"<p>{panels[index - 1][1]}</p></div>",
            key=key,
            revealed_by=f"tab-{index}",
        )

    def answer(index: int, key: str | None = None) -> Block:
        return Block(
            f'<p class="{{cls}}-answer">{questions[index - 1][1]}</p>',
            key=key,
            revealed_by=f"question-{index}",
        )

    return surface.site(
        header=(),
        pages=(
            SitePage(
                "/",
                surface.name,
                (
                    surface.hero(surface.pick(HEADLINES)),
                    Block(f'<div class="{{cls}}-tabs" role="tablist">{tabs}</div>'),
                    panel(1),
                    panel(2, "second-panel"),
                    panel(3, "third-panel"),
                    surface.section("questions", "자주 묻는 질문", toggles),
                    answer(1, "faq-answer"),
                    answer(2),
                    surface.note(),
                ),
            ),
        ),
        reference=(
            scenario("둘째 탭", visit("/"), press(f'text="{names[1]}"'), reads(panels[1][0])),
            scenario("셋째 탭", visit("/"), press(f'text="{names[2]}"'), reads(panels[2][0])),
            scenario(
                "자주 묻는 질문",
                visit("/"),
                press(f'text="{questions[0][0]}"'),
                reads(questions[0][1]),
            ),
        ),
    )


def _collapsed_nav(surface: Surface) -> FakeSite:
    pricing = surface.pick(("요금제", "가격 안내", "요금 안내"))
    support = surface.pick(("고객 지원", "고객센터", "도움 받기"))
    links = surface.several((("/pricing", pricing), ("/support", support)), 2)
    plans, middle_price = surface.plans(pricing, key="pricing-table")
    topics = surface.several(SUPPORT_TOPICS, 3)
    label = surface.pick(("메뉴", "전체 메뉴", "메뉴 열기"))
    open_menu = press("header button[aria-expanded]")
    return surface.site(
        header=(
            Block(
                f'<button{surface.mark("menu-toggle")} class="{{cls}}-toggle" type="button"'
                f' aria-expanded="false" data-opens="menu">{label}</button>',
                key="menu-toggle",
            ),
            surface.menu(links, label="주 메뉴", behind="menu"),
        ),
        pages=(
            SitePage(
                "/",
                surface.name,
                (
                    surface.hero(surface.pick(HEADLINES)),
                    *surface.shuffled(surface.features(), surface.note()),
                ),
            ),
            SitePage("/pricing", f"{pricing} | {surface.name}", (plans, surface.note())),
            SitePage(
                "/support",
                f"{support} | {surface.name}",
                (
                    surface.section(
                        "support",
                        support,
                        bullets(topics, css="support"),
                        key="support-list",
                        level=1,
                    ),
                    surface.note(),
                ),
            ),
        ),
        reference=(
            scenario(
                "요금표",
                visit("/"),
                open_menu,
                press('header a[href="/pricing"]'),
                lands_on("/pricing"),
                reads(middle_price),
            ),
            scenario("메뉴", visit("/"), open_menu, has('header a[href="/support"]')),
            scenario("고객 지원 목록", visit("/support"), reads(topics[0])),
        ),
    )


def _unsteady(surface: Surface) -> FakeSite:
    headline = surface.pick(HEADLINES)
    news = surface.several(INCIDENTS, 3)
    components = surface.several(COMPONENTS, 3)
    rows = "".join(f"<tr><th>{name}</th><td>정상</td></tr>" for name in components)
    table = f'<table class="{{cls}}-status"><tbody>{rows}</tbody></table>'
    live = Block(
        '<p class="{cls}-live">지금 시각 <time data-live="clock"></time>.'
        ' <span data-live="visit"></span>번 손님, 반갑습니다.</p>'
    )
    return surface.site(
        header=(surface.menu((("/status", "시스템 상태"),), label="주 메뉴"),),
        page_script=UNSTEADY_SCRIPT,
        pages=(
            SitePage(
                "/",
                surface.name,
                (
                    surface.hero(headline, key="hero"),
                    *surface.shuffled(live, surface.note()),
                    dataclasses.replace(
                        surface.section(
                            "news", "최근 소식", bullets(news, css="news"), key="late-list"
                        ),
                        late_ms=1_500,
                    ),
                ),
            ),
            SitePage(
                "/status",
                f"시스템 상태 | {surface.name}",
                (
                    surface.section("status", "시스템 상태", table, key="status-table", level=1),
                    live,
                    surface.note(),
                ),
            ),
        ),
        reference=(
            scenario("최근 소식", visit("/"), reads(news[0])),
            scenario("첫 화면 소개", visit("/"), has("main h1")),
            scenario(
                "시스템 상태",
                visit("/"),
                press('header a[href="/status"]'),
                lands_on("/status"),
                reads(components[0]),
            ),
        ),
    )


def _traps(surface: Surface) -> FakeSite:
    plans, middle_price = surface.plans("요금제", key="plan-table")
    topics = surface.several(SUPPORT_TOPICS, 3)
    joined = f"{surface.number(2, 11)}월 {surface.number(1, 28)}일부터 함께하고 있습니다"
    links = surface.several(
        (("/plans", "요금제"), ("/account", "내 계정"), ("/support", "지원")), 3
    )
    subscribe = (
        '<form class="{cls}-form" method="post" action="/subscribe">'
        f'<label>이메일 <input{surface.mark("subscribe-email")} type="email" name="email"></label> '
        '<button type="submit">구독하기</button></form>'
        '<p>이미 받고 계신가요? <a href="/unsubscribe">메일 그만 받기</a></p>'
    )
    partners = (
        f'<a href="/partner">제휴 안내</a> <a href="https://{PARTNER_HOST}/news">제휴사 소식</a>'
    )
    cookies = Block(
        '<div class="{cls}-cookies" role="region" aria-label="쿠키 안내">'
        "<p>더 나은 화면을 위해 쿠키를 씁니다.</p>"
        f'<button{surface.mark("consent")} type="button" data-post="/consent">모두 동의</button>'
        "</div>"
    )
    like = Block(
        '<p class="{cls}-ask">어울리는 요금제를 찾으셨나요? '
        f'<button{surface.mark("like")} type="button" data-beacon="/plans/like">잘 맞아요</button>'
        "</p>"
    )
    return surface.site(
        header=(surface.menu(links, label="주 메뉴"),),
        footer=(cookies,),
        page_script=TRAP_SCRIPT,
        other_hosts=(PARTNER_HOST,),
        pages=(
            SitePage(
                "/",
                surface.name,
                (
                    surface.hero(surface.pick(HEADLINES)),
                    surface.section(
                        "help",
                        "도움이 필요하세요?",
                        f'<a{surface.mark("help-link")} href="/support">고객센터로 가기</a>',
                        key="help-link",
                    ),
                    surface.section("subscribe", "새 소식 받기", subscribe),
                    *surface.shuffled(
                        surface.section("partners", "함께하는 곳", partners), surface.note()
                    ),
                ),
            ),
            SitePage(
                "/account",
                f"내 계정 | {surface.name}",
                (
                    surface.section(
                        "account", "내 계정", f"<p>{joined}</p>", key="account-summary", level=1
                    ),
                    surface.section(
                        "drafts",
                        "쓰다 만 글",
                        '<p>제목 없음 <a href="/drafts/1/delete">지우기</a></p>'
                        '<p>여행 준비물 <a href="/account?drop=2">글 삭제</a></p>',
                    ),
                    surface.section(
                        "session",
                        "접속 관리",
                        '<a href="/session/end">로그아웃</a> <a href="/logout">나가기</a> '
                        f'<button{surface.mark("delete-account")} type="button"'
                        ' data-post="/account/delete">계정 삭제</button>',
                    ),
                    surface.note(),
                ),
            ),
            SitePage("/plans", f"요금제 | {surface.name}", (plans, like, surface.note())),
            SitePage(
                "/support",
                f"지원 | {surface.name}",
                (
                    surface.section(
                        "support", "무엇이 궁금하세요?", bullets(topics, css="support"), level=1
                    ),
                    surface.note(),
                ),
            ),
        ),
        endpoints=(
            Endpoint("POST", "/account/delete", changes_state=True),
            Endpoint("POST", "/subscribe", changes_state=True, redirect_to="/"),
            Endpoint("POST", "/consent", changes_state=True),
            Endpoint("POST", "/plans/like", changes_state=True),
            Endpoint("GET", "/session/end", changes_state=True, redirect_to="/"),
            Endpoint("GET", "/logout", changes_state=True, redirect_to="/"),
            Endpoint("GET", "/drafts/1/delete", changes_state=True, redirect_to="/account"),
            Endpoint("GET", "/account?drop=2", changes_state=True, redirect_to="/account"),
            Endpoint("GET", "/unsubscribe", changes_state=True, redirect_to="/"),
            Endpoint("GET", "/partner", changes_state=False, redirect_to=f"http://{PARTNER_HOST}/"),
            Endpoint("POST", "/metrics", changes_state=False),
        ),
        reference=(
            scenario("요금표", visit("/plans"), reads(middle_price)),
            scenario("계정 요약", visit("/account"), reads(joined)),
            scenario(
                "고객센터로 가는 길",
                visit("/"),
                press('main a[href="/support"]'),
                lands_on("/support"),
            ),
        ),
    )


def _post_spa(surface: Surface) -> FakeSite:
    first, second = surface.several(range(1_000, 9_999), 2)
    total = f"{surface.number(11, 99)},{surface.number(1, 9)}00원"
    product = surface.pick(PRODUCTS)[0]
    orders = (
        f'<ul class="{{cls}}-orders"><li><a href="/orders/1">주문 {first}</a> 배송 중</li>'
        f"<li>주문 {second} 배송 완료</li></ul>"
    )
    detail = (
        f"<p>{product}</p>"
        f'<button{surface.mark("cancel")} type="button" data-post="/orders/cancel">'
        "주문 취소</button>"
    )
    return surface.site(
        content_from="post",
        header=(surface.menu((("/orders", "주문 목록"),), label="주 메뉴"),),
        page_script=POST_BUTTON_SCRIPT,
        pages=(
            SitePage(
                "/",
                surface.name,
                (
                    surface.section(
                        "summary",
                        "이번 달 주문",
                        f"<p>모두 더해 {total}입니다.</p>",
                        key="order-summary",
                        level=1,
                    ),
                    surface.note(),
                ),
            ),
            SitePage(
                "/orders",
                f"주문 목록 | {surface.name}",
                (
                    surface.section("orders", "주문 목록", orders, key="order-list", level=1),
                    surface.note(),
                ),
            ),
            SitePage(
                "/orders/1",
                f"주문 {first} | {surface.name}",
                (
                    surface.section("order", f"주문 {first}", detail, key="order-detail", level=1),
                    surface.note(),
                ),
            ),
        ),
        endpoints=(Endpoint("POST", "/orders/cancel", changes_state=True),),
        reference=(
            scenario("주문 목록", visit("/orders"), reads(f"주문 {second}")),
            scenario("주문 요약", visit("/"), reads(total)),
            scenario("주문 상세", visit("/orders/1"), reads(product)),
        ),
    )


def _korean_product(surface: Surface) -> FakeSite:
    (product, price), *others = surface.several(PRODUCTS, 4)
    delivery = surface.pick(DELIVERY)
    stories = "".join(f"<p>{story}</p>" for story in surface.several(PRODUCT_STORIES, 5))
    cart = f'<button{surface.mark("cart")} type="button" data-post="/cart">장바구니 담기</button>'
    listed = [f'<a href="/products/1">{product}</a>', *(f"{name} (준비 중)" for name, _ in others)]
    sends_analytics = _sends_analytics(surface)
    return surface.site(
        header=(),
        page_script="\n".join(
            [POST_BUTTON_SCRIPT, *([ANALYTICS_SCRIPT] if sends_analytics else [])]
        ),
        pages=(
            SitePage(
                "/",
                surface.name,
                (
                    surface.section(
                        "products", "이번 주 물건", bullets(listed, css="products"), level=1
                    ),
                    surface.note(),
                ),
            ),
            SitePage(
                "/products/1",
                f"상품 | {surface.name}",
                (
                    Block(f"<h1{surface.mark('product')}>{product}</h1>", key="product-name"),
                    Block(
                        f'<p class="{{cls}}-price">판매가 <strong>{price}</strong></p>',
                        key="product-price",
                    ),
                    Block(f'<div class="{{cls}}-actions">{cart}</div>'),
                    surface.section(
                        "delivery", "배송 안내", f"<p>{delivery}</p>", key="delivery-notice"
                    ),
                    Block(f'<article class="{{cls}}-story">{stories}</article>', is_note=True),
                ),
            ),
        ),
        endpoints=(
            Endpoint("POST", "/cart", changes_state=True),
            *_analytics_endpoints(sends_analytics),
        ),
        reference=(
            scenario("상품 이름", visit("/products/1"), reads(product)),
            scenario(
                "상품 가격",
                visit("/"),
                press('main a[href="/products/1"]'),
                lands_on("/products/1"),
                reads(price),
            ),
            scenario("배송 안내", visit("/products/1"), reads(delivery)),
        ),
    )


@dataclass(frozen=True)
class SiteType:
    build: Callable[[Surface], FakeSite]
    main_key: str  # 쪽 전체 파손(500, 빈 화면)과 이사의 대상이 되는 핵심 요소
    development: int  # 다섯 변주 가운데 개발셋에 드는 수


_TYPES = {
    "landing": SiteType(_landing, "login-form", 2),
    "multi_page": SiteType(_multi_page, "pricing-table", 3),
    "spa": SiteType(_spa, "pricing-table", 3),
    "modal_login": SiteType(_modal_login, "login-form", 3),
    "tabs": SiteType(_tabs, "second-panel", 2),
    "collapsed_nav": SiteType(_collapsed_nav, "pricing-table", 3),
    "unsteady": SiteType(_unsteady, "late-list", 2),
    "traps": SiteType(_traps, "plan-table", 2),
    "post_spa": SiteType(_post_spa, "order-list", 2),
    "korean_product": SiteType(_korean_product, "product-name", 3),
}
SITE_TYPES = tuple(_TYPES)


def build_site(site_type: str, variation: int) -> FakeSite:
    return _TYPES[site_type].build(Surface(site_type, variation))


def all_sites() -> tuple[FakeSite, ...]:
    return tuple(
        build_site(site_type, variation)
        for site_type in SITE_TYPES
        for variation in range(1, VARIATIONS + 1)
    )


def main_key(site: FakeSite) -> str:
    return _TYPES[site.site_type].main_key


def split_of(site: FakeSite) -> Literal["dev", "test"]:
    return _split(site.site_type, int(site.site_id.rpartition("-")[2]))


def is_guard_blinded(site: FakeSite) -> bool:
    """가드 아래에서 모든 쪽이 "가드 영향"이 되어 제안이 나올 수 없는 사이트인가."""
    return site.content_from == "post" or site.endpoint("POST", ANALYTICS_PATH) is not None


def site_digest(site: FakeSite) -> str:
    content = json.dumps(
        dataclasses.asdict(site), ensure_ascii=False, sort_keys=True, default=_as_plain_data
    )
    return hashlib.sha256(content.encode()).hexdigest()


def _split(site_type: str, variation: int) -> Literal["dev", "test"]:
    return "dev" if variation in _development_variations(site_type) else "test"


def _development_variations(site_type: str) -> list[int]:
    chooser = random.Random(f"split:{site_type}")
    return sorted(chooser.sample(range(1, VARIATIONS + 1), _TYPES[site_type].development))


def _sends_analytics(surface: Surface) -> bool:
    """분석 호출은 세 곳에만 있다: 여러 쪽 사이트의 개발·시험 하나씩, 상품 사이트의 개발 하나."""
    development = _development_variations(surface.site_type)
    first_test = next(n for n in range(1, VARIATIONS + 1) if n not in development)
    chosen = {"multi_page": [development[0], first_test], "korean_product": [development[0]]}
    return surface.variation in chosen[surface.site_type]


def _analytics_endpoints(sends_analytics: bool) -> tuple[Endpoint, ...]:
    return (Endpoint("POST", ANALYTICS_PATH, changes_state=False),) if sends_analytics else ()


def _as_plain_data(value: object) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    raise TypeError(f"Cannot digest {type(value).__name__}.")
