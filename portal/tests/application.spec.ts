import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import type { AccountInfo } from "@azure/msal-browser";

const portalUrl = "http://localhost:4280";
const apiUrl = process.env.WAVEALERT_TEST_API_URL ?? "http://127.0.0.1:4290";
const directory = "11111111-1111-4111-8111-111111111111";
const clientId = "22222222-2222-4222-8222-222222222222";
const apiClientId = "33333333-3333-4333-8333-333333333333";
const authority = `https://login.microsoftonline.com/${directory}`;
const msalSource = readFileSync(join("node_modules", "@azure", "msal-browser", "lib", "msal-browser.min.js"), "utf8");
const productionHeaders: Record<string, string> = Object.fromEntries(Object.entries(
  JSON.parse(readFileSync(join("dist", "staticwebapp.config.json"), "utf8")).globalHeaders as Record<string, string>,
).map(([name, value]) => [name.toLowerCase(), value]));
const productionCsp = productionHeaders["content-security-policy"];
const productionConfiguration = JSON.parse(readFileSync(join("dist", "config.json"), "utf8")) as Session["configuration"];
interface Session {
  configuration: { tenantId: string; clientId: string; apiClientId: string; apiUrl: string };
  account: AccountInfo;
  idToken: string;
  accessToken: string;
  clientInfo: string;
}
type RecordData = Record<string, any>;
const browserDiagnostics = new WeakMap<Page, string[]>();

// Never capture one-time synthetic credentials or cached bearer tokens in artifacts.
test.use({ screenshot: "off", trace: "off", video: "off" });
test.setTimeout(120_000);

function controlHeaders() {
  const token = process.env.WAVEALERT_TEST_CONTROL_TOKEN;
  if (!token) throw new Error("Set WAVEALERT_TEST_CONTROL_TOKEN for the isolated SQL-backed test host.");
  return { "X-Test-Control": token };
}
async function send(request: APIRequestContext, path: string, options: Parameters<APIRequestContext["fetch"]>[1]) {
  try { return await request.fetch(`${apiUrl}${path}`, { timeout: 15_000, ...options }); }
  catch { throw new Error(`Isolated host request failed (${path}); transport details suppressed to protect credentials.`); }
}
async function session(request: APIRequestContext, role: "admin" | "operator"): Promise<Session> {
  const response = await send(request, `/__test__/session?role=${role}`, { headers: controlHeaders() });
  expect(response.ok(), "isolated host must supply a signed synthetic session").toBe(true);
  const value = await response.json() as Session;
  expect(value.configuration).toMatchObject({ tenantId: directory, clientId, apiClientId });
  return value;
}
async function api(request: APIRequestContext, identity: Session, path: string, method = "GET", data?: unknown) {
  return send(request, `/api/v1/${path}`, {
    method, data, headers: { Authorization: `Bearer ${identity.accessToken}` },
  });
}
async function records(request: APIRequestContext, identity: Session, path: string): Promise<RecordData[]> {
  const response = await api(request, identity, path);
  expect(response.ok(), `GET ${path} must reach the real API`).toBe(true);
  return response.json();
}

