import { expect, test, type Page } from "@playwright/test";
import { Client } from "pg";
import { E2E_DATABASE_URL_PG } from "../playwright.config";

/**
 * 핵심 사용자 여정: 가입 → 프로젝트 생성 → 도메인 인증 → 검사 시작 → 결과 화면.
 *
 * 이 저장소는 Playwright를 제품 기능으로 이미 돌리면서 자기 UI에는 쓰지 않고
 * 있었다. 이 스위트의 일차 목적은 인증 경로의 회귀 방어다 — httpOnly 쿠키
 * 전환(B-1)이 갈아엎을 부분이 정확히 여기라서, 그 작업 전에 안전망이 필요하다.
 *
 * 테스트 더블은 단 하나, 도메인 소유권 인증이다. 실제 인증은 대상 사이트에
 * meta 태그를 심어야 통과하는데 E2E가 example.com을 수정할 수는 없다. DB에서
 * verified_at을 직접 마킹한다 — 이 단계의 실검증은 lab 실험대 도그푸딩이
 * 담당한다. 'Meta 태그 확인' 버튼의 성공 뒤 화면을 보는 단계에서는 같은 더블을
 * 한 걸음 늘려, 그 요청에 DB가 아는 인증 상태를 그대로 돌려준다. 이메일 인증은
 * 더블이 필요 없다: SMTP 미설정 환경은 가입 즉시 인증 완료가 서비스의 실제
 * 동작이다.
 *
 * 검사는 QUEUED 표시까지만 본다. 완주에는 워커·Lighthouse·대상 사이트가
 * 필요해 E2E가 취약해지고, 이 스위트가 지키려는 것은 스캔 파이프라인이 아니라
 * 인증·CRUD·큐잉의 배선이다.
 */

const runId = Date.now();
const email = `e2e-${runId}@example.com`;
const password = "correct horse battery staple";
const projectName = `E2E ${runId}`;

async function markProjectVerified(name: string): Promise<void> {
  const client = new Client({ connectionString: E2E_DATABASE_URL_PG });
  await client.connect();
  try {
    const result = await client.query(
      "UPDATE projects SET verified_at = now() WHERE name = $1",
      [name]
    );
    if (result.rowCount !== 1) {
      throw new Error(`expected to verify exactly one project, matched ${result.rowCount}`);
    }
  } finally {
    await client.end();
  }
}

async function logIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.locator("#email").fill(email);
  await page.locator("#password").fill(password);
  await page.getByRole("button", { name: "로그인" }).click();
  await page.waitForURL("**/dashboard");
}

/** 대시보드에서 프로젝트 설정으로 들어가고, 주소에서 읽은 프로젝트 id를 돌려준다. */
async function openProjectSettings(page: Page): Promise<string> {
  const card = page.locator("article").filter({ hasText: projectName }).first();
  await card.getByRole("link", { name: "설정" }).click();
  await page.waitForURL(/\/projects\/[0-9a-f-]+\/settings/);
  const match = /\/projects\/([0-9a-f-]+)\/settings/.exec(page.url());
  if (!match) {
    throw new Error(`could not read the project id from ${page.url()}`);
  }
  return match[1];
}

