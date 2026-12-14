import { expect, test, type Page } from "@playwright/test";
import { join } from "node:path";

const baseUrl = "http://127.0.0.1:4280";
const userId = "72c31c2f-2331-48fe-a11b-d3a6e2d22222";
const tenants = [{ tenantId: "tenant-a", name: "Coastal Agency" }, { tenantId: "tenant-b", name: "Harbor District" }];
const sites = [
  { siteId: "site-a", tenantId: "tenant-a", name: "North Beach", latitude: 37, longitude: -122, sourceStatus: "OK", sourceFreshness: "FRESH", lastSuccessAt: new Date().toISOString(), warningDecision: "REVIEW_REQUIRED", alertsJson: "[]", errorCode: null },
  { siteId: "site-b", tenantId: "tenant-b", name: "South Cove", latitude: 38, longitude: -122, sourceStatus: "ERROR", sourceFreshness: "STALE_OR_UNAVAILABLE", lastSuccessAt: null, warningDecision: "REVIEW_REQUIRED", alertsJson: "[]", errorCode: "NWS_UNAVAILABLE" },
];
const device = { deviceId: "device-a", unitId: "WA360-000001", manufacturerSerial: "SIMULATED-NOT-HARDWARE", factoryMac: "02:00:00:36:00:01", tenantId: "tenant-a", siteId: "site-a", position: "North entrance", version: 1, connectivity: "OFFLINE", lastSeenAt: null, reportedMode: null, outputsJson: null, faultsJson: "[]", desiredVersion: 1, appliedVersion: null };

// Only the local Vite import is intercepted; no test identity or bypass ships in the application.
async function workspace(page: Page, role = "PlatformAdmin", options: {
  denied?: boolean; empty?: boolean; multipleAccounts?: boolean; photo?: "available" | "error" | "consent" | "invalid";
  device?: Partial<{ manufacturerSerial: string | null; connectivity: string; lastSeenAt: string | null; outputsJson: string | null }>;
} = {}) {
  const errors: string[] = [];
  const calls: string[] = [];
  let warningControl = {
    version: 0, deviceVersion: 1, mode: "AUTOMATIC",
    override: null as { color: string; reason: string; expiresAt: string; operator: string } | null,
    automaticColor: null, automaticReason: "NWS-to-color rules are not active.", hardwareControlEnabled: false,
  };
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/config.json", route => route.fulfill({ json: {
    tenantId: "test-directory", clientId: "test-client", apiClientId: "test-api", apiUrl: "https://api.wavealert360.test",
  } }));
  await page.route("**/node_modules/.vite/deps/@azure_msal-browser.js*", route => route.fulfill({
    contentType: "application/javascript",
    body: `
      const account = { name: "Test Administrator", username: "admin@example.test", idTokenClaims: { email: "admin@example.test" } };
      export class InteractionRequiredAuthError extends Error {}
      export class PublicClientApplication {
        async initialize() {}
        async handleRedirectPromise() { return null; }
        getAllAccounts() { return ${options.multipleAccounts ? '[account, { ...account, username: "other@example.test" }]' : "[account]"}; }
        setActiveAccount() {}
        getActiveAccount() { return ${options.multipleAccounts ? "null" : "account"}; }
        async acquireTokenSilent(request) {
          if (request.scopes.includes("https://graph.microsoft.com/User.Read")) {
            ${options.photo === "consent" ? 'throw new InteractionRequiredAuthError("consent_required");' : 'return { accessToken: "graph-photo-fixture-token" };'}
          }
          return { accessToken: "ui-fixture-not-a-real-token" };
        }
      }`,
  }));
  await page.route("https://graph.microsoft.com/v1.0/me/photo/$value", async route => {
    expect(route.request().headers().authorization).toBe("Bearer graph-photo-fixture-token");
    if (options.photo === "available") await route.fulfill({ contentType: "image/png", path: join("public", "wavealert360-icon.png") });
    else if (options.photo === "error") await route.fulfill({ status: 503, json: { error: { code: "Unavailable" } } });
    else if (options.photo === "invalid") await route.fulfill({ contentType: "image/png", body: "not-an-image" });
    else await route.fulfill({ status: 404, json: { error: { code: "ImageNotFound" } } });
  });
  await page.route("https://api.wavealert360.test/api/v1/**", async route => {
    expect(route.request().headers().authorization).toBe("Bearer ui-fixture-not-a-real-token");
    const path = new URL(route.request().url()).pathname.split("/api/v1/")[1];
    calls.push(path);
    if (options.denied) {
      await route.fulfill({ status: 403, json: { error: { code: "ACCESS_DENIED", message: "Your identity has no WaveAlert360 access assignment." } } });
      return;
    }
    const operator = role === "Operator";
    if (path === "devices/device-a/warning-control") {
      if (route.request().method() === "PUT") {
        const body = route.request().postDataJSON() as { color: string; reason: string; expiresAt: string; expectedVersion: number; expectedDeviceVersion: number };
        expect(body.expectedVersion).toBe(warningControl.version);
        expect(body.expectedDeviceVersion).toBe(1);
        warningControl = { ...warningControl, version: warningControl.version + 1, mode: "OPERATOR",
          override: { color: body.color, reason: body.reason, expiresAt: body.expiresAt, operator: "Test Administrator" } };
      } else if (route.request().method() === "DELETE") {
        warningControl = { ...warningControl, version: warningControl.version + 1, mode: "AUTOMATIC", override: null };
      }
      await route.fulfill({ json: warningControl }); return;
    }
    const responses: Record<string, unknown> = {
      me: { userId, role, memberships: operator ? [{ tenantId: "tenant-a", siteId: "site-a" }] : [] },
      tenants: options.empty ? [] : operator ? tenants.slice(0, 1) : tenants,
      sites: options.empty ? [] : operator ? sites.slice(0, 1) : sites,
      devices: options.empty ? [] : [{ ...device, ...options.device }],
      access: [{ userId, displayName: "Test Administrator", objectId: "test-directory-object", role, isEnabled: true, accessId: null, tenantId: null, siteId: null }],
      audit: [],
    };
    if (!(path in responses)) throw new Error(`Unexpected fixture request: ${path}`);
    await route.fulfill({ json: responses[path] });
  });
  await page.goto(baseUrl);
  return { errors, calls };
}