// Only external identity/photo boundaries and public configuration are fixtures.
// Application /api/v1 requests are never routed, fulfilled or replaced.
async function boundaries(page: Page, identity: Session, authenticated = false) {
  const diagnostics: string[] = [];
  browserDiagnostics.set(page, diagnostics);
  page.on("console", message => {
    if (message.type() === "error") diagnostics.push(message.text().replace(/eyJ[\w-]+\.[\w-]+\.[\w-]+/g, "[redacted-token]"));
  });
  page.on("requestfailed", request => {
    const url = new URL(request.url());
    diagnostics.push(`${request.method()} ${url.origin}${url.pathname}: ${request.failure()?.errorText}`);
  });
  await page.addInitScript(() => {
    (window as any).__cspViolations = [];
    document.addEventListener("securitypolicyviolation", event => {
      (window as any).__cspViolations.push(event.effectiveDirective);
    });
  });
  if (authenticated) await page.route(url => url.origin === portalUrl && url.pathname === "/", route => route.continue({
    headers: { ...route.request().headers(), "X-WaveAlert-Test-Authenticated": "1" },
  }));
  await page.route(`${portalUrl}/__test__/msal-browser.js`, route => route.fulfill({
    contentType: "application/javascript", body: msalSource,
  }));
  await page.route("**/config.json", route => route.fulfill({
    json: authenticated ? { ...identity.configuration, apiUrl } : productionConfiguration,
  }));
  await page.route("https://login.microsoftonline.com/**", route => {
    if (!authenticated) return route.continue();
    const url = new URL(route.request().url());
    if (url.pathname.includes("/discovery/instance")) return route.fulfill({ json: {
      tenant_discovery_endpoint: `${authority}/v2.0/.well-known/openid-configuration`,
      metadata: [{
        preferred_network: "login.microsoftonline.com", preferred_cache: "login.windows.net",
        aliases: ["login.microsoftonline.com", "login.windows.net", "login.microsoft.com", "sts.windows.net"],
      }],
    } });
    if (url.pathname.endsWith("/.well-known/openid-configuration")) return route.fulfill({ json: {
      authorization_endpoint: `${authority}/oauth2/v2.0/authorize`,
      token_endpoint: `${authority}/oauth2/v2.0/token`,
      end_session_endpoint: `${authority}/oauth2/v2.0/logout`,
      issuer: `${authority}/v2.0`,
      jwks_uri: `${authority}/discovery/v2.0/keys`,
      response_types_supported: ["code", "id_token"],
      response_modes_supported: ["query", "fragment", "form_post"],
      subject_types_supported: ["pairwise"],
      id_token_signing_alg_values_supported: ["RS256"],
    } });
    if (url.pathname.endsWith("/authorize")) return route.fulfill({
      contentType: "text/html", body: "<!doctype html><title>Microsoft identity boundary</title><h1>Choose your Microsoft account</h1>",
    });
    return route.abort("blockedbyclient");
  });
  await page.route("https://graph.microsoft.com/**", route => route.fulfill({ status: 404, json: { error: { code: "ImageNotFound" } } }));
}

async function signIn(page: Page, identity: Session) {
  await boundaries(page, identity, true);
  await page.goto(portalUrl);
  await expect(page.locator("#status")).toContainText("invitation-only");
  // Execute the installed, unmodified SDK. It seeds exactly the same cache that
  // the separately compiled application SDK subsequently reads after reload.
  await page.addScriptTag({ url: `${portalUrl}/__test__/msal-browser.js` });
  await page.evaluate(async ({ identity, authority }) => {
    const sdk = (window as any).msal;
    const application = new sdk.PublicClientApplication({
      auth: { clientId: identity.configuration.clientId, authority, redirectUri: `${location.origin}/` },
      cache: { cacheLocation: "sessionStorage" },
    });
    await application.initialize();
    const result = await application.getTokenCache().loadExternalTokens({
      account: identity.account,
      scopes: [`api://${identity.configuration.apiClientId}/access_as_user`],
    }, {
      id_token: identity.idToken, access_token: identity.accessToken,
      token_type: "Bearer", expires_in: 3600,
      scope: `api://${identity.configuration.apiClientId}/access_as_user`,
    }, { clientInfo: identity.clientInfo });
    await application.getTokenCache().loadExternalTokens({
      account: result.account,
      scopes: ["https://graph.microsoft.com/User.Read"],
    }, {
      id_token: identity.idToken, access_token: "synthetic-graph-photo-boundary-only",
      token_type: "Bearer", expires_in: 3600, scope: "https://graph.microsoft.com/User.Read",
    }, { clientInfo: identity.clientInfo });
    application.setActiveAccount(result.account);
    if (!application.getAllAccounts().length) throw new Error("Real MSAL cache seeding failed.");
  }, { identity, authority });
  await page.reload();
  await expect(page.locator("#workspace")).toBeVisible();
  expect(await page.evaluate(() => (window as any).__cspViolations)).toEqual([]);
}
async function tab(page: Page, name: string) {
  await page.getByRole("navigation").getByRole("button", { name, exact: true }).click();
}
async function save(page: Page, form: string, label: string) {
  const done = page.waitForResponse(response => response.url().startsWith(`${apiUrl}/api/v1/`) &&
    ["POST", "PUT", "DELETE", "PATCH"].includes(response.request().method()), { timeout: 15_000 });
  await page.locator(form).getByRole("button", { name: label, exact: true }).click();
  expect((await done).ok(), `${label} must persist in the real database`).toBe(true);
  await expect(page.locator("#refresh")).toBeEnabled();
  await expect(page.locator("#status")).toContainText("Changes saved.");
}
async function registerDevice(page: Page, serial = "SIMULATED-NOT-HARDWARE") {
  await tab(page, "Devices");
  await page.getByText("Register a device", { exact: true }).click();
  await page.locator('#device-form [name="factoryMac"]').fill("02:00:00:36:99:01");
  await page.locator('#device-form [name="manufacturerSerial"]').fill(serial);
  await save(page, "#device-form", "Register inventory unit");
}
async function assignment(page: Page, deviceId: string, siteId: string, position: string) {
  await tab(page, "Devices");
  const disclosure = page.locator("#assignment-form").locator("..");
  if (await disclosure.getAttribute("open") === null) await disclosure.locator("summary").click();
  await page.locator('#assignment-form [name="deviceId"]').selectOption(deviceId);
  await page.locator('#assignment-form [name="siteId"]').selectOption(siteId);
  await page.locator('#assignment-form [name="position"]').fill(position);
  await save(page, "#assignment-form", "Save assignment");
}

