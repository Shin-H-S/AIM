"""마치기 전에 한 번 알려 줄 것.

화면에서 보았지만 통과한 제안이 하나도 확인하지 않은 요소와, 아직 눌러 보지 않은 메뉴·탭이다.
무엇이 중요한지는 정책이 고른다.
"""

from collections.abc import Collection, Iterable, Sequence

from aim_worker.scenario_drafting.draft_rules import ScenarioDraft, Sightings
from aim_worker.scenario_drafting.page_summary import PageElement, shown_text, way_to

MAX_PER_SCREEN = 25
Identity = tuple[str, str | None, str]  # 쪽이 달라도 같은 요소인지 알아보는 값


def what_is_left(
    sightings: Sightings,
    *,
    passed: Sequence[ScenarioDraft],
    pressed: Collection[str],
    guard_affected: Collection[int],
) -> list[dict[str, object]]:
    """화면마다 남은 것. passed는 통과한 초안들, pressed는 세션에서 누른 참조 번호들이다."""
    steps = [step for draft in passed for step in draft.steps]
    checked_texts = [step.value.strip() for step in steps if step.action == "assert_text_exists"]
    on_elements = [
        step.value.strip() for step in steps if step.action in {"click", "assert_element_exists"}
    ]
    checked = _identities(sightings, on_elements)
    already_pressed = _identities(sightings, pressed)

    left = []
    # 쪽마다 되풀이되는 머리말의 링크는 한 곳에서 확인했으면 된 것이고, 처음 본 화면에만 싣는다.
    listed: set[Identity] = set()
    for page in sightings.pages:
        not_checked: list[PageElement] = []
        not_pressed: list[PageElement] = []
        for element in page.elements:
            identity = _identity(element)
            can_be_used = element.ref is not None and page.observation not in guard_affected
            if not can_be_used or identity in listed:
                continue
            listed.add(identity)
            if _is_closed(element, sightings.unsafe) and identity not in already_pressed:
                # 있는지 확인한 초안이 있어도, 그 뒤에 무엇이 있는지는 아직 본 적이 없다.
                not_pressed.append(element)
            elif identity not in checked and not any(
                text in element.text for text in checked_texts
            ):
                not_checked.append(element)
        # 링크는 많고 대개 덜 중요하다. 잘려도 제목과 버튼이 남게 한다.
        not_checked.sort(key=lambda element: element.kind == "link")
        found = {
            "not_checked": [element for element in not_checked if not element.is_found_by_text],
            "not_checked_by_text": [element for element in not_checked if element.is_found_by_text],
            "not_pressed": not_pressed,
        }
        if any(found.values()):
            left.append(way_to(page) | {name: _names(some) for name, some in found.items() if some})
    return left


def _identity(element: PageElement) -> Identity:
    return element.kind, element.selector, element.text


def _identities(sightings: Sightings, refs: Iterable[str]) -> set[Identity]:
    return {_identity(element) for ref in refs if (element := sightings.element(ref)) is not None}


def _is_closed(element: PageElement, unsafe: Collection[str]) -> bool:
    """누르면 가려진 것이 나올 만한 요소인가."""
    can_press = element.can_press and element.selector not in unsafe
    return element.kind in {"tab", "toggle"} and can_press and not element.is_open


def _names(elements: Sequence[PageElement]) -> dict[str | None, str]:
    return {element.ref: shown_text(element.text) for element in elements[:MAX_PER_SCREEN]}