test.describe.serial("핵심 플로우", () => {
  test("가입하면 자동 로그인되어 프로젝트 생성으로 이어진다", async ({ page }) => {
    await page.goto("/signup");
    await page.locator("#signup-email").fill(email);
    await page.locator("#signup-password").fill(password);
    await page.locator("#signup-confirm-password").fill(password);
    await page.getByRole("button", { name: /가입/ }).click();

    // SMTP 미설정 → 즉시 인증 → 자동 로그인 → 새 프로젝트 화면.
    await page.waitForURL("**/projects/new");
  });

  test("프로젝트를 만들면 도메인 인증 안내로 이어진다", async ({ page }) => {
    await logIn(page);
    await page.goto("/projects/new");
    await page.locator("#name").fill(projectName);
    await page.locator("#service_url").fill("https://example.com");
    await page.getByRole("button", { name: /생성|등록|저장/ }).click();

    // 신규 생성은 대시보드가 아니라 설정 화면으로 간다 — 도메인 인증(meta 태그)
    // 안내가 거기 있기 때문이다. 인증 전이라는 사실이 화면에 드러나야 한다.
    await page.waitForURL(/\/projects\/[0-9a-f-]+\/settings/);
    await expect(page.getByText(/인증/).first()).toBeVisible();

    // 대시보드는 막다른 길 대신 다음 행동을 보여야 한다(R3) — 미인증 프로젝트의
    // 주 행동은 "인증하기"이고, 온보딩 체크리스트가 남은 여정을 안내한다.
    await page.goto("/dashboard");
    const card = page.locator("article").filter({ hasText: projectName }).first();
    await expect(card.getByRole("link", { name: "인증하기" })).toBeVisible();
    await expect(card.getByText("도메인 인증")).toBeVisible();
    await expect(card.getByRole("link", { name: /핵심 흐름 시나리오/ })).toBeVisible();
    // 관제 스트립에도 인증 대기가 조치 항목으로 떠야 한다.
    await expect(page.getByRole("link", { name: new RegExp(`${projectName}.*인증 대기`) })).toBeVisible();
  });

  test("인증된 프로젝트는 검사를 시작해 대기 상태 화면에 도착한다", async ({ page }) => {
    await markProjectVerified(projectName);

    await logIn(page);
    const card = page.locator("article, section, li").filter({ hasText: projectName }).first();
    await card.getByRole("button", { name: "검사 시작" }).click();

    // 성공 시 검사 상세로 이동한다. 워커가 없으므로 QUEUED에 머문다 —
    // 여기까지가 이 스위트의 책임 범위다.
    await page.waitForURL(/\/projects\/[0-9a-f-]+\/check-runs\/[0-9a-f-]+/);
    await expect(page.getByText("대기 중").first()).toBeVisible();
    // 판정 헤더(R1)는 진행 중에도 첫 블록에서 상태를 말해야 한다.
    await expect(page.getByText("검사가 아직 진행 중입니다.")).toBeVisible();
  });

  test("서비스 URL의 호스트를 바꾸면 도메인 인증이 초기화되고 재인증을 안내한다", async ({ page }) => {
    await logIn(page);
    const card = page.locator("article").filter({ hasText: projectName }).first();
    await card.getByRole("link", { name: "설정" }).click();
    await page.waitForURL(/\/projects\/[0-9a-f-]+\/settings/);
    // 앞 단계에서 인증해 둔 상태로 출발한다.
    await expect(page.getByText("인증됨", { exact: true })).toBeVisible();

    // 경로만 바꾸는 것은 같은 호스트다 — 경고하지 않는다.
    await page.locator("#service_url").fill("https://example.com/pricing");
    await expect(page.getByText(/도메인 인증이 초기화/)).toHaveCount(0);

    // 호스트가 바뀌면 저장하기 전에 결과를 알린다.
    await page.locator("#service_url").fill("https://example.org");
    await expect(page.getByText(/저장하면 도메인 인증이 초기화/)).toBeVisible();

    await page.getByRole("button", { name: "프로젝트 저장" }).click();

    // 저장 뒤 대시보드로 떠나지 않는다 — 인증이 풀렸다는 사실과 다음 행동을
    // 인증 패널이 있는 이 화면에서 보여 준다. 화면을 보지 않는 사용자에게도
    // 전해지도록 알림 영역(role="status") 안에 나와야 한다.
    await expect(
      page.getByRole("status").filter({ hasText: /도메인 인증이 초기화되었습니다/ })
    ).toBeVisible();
    await expect(page).toHaveURL(/\/projects\/[0-9a-f-]+\/settings/);
    await expect(page.getByText("미인증", { exact: true })).toBeVisible();
    await expect(page.locator("#service_url")).toHaveValue("https://example.org/");

    // 대시보드도 인증 대기로 돌아간다.
    await page.goto("/dashboard");
    await expect(
      page.getByRole("link", { name: new RegExp(`${projectName}.*인증 대기`) })
    ).toBeVisible();
  });

  test("새 호스트를 다시 인증하면 초기화 안내가 사라진다", async ({ page }) => {
    // 앞 단계가 호스트를 옮겨 인증이 풀려 있다. 인증된 프로젝트에서 다시 출발한다.
    await markProjectVerified(projectName);
    await logIn(page);
    await openProjectSettings(page);
    await expect(page.getByText("인증됨", { exact: true })).toBeVisible();

    await page.locator("#service_url").fill("https://example.net");
    await page.getByRole("button", { name: "프로젝트 저장" }).click();
    const resetNotice = page
      .getByRole("status")
      .filter({ hasText: /도메인 인증이 초기화되었습니다/ });
    await expect(resetNotice).toBeVisible();
    await expect(page.getByText("미인증", { exact: true })).toBeVisible();

    // 재인증이 실제로 통과하려면 대상 사이트에 meta 태그가 있어야 한다(파일 머리말의
    // 테스트 더블). DB에 인증을 마킹하고, 'Meta 태그 확인' 요청에는 서버가 지금 알고
    // 있는 인증 상태를 그대로 돌려준다 — 화면이 성공 응답을 받은 뒤의 동작만 본다.
    await markProjectVerified(projectName);
    await page.route("**/projects/*/verify", async (route) => {
      if (route.request().method() !== "POST") {
        await route.fallback();
        return;
      }
      const verification = await page.request.get(
        route.request().url().replace(/\/verify$/, "/verification")
      );
      await route.fulfill({ status: 200, json: await verification.json() });
    });
    await page.getByRole("button", { name: "Meta 태그 확인" }).click();

    await expect(page.getByText("인증됨", { exact: true })).toBeVisible();
    // 인증이 끝났는데 "초기화되었습니다 … 검사는 실행되지 않습니다"가 남아 있으면
    // 화면이 서로 다른 말을 한다.
    await expect(resetNotice).toHaveCount(0);
  });

  test("알림 설정 저장은 다른 탭에서 바꾼 서비스 URL과 도메인 인증을 되돌리지 않는다", async ({
    page
  }) => {
    await logIn(page);
    const projectId = await openProjectSettings(page);

    // 이 탭은 알림 화면을 열어 둔다. 화면이 불러온 서비스 URL은 지금 값(example.net)이다.
    await page.goto(`/projects/${projectId}/alerts`);
    await expect(page.getByText("https://example.net/")).toBeVisible();

    // 그 사이 다른 탭에서 서비스 URL의 호스트를 옮기고 새 호스트를 인증한다.
    const otherTab = await page.context().newPage();
    await otherTab.goto(`/projects/${projectId}/settings`);
    await expect(otherTab.locator("#service_url")).toHaveValue("https://example.net/");
    await otherTab.locator("#service_url").fill("https://example.org");
    await otherTab.getByRole("button", { name: "프로젝트 저장" }).click();
    await expect(otherTab.getByText("미인증", { exact: true })).toBeVisible();
    await markProjectVerified(projectName);
    await otherTab.close();

    // 열어 둔 알림 화면에서 저장한다 — 알림 설정만 바뀌어야 한다.
    await page.getByRole("button", { name: "알림 설정 저장" }).click();
    await expect(page.getByText(/알림 채널 설정을 저장했습니다/)).toBeVisible();

    await page.goto(`/projects/${projectId}/settings`);
    await expect(page.locator("#service_url")).toHaveValue("https://example.org/");
    await expect(page.getByText("인증됨", { exact: true })).toBeVisible();
  });

  test("정기 검사에 시나리오 포함은 정기 검사를 켜야 고를 수 있고 저장하면 유지된다", async ({
    page
  }) => {
    await logIn(page);
    await openProjectSettings(page);
    const scheduledScans = page.locator("#scheduled_scans_enabled");
    const scheduledScenarios = page.locator("#scheduled_scenarios_enabled");

    // 정기 검사가 꺼져 있으면 시나리오 포함은 고를 수 없다.
    await expect(scheduledScans).not.toBeChecked();
    await expect(scheduledScenarios).toBeDisabled();

    await scheduledScans.check();
    await scheduledScenarios.check();
    await page.getByRole("button", { name: "프로젝트 저장" }).click();
    await page.waitForURL("**/dashboard");

    await openProjectSettings(page);
    await expect(scheduledScans).toBeChecked();
    await expect(scheduledScenarios).toBeChecked();

    // 정기 검사를 끄면 시나리오 포함도 꺼진 값으로 저장된다 — 정기 검사를 다시 켜도
    // 체크가 따라 돌아오지 않는다.
    await scheduledScans.uncheck();
    await expect(scheduledScenarios).not.toBeChecked();
    await page.getByRole("button", { name: "프로젝트 저장" }).click();
    await page.waitForURL("**/dashboard");

    await openProjectSettings(page);
    await expect(scheduledScans).not.toBeChecked();
    await scheduledScans.check();
    await expect(scheduledScenarios).toBeEnabled();
    await expect(scheduledScenarios).not.toBeChecked();
  });

  test("로그아웃하면 대시보드가 로그인으로 안내한다", async ({ page }) => {
    await logIn(page);
    // 로그아웃은 계정 드롭다운(aria-label="계정 메뉴") 안의 menuitem이다.
    await page.getByRole("button", { name: "계정 메뉴" }).click();
    await page.getByRole("menuitem", { name: "로그아웃" }).click();
    // 로그아웃은 서버가 쿠키를 지운 뒤(응답 완료 후) 홈으로 이동한다.
    // 그 이동을 기다리지 않고 goto 하면 앱의 이동이 테스트의 이동을 중단시킨다.
    await page.waitForURL((url) => url.pathname === "/");

    await page.goto("/dashboard");
    await expect(page.getByRole("link", { name: "로그인 페이지로 이동" })).toBeVisible();
  });
});

test("문서 응답은 nonce CSP를 싣고, script-src에 unsafe-inline이 없다", async ({ page }) => {
  const response = await page.goto("/login");
  const csp = response?.headers()["content-security-policy"] ?? "";

  expect(csp).toContain("nonce-");
  expect(csp).toContain("strict-dynamic");
  const scriptSrc = csp.split(";").find((d) => d.trim().startsWith("script-src")) ?? "";
  expect(scriptSrc).not.toContain("unsafe-inline");
  // CSP가 걸린 채로도 하이드레이션이 살아 있어야 한다 — 폼이 동작하면 산 것이다.
  await page.locator("#email").fill("csp@example.com");
  await expect(page.locator("#email")).toHaveValue("csp@example.com");
});

test("잘못된 비밀번호는 대시보드에 들어가지 못한다", async ({ page }) => {
  await page.goto("/login");
  await page.locator("#email").fill(email);
  await page.locator("#password").fill("definitely-wrong-password");
  await page.getByRole("button", { name: "로그인" }).click();

  // 어떤 문구를 쓰든, 핵심 계약은 "대시보드로 넘어가지 않는다"이다.
  await page.waitForTimeout(1_500);
  expect(page.url()).not.toContain("/dashboard");
});