test.beforeEach(async ({ request }) => {
  expect(process.env.PORTAL_TEST_BUILT, "Application E2E must run against npm run build output, not transformed source").toBe("1");
  const response = await send(request, "/__test__/reset", { method: "POST", headers: controlHeaders() });
  expect(response.ok(), "reset must recreate synthetic SQL records without external side effects").toBe(true);
});

test.afterEach(async ({ context }, testInfo) => {
  for (const page of context.pages()) {
    if (testInfo.status !== testInfo.expectedStatus) {
      await testInfo.attach("browser-network-errors", {
        body: JSON.stringify(browserDiagnostics.get(page) ?? []), contentType: "application/json",
      });
    }
    if (new URL(page.url()).origin === portalUrl) {
      expect(await page.evaluate(() => (window as any).__cspViolations), "compiled UI must not violate the deployed CSP").toEqual([]);
    }
  }
});

test("anonymous compiled portal requires explicit Microsoft sign-in", async ({ page, request }) => {
  const admin = await session(request, "admin");
  await boundaries(page, admin);
  const requests: string[] = [];
  page.on("request", request => { if (request.url().includes("/api/v1/")) requests.push(request.url()); });
  const response = await page.goto(portalUrl);
  expect(response?.headers()["content-security-policy"]).toBe(productionCsp);
  await expect(page.locator("#status")).toContainText("Access is invitation-only");
  await expect(page.locator("#workspace")).toBeHidden();
  await expect(page.locator("#session")).toBeHidden();
  await expect(page.locator(".notice")).toContainText("Live light control, tests and overrides are disabled");
  expect(requests).toEqual([]);
  expect(await page.evaluate(() => (window as any).__cspViolations)).toEqual([]);
  await page.getByRole("button", { name: "Sign in with Microsoft" }).click();
  await expect(page.locator('input[name="loginfmt"]')).toBeVisible({ timeout: 30_000 });
  const url = new URL(page.url());
  expect(url.hostname).toMatch(/(^|\.)microsoftonline\.com$/);
  expect(url.searchParams.get("client_id")).toBe(productionConfiguration.clientId);
  expect(url.searchParams.get("scope")).toContain(`api://${productionConfiguration.apiClientId}/access_as_user`);
  expect(url.searchParams.get("prompt")).toBe("select_account");
});

test("real MSAL signs a SQL-backed admin into the compiled dashboard", async ({ page, request }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const admin = await session(request, "admin");
  await signIn(page, admin);
  await expect(page.locator("#account-role")).toHaveText("Platform Admin");
  await expect(page.locator("#site-cards")).toContainText("E2E Beach");
  await expect(page.locator("#summary")).toContainText("0 online / 0 not connected");
  await expect(page.locator("#attention")).toContainText("Register your first device");
  await page.locator("#account").click();
  await expect(page.getByRole("dialog")).toContainText("All tenants, sites and devices.");
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await expect(page.locator("#details-body")).toBeEmpty();
  expect(errors).toEqual([]);
});

