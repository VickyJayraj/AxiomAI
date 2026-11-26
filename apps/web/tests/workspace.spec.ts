import path from "node:path";
import { expect, test } from "@playwright/test";

const identity = "browser-" + process.pid;
const apiURL = process.env.AXIOM_TEST_WEB_URL ?? "http://127.0.0.1:3000";

test.beforeEach(async ({ page }) => {
  await page.route(apiURL + "/v1/**", route => route.continue({ headers: { ...route.request().headers(), "X-Dev-User": identity } }));
});

test("load, validate, inspect and pin the retail analysis", async ({ page }, info) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Follow the evidence." })).toBeVisible();
  if (process.env.AXIOM_SCREENSHOTS) await page.screenshot({ path: info.outputPath("landing.png") });

  await page.getByRole("link", { name: "Try the retail sample" }).click();
  await expect(page.getByLabel("Dataset", { exact: true })).not.toHaveValue("", { timeout: 20_000 });
  await expect(page.getByText("4,644 rows · 13 columns")).toBeVisible();
  await page.getByRole("button", { name: "Run analysis" }).click();
  await expect(page.getByRole("heading", { name: "Retail performance" })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("Analysis complete", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Product costs · Furniture" })).toBeVisible();
  await expect(page.getByText("-$207,000.00", { exact: true })).toBeVisible();
  await expect(page.getByText("26.76%", { exact: true }).first()).toBeVisible();

  await page.getByRole("button", { name: "Inspect evidence for Monthly performance" }).click();
  const evidence = page.getByRole("dialog", { name: "Monthly performance" });
  await expect(evidence.getByText("Validated evidence", { exact: false })).toBeVisible();
  await evidence.getByText("Compiled query and parameters").click();
  await expect(evidence.locator("pre")).toContainText("FROM dataset");
  const download = page.waitForEvent("download");
  await evidence.getByRole("button", { name: "Download CSV" }).click();
  expect((await download).suggestedFilename()).toBe("axiom-evidence.csv");
  await evidence.getByRole("button", { name: "Close dialog" }).click();

  if (process.env.AXIOM_SCREENSHOTS) {
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: info.outputPath("report.png"), fullPage: true });
  }
  await page.getByRole("button", { name: "Pin Monthly performance" }).click();
  await expect(page.getByText("Pinned to your dashboard.")).toBeVisible();
  await page.getByRole("button", { name: "Dashboard", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Monthly performance" })).toBeVisible();

  await page.reload();
  await page.getByRole("button", { name: "Dashboard", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Monthly performance" })).toBeVisible();
});

test("upload a CSV and inspect a grouped aggregation on a narrow viewport", async ({ page, request }) => {
  const response = await request.post(apiURL + "/v1/workspaces", { headers: { "X-Dev-User": identity }, data: { name: "Mobile upload" } });
  expect(response.ok()).toBeTruthy();
  const workspace = await response.json();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/workspace");
  await page.getByRole("button", { name: "Toggle navigation" }).click();
  await page.getByRole("combobox", { name: "Switch workspace" }).selectOption(workspace.id);
  await page.getByRole("button", { name: "Upload dataset", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Upload a dataset" });
  await dialog.getByLabel("CSV or Excel file").setInputFiles({
    name: path.basename("state-sales.csv"), mimeType: "text/csv",
    buffer: Buffer.from("State,Sales\nOregon,80\nTexas,195\nOregon,60\n"),
  });
  await dialog.getByRole("button", { name: "Upload and profile" }).click();
  await expect(page.getByText("3 rows", { exact: true })).toBeVisible({ timeout: 30_000 });
  await page.getByRole("button", { name: "Analyze", exact: true }).click();
  await page.getByRole("textbox", { name: "Question" }).fill("Sum Sales by State");
  await page.getByRole("button", { name: "Run analysis" }).click();
  await expect(page.getByRole("heading", { name: "Dataset summary" })).toBeVisible({ timeout: 30_000 });
  await page.getByText("View chart data").click();
  await expect(page.getByRole("cell", { name: "195", exact: true })).toBeVisible();
  await expect(page.getByRole("cell", { name: "140", exact: true })).toBeVisible();
  const dimensions = await page.evaluate(() => [document.documentElement.clientWidth, document.documentElement.scrollWidth]);
  expect(dimensions[1]).toBe(dimensions[0]);
});

test("shows exact cents beyond JavaScript's safe integer range", async ({ page, request }) => {
  const response = await request.post(apiURL + "/v1/workspaces", { headers: { "X-Dev-User": identity }, data: { name: "Exact currency" } });
  expect(response.ok()).toBeTruthy();
  const workspace = await response.json();
  await page.goto("/workspace");
  await page.getByRole("combobox", { name: "Switch workspace" }).selectOption(workspace.id);
  await page.getByRole("button", { name: "Upload dataset", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Upload a dataset" });
  await dialog.getByLabel("CSV or Excel file").setInputFiles({
    name: "exact-currency.csv", mimeType: "text/csv",
    buffer: Buffer.from([
      "order_line_id,order_date,region,category,channel,currency,units,returned_units,list_price_cents,discount_per_unit_cents,unit_cost_cents,return_handling_per_unit_cents",
      "a,2025-04-01,East,Furniture,Retail,USD,1000000000,0,999999999,0,0,0",
      "b,2025-04-02,East,Furniture,Retail,USD,1,0,1,0,0,0", "",
    ].join("\n")),
  });
  await dialog.getByRole("button", { name: "Upload and profile" }).click();
  await expect(page.getByText("2 rows", { exact: true })).toBeVisible({ timeout: 20_000 });
  await page.getByRole("button", { name: "Analyze", exact: true }).click();
  await page.getByRole("textbox", { name: "Question" }).fill("What was net revenue in Q2 2025?");
  await page.getByRole("button", { name: "Run analysis" }).click();
  await expect(page.getByRole("cell", { name: "$9,999,999,990,000,000.01", exact: true }).first()).toBeVisible({ timeout: 20_000 });
});