test("identity, role and scope stay visible across dashboard navigation", async ({ page }) => {
  const { errors } = await workspace(page);
  await expect(page.locator("#workspace")).toBeVisible();
  await expect(page.locator("#account-name")).toHaveText("Test Administrator");
  await expect(page.locator("#account-email")).toHaveText("admin@example.test");
  await expect(page.locator("#account-role")).toHaveText("Platform Admin");
  await expect(page.locator("#identity")).toContainText("All tenants, sites and devices");
  await expect(page.locator(".topbar")).not.toContainText(userId);
  await expect(page.locator("#summary")).toContainText("1 / 2");
  await expect(page.locator("#site-cards")).toContainText("NWS data current");
  await expect(page.locator("#site-cards")).toContainText("NWS data needs attention");
  await expect(page.locator("#attention")).toContainText("1 device is not connected");
  await expect(page.locator("#attention")).toContainText("1 NWS feed needs attention");
  await page.getByRole("navigation").getByRole("button", { name: "Devices", exact: true }).click();
  await expect(page.locator("#devices")).toBeVisible();
  await expect(page.locator("#devices-table")).toContainText("Simulated");
  await expect(page.locator("#account-email")).toBeVisible();
  await page.locator("#devices-table summary").click();
  await page.locator("#devices-table").getByRole("button", { name: "Details", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("No report received");
  await expect(page.getByRole("dialog")).toContainText("Factory MAC");
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await page.locator("#devices-table summary").click();
  await page.locator("#account").click();
  await expect(page.getByRole("dialog")).toContainText("Your account & access");
  await expect(page.getByRole("dialog")).toContainText("All tenants, sites and devices");
  await expect(page.locator(".technical-details")).not.toHaveAttribute("open");
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await page.screenshot({ path: test.info().outputPath("dark-devices.png"), fullPage: true });
  await page.getByRole("navigation").getByRole("button", { name: "Dashboard", exact: true }).click();
  await page.screenshot({ path: test.info().outputPath("dark-dashboard.png"), fullPage: true });
  expect(errors).toEqual([]);
});

test("reported light pulse stops when reports age out and respects reduced motion", async ({ page }) => {
  const now = new Date();
  await page.clock.install({ time: now });
  await workspace(page, "Operator", { device: {
    manufacturerSerial: null, connectivity: "ONLINE", lastSeenAt: new Date(now.getTime() - 10_000).toISOString(),
    outputsJson: '{"red":true,"yellow":false,"green":false}',
  } });
  await page.getByRole("navigation").getByRole("button", { name: "Devices", exact: true }).click();
  const report = page.locator("#devices-table .device-report");
  await expect(report).toHaveClass(/is-current/);
  await expect(report).toContainText("Device reports RED");
  expect(await report.locator(".light-dot").evaluate(node => getComputedStyle(node).animationName)).toBe("report-pulse");
  await page.emulateMedia({ reducedMotion: "reduce" });
  expect(await report.locator(".light-dot").evaluate(node => getComputedStyle(node).animationName)).toBe("none");
  await page.clock.fastForward(171_000);
  await expect(report).not.toHaveClass(/is-current/);
  await expect(report).toContainText("Device not reporting");
});

test("software override requires Submit and keeps reported color separate from operator choice", async ({ page }) => {
  const { errors } = await workspace(page, "Operator", { device: {
    manufacturerSerial: null, connectivity: "ONLINE", lastSeenAt: new Date().toISOString(),
    outputsJson: '{"red":true,"yellow":false,"green":false}',
  } });
  const writes: string[] = [];
  page.on("request", request => {
    if (request.url().endsWith("/warning-control") && request.method() !== "GET") writes.push(request.method());
  });
  await page.getByRole("navigation").getByRole("button", { name: "Devices", exact: true }).click();
  await page.locator("#devices-table summary").click();
  await page.getByRole("button", { name: "Warning control", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Based on NWS data: Not available");
  await expect(dialog.getByRole("button", { name: "Use NWS", exact: true })).toBeDisabled();
  await dialog.getByRole("button", { name: "Keep current color", exact: true }).click();
  await expect(dialog.getByRole("radio", { name: "RED", exact: true })).toBeChecked();
  await dialog.getByRole("radio", { name: "GREEN", exact: true }).check();
  expect(writes).toEqual([]);
  await dialog.getByLabel("Why are you changing the color?").fill("Synthetic operator test");
  const future = new Date(Date.now() + 7_200_000);
  const local = new Date(future.getTime() - future.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
  await dialog.getByLabel("Keep this color until").fill(local);
  await dialog.getByRole("button", { name: "Submit override", exact: true }).click();
  await expect(dialog).toContainText("Operator chose GREEN");
  await expect(dialog.locator(".device-report")).toContainText("Device reports RED");
  await expect(dialog).toContainText("No command was sent to the physical light");
  await expect(dialog).toContainText("then WA360 returns to NWS-based automatic control");
  await dialog.getByRole("button", { name: "End override", exact: true }).click();
  await expect(dialog).toContainText("No operator override");
  expect(writes).toEqual(["PUT", "DELETE"]);
  expect(errors).toEqual([]);
});

test("simulated device reports never pulse or qualify for Keep current color", async ({ page }) => {
  await workspace(page, "Operator", { device: {
    connectivity: "ONLINE", lastSeenAt: new Date().toISOString(),
    outputsJson: '{"red":false,"yellow":true,"green":false}',
  } });
  await page.getByRole("navigation").getByRole("button", { name: "Devices", exact: true }).click();
  await expect(page.locator("#devices-table .device-report")).not.toHaveClass(/is-current/);
  await expect(page.locator("#devices-table .device-report")).toContainText("Simulated report: YELLOW");
  await page.locator("#devices-table summary").click();
  await page.getByRole("button", { name: "Warning control", exact: true }).click();
  await expect(page.getByRole("button", { name: "Keep current color", exact: true })).toBeDisabled();
});

test("Operator sees assigned scope without administrative navigation or API requests", async ({ page }) => {
  const { errors, calls } = await workspace(page, "Operator");
  await expect(page.locator("#workspace")).toBeVisible();
  await expect(page.locator("#account-role")).toHaveText("Operator");
  await expect(page.locator("#identity")).toContainText("Only your assigned tenants and sites");
  await expect(page.getByRole("navigation").getByRole("button", { name: "Tenants", exact: true })).toBeHidden();
  await expect(page.getByRole("navigation").getByRole("button", { name: "People & access", exact: true })).toBeHidden();
  await page.locator("#account").click();
  await expect(page.getByRole("dialog")).toContainText("Coastal Agency / North Beach");
  expect(calls).not.toContain("access");
  expect(calls).not.toContain("audit");
  expect(errors).toEqual([]);
});

test("access pickers restrict site choices to the chosen tenant and explain global roles", async ({ page }) => {
  await workspace(page);
  await expect(page.locator("#workspace")).toBeVisible();
  await page.getByRole("navigation").getByRole("button", { name: "People & access", exact: true }).click();
  await page.getByText("Invite an Operator", { exact: true }).click();
  const invite = page.locator("#invite-form");
  await invite.locator("[name=tenantId]").selectOption("tenant-b");
  await expect(invite.locator("[name=siteId] option")).toHaveText(["All sites in selected tenant", "South Cove"]);
  await page.getByText("Grant access to an existing identity", { exact: true }).click();
  const grant = page.locator("#access-form");
  await grant.locator("[name=role]").selectOption("PlatformAdmin");
  await expect(grant.locator("[name=tenantId]")).toBeDisabled();
  await expect(grant.locator("[name=siteId]")).toBeDisabled();
  await expect(grant.locator("[name=siteId] option")).toHaveText(["All sites (platform-wide)"]);
  await grant.locator("[name=role]").selectOption("Operator");
  await expect(grant.locator("[name=tenantId]")).toBeEnabled();
  await expect(grant.locator("[name=tenantId]")).toHaveAttribute("required", "");
});

test("an unassigned identity remains identifiable when application access is denied", async ({ page }) => {
  const { errors } = await workspace(page, "Operator", { denied: true });
  await expect(page.locator("#account-name")).toHaveText("Test Administrator");
  await expect(page.locator("#account-email")).toHaveText("admin@example.test");
  await expect(page.locator("#account-role")).toContainText("Access unavailable");
  await expect(page.locator("#status")).toContainText("no WaveAlert360 access assignment");
  await expect(page.locator("#workspace")).toBeHidden();
  await expect(page.locator("#refresh")).toBeVisible();
  await expect(page.locator("#logout")).toBeVisible();
  expect(errors).toEqual([]);
});

test("empty inventory explains how to start without inventing healthy devices or sites", async ({ page }) => {
  await workspace(page, "PlatformAdmin", { empty: true });
  await expect(page.locator("#workspace")).toBeVisible();
  await expect(page.locator("#site-cards")).toContainText("Create a tenant, then add a site");
  await expect(page.locator("#summary")).toContainText("0 online / 0 not connected");
  await expect(page.locator("#attention")).toContainText("Create your first tenant");
});

test("a failed permission refresh hides the previous workspace without losing the signed-in identity", async ({ page }) => {
  await workspace(page);
  await expect(page.locator("#workspace")).toBeVisible();
  await page.route("https://api.wavealert360.test/api/v1/me", route => route.fulfill({
    status: 403, json: { error: { code: "ACCESS_DENIED", message: "Your access assignment is no longer available." } },
  }));
  await page.locator("#refresh").click();
  await expect(page.locator("#workspace")).toBeHidden();
  await expect(page.locator("#account-email")).toHaveText("admin@example.test");
  await page.locator("#account").click();
  await expect(page.getByRole("dialog")).toContainText("Access unavailable");
  await expect(page.getByRole("dialog")).not.toContainText("All tenants, sites and devices");
});

test("mobile tiles and account information fit without horizontal page overflow", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { errors } = await workspace(page);
  await expect(page.locator("#workspace")).toBeVisible();
  await expect(page.locator("#account-email")).toBeVisible();
  const logo = page.getByRole("img", { name: "WaveAlert360", exact: true });
  await expect(logo).toBeVisible();
  await expect(logo).toHaveJSProperty("naturalWidth", 888);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: test.info().outputPath("dark-mobile.png"), fullPage: true });
  expect(errors).toEqual([]);
});

test("multiple cached identities without an active account require an explicit sign-in choice", async ({ page }) => {
  const { errors, calls } = await workspace(page, "PlatformAdmin", { multipleAccounts: true });
  await expect(page.locator("#status")).toContainText("Access is invitation-only");
  await expect(page.locator("#session")).toBeHidden();
  await expect(page.locator("#workspace")).toBeHidden();
  await expect(page.locator("#login")).toBeVisible();
  expect(calls).toEqual([]);
  expect(errors).toEqual([]);
});

test("Microsoft profile photos replace initials using a separate Graph token", async ({ page }) => {
  const { errors } = await workspace(page, "PlatformAdmin", { photo: "available" });
  const photo = page.locator("#avatar img");
  await expect(photo).toBeVisible();
  await expect(photo).toHaveJSProperty("naturalWidth", 128);
  await expect(photo).toHaveAttribute("src", /^blob:/);
  await page.locator("#account").click();
  await expect(page.locator("#photo-status")).toContainText("loaded from your Microsoft identity");
  expect(errors).toEqual([]);
});

for (const [mode, message] of [
  [undefined, "No photo is available"],
  ["error", "HTTP 503"],
  ["invalid", "unreadable profile photo"],
  ["consent", "Microsoft permission is needed"],
] as const) {
  test(`photo ${mode ?? "not found"} preserves initials and explains the fallback`, async ({ page }) => {
    const { errors } = await workspace(page, "PlatformAdmin", { photo: mode });
    await expect(page.locator("#avatar")).toHaveAttribute("title", new RegExp(message));
    await expect(page.locator("#avatar")).toHaveText("TA");
    await expect(page.locator("#workspace")).toBeVisible();
    await page.locator("#account").click();
    await expect(page.locator("#photo-status")).toContainText(message);
    if (mode === "consent") await expect(page.getByRole("button", { name: "Allow Microsoft profile photo" })).toBeVisible();
    expect(errors).toEqual([]);
  });
}

test("dashboard text and table headings remain comfortably sized on desktop and mobile", async ({ page }) => {
  await workspace(page);
  await expect(page.locator("#workspace")).toBeVisible();
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    for (const [selector, minimum] of [[".metric-label", 14], [".metric-value", 36], [".metric-note", 13], [".site-card h4", 19], [".site-updated", 14]] as const) {
      const actual = await page.locator(selector).first().evaluate(node => parseFloat(getComputedStyle(node).fontSize));
      expect(actual, `${selector} at ${width}px`).toBeGreaterThanOrEqual(minimum);
    }
    await page.getByRole("navigation").getByRole("button", { name: "Devices", exact: true }).click();
    const headings = await page.locator("#devices-table th").evaluateAll(nodes => nodes.map(node => parseFloat(getComputedStyle(node).fontSize)));
    expect(headings.every(size => size >= 14)).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.getByRole("navigation").getByRole("button", { name: "Dashboard", exact: true }).click();
  }
});
