import { expect, test } from "@playwright/test";

/**
 * 개인정보 안내는 로그인하지 않은 사람이 가입 전에 읽을 수 있어야 한다.
 * 페이지가 있어도 가는 길이 끊기면 없는 것과 같으므로, 두 입구를 실제로 눌러 본다.
 */

test("홈 하단의 링크로 개인정보 안내를 연다", async ({ page }) => {
  await page.goto("/");
  // 홈의 footer는 main 안에 있어 contentinfo 역할을 갖지 않는다. 요소 이름으로 찾는다.
  await page.locator("footer").getByRole("link", { name: "개인정보 안내" }).click();

  await expect(page).toHaveURL(/\/privacy$/);
  await expect(page.getByRole("heading", { level: 1, name: "개인정보 안내" })).toBeVisible();
  // 안내의 뼈대: 무엇을 저장하는지, 어디로 보내는지, 어떻게 지우는지.
  for (const heading of ["저장하는 것", "밖으로 보내는 곳", "지우는 방법"]) {
    await expect(page.getByRole("heading", { level: 2, name: heading })).toBeVisible();
  }
});

test("가입 화면에서 개인정보 안내로 갈 수 있다", async ({ page }) => {
  await page.goto("/signup");
  await page.getByRole("link", { name: "개인정보 안내" }).click();

  await expect(page).toHaveURL(/\/privacy$/);
  await expect(page.getByRole("heading", { level: 1, name: "개인정보 안내" })).toBeVisible();
});
