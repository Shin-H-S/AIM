FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

# 줄 순서의 원칙과 UV_NO_CACHE, 계정 번호 999의 이유는 apps/worker/Dockerfile에 적었다.
# 요약: 덜 바뀌는 것이 위, 무거운 단계는 소스 COPY보다 위, 마지막에 `chown -R`을 하지
# 않는다(소유자만 바꿔도 파일이 통째로 새 레이어에 복제된다).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    PATH="/app/.venv/bin:${PATH}"

WORKDIR /app

RUN groupadd --system --gid 999 aim \
    && useradd --system --uid 999 --gid aim --create-home aim \
    && mkdir -p /data/aim/artifacts \
    && chown -R aim:aim /app /data/aim

USER aim

# 의존성은 잠금 파일 두 개만으로 설치한다. README.md를 여기서 함께 복사하면 문서 한 줄
# 수정에도 의존성 설치가 다시 돈다.
COPY --chown=aim:aim pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# 여기부터가 배포마다 바뀌는 부분이다. 이 아래에는 가벼운 단계만 둔다.
# README.md는 pyproject.toml의 readme로, 프로젝트 자체를 설치할 때 필요하다.
COPY --chown=aim:aim README.md ./
COPY --chown=aim:aim apps/api/src ./apps/api/src
COPY --chown=aim:aim apps/worker/src ./apps/worker/src
COPY --chown=aim:aim migrations ./migrations
RUN uv sync --frozen --no-dev

EXPOSE 8000

CMD ["uvicorn", "aim_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
