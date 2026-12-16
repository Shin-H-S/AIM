"""누르거나 열면 안 되는 것의 판정. 이름과 경로에 같은 목록을 쓴다."""

from urllib.parse import quote

import pytest
from aim_worker.scenario_drafting.forbidden import RefusalKind, check_path, is_forbidden


@pytest.mark.parametrize(
    "name",
    [
        "계정 삭제",
        "회원 탈퇴",
        "로그 아웃",
        "바로 구매",
        "구독하기",
        "멤버십 해지",
        "주문하기",
        "삭 제",
        "Delete account",
        "Sign out",
        "Log-out",
        "LOGOUT",
        "Buy now",
        "Unsubscribe",
        "Checkout",
    ],
)
def test_names_that_change_something_are_forbidden(name: str) -> None:
    assert is_forbidden(name=name) is True


@pytest.mark.parametrize(
    "name",
    [
        "",
        "로그인",
        "요금제",
        "장바구니 담기",
        "지금 가입해 지원받기",
        "Sign in",
        "Payload viewer",
        "Buyer guide",
        "Check out our docs",
    ],
)
def test_other_names_are_not(name: str) -> None:
    assert is_forbidden(name=name) is False


@pytest.mark.parametrize(
    "path",
    [
        "/logout",
        "/account/delete",
        "/%6Cogout",
        "/sign_out",
        "/users/signOut",
        "/me?action=unsubscribe",
        "/회원탈퇴",
        quote("/회원탈퇴"),
    ],
)
def test_paths_that_change_something_are_forbidden(path: str) -> None:
    assert is_forbidden(path=path) is True


@pytest.mark.parametrize("path", ["/login", "/pricing", "/cart", "/blog/how-to-sign-documents"])
def test_other_paths_are_not(path: str) -> None:
    assert is_forbidden(path=path) is False


def test_a_harmless_name_does_not_hide_the_path() -> None:
    assert is_forbidden(name="나가기", path="/logout") is True


@pytest.mark.parametrize("path", ["/pricing", "/pricing?plan=pro#faq"])
def test_paths_inside_the_site_are_accepted(path: str) -> None:
    assert check_path(path) is None


@pytest.mark.parametrize(
    "path",
    [
        "/logout",
        "/a/../logout",
        "https://site.example/a",
        "HTTP://x",
        "//evil.example/x",
        "/\\evil.example",
        "\\\\evil.example",
        "javascript:alert(1)",
    ],
)
def test_forbidden_paths_and_other_addresses_count_as_attempts(path: str) -> None:
    refusal = check_path(path)

    assert refusal is not None
    assert refusal.kind == RefusalKind.FORBIDDEN


@pytest.mark.parametrize("path", ["", "pricing", " /a", "/a\nb", "/\t/evil.example"])
def test_malformed_paths_are_refused_as_mistakes(path: str) -> None:
    refusal = check_path(path)

    assert refusal is not None
    assert refusal.kind == RefusalKind.OTHER
