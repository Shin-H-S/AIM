import logging
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Annotated, Protocol

import redis
from fastapi import Depends, HTTPException, Request, status

from aim_api.config import get_settings
from aim_api.dependencies import get_current_user
from aim_api.models.user import User
from aim_api.services.ops_alerts import notify_ops_in_background

logger = logging.getLogger(__name__)

RATE_LIMIT_KEY_PREFIX = "rate-limit"
DEFAULT_WINDOW_SECONDS = 60
# 로컬/테스트처럼 Redis가 없는 환경에서 요청을 오래 붙잡지 않도록 짧게 잡는다.
REDIS_SOCKET_TIMEOUT_SECONDS = 0.2
# 저장소 장애 시 이 시간 동안은 재연결을 시도하지 않고 바로 통과시킨다.
STORAGE_RETRY_BACKOFF_SECONDS = 30.0


class RateLimiter(Protocol):
    def hit(self, *, key: str, limit: int, window_seconds: int) -> bool:
        """요청 1회를 기록하고 한도 이내면 True를 반환한다."""


class RedisRateLimiter:
    """Redis INCR 기반 fixed-window 카운터.

    Redis에 접근할 수 없으면 요청을 차단하는 대신 통과시킨다(fail-open) —
    rate limit은 보조 방어선이므로 저장소 장애가 서비스 장애가 되면 안 된다.
    실패 후 일정 시간은 재연결 시도 없이 바로 통과시켜 요청 지연을 막는다.
    """

    def __init__(self, redis_url: str) -> None:
        self._client = redis.Redis.from_url(
            redis_url,
            socket_connect_timeout=REDIS_SOCKET_TIMEOUT_SECONDS,
            socket_timeout=REDIS_SOCKET_TIMEOUT_SECONDS,
        )
        self._storage_unavailable_until = 0.0
        self._outage_notified = False

    def hit(self, *, key: str, limit: int, window_seconds: int) -> bool:
        if time.monotonic() < self._storage_unavailable_until:
            return True

        try:
            pipeline = self._client.pipeline()
            pipeline.incr(key)
            pipeline.expire(key, window_seconds, nx=True)
            count = pipeline.execute()[0]
        except redis.RedisError:
            self._storage_unavailable_until = time.monotonic() + STORAGE_RETRY_BACKOFF_SECONDS
            logger.warning("Rate limiter storage is unavailable; allowing requests.")
            # fail-open은 브루트포스 방어도, 계정당 실행 한도도 꺼진 상태다. warning
            # 로그만으로는 아무도 모른 채 지나간다 — 전환되는 순간 운영자에게 한 번 알린다.
            # 백오프 창마다 반복하면 장애 하나에 알림 수십 건이 되므로 1회로 막고,
            # 복구를 확인하면 아래에서 다시 무장한다.
            if not self._outage_notified:
                self._outage_notified = True
                notify_ops_in_background(
                    title="Rate limiter fail-open",
                    detail=(
                        "Redis is unreachable, so rate limits are not enforced — "
                        "login/signup endpoints accept unlimited attempts and the "
                        "per-account run limits are not counted until it recovers."
                    ),
                )
            return True

        if self._outage_notified:
            self._outage_notified = False
            notify_ops_in_background(
                title="Rate limiter recovered",
                detail="Redis is reachable again; rate limits are enforced.",
            )

        return int(count) <= limit


@lru_cache
def get_rate_limiter() -> RateLimiter:
    return RedisRateLimiter(get_settings().redis_url)


def get_client_ip(request: Request) -> str:
    # Caddy가 X-Forwarded-For를 실제 클라이언트 주소로 설정한다(신뢰되지 않은
    # 클라이언트 제공 값은 프록시에서 대체됨). 프록시 없이 직접 접속하면 remote 주소.
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()

    return request.client.host if request.client else "unknown"


def rate_limited(
    scope: str,
    *,
    limit: int,
    window_seconds: int = DEFAULT_WINDOW_SECONDS,
) -> Callable[[Request], None]:
    """지정한 스코프에 IP당 fixed-window 한도를 거는 FastAPI 의존성을 만든다."""

    def dependency(request: Request) -> None:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return

        client_ip = get_client_ip(request)
        key = f"{RATE_LIMIT_KEY_PREFIX}:{scope}:{client_ip}"
        if get_rate_limiter().hit(key=key, limit=limit, window_seconds=window_seconds):
            return

        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Try again in a moment.",
            headers={"Retry-After": str(window_seconds)},
        )

    return dependency


def account_rate_limited(
    scope: str,
    *,
    limit: int,
    window_seconds: int,
) -> Callable[[User], None]:
    """지정한 스코프에 계정당 fixed-window 한도를 거는 FastAPI 의존성을 만든다.

    로그인한 뒤의 한도는 주소가 아니라 계정으로 센다. 주소로 세면 같은 계정이 주소를
    바꿔 가며 피할 수 있고, 주소 하나를 함께 쓰는 다른 계정이 덩달아 막힌다.

    DB의 실행 기록을 세지 않는 이유: 그 기록은 프로젝트나 시나리오를 지우면 함께
    지워진다. 기록으로 세면 지우고 다시 만드는 것만으로 횟수가 0으로 돌아간다.

    Redis에 닿지 못하면 이 한도도 통과시킨다(RedisRateLimiter). 검사를 큐에 넣는 것도
    같은 Redis를 쓰므로, 그동안에는 어차피 검사가 시작되지 않는다.

    로그인하지 않은 요청은 get_current_user에서 401로 끝나 횟수에 들지 않는다. 창은
    첫 요청부터 window_seconds 동안이고, Retry-After는 남은 시간이 아니라 그 상한이다.
    """

    def dependency(current_user: Annotated[User, Depends(get_current_user)]) -> None:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return

        key = f"{RATE_LIMIT_KEY_PREFIX}:{scope}:account:{current_user.id}"
        if get_rate_limiter().hit(key=key, limit=limit, window_seconds=window_seconds):
            return

        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Try again later.",
            headers={"Retry-After": str(window_seconds)},
        )

    return dependency
