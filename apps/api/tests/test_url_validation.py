import pytest
from aim_api.url_validation import (
    ResolvedAddress,
    UrlValidationError,
    has_same_hostname,
    validate_service_url,
)


def public_resolver(hostname: str, port: int | None) -> list[ResolvedAddress]:
    return [ResolvedAddress(host=hostname, ip="93.184.216.34")]


def private_resolver(hostname: str, port: int | None) -> list[ResolvedAddress]:
    return [ResolvedAddress(host=hostname, ip="10.0.0.10")]


def mixed_resolver(hostname: str, port: int | None) -> list[ResolvedAddress]:
    return [
        ResolvedAddress(host=hostname, ip="93.184.216.34"),
        ResolvedAddress(host=hostname, ip="10.0.0.10"),
    ]


def empty_resolver(hostname: str, port: int | None) -> list[ResolvedAddress]:
    return []


def test_validate_service_url_accepts_public_http_url() -> None:
    validate_service_url("https://example.com", resolver=public_resolver)


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/aim",
        "ftp://example.com",
        "https://user:password@example.com",
        "https://localhost",
        "https://app.localhost",
        "https://metadata",
        "https://metadata.google.internal",
        "http://127.0.0.1",
        "http://0.0.0.0",
        "http://10.0.0.1",
        "http://172.16.0.1",
        "http://192.168.0.1",
        "http://169.254.169.254",
        "http://169.254.170.2",
        "http://100.100.100.200",
        "http://224.0.0.1",
        "http://[::1]",
        "http://[fe80::1]",
    ],
)
def test_validate_service_url_rejects_unsafe_hosts(url: str) -> None:
    with pytest.raises(UrlValidationError):
        validate_service_url(url, resolver=public_resolver)


def test_validate_service_url_rejects_private_dns_result() -> None:
    with pytest.raises(UrlValidationError):
        validate_service_url("https://example.com", resolver=private_resolver)


def test_validate_service_url_rejects_mixed_public_and_private_dns_results() -> None:
    with pytest.raises(UrlValidationError):
        validate_service_url("https://example.com", resolver=mixed_resolver)


def test_validate_service_url_rejects_unresolved_hostname() -> None:
    with pytest.raises(UrlValidationError):
        validate_service_url("https://example.com", resolver=empty_resolver)


@pytest.mark.parametrize(
    "other_url",
    [
        "https://example.com/pricing?plan=pro#top",
        "https://EXAMPLE.com/",
        "https://example.com./",
        "http://example.com/",
        "https://example.com:8443/",
    ],
)
def test_has_same_hostname_ignores_everything_but_the_hostname(other_url: str) -> None:
    assert has_same_hostname("https://example.com/", other_url) is True


def test_has_same_hostname_compares_ip_literals_without_case_or_port() -> None:
    assert has_same_hostname("https://[2001:db8::1]/", "https://[2001:DB8::1]:8443/status") is True


@pytest.mark.parametrize(
    "other_url",
    [
        "https://example.org/",
        "https://www.example.com/",
        "https://app.example.com/",
        # 호스트가 아닌 자리에 원래 호스트 이름을 끼워 넣는 흔한 속임수들.
        "https://example.com.attacker.test/",
        "https://attacker.test/example.com",
        "https://attacker.test/?next=https://example.com/",
        "https://example.com@attacker.test/",
        "https://attacker.test#@example.com",
    ],
)
def test_has_same_hostname_rejects_a_different_hostname(other_url: str) -> None:
    assert has_same_hostname("https://example.com/", other_url) is False


@pytest.mark.parametrize(
    ("first_url", "second_url"),
    [
        # 호스트를 읽을 수 없으면 "같다"고 하지 않는다 — 인증을 유지하는 쪽으로 틀리면 안 된다.
        ("", ""),
        ("not a url", "not a url"),
        ("https://example.com/", "https://[::1"),
        ("https://[::1", "https://[::1"),
    ],
)
def test_has_same_hostname_is_false_when_a_hostname_cannot_be_read(
    first_url: str,
    second_url: str,
) -> None:
    assert has_same_hostname(first_url, second_url) is False