test("operator overrides persist in real SQL without changing reported outputs or commanding hardware", async ({ page, request }) => {
  const admin = await session(request, "admin");
  const operator = await session(request, "operator");
  const [site] = await records(request, admin, "sites");
  const created = await api(request, admin, "devices", "POST", {
    factoryMac: "02:00:00:36:99:02", manufacturerSerial: "SIMULATED-NOT-HARDWARE",
  });
  expect(created.ok()).toBe(true);
  const unit = await created.json() as { deviceId: string };
  const root = `devices/${unit.deviceId}`;
  expect((await api(request, admin, root + "/assignment", "PUT", {
    expectedVersion: 1, siteId: site.siteId, position: "North entrance",
  })).ok()).toBe(true);
  const credentialResponse = await api(request, admin, root + "/credentials", "POST", {});
  expect(credentialResponse.ok()).toBe(true);
  const credential = await credentialResponse.json() as { credential: string };
  const checkIn = () => send(request, "/api/device/v1/check-in", {
    method: "POST", headers: { Authorization: `Bearer ${credential.credential}` },
    data: {
      bootId: "77777777-7777-4777-8777-777777777777", firmwareVersion: "SIMULATED",
      reportedMode: "BENCH_TEST", outputs: { red: false, yellow: true, green: false },
    },
  });
  expect((await checkIn()).ok()).toBe(true);
  await signIn(page, operator);
  await tab(page, "Devices");
  await page.locator("#devices-table summary").click();
  await page.getByRole("button", { name: "Warning control", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.locator(".device-report")).toContainText("Simulated report: YELLOW");
  await expect(dialog.getByRole("button", { name: "Use NWS", exact: true })).toBeDisabled();
  await dialog.getByRole("radio", { name: "RED", exact: true }).check();
  await dialog.getByLabel("Why are you changing the color?").fill("Synthetic observed currents");
  const future = new Date(Date.now() + 7_200_000);
  await dialog.getByLabel("Keep this color until").fill(
    new Date(future.getTime() - future.getTimezoneOffset() * 60_000).toISOString().slice(0, 16),
  );
  await dialog.getByRole("button", { name: "Submit override", exact: true }).click();
  await expect(dialog).toContainText("Operator chose RED");
  await expect(dialog.locator(".device-report")).toContainText("YELLOW");
  const stored = await api(request, operator, root + "/warning-control");
  const saved = await stored.json() as { mode: string; version: number; override: { color: string }; hardwareControlEnabled: boolean };
  expect(saved).toMatchObject({ mode: "OPERATOR", version: 1, override: { color: "RED" }, hardwareControlEnabled: false });
  const response = await checkIn();
  expect(response.ok()).toBe(true);
  const instruction = await response.json() as { desiredState: { outputs: object; warning: null } };
  expect(instruction.desiredState.outputs).toEqual({ red: false, yellow: false, green: false });
  expect(instruction.desiredState.warning).toBeNull();
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await page.getByRole("button", { name: "Warning control", exact: true }).click();
  await expect(dialog).toContainText("Operator chose RED");
  await dialog.getByRole("button", { name: "End override", exact: true }).click();
  await expect(dialog).toContainText("No operator override");
  const audit = await records(request, admin, "audit");
  expect(audit.filter(row => row.action.startsWith("SOFTWARE_OVERRIDE_")).map(row => row.action).sort()).toEqual([
    "SOFTWARE_OVERRIDE_ENDED", "SOFTWARE_OVERRIDE_SAVED",
  ]);
});

test("admin persists tenant, site, inventory, assignments and immutable audit; stale versions fail", async ({ page, request }) => {
  const admin = await session(request, "admin");
  await signIn(page, admin);
  const unsafeName = '<img src=x onerror="window.__injected=true"> Test coast';
  await tab(page, "Tenants");
  await page.getByText("Add a tenant", { exact: true }).click();
  await page.locator('#tenant-form [name="name"]').fill(unsafeName);
  await save(page, "#tenant-form", "Create tenant");
  await expect(page.locator("#tenants-table")).toContainText(unsafeName);
  await expect(page.locator("#tenants-table img")).toHaveCount(0);
  const tenant = (await records(request, admin, "tenants")).find(t => t.name === unsafeName)!;
  expect(tenant?.tenantId).toBeTruthy();
  await tab(page, "Sites");
  await page.getByText("Add a site", { exact: true }).click();
  await page.locator('#site-form [name="tenantId"]').selectOption(tenant.tenantId);
  await page.locator('#site-form [name="name"]').fill("Synthetic Cove");
  await page.locator('#site-form [name="latitude"]').fill("37.25");
  await page.locator('#site-form [name="longitude"]').fill("-122.5");
  await save(page, "#site-form", "Create site");
  const site = (await records(request, admin, "sites")).find(s => s.name === "Synthetic Cove")!;
  expect(site).toMatchObject({ tenantId: tenant.tenantId, latitude: 37.25, longitude: -122.5 });
  await registerDevice(page);
  const original = (await records(request, admin, "devices"))[0];
  expect(original.manufacturerSerial).toBe("SIMULATED-NOT-HARDWARE");
  await assignment(page, original.deviceId, site.siteId, "Synthetic north entrance");
  let persisted = (await records(request, admin, "devices"))[0];
  expect(persisted).toMatchObject({ siteId: site.siteId, position: "Synthetic north entrance", version: original.version + 1 });
  const stale = await api(request, admin, `devices/${original.deviceId}/assignment`, "PUT", {
    expectedVersion: original.version, siteId: null, position: "Stale write",
  });
  expect(stale.status()).toBe(409);
  persisted = (await records(request, admin, "devices"))[0];
  expect(persisted.position).toBe("Synthetic north entrance");
  await assignment(page, original.deviceId, "", "");
  expect((await records(request, admin, "devices"))[0].siteId).toBeNull();
  await page.locator("#devices-table summary").click();
  await page.getByRole("button", { name: "Assignment history", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("Synthetic north entrance");
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await tab(page, "Activity");
  const audit = await records(request, admin, "audit");
  expect(audit.length).toBeGreaterThanOrEqual(5);
  await expect(page.locator("#audit-table tbody tr")).toHaveCount(audit.length);
  await page.locator("#audit-table button").first().click();
  await expect(page.locator("#details-body pre")).not.toBeEmpty();
  expect(await page.evaluate(() => (window as any).__injected)).toBeUndefined();
  await page.reload();
  await expect(page.locator("#workspace")).toBeVisible();
  expect(await records(request, admin, "audit")).toEqual(audit);
});

test("draft policies and one-time credentials persist without issuing hardware control", async ({ page, request }) => {
  const admin = await session(request, "admin");
  await signIn(page, admin);
  const site = (await records(request, admin, "sites"))[0];
  await tab(page, "Sites");
  await page.getByRole("button", { name: "Fetch history" }).click();
  await expect(page.locator("#details-title")).toContainText("retrieval history");
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await page.getByRole("button", { name: "Draft policy" }).click();
  await expect(page.getByRole("dialog")).toContainText("Draft storage only.");
  const editor = page.locator("#details-body textarea");
  const document = JSON.parse(await editor.inputValue());
  await editor.fill("{broken");
  await page.getByRole("button", { name: "Save draft", exact: true }).click();
  await expect(page.locator("#status")).toHaveAttribute("role", "alert");
  await expect(page.getByRole("dialog")).toBeVisible();
  await editor.fill(JSON.stringify(document));
  await page.getByRole("button", { name: "Save draft", exact: true }).click();
  await expect(page.locator("#status")).toContainText("Draft policy saved. It is not active.");
  const saved = await api(request, admin, `sites/${site.siteId}/policy`);
  expect(saved.ok()).toBe(true);
  expect(JSON.parse((await saved.json()).documentJson)).toEqual(document);
  await registerDevice(page);
  const device = (await records(request, admin, "devices"))[0];
  await page.locator("#devices-table summary").click();
  page.once("dialog", dialog => dialog.dismiss());
  await page.getByRole("button", { name: "Issue / rotate credential" }).click();
  await expect(page.getByRole("dialog")).toBeHidden();
  page.once("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "Issue / rotate credential" }).click();
  await expect(page.locator("#details-title")).toContainText("credential shown once");
  const first = await page.locator("#details-body textarea").inputValue();
  expect(first.length > 20).toBe(true);
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await expect(page.locator("#details-body")).toBeEmpty();
  page.once("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "Issue / rotate credential" }).click();
  const rotated = await page.locator("#details-body textarea").inputValue();
  expect(rotated !== first).toBe(true);
  expect(await page.evaluate(({ first, rotated }) =>
    [...Object.values(localStorage), ...Object.values(sessionStorage)].some(value => value.includes(first) || value.includes(rotated)),
  { first, rotated })).toBe(false);
  await page.getByRole("button", { name: "Close", exact: true }).click();
  page.once("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "Revoke credential", exact: true }).click();
  await expect(page.locator("#status")).toHaveText("Credential revoked.");
  page.once("dialog", dialog => dialog.accept("Synthetic inspection only"));
  await page.getByRole("button", { name: "Acknowledge fault" }).click();
  await expect(page.locator("#status")).toContainText("hardware fault state was not cleared");
  const current = (await records(request, admin, "devices")).find(d => d.deviceId === device.deviceId)!;
  expect(current.connectivity).not.toBe("ONLINE");
  expect(current.reportedMode).toBeNull();
  const audit = await records(request, admin, "audit");
  const serialized = JSON.stringify(audit);
  expect(serialized.includes(first) || serialized.includes(rotated)).toBe(false);
  await expect(page.locator(".notice")).toContainText("Live light control, tests and overrides are disabled");
});

test("SQL scopes constrain operators, and revocation/disable takes effect without a new token", async ({ page, context, request }) => {
  const admin = await session(request, "admin");
  const operator = await session(request, "operator");
  const tenantResponse = await api(request, admin, "tenants", "POST", { name: "Unassigned synthetic coast" });
  expect(tenantResponse.status()).toBe(201);
  const foreignTenant = await tenantResponse.json();
  const siteResponse = await api(request, admin, "sites", "POST", {
    tenantId: foreignTenant.tenantId, name: "Unassigned synthetic beach", latitude: 38, longitude: -123,
  });
  expect(siteResponse.status()).toBe(201);
  const foreignSite = await siteResponse.json();
  await signIn(page, admin);
  const operatorPage = await context.newPage();
  await signIn(operatorPage, operator);
  await expect(operatorPage.locator("#account-role")).toHaveText("Operator");
  await expect(operatorPage.getByRole("navigation").getByRole("button", { name: "People & access", exact: true })).toBeHidden();
  await expect(operatorPage.locator("#site-cards")).toContainText("E2E Beach");
  await expect(operatorPage.locator("#site-cards")).not.toContainText("Unassigned synthetic beach");
  expect((await records(request, operator, "tenants")).some(t => t.name === "Unassigned synthetic coast")).toBe(false);
  expect((await records(request, operator, "sites")).some(s => s.name === "Unassigned synthetic beach")).toBe(false);
  expect([403, 404]).toContain((await api(request, operator, `sites/${foreignSite.siteId}/history`)).status());
  for (const path of ["access", "audit"]) expect((await api(request, operator, path)).status()).toBe(403);
  expect((await api(request, operator, "tenants", "POST", { name: "Forbidden synthetic tenant" })).status()).toBe(403);
  await tab(page, "People & access");
  const access = await records(request, admin, "access");
  const operatorRow = access.find(row => row.role === "Operator" && row.accessId)!;
  expect(operatorRow?.accessId).toBeTruthy();
  const row = page.locator("#access-table tbody tr").filter({ hasText: operatorRow.displayName }).first();
  page.once("dialog", dialog => dialog.accept());
  await row.getByRole("button", { name: "Revoke scope" }).click();
  await expect(page.locator("#refresh")).toBeEnabled();
  expect((await records(request, admin, "access")).some(a => a.accessId === operatorRow.accessId)).toBe(false);
  await operatorPage.locator("#refresh").click();
  // An enabled operator with no scopes may retain an empty workspace, but must
  // never retain the site or gain broader tenant access.
  await expect.poll(async () => (await records(request, operator, "sites")).length).toBe(0);
  await expect(operatorPage.locator("#site-cards")).not.toContainText("E2E Beach");
  await page.getByText("Grant access to an existing identity", { exact: true }).click();
  await page.locator('#access-form [name="objectId"]').fill(operatorRow.objectId);
  await page.locator('#access-form [name="displayName"]').fill(operatorRow.displayName);
  await page.locator('#access-form [name="tenantId"]').selectOption(operatorRow.tenantId);
  await page.locator('#access-form [name="siteId"]').selectOption(operatorRow.siteId);
  await save(page, "#access-form", "Grant access");
  await operatorPage.locator("#refresh").click();
  await expect(operatorPage.locator("#site-cards")).toContainText("E2E Beach");
  page.once("dialog", dialog => dialog.accept());
  await page.locator("#access-table tbody tr").filter({ hasText: operatorRow.displayName }).first().getByRole("button", { name: "Disable user" }).click();
  await expect.poll(async () => (await api(request, operator, "me")).status()).toBe(403);
  await operatorPage.locator("#refresh").click();
  await expect(operatorPage.locator("#workspace")).toBeHidden();
  await expect(operatorPage.locator("#account-role")).toContainText("Access unavailable");
  await expect(operatorPage.locator("#account-name")).not.toBeEmpty();
  await operatorPage.locator("#account").click();
  await expect(operatorPage.getByRole("dialog")).toContainText("Access unavailable");
});
