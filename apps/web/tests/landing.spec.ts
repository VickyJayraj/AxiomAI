import { expect, test } from "@playwright/test";

test("landing scrolls the scene and glass at different rates and reveals the story", async ({ page }, info) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Follow the evidence." })).toBeVisible();
  const header = page.getByRole("navigation", { name: "Primary" });
  const originalY = await header.evaluate(node => node.getBoundingClientRect().top);
  const hero = page.locator(".hero");
  const reveal = page.getByRole("heading", { name: "From spreadsheet to evidence." }).locator("..");
  await expect(page.locator(".landing")).toHaveAttribute("data-motion", "on");
  await expect(reveal).toHaveCSS("opacity", "0");
  if (process.env.AXIOM_SCREENSHOTS) await page.screenshot({ path: info.outputPath("landing.png") });
  await page.evaluate(() => window.scrollTo({ top: 400, behavior: "instant" }));
  await expect.poll(() => hero.evaluate(node => {
    const style = (node as HTMLElement).style;
    const scene = parseFloat(style.getPropertyValue("--scene-shift"));
    const glass = parseFloat(style.getPropertyValue("--glass-shift"));
    return scene > 120 && glass < -48;
  })).toBe(true);
  await expect(reveal).toHaveAttribute("data-visible", "");
  await expect(reveal).toHaveCSS("opacity", "1");
  await page.getByRole("heading", { name: "Sales rose. Profit fell." }).scrollIntoViewIfNeeded();
  await expect(page.locator(".contribution-card")).toHaveCSS("opacity", "1");
  await expect(header.getByRole("link", { name: "Sign in" })).toBeInViewport();
  expect(await header.evaluate(node => node.getBoundingClientRect().top)).toBeCloseTo(originalY);
  await header.getByRole("link", { name: "How it works" }).click();
  await expect(page).toHaveURL(/#workflow$/);
  await expect(reveal).toBeInViewport();
  if (process.env.AXIOM_SCREENSHOTS) await page.screenshot({ path: info.outputPath("benchmark.png") });
});

test("the mobile landing respects reduced motion and keeps all content discoverable", async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  await expect(page.locator(".landing")).not.toHaveAttribute("data-motion", "on");
  await expect(page.locator(".workflow-card").first()).toHaveCSS("opacity", "1");
  await page.evaluate(() => window.scrollTo({ top: 400, behavior: "instant" }));
  await expect(page.getByRole("navigation", { name: "Primary" }).getByRole("link", { name: "Sign in" })).toBeInViewport();
  const shift = await page.locator(".hero").evaluate(node => (node as HTMLElement).style.getPropertyValue("--scene-shift"));
  expect(shift).toBe("");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  if (process.env.AXIOM_SCREENSHOTS) {
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
    await page.screenshot({ path: info.outputPath("mobile.png"), fullPage: true });
  }
});

test("the main navigation opens a dedicated sign-in page", async ({ page }, info) => {
  await page.goto("/");
  await page.getByRole("navigation", { name: "Primary" }).getByRole("link", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/sign-in/);
  await expect(page.getByRole("heading", { name: "Pick up where you left off." })).toBeVisible();
  if (process.env.AXIOM_TEST_CLERK) {
    await expect(page.getByRole("heading", { name: "Sign in to Axiom AI" })).toBeVisible({ timeout: 30_000 });
    await expect(page.getByLabel("Email address")).toBeVisible();
  } else {
    await expect(page.getByRole("link", { name: "Open local workspace" })).toBeVisible();
  }
  if (process.env.AXIOM_SCREENSHOTS) await page.screenshot({ path: info.outputPath("sign-in.png") });
});
