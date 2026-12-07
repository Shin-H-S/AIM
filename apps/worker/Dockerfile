FROM node:26.14-bookworm-slim AS node-runtime

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

# 이 파일의 줄 순서는 "덜 바뀌는 것이 위"다. Docker는 입력이 바뀐 줄부터 그 아래를 전부
# 다시 만들고, 새 레이어는 교체가 끝날 때까지 옛 이미지 옆에 쌓인다. 운영 VM은 그
# 디스크를 PostgreSQL과 나눠 쓰므로, 무거운 단계(의존성 설치, Chromium)가 자주 바뀌는
# 소스 COPY 아래에 있으면 코드 한 줄 수정에도 GB 단위로 디스크가 찬다
# (2026-12-04 배포에서 60% → 96%). scripts/check-image-layers.sh가 CI에서 이 순서를 지킨다.
#
# UV_NO_CACHE: uv의 다운로드 캐시(약 240MB)를 레이어에 남기지 않는다. 이미지 안에서는
# 다시 쓰일 일이 없다.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    CHROME_PATH=/usr/local/bin/chromium \
    PATH="/app/.venv/bin:${PATH}"

WORKDIR /app

# 실행 계정을 가장 먼저 만든다. 뒤의 단계가 처음부터 이 계정 소유로 파일을 만들면
# 마지막에 `chown -R`을 할 필요가 없다 — chown은 소유자만 바꿔도 파일을 통째로 새
# 레이어에 복제해서, 전에는 그 한 줄이 1.29GB짜리 레이어였다.
#
# 번호를 999로 고정하는 이유: artifacts 볼륨의 파일이 uid 999 소유이고, 시나리오 시크릿
# 디렉토리는 호스트에서 gid 999에게만 읽기를 열어 두었다. 번호를 정하지 않으면
# useradd가 그때 비어 있는 번호를 고르므로, 줄 순서나 베이스 이미지가 바뀔 때 조용히
# 달라질 수 있다.
RUN groupadd --system --gid 999 aim \
    && useradd --system --uid 999 --gid aim --create-home aim \
    && mkdir -p /data/aim/artifacts \
    && chown -R aim:aim /app /data/aim

COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node-runtime /usr/local/lib/node_modules /usr/local/lib/node_modules

RUN ln -sf ../lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack \
    && ln -sf ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && corepack enable

RUN npm install --global lighthouse@13.4.0 \
    && npm cache clean --force

# 의존성은 잠금 파일 두 개만으로 설치한다. README.md를 여기서 함께 복사하면 문서 한 줄
# 수정에도 이 아래(의존성 설치와 Chromium)가 전부 다시 만들어진다.
COPY --chown=aim:aim pyproject.toml uv.lock ./
USER aim
RUN uv sync --frozen --no-dev --no-install-project

# Chromium은 Playwright 버전(= 잠금 파일)에만 달려 있으므로 소스 COPY보다 위에 둔다.
# 시스템 패키지를 설치하므로 root로 실행하고, 브라우저 파일의 소유자는 같은 RUN 안에서
# 바꾼다 — 같은 레이어 안에서는 복제가 일어나지 않는다.
#
# Lighthouse(CHROME_PATH)가 시나리오와 같은 브라우저를 쓰도록 실행 파일에 링크를 건다.
# 그 위치는 Playwright에게 묻는다. 디렉토리 이름은 버전과 CPU 구조에 따라 달라서
# (arm64에서 1.60은 chrome-linux, 1.65는 chrome-linux-arm64) 이름으로 찾으면 Playwright를
# 올릴 때 빌드가 깨진다.
#
# libatomic1: Playwright 1.65의 드라이버(패키지에 들어 있는 node)가 arm64에서 이
# 라이브러리를 요구하는데 slim 이미지에는 없다. 없으면 `playwright` 명령이 시작하지
# 못하고, 시나리오 실행도 같은 이유로 실패한다.
USER root
RUN apt-get update \
    && apt-get install --yes --no-install-recommends libatomic1 \
    && playwright install --with-deps chromium \
    && chromium_path="$(python -c 'from playwright.sync_api import sync_playwright; playwright = sync_playwright().start(); print(playwright.chromium.executable_path); playwright.stop()')" \
    && test -x "${chromium_path}" \
    && ln -s "${chromium_path}" /usr/local/bin/chromium \
    && chown -R aim:aim /ms-playwright
USER aim

# 여기부터가 배포마다 바뀌는 부분이다. 이 아래에는 가벼운 단계만 둔다.
# README.md는 pyproject.toml의 readme로, 프로젝트 자체를 설치할 때 필요하다.
COPY --chown=aim:aim README.md ./
COPY --chown=aim:aim apps/api/src ./apps/api/src
COPY --chown=aim:aim apps/worker/src ./apps/worker/src
COPY --chown=aim:aim migrations ./migrations
RUN uv sync --frozen --no-dev

CMD ["celery", "-A", "aim_worker.celery_app.celery_app", "worker", "--loglevel=INFO", "--concurrency=1"]
