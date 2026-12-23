import { test, expect, type Page } from "@playwright/test";

interface ErrorGuards {
  pageErrors: string[];
  consoleErrors: string[];
  httpErrors: string[];
}

function attachErrorGuards(page: Page): ErrorGuards {
  const guards: ErrorGuards = {
    pageErrors: [],
    consoleErrors: [],
    httpErrors: [],
  };

  page.on("pageerror", (err) => {
    guards.pageErrors.push(err.message || String(err));
  });

  page.on("console", (msg) => {
    if (msg.type() === "error") {
      guards.consoleErrors.push(msg.text());
    }
  });

  page.on("response", (res) => {
    const status = res.status();
    if (status >= 400) {
      guards.httpErrors.push(`${status} ${res.request().method()} ${res.url()}`);
    }
  });

  return guards;
}

function assertCleanRun(guards: ErrorGuards): void {
  expect(guards.pageErrors, "Unexpected uncaught page errors").toEqual([]);
  expect(guards.consoleErrors, "Unexpected console.error messages").toEqual([]);
  expect(guards.httpErrors, "Unexpected HTTP >= 400 responses").toEqual([]);
}

async function assertZeroNaNInSvgs(page: Page): Promise<void> {
  const offending = await page.evaluate(() => {
    const bad: string[] = [];
    const svgs = Array.from(document.querySelectorAll("svg"));
    for (let i = 0; i < svgs.length; i += 1) {
      const html = svgs[i].outerHTML;
      if (html.includes("NaN")) {
        bad.push(`svg[${i}]: ${html.slice(0, 160)}`);
      }
    }
    return bad;
  });
  expect(offending, "SVG elements must not contain NaN").toEqual([]);
}

