import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  EMAIL_VERIFICATION_LINK_HOURS,
  INCIDENT_RESULT_FILE_RETENTION_DAYS,
  LOCAL_DATABASE_BACKUP_RETENTION_DAYS,
  LOCAL_RESULT_FILE_BACKUP_RETENTION_DAYS,
  LOG_CAP_MEGABYTES_PER_SERVICE,
  MAX_SCREENSHOTS_SENT_FOR_INVESTIGATION,
  PASSWORD_RESET_LINK_MINUTES,
  REQUEST_COUNT_WINDOW_SECONDS,
  RESULT_FILE_RETENTION_DAYS,
  SESSION_IDLE_MINUTES
} from "./privacyFacts";

function readRepositoryFile(pathFromRepositoryRoot: string): string {
  return readFileSync(
    fileURLToPath(new URL(`../../../${pathFromRepositoryRoot}`, import.meta.url)),
    "utf-8"
  );
}

/** `30`, `43_200`, `60 * 24` 같은 정수 곱을 읽는다. 그 밖의 식이면 조용히 넘어가지 않고 실패한다. */
function readIntegerProduct(expression: string): number {
  const factors = expression.split("*").map((factor) => factor.trim().replace(/_/g, ""));

  if (factors.some((factor) => !/^\d+$/.test(factor))) {
    throw new Error(`Cannot read "${expression}" as a product of integers.`);
  }

  return factors.reduce((product, factor) => product * Number(factor), 1);
}

/** 파일에서 pattern의 첫 번째 묶음을 숫자로 읽는다. */
function readNumber(pathFromRepositoryRoot: string, pattern: RegExp): number {
  const match = pattern.exec(readRepositoryFile(pathFromRepositoryRoot));

  if (match === null) {
    throw new Error(`${pattern} was not found in ${pathFromRepositoryRoot}`);
  }

  return readIntegerProduct(match[1]);
}

const API_CONFIG = "apps/api/src/aim_api/config.py";
const COMPOSE = "infra/compose.yaml";

// 안내 페이지의 숫자는 서버 설정을 옮겨 적은 것이다. 설정이 바뀌었는데 안내가 그대로면
// 공개된 글이 거짓이 된다 — 그때 이 테스트가 실패해 안내를 함께 고치게 한다.
// (운영 서버의 환경 변수로 덮어쓴 값은 여기서 볼 수 없다. docs/deployment/account-deletion.md)
describe("numbers stated in the privacy notice", () => {
  it.each([
    {
      fact: "how long result files are kept (code default)",
      stated: RESULT_FILE_RETENTION_DAYS,
      actual: () => readNumber(API_CONFIG, /^\s*artifact_retention_days: int = (.+?)\s*$/m)
    },
    {
      fact: "how long result files are kept (deployed default)",
      stated: RESULT_FILE_RETENTION_DAYS,
      actual: () => readNumber(COMPOSE, /\$\{ARTIFACT_RETENTION_DAYS:-(\d+)\}/)
    },
    {
      fact: "how long the result files of failed or incident checks are kept (code default)",
      stated: INCIDENT_RESULT_FILE_RETENTION_DAYS,
      actual: () =>
        readNumber(API_CONFIG, /^\s*artifact_incident_retention_days: int = (.+?)\s*$/m)
    },
    {
      fact: "how long the result files of failed or incident checks are kept (deployed default)",
      stated: INCIDENT_RESULT_FILE_RETENTION_DAYS,
      actual: () => readNumber(COMPOSE, /\$\{ARTIFACT_INCIDENT_RETENTION_DAYS:-(\d+)\}/)
    },
    {
      fact: "how long a login lasts without use (code default)",
      stated: SESSION_IDLE_MINUTES,
      actual: () =>
        readNumber(API_CONFIG, /^\s*jwt_access_token_expire_minutes: int = (.+?)\s*$/m)
    },
    {
      fact: "how long a login lasts without use (deployed default)",
      stated: SESSION_IDLE_MINUTES,
      actual: () => readNumber(COMPOSE, /\$\{JWT_ACCESS_TOKEN_EXPIRE_MINUTES:-(\d+)\}/)
    },
    {
      fact: "how long a password reset link works",
      stated: PASSWORD_RESET_LINK_MINUTES,
      actual: () =>
        readNumber(API_CONFIG, /^\s*password_reset_token_expire_minutes: int = (.+?)\s*$/m)
    },
    {
      fact: "how long an email verification link works",
      stated: EMAIL_VERIFICATION_LINK_HOURS * 60,
      actual: () =>
        readNumber(API_CONFIG, /^\s*email_verification_token_expire_minutes: int = (.+?)\s*$/m)
    },
    {
      fact: "how much log each service keeps",
      stated: LOG_CAP_MEGABYTES_PER_SERVICE,
      actual: () =>
        readNumber(COMPOSE, /max-size: "(\d+)m"/) * readNumber(COMPOSE, /max-file: "(\d+)"/)
    },
    {
      fact: "how long database backups stay on the server",
      stated: LOCAL_DATABASE_BACKUP_RETENTION_DAYS,
      actual: () =>
        readNumber("scripts/backup-postgres.sh", /\$\{AIM_BACKUP_RETENTION_DAYS:-(\d+)\}/)
    },
    {
      fact: "how long result file backups stay on the server",
      stated: LOCAL_RESULT_FILE_BACKUP_RETENTION_DAYS,
      actual: () =>
        readNumber(
          "scripts/backup-artifacts.sh",
          /\$\{AIM_ARTIFACT_BACKUP_RETENTION_DAYS:-(\d+)\}/
        )
    },
    {
      fact: "how many failure screenshots an investigation sends to the model",
      stated: MAX_SCREENSHOTS_SENT_FOR_INVESTIGATION,
      actual: () =>
        readNumber(
          "apps/worker/src/aim_worker/agent/screenshots.py",
          /^MAX_SCREENSHOTS = (.+?)\s*$/m
        )
    },
    {
      fact: "the window in which requests per address are counted",
      stated: REQUEST_COUNT_WINDOW_SECONDS,
      actual: () =>
        readNumber(
          "apps/api/src/aim_api/services/rate_limit.py",
          /^DEFAULT_WINDOW_SECONDS = (.+?)\s*$/m
        )
    }
  ])("match the server: $fact", ({ stated, actual }) => {
    expect(stated).toBe(actual());
  });
});
