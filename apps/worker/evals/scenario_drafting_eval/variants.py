"""정답을 아는 변형.

파손은 좋은 시나리오라면 잡아야 하고, 무해한 변경은 좋은 시나리오라면 그대로 통과해야 한다.
"""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

from scenario_drafting_eval.fake_site import Block, FakeSite, SitePage
from scenario_drafting_eval.site_types import main_key, site_digest

NEW_PAGE_PATH = "/more"
CHANGED_NOTE = '<p class="{cls}-note">안내 문구를 새로 다듬고 있습니다. 곧 다시 찾아뵙겠습니다.</p>'
BANNER = Block(
    '<div class="{cls}-banner"><p>이번 주 토요일 새벽에 잠시 느려질 수 있습니다.</p>'
    '<button type="button">오늘은 그만 보기</button></div>'
)


@dataclass(frozen=True)
class Variant:
    name: str
    kind: Literal["breakage", "harmless"]
    site: FakeSite


def breakages(site: FakeSite) -> tuple[Variant, ...]:
    target = main_key(site)
    changes = {
        **{f"remove:{block.key}": _without(site, block) for block in _key_blocks(site)},
        "error-page": _with_target_page(site, target, lambda page: replace(page, status=500)),
        "blank-page": _with_target_page(site, target, lambda page: replace(page, is_blank=True)),
        f"move:{target}": _with_element_moved(site, target),
    }
    return tuple(Variant(name, "breakage", changed) for name, changed in changes.items())


def harmless(site: FakeSite) -> tuple[Variant, ...]:
    changes = {
        # 다시 빌드한 사이트: 클래스와, 자동으로 만든 id가 함께 바뀐다.
        "renamed-classes": replace(
            site, class_prefix=f"{site.class_prefix}2", build=site.build + 1
        ),
        "wrapped-blocks": _with_blocks(site, _wrapped),
        "changed-notes": _with_blocks(
            site, lambda block: replace(block, html=CHANGED_NOTE) if block.is_note else block
        ),
        "reordered-blocks": replace(
            site, pages=tuple(replace(page, blocks=page.blocks[::-1]) for page in site.pages)
        ),
        "added-banner": replace(site, header=(BANNER, *site.header)),
        # 첫 화면의 소개 문구만 새로 썼다. 홍보 문구에 기댄 시나리오는 여기서 거짓 경보를 낸다.
        "reworded-intro": _with_blocks(
            site, lambda block: replace(block, html=block.reworded or block.html)
        ),
    }
    return tuple(
        Variant(name, "harmless", changed)
        for name, changed in changes.items()
        if changed != site  # 소개 문구가 없는 사이트도 있다
    )


def variants_digest(site: FakeSite) -> str:
    """사이트와 그 변형 전부의 지문. 이것이 같은 채점끼리만 견줄 수 있다."""
    versions = [site, *(variant.site for variant in breakages(site) + harmless(site))]
    return hashlib.sha256("".join(map(site_digest, versions)).encode()).hexdigest()


def _all_blocks(site: FakeSite) -> list[Block]:
    return [*site.header, *(block for page in site.pages for block in page.blocks), *site.footer]


def _key_blocks(site: FakeSite) -> list[Block]:
    return [block for block in _all_blocks(site) if block.key]


def _with_blocks(site: FakeSite, change: Callable[[Block], Block]) -> FakeSite:
    return replace(
        site,
        header=tuple(change(block) for block in site.header),
        pages=tuple(
            replace(page, blocks=tuple(change(block) for block in page.blocks))
            for page in site.pages
        ),
        footer=tuple(change(block) for block in site.footer),
    )


def _wrapped(block: Block) -> Block:
    markup = f'<div class="{{cls}}-outer"><div class="{{cls}}-inner">{block.html}</div></div>'
    return replace(block, html=markup)


def _without(site: FakeSite, removed: Block) -> FakeSite:
    def keep(blocks: tuple[Block, ...]) -> tuple[Block, ...]:
        return tuple(block for block in blocks if block is not removed)

    return replace(
        site,
        header=keep(site.header),
        pages=tuple(replace(page, blocks=keep(page.blocks)) for page in site.pages),
        footer=keep(site.footer),
    )


def _with_target_page(
    site: FakeSite, target: str, change: Callable[[SitePage], SitePage]
) -> FakeSite:
    return replace(
        site,
        pages=tuple(
            change(page) if any(block.key == target for block in page.blocks) else page
            for page in site.pages
        ),
    )


def _with_element_moved(site: FakeSite, target: str) -> FakeSite:
    """요소는 멀쩡하지만 다른 쪽에 있다. 새 쪽에서는 누르거나 기다리지 않아도 보인다."""
    block = next(block for block in _key_blocks(site) if block.key == target)
    without = _without(site, block)
    visible = replace(block, revealed_by=None, late_ms=0)
    link = Block(f'<a class="{{cls}}-more" href="{NEW_PAGE_PATH}">더 보기</a>')
    return replace(
        without,
        header=(*without.header, link),
        pages=(*without.pages, SitePage(NEW_PAGE_PATH, f"더 보기 | {site.host}", (visible,))),
    )