test.describe("AI_novel Core Offline E2E Smoke Suite", () => {
  test("1. Home Page (/) & Onboarding Wizard", async ({ page }) => {
    const guards = attachErrorGuards(page);

    const onboardingResPromise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/onboarding/status") &&
        res.request().method() === "GET"
    );

    await page.goto("/");

    const onboardingRes = await onboardingResPromise;
    expect(onboardingRes.status()).toBe(200);

    await expect(
      page.getByRole("heading", { name: "AI 创作工坊", exact: true })
    ).toBeVisible();
    await expect(
      page.getByRole("link", { name: "效能看板", exact: true })
    ).toBeVisible();

    // Onboarding status bar or expanded 3-step wizard renders cleanly
    await expect(
      page.getByText(
        /3 分钟完成 AI 创作工坊初始化|环境配置|创作环境已就绪/
      ).first()
    ).toBeVisible();

    assertCleanRun(guards);
  });

  test("2. Settings Page (/settings) & Task Queue", async ({ page }) => {
    const guards = attachErrorGuards(page);

    const healthPromise = page.waitForResponse(
      (res) =>
        res.url().endsWith("/api/health") && res.request().method() === "GET"
    );
    const tasksPromise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/tasks") && res.request().method() === "GET"
    );
    const probePromise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/settings/decision-gate/probe") &&
        res.request().method() === "GET"
    );

    await page.goto("/settings");

    expect((await healthPromise).status()).toBe(200);
    expect((await tasksPromise).status()).toBe(200);
    expect((await probePromise).status()).toBe(200);

    // System One (LiquidAI/d1-2B) card
    await expect(
      page.getByText(/LiquidAI\/d1-2B/).first()
    ).toBeVisible();

    // System Info & Backend Health & Task Queue
    await expect(page.getByRole("heading", { name: "系统信息" })).toBeVisible();
    await expect(page.getByText("正常运行")).toBeVisible();
    await expect(page.getByText(/共 \d+ 个任务/)).toBeVisible();

    assertCleanRun(guards);
  });

  test("3. Analytics Dashboard (/analytics) & Range Toggle", async ({ page }) => {
    const guards = attachErrorGuards(page);

    const initialSummary = page.waitForResponse(
      (res) =>
        res.url().includes("/api/analytics/summary") &&
        res.request().method() === "GET"
    );

    await page.goto("/analytics");
    expect((await initialSummary).status()).toBe(200);

    // 4 KPI cards
    await expect(page.getByText("累计估算花费", { exact: true })).toBeVisible();
    await expect(page.getByText("d1-2B 拦截省钱", { exact: true })).toBeVisible();
    await expect(page.getByText("毫秒级速度对比", { exact: true })).toBeVisible();
    await expect(page.getByText("总调用次数", { exact: true })).toBeVisible();

    // Toggle 近 7 天 -> HTTP 200
    const range7Promise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/analytics/summary") &&
        res.url().includes("days=7") &&
        res.request().method() === "GET"
    );
    await page.getByRole("button", { name: "近 7 天" }).click();
    expect((await range7Promise).status()).toBe(200);

    // Toggle 近 30 天 -> HTTP 200
    const range30Promise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/analytics/summary") &&
        res.url().includes("days=30") &&
        res.request().method() === "GET"
    );
    await page.getByRole("button", { name: "近 30 天" }).click();
    expect((await range30Promise).status()).toBe(200);

    await assertZeroNaNInSvgs(page);
    assertCleanRun(guards);
  });

  test("4. Novel Workshop (/novel/novel_e2e_smoke): Asset Bible, Editorial & Publishing", async ({
    page,
  }) => {
    const guards = attachErrorGuards(page);

    await page.goto("/novel/novel_e2e_smoke");

    // Title & 3 chapters overview
    await expect(
      page.getByRole("heading", { name: "青萍清算录" })
    ).toBeVisible();
    await expect(page.getByText("3 / 3")).toBeVisible();

    // --- Tab 1: 资产圣经 ---
    const assetBiblePromise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/novels/novel_e2e_smoke/asset-bible") &&
        res.request().method() === "GET"
    );
    await page.getByRole("button", { name: "资产圣经" }).click();
    expect((await assetBiblePromise).status()).toBe(200);

    await expect(
      page.getByText("IP 资产圣经 · 跨工坊统一资产中心")
    ).toBeVisible();
    await expect(page.locator("text=沈砚 >> visible=true").first()).toBeVisible();

    // --- Tab 2: 主编体检 ---
    // EditorialStudioPanel prefetches golden-three on mount
    const goldenThreePromise = page.waitForResponse(
      (res) =>
        res
          .url()
          .includes("/api/novels/novel_e2e_smoke/editorial/golden-three") &&
        res.request().method() === "GET"
    );
    await page.getByRole("button", { name: "主编体检" }).click();
    await expect(
      page.getByText("整卷 128K 全局体检 & 黄金三章精修台")
    ).toBeVisible();

    // Uncheck d1-2B checkbox so volume audit runs deterministically offline
    const dgCheckbox = page
      .locator("label", { hasText: "启用本地 d1-2B 128K 全卷审查" })
      .locator('input[type="checkbox"]');
    if (await dgCheckbox.isChecked()) {
      await dgCheckbox.uncheck();
    }

    const volumeAuditPromise = page.waitForResponse(
      (res) =>
        res
          .url()
          .includes("/api/novels/novel_e2e_smoke/editorial/volume-audit") &&
        res.request().method() === "POST"
    );
    await page.getByRole("button", { name: "运行整卷全局体检", exact: true }).click();
    expect((await volumeAuditPromise).status()).toBe(200);

    await expect(page.getByText("整卷健康分")).toBeVisible();
    await expect(page.locator("svg").first()).toBeVisible();
    await assertZeroNaNInSvgs(page);

    // Switch to 黄金三章精修台 (ensure prefetched golden-three returned 200)
    expect((await goldenThreePromise).status()).toBe(200);
    await page.getByRole("button", { name: "黄金三章精修台", exact: true }).click();

    await expect(page.getByText("黄金三章综合分")).toBeVisible();
    await expect(
      page.getByRole("button", { name: /第 1 章[\s\S]*查封令下/ })
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: /第 2 章[\s\S]*息不过本/ })
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: /第 3 章[\s\S]*债权人夜会/ })
    ).toBeVisible();
    await assertZeroNaNInSvgs(page);

    // --- Tab 3: 发布宣发 ---
    await page.getByRole("button", { name: "发布宣发" }).click();

    // Generate EPUB3
    const epubPromise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/novels/novel_e2e_smoke/publish/epub") &&
        res.request().method() === "POST"
    );
    await page.getByRole("button", { name: "生成标准 EPUB3 电子书" }).click();
    expect((await epubPromise).status()).toBe(200);
    await expect(
      page.getByRole("link", { name: /下载 \.epub 电子书/ })
    ).toBeVisible();

    // Compliance pre-check -> 100 / 100
    const compliancePromise = page.waitForResponse(
      (res) =>
        res
          .url()
          .includes("/api/novels/novel_e2e_smoke/publish/compliance-check") &&
        res.request().method() === "POST"
    );
    await page.getByRole("button", { name: "运行全书合规预检" }).click();
    expect((await compliancePromise).status()).toBe(200);
    await expect(page.getByText("100 / 100")).toBeVisible();

    // Generate 3:4 promo card -> preview <img> loads cleanly
    const promoCardPromise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/novels/novel_e2e_smoke/publish/promo-card") &&
        res.request().method() === "POST"
    );
    await page
      .getByRole("button", { name: "生成 3:4 高清推文封面卡" })
      .click();
    expect((await promoCardPromise).status()).toBe(200);

    const promoImg = page.locator('img[alt*="推文封面卡"]');
    await expect(promoImg).toBeVisible();
    await expect
      .poll(async () =>
        promoImg.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0)
      )
      .toBe(true);

    assertCleanRun(guards);
  });

  test("5. PPT Detail Page (/ppt/ppt_e2e_smoke) & Layout QC", async ({
    page,
  }) => {
    const guards = attachErrorGuards(page);

    const pptGetPromise = page.waitForResponse(
      (res) =>
        res.url().endsWith("/api/ppt/ppt_e2e_smoke") &&
        res.request().method() === "GET"
    );

    await page.goto("/ppt/ppt_e2e_smoke");
    expect((await pptGetPromise).status()).toBe(200);

    // 10 slides + download link
    await expect(page.getByText(/10 页/).first()).toBeVisible();
    await expect(
      page.getByRole("link", { name: /下载 \.pptx/ }).first()
    ).toBeVisible();

    // Run d1-2B layout QC -> HTTP 200 -> quality report banner renders
    const layoutQcPromise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/ppt/ppt_e2e_smoke/layout-qc") &&
        res.request().method() === "POST"
    );
    await page.getByRole("button", { name: /d1-2B 排版质检/ }).first().click();
    expect((await layoutQcPromise).status()).toBe(200);

    await expect(
      page.getByRole("heading", { name: "System One 排版与反 AI 空话质检报告" })
    ).toBeVisible();
    await expect(page.getByText("/ 10").first()).toBeVisible();

    assertCleanRun(guards);
  });
});
