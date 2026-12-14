import { expect, test } from "@playwright/test";

test("deployed portal loads safely and starts Microsoft sign-in", async ({ page }) => {
  const url = process.env.PORTAL_URL;
  if (!url) throw new Error("Set PORTAL_URL to the deployed development portal.");
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const response = await page.goto(url);
  const policy = response?.headers()["content-security-policy"] ?? "";
  expect(policy).toContain("https://graph.microsoft.com");
  expect(policy).toMatch(/img-src[^;]*blob:/);
  await expect(page.getByRole("img", { name: "WaveAlert360", exact: true })).toBeVisible();
  await expect(page.locator("#status")).toContainText("Access is invitation-only", { timeout: 30000 });
  await expect(page.locator("#workspace")).toBeHidden();
  await expect(page.locator(".notice")).toContainText("Live light control, tests and overrides are disabled");
  await expect(page.locator("#session")).toBeHidden();
  await expect(page.locator("#account-email")).toBeHidden();
  expect(await page.locator("body").evaluate(node => getComputedStyle(node).colorScheme)).toBe("dark");
  expect(errors).toEqual([]);
  await page.getByRole("button", { name: "Sign in with Microsoft" }).click();
  await expect(page.locator('input[name="loginfmt"]')).toBeVisible({ timeout: 30000 });
  expect(new URL(page.url()).hostname).toMatch(/(^|\.)microsoftonline\.com$/);
  expect(errors).toEqual([]);
});
