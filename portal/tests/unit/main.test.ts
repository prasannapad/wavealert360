import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const auth = vi.hoisted(() => {
  class InteractionRequiredAuthError extends Error {}
  const sdk = {
    initialize: vi.fn(), handleRedirectPromise: vi.fn(), getAllAccounts: vi.fn(),
    getActiveAccount: vi.fn(), setActiveAccount: vi.fn(), acquireTokenSilent: vi.fn(),
    acquireTokenRedirect: vi.fn(), loginRedirect: vi.fn(), logoutRedirect: vi.fn(),
  };
  return { sdk, InteractionRequiredAuthError, construct: vi.fn() };
});
vi.mock("@azure/msal-browser", () => ({
  InteractionRequiredAuthError: auth.InteractionRequiredAuthError,
  PublicClientApplication: class {
    constructor(config: unknown) { auth.construct(config); return auth.sdk; }
  },
}));

const html = readFileSync("index.html", "utf8");
const account = { homeAccountId: "home", name: "Test Administrator", username: "admin@example.test", idTokenClaims: { email: "claim@example.test" } };
const tenant = { tenantId: "TENANT-A", name: "Coastal Agency" };
const site = { siteId: "SITE-A", tenantId: "tenant-a", name: "North Beach", latitude: 37, longitude: -122, sourceStatus: "OK", sourceFreshness: "FRESH", lastSuccessAt: "2026-01-01T00:00:00Z", warningDecision: "REVIEW_REQUIRED", alertsJson: "[]", errorCode: null };
const device = { deviceId: "device-a", unitId: "WA360-000001", manufacturerSerial: "SIMULATED-NOT-HARDWARE", factoryMac: "02:00:00:36:00:01", tenantId: "tenant-a", siteId: "site-a", position: "North entrance", version: 3, connectivity: "OFFLINE", lastSeenAt: null, reportedMode: null, outputsJson: null, faultsJson: "[]", desiredVersion: 1, appliedVersion: null };
const me = { userId: "ADMIN", role: "PlatformAdmin", memberships: [] };
const config = { tenantId: "directory", clientId: "spa", apiClientId: "api", apiUrl: "https://api.example.test" };
type Reply = { status?: number; body?: unknown; blob?: Blob };
type Call = { path: string; method: string; body: any; headers: Record<string, string> };
let data: Record<string, any>;
let overrides: Record<string, Reply | (() => Reply | Promise<Reply>)>;
let calls: Call[];
let configuration: unknown;
let configurationStatus: number;
let graph: Reply;
let fetcher: ReturnType<typeof vi.fn>;
const $ = <T extends HTMLElement = HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
const text = (selector: string) => $(selector).textContent;
const click = (selector: string) => $(selector).click();
const settle = async () => { await new Promise(resolve => setTimeout(resolve, 0)); };
const idle = async () => {
  await vi.waitFor(() => expect($<HTMLButtonElement>("#refresh").disabled).toBe(false));
  await settle();
};
async function launch() {
  await import("../../src/main");
  await vi.waitFor(() => expect(text("#status")).not.toBe("Loading your workspace..."));
  await idle();
}
async function ready() {
  await launch();
  await vi.waitFor(() => expect($("#workspace").hidden).toBe(false));
  await vi.waitFor(() => expect($("#avatar").title).not.toBe(""));
}
async function action(label: string, root = document.body) {
  const target = Array.from(root.querySelectorAll("button")).find(b => b.textContent === label);
  expect(target, label).toBeTruthy(); target!.click(); await idle();
}
async function submit(id: string, values: Record<string, string>) {
  const form = $<HTMLFormElement>(`#${id}`);
  for (const [name, value] of Object.entries(values)) {
    const field = form.elements.namedItem(name) as HTMLInputElement;
    field.value = value;
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }
  form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  await idle();
}
const writes = () => calls.filter(c => c.method !== "GET");

beforeEach(() => {
  vi.resetModules();
  vi.resetAllMocks();
  document.documentElement.innerHTML = html.replace(/<!doctype html>/i, "");
  vi.stubGlobal("scrollTo", vi.fn());
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value: vi.fn(function (this: HTMLDialogElement) { this.open = true; }) },
    close: { configurable: true, value: vi.fn(function (this: HTMLDialogElement) { this.open = false; this.dispatchEvent(new Event("close")); }) },
  });
  Object.defineProperty(HTMLImageElement.prototype, "decode", { configurable: true, value: vi.fn().mockResolvedValue(undefined) });
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL = vi.fn(() => "blob:profile");
    static revokeObjectURL = vi.fn();
  });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  vi.spyOn(window, "prompt").mockReturnValue("Checked synthetic fault");
  configuration = { ...config }; configurationStatus = 200;
  data = {
    me: structuredClone(me), tenants: [structuredClone(tenant)], sites: [structuredClone(site)], devices: [structuredClone(device)],
    access: [
      { userId: "admin", displayName: "Administrator", role: "PlatformAdmin", isEnabled: true, accessId: null, tenantId: null, siteId: null },
      { userId: "operator", displayName: "Operator", role: "Operator", isEnabled: true, accessId: "scope-a", tenantId: "tenant-a", siteId: "site-a" },
      { userId: "disabled", displayName: "Disabled operator", role: "Operator", isEnabled: false, accessId: null, tenantId: "missing", siteId: null },
    ],
    audit: [{ occurredAt: null, action: "DeviceRegistered", detailsJson: '{"safe":true}' }],
    "sites/SITE-A/history": [{ status: "OK" }],
    "sites/SITE-A/policy": { version: 4, documentJson: '{"draft":true}' },
    "devices/device-a/history": [{ position: "North entrance" }],
    "devices/device-a/warning-control": {
      version: 0, deviceVersion: 3, mode: "AUTOMATIC", override: null,
      automaticColor: null, automaticReason: "No active rules.", hardwareControlEnabled: false,
    },
  };
  graph = { status: 404 };
  overrides = {}; calls = [];
  auth.sdk.initialize.mockResolvedValue(undefined);
  auth.sdk.handleRedirectPromise.mockResolvedValue(null);
  auth.sdk.getAllAccounts.mockReturnValue([account]);
  auth.sdk.getActiveAccount.mockReturnValue(account);
  auth.sdk.setActiveAccount.mockImplementation(identity => auth.sdk.getActiveAccount.mockReturnValue(identity));
  auth.sdk.acquireTokenSilent.mockResolvedValue({ accessToken: "fixture-token" });
  auth.sdk.acquireTokenRedirect.mockResolvedValue(undefined);
  auth.sdk.loginRedirect.mockResolvedValue(undefined);
  auth.sdk.logoutRedirect.mockResolvedValue(undefined);
  fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    let reply: Reply;
    if (url === "/config.json") reply = { status: configurationStatus, body: configuration };
    else if (url.startsWith("https://graph.microsoft.com/")) reply = graph;
    else {
      const path = url.split("/api/v1/")[1];
      const method = init?.method ?? "GET";
      calls.push({ path, method, body: init?.body ? JSON.parse(String(init.body)) : undefined, headers: init?.headers as Record<string, string> });
      const replacement = overrides[`${method} ${path}`];
      reply = typeof replacement === "function" ? await replacement() : replacement ?? {
        body: method === "GET" ? data[path] : path.endsWith("/credentials") ? { credential: "synthetic-once-only" } : {},
      };
    }
    return { ok: (reply.status ?? 200) < 400, status: reply.status ?? 200, json: async () => reply.body, blob: async () => reply.blob };
  });
  vi.stubGlobal("fetch", fetcher);
});
afterEach(() => { vi.unstubAllGlobals(); window.dispatchEvent(new Event("pagehide")); });

describe("configuration and Microsoft sign-in", () => {
  it.each([
    [404, config, "configuration is missing"],
    [200, { ...config, tenantId: "" }, "configuration is invalid"],
    [200, { ...config, clientId: "" }, "configuration is invalid"],
    [200, { ...config, apiClientId: "" }, "configuration is invalid"],
    [200, { ...config, apiUrl: "http://api.example.test:4290" }, "must be HTTPS"],
    [200, { ...config, apiUrl: "not a URL" }, "Invalid URL"],
  ])("rejects unsafe configuration (%s, %j)", async (code, value, message) => {
    configurationStatus = code; configuration = value;
    await launch();
    expect(text("#status")).toContain(message);
    expect($("#status").getAttribute("role")).toBe("alert");
    expect(auth.construct).not.toHaveBeenCalled();
  });
  it("reports initialization errors, including non-Error failures", async () => {
    auth.sdk.initialize.mockRejectedValue("failure");
    await launch(); expect(text("#status")).toBe("Application initialization failed.");
  });
  it.each(["127.0.0.1", "localhost", "[::1]"])("allows a real local HTTP API only on loopback (%s)", async hostname => {
    configuration = { ...config, apiUrl: `http://${hostname}:4290` };
    await ready();
    expect(calls.some(c => c.path === "me")).toBe(true);
  });
  it("does not allow a remotely hosted portal to use an HTTP API", async () => {
    vi.stubGlobal("window", {
      ...window, addEventListener: window.addEventListener.bind(window),
      location: { hostname: "portal.example.test", origin: "https://portal.example.test" },
    });
    configuration = { ...config, apiUrl: "http://127.0.0.1:4290" };
    await launch();
    expect(text("#status")).toContain("must be HTTPS");
    expect(auth.construct).not.toHaveBeenCalled();
  });
  it("reports missing required markup instead of silently accepting a broken page", async () => {
    $("#account-name").remove();
    await launch(); expect(text("#status")).toBe("Missing UI element: account-name");
  });
  it.each([[], [account, { ...account, username: "other@example.test" }]].map(accounts => [accounts]))("requires explicit identity selection for %j", async accounts => {
    auth.sdk.getAllAccounts.mockReturnValue(accounts);
    auth.sdk.getActiveAccount.mockReturnValue(null);
    await launch();
    expect(text("#status")).toContain("invitation-only");
    expect(calls).toEqual([]);
    expect($("#session").hidden).toBe(true);
    click("#login"); await idle();
    expect(auth.sdk.loginRedirect).toHaveBeenCalledWith({
      prompt: "select_account", scopes: ["api://api/access_as_user"],
      extraScopesToConsent: ["https://graph.microsoft.com/User.Read"],
    });
  });
  it("prefers the redirect identity and uses session-only MSAL storage", async () => {
    const redirect = { ...account, name: "Redirect Identity" };
    auth.sdk.handleRedirectPromise.mockResolvedValue({ account: redirect });
    await ready();
    expect(auth.sdk.setActiveAccount).toHaveBeenCalledWith(redirect);
    expect(text("#account-name")).toBe("Redirect Identity");
    expect(text("#account-email")).toBe("claim@example.test");
    expect(auth.construct).toHaveBeenCalledWith(expect.objectContaining({
      auth: expect.objectContaining({ authority: "https://login.microsoftonline.com/directory" }),
      cache: { cacheLocation: "sessionStorage" },
    }));
    click("#logout"); await idle();
    expect(auth.sdk.logoutRedirect).toHaveBeenCalledWith({ account: redirect });
  });
  it.each([
    [{ ...account, name: "", idTokenClaims: undefined }, "admin@example.test", "admin@example.test"],
    [{ ...account, name: "", username: "", idTokenClaims: { email: 123 } }, "Signed-in Microsoft user", "Email not provided by Microsoft"],
    [{ ...account, idTokenClaims: { email: "" } }, "Test Administrator", "admin@example.test"],
  ])("uses safe identity fallbacks", async (identity, name, email) => {
    auth.sdk.getActiveAccount.mockReturnValue(null);
    auth.sdk.getAllAccounts.mockReturnValue([identity]);
    await ready();
    expect(text("#account-name")).toBe(name); expect(text("#account-email")).toBe(email);
    click("#account"); expect(text("#details-body")).toContain(email.startsWith("Email") ? "Not provided" : email);
  });
});

describe("workspace rendering and roles", () => {
  it("opens real warning-control API actions without re-enabling unavailable controls", async () => {
    await ready();
    await action("Warning control", $("#devices-table"));
    expect(text("#details-title")).toContain("warning control");
    expect(text("#details-body")).toContain("Based on NWS data: Not available");
    const find = (label: string) => Array.from($("#details-body").querySelectorAll("button")).find(b => b.textContent === label)!;
    expect(find("Use NWS").disabled).toBe(true);
    expect(find("Keep current color").disabled).toBe(true);
    const form = $<HTMLFormElement>(".override-form");
    $<HTMLInputElement>('input[value="RED"]').checked = true;
    $<HTMLInputElement>('.override-form [name="reason"]').value = "Synthetic currents";
    $<HTMLInputElement>('.override-form [name="expiresAt"]').value = "2099-01-01T12:00";
    const saved = {
      ...data["devices/device-a/warning-control"], version: 1, mode: "OPERATOR",
      override: { color: "RED", reason: "Synthetic currents", expiresAt: "2099-01-01T12:00:00Z", operator: "Test operator" },
    };
    overrides["PUT devices/device-a/warning-control"] = { body: saved };
    form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await vi.waitFor(() => expect(text("#details-body")).toContain("Saved in software"));
    overrides["DELETE devices/device-a/warning-control"] = { body: { ...saved, override: null, mode: "AUTOMATIC" } };
    find("End override").click();
    await vi.waitFor(() => expect(text("#details-body")).toContain("No operator override"));
    expect(writes().map(call => call.method)).toEqual(["PUT", "DELETE"]);
  });
  it("renders reported states without claiming live control, exposes safe details and cleans dialogs", async () => {
    data.sites.push({ ...site, siteId: "other", name: "<img src=x onerror=alert(1)>", sourceStatus: "ERROR", sourceFreshness: "STALE", lastSuccessAt: null, tenantId: "unknown" });
    data.devices.push({ ...device, deviceId: "online", unitId: "Online unit", manufacturerSerial: null, connectivity: "ONLINE", reportedMode: "AUTO_WARNING", position: "", lastSeenAt: "2026-01-01T00:00:00Z", siteId: null, tenantId: null });
    await ready();
    expect(text("#summary")).toContain("1 online / 1 not connected");
    expect(text("#summary")).toContain("1 / 2");
    expect(text("#site-cards")).toContain("<img src=x onerror=alert(1)>");
    expect($("#site-cards img")).toBeNull();
    expect(text("#devices-table")).toContain("Commissioning only / Auto warning");
    expect(text("#attention")).toContain("1 device is not connected");
    await action("Review devices");
    expect(document.title).toBe("Devices | WaveAlert360");
    expect($("[data-tab=devices]").getAttribute("aria-current")).toBe("page");
    await action("Details", $("#devices-table"));
    expect(text("#details-body")).toContain("Offline");
  });
  it("shows device details for offline and online states with optional field fallbacks", async () => {
    await ready();
    await action("Details", $("#devices-table"));
    expect(text("#details-body")).toContain("Offline");
    expect(text("#details-body")).toContain("No report received");
    expect(text("#details-body")).toContain("not physical lamp verification");
    click("#close-details");
    expect($("#details-body").children.length).toBe(0);
    data.devices = [{ ...device, connectivity: "ONLINE", reportedMode: "WARNING", manufacturerSerial: "", position: "", tenantId: null, siteId: "missing", lastSeenAt: "2026-01-01T00:00:00Z" }];
    click("#refresh"); await idle();
    await action("Details", $("#devices-table"));
    expect(text("#details-body")).toContain("Online (recent check-in)");
    expect(text("#details-body")).toContain("Not recorded");
    expect(text("#details-body")).toContain("Not specified");
    expect(text("#details-body")).toContain("Warning");
    expect(text("#details-body")).toContain("Unassigned");
    expect(text("#details-body")).toContain("missing");
  });
  it("loads observations and tenant, retrieval, assignment and audit details only on request", async () => {
    await ready();
    await action("View NWS observations", $("#site-cards"));
    expect(text("#details-title")).toContain("not safety clearance");
    expect(text("#details-body")).toContain('"alerts": []');
    await action("View details", $("#tenants-table"));
    expect(text("#details-title")).toBe("Coastal Agency");
    await action("Fetch history", $("#sites-table"));
    expect(text("#details-body")).toContain('"status": "OK"');
    await action("Assignment history", $("#devices-table"));
    expect(text("#details-body")).toContain("North entrance");
    await action("View details", $("#audit-table"));
    expect(text("#details-title")).toBe("Device registered");
    expect(text("#details-body")).toContain('"safe": true');
    expect(calls.every(c => c.headers.Authorization === "Bearer fixture-token")).toBe(true);
    expect(fetcher).toHaveBeenCalledWith("/config.json", { cache: "no-store" });
  });
  it.each(["PlatformAdmin", "Operator"])("explains empty %s workspaces", async role => {
    data.me.role = role; data.tenants = []; data.sites = []; data.devices = [];
    await ready();
    expect(text("#summary")).toContain("0 online / 0 not connected");
    expect(text("#sites-table")).toContain("No records yet");
    expect(text("#site-cards")).toContain(role === "Operator" ? "administrator can assign" : "Create a tenant");
    await action(role === "Operator" ? "Go to sites" : "Set up a tenant");
    expect(document.title).toBe(`${role === "Operator" ? "Sites" : "Tenants"} | WaveAlert360`);
  });
  it("guides setup when tenants exist without sites, and sites without devices", async () => {
    data.sites = []; data.devices = [];
    await ready();
    expect(text("#attention")).toContain("Start with a site");
    data.sites = [site]; click("#refresh"); await idle();
    expect(text("#attention")).toContain("Register your first device");
    await action("Go to devices");
    expect($("#devices").hidden).toBe(false);
  });
  it("pluralizes stale feeds and disconnected units without implying safety", async () => {
    data.sites = [site, { ...site, siteId: "b" }].map(s => ({ ...s, sourceFreshness: "STALE" }));
    data.devices.push({ ...device, deviceId: "b" });
    await ready();
    expect(text("#attention")).toContain("2 devices are not connected");
    expect(text("#attention")).toContain("2 NWS feeds need attention");
    expect(text("#attention")).toContain("must not be treated as a safety clearance");
  });
  it("restricts operator navigation and removes stale admin navigation on role refresh", async () => {
    await ready();
    click("nav [data-tab=access]");
    data.me = { userId: "operator", role: "Operator", memberships: [{ tenantId: "tenant-a", siteId: "site-a" }, { tenantId: "missing", siteId: null }] };
    calls = []; click("#refresh"); await idle();
    expect(document.title).toBe("Dashboard | WaveAlert360");
    expect(calls.map(c => c.path)).not.toContain("access");
    expect(calls.map(c => c.path)).not.toContain("audit");
    expect($("nav [data-tab=access]").hidden).toBe(true);
    click("nav [data-tab=audit]");
    expect($("#overview").hidden).toBe(false);
    click("#account");
    expect(text("#details-body")).toContain("Coastal Agency / North Beach; missing / All sites");
    data.me.memberships = []; click("#refresh"); await idle(); click("#account");
    expect(text("#details-body")).toContain("No site assignments.");
  });
  it("renders null cells and handles missing/unknown navigation data safely", async () => {
    data.tenants = [{ tenantId: "t", name: null }];
    data.access = [];
    const nav = document.createElement("button"); nav.dataset.tab = ""; document.body.append(nav);
    await ready();
    expect(text("#tenants-table")).toContain("—");
    delete nav.dataset.tab;
    nav.click(); expect(document.title).toBe("Dashboard | WaveAlert360");
    nav.dataset.tab = "unknown";
    nav.click(); expect(document.title).toBe("Workspace | WaveAlert360");
  });
});

describe("API errors and action sequencing", () => {
  it("hides stale authorized data when /me fails but preserves identity and retry", async () => {
    await ready();
    overrides["GET me"] = { status: 403, body: { error: { code: "ACCESS_DENIED", message: "Assignment removed." } } };
    click("#refresh"); await idle();
    expect($("#workspace").hidden).toBe(true);
    expect(text("#account-name")).toBe("Test Administrator");
    expect(text("#account-role")).toContain("Access unavailable");
    expect(text("#status")).toContain("ACCESS_DENIED: Assignment removed.");
    click("#account");
    expect(text("#details-body")).toContain("Access has not been verified.");
    expect(text("#details-body")).toContain("Access unavailable");
    delete overrides["GET me"];
    click("#refresh"); await idle();
    expect($("#workspace").hidden).toBe(false);
  });
  it("requires an active account for API actions", async () => {
    await ready();
    auth.sdk.getActiveAccount.mockReturnValue(null);
    click("#refresh"); await idle();
    expect(text("#status")).toBe("Sign in first.");
  });
  it("redirects only interaction-required API token failures", async () => {
    await ready();
    auth.sdk.acquireTokenSilent.mockRejectedValue(new auth.InteractionRequiredAuthError("consent"));
    click("#refresh"); await idle();
    expect(auth.sdk.acquireTokenRedirect).toHaveBeenCalledWith({ account, scopes: ["api://api/access_as_user"] });
    expect(text("#status")).toBe("Redirecting to Microsoft sign-in.");
  });
  it.each([
    [new Error("Network unavailable"), "Network unavailable"],
    ["unexpected", "Unexpected application error."],
  ])("surfaces non-interactive failures without redirect", async (failure, message) => {
    await ready();
    auth.sdk.acquireTokenSilent.mockRejectedValue(failure);
    click("#refresh"); await idle();
    expect(text("#status")).toBe(message);
    expect(auth.sdk.acquireTokenRedirect).not.toHaveBeenCalled();
  });
  it("uses safe fallback API errors and reenables buttons", async () => {
    await ready();
    overrides["POST tenants"] = { status: 500, body: {} };
    await submit("tenant-form", { name: "Synthetic" });
    expect(text("#status")).toBe("500: Request failed");
    expect($("#status").classList.contains("error")).toBe(true);
    expect(Array.from(document.querySelectorAll("button")).every(b => !b.disabled)).toBe(true);
  });
  it("serializes actions and ignores reentrant submissions", async () => {
    await ready();
    let release!: () => void;
    overrides["POST tenants"] = async () => { await new Promise<void>(resolve => { release = resolve; }); return { body: {} }; };
    const form = $("#tenant-form");
    form.dispatchEvent(new Event("submit", { cancelable: true }));
    form.dispatchEvent(new Event("submit", { cancelable: true }));
    await vi.waitFor(() => expect(release).toBeTypeOf("function"));
    expect($<HTMLButtonElement>("#refresh").disabled).toBe(true);
    expect(writes()).toHaveLength(1);
    release(); await idle();
    expect(text("#status")).toContain("Changes saved.");
    expect($("#status").getAttribute("role")).toBe("status");
  });
});

describe("forms, scope pickers and commissioning actions", () => {
  it("submits typed tenant/site/inventory payloads and resets successful forms", async () => {
    await ready();
    $("#tenant-form").closest("details")!.open = true;
    await submit("tenant-form", { name: "<script>synthetic</script>" });
    expect(writes().at(-1)).toMatchObject({ path: "tenants", method: "POST", body: { name: "<script>synthetic</script>" } });
    expect($<HTMLInputElement>("#tenant-form input").value).toBe("");
    expect($("#tenant-form").closest("details")!.open).toBe(false);
    await submit("site-form", { tenantId: "TENANT-A", name: "Test beach", latitude: "37.5", longitude: "-122.4" });
    expect(writes().at(-1)?.body).toMatchObject({ latitude: 37.5, longitude: -122.4 });
    await submit("device-form", { factoryMac: "02:00:00:00:00:01", manufacturerSerial: "" });
    expect(writes().at(-1)?.body.manufacturerSerial).toBeNull();
    await submit("device-form", { factoryMac: "02:00:00:00:00:02", manufacturerSerial: "SIMULATED-NOT-HARDWARE" });
    expect(writes().at(-1)?.body.manufacturerSerial).toBe("SIMULATED-NOT-HARDWARE");
  });
  it("assigns and unassigns using the displayed optimistic version and rejects nonexistent units", async () => {
    await ready();
    await submit("assignment-form", { deviceId: "device-a", siteId: "SITE-A", position: "Tower" });
    expect(writes().at(-1)).toMatchObject({ path: "devices/device-a/assignment", method: "PUT", body: { siteId: "SITE-A", position: "Tower", expectedVersion: 3 } });
    await submit("assignment-form", { deviceId: "device-a", siteId: "", position: "" });
    expect(writes().at(-1)?.body.siteId).toBeNull();
    await submit("assignment-form", { deviceId: "missing" });
    expect(text("#status")).toBe("Select an accessible device.");
  });
  it("keeps tenant-specific scope selections and distinguishes global grants from operator invitations", async () => {
    data.tenants.push({ tenantId: "tenant-b", name: "Harbor" });
    data.sites.push({ ...site, tenantId: "tenant-b", siteId: "site-b", name: "South Beach" });
    await ready();
    const scope = $<HTMLSelectElement>("#access-form [name=siteId]");
    const tenantPicker = $<HTMLSelectElement>("#access-form [name=tenantId]");
    expect(scope.disabled).toBe(true);
    expect(scope.options[0].text).toBe("Choose a tenant first");
    tenantPicker.value = "tenant-b"; tenantPicker.dispatchEvent(new Event("change"));
    expect(Array.from(scope.options).map(o => o.text)).toEqual(["All sites in selected tenant", "South Beach"]);
    scope.value = "site-b"; tenantPicker.dispatchEvent(new Event("change"));
    expect(scope.value).toBe("site-b");
    click("#refresh"); await idle();
    expect(tenantPicker.value).toBe("tenant-b"); expect(scope.value).toBe("site-b");
    await submit("access-form", { objectId: "object", displayName: "Operator", role: "Operator", tenantId: "tenant-b", siteId: "site-b" });
    expect(writes().at(-1)?.body).toMatchObject({ tenantId: "tenant-b", siteId: "site-b" });
    await submit("access-form", { objectId: "object", displayName: "Admin", role: "PlatformAdmin" });
    expect(writes().at(-1)?.body).toMatchObject({ role: "PlatformAdmin", tenantId: null, siteId: null });
    expect(tenantPicker.required).toBe(true); // Refresh reapplies the reset Operator role.
    await submit("invite-form", { displayName: "Invited", email: "synthetic@example.test", tenantId: "TENANT-A", siteId: "" });
    expect(writes().at(-1)?.body).toMatchObject({ role: "Operator", siteId: null });
    await submit("invite-form", { displayName: "Invited", email: "synthetic@example.test", tenantId: "TENANT-A", siteId: "SITE-A" });
    expect(writes().at(-1)?.body.siteId).toBe("SITE-A");
  });
  it("edits draft policies without activating them, and preserves invalid input for correction", async () => {
    await ready();
    await action("Draft policy");
    expect(text("#details-body")).toContain("does not enable warning decisions");
    $<HTMLTextAreaElement>("#details-body textarea").value = "{bad";
    await action("Save draft");
    expect($("#details") as HTMLDialogElement).toHaveProperty("open", true);
    expect(writes()).toEqual([]);
    $<HTMLTextAreaElement>("#details-body textarea").value = '{"draft":"updated"}';
    await action("Save draft");
    expect(writes().at(-1)).toMatchObject({ path: "sites/SITE-A/policy", method: "PUT", body: { expectedVersion: 4, document: { draft: "updated" } } });
    expect(text("#status")).toBe("Draft policy saved. It is not active.");
    expect($("#details-body").children.length).toBe(0);
  });
  it("records acknowledgements only with a reason; cancellations issue no writes", async () => {
    await ready();
    vi.mocked(window.prompt).mockReturnValueOnce(null).mockReturnValueOnce("");
    await action("Acknowledge fault"); await action("Acknowledge fault");
    expect(writes()).toEqual([]);
    await action("Acknowledge fault");
    expect(writes().at(-1)?.body).toEqual({ reason: "Checked synthetic fault" });
    expect(text("#status")).toContain("hardware fault state was not cleared");
  });
  it("requires confirmations for credentials and access mutations and displays secrets only in the dialog", async () => {
    await ready();
    vi.mocked(window.confirm).mockReturnValue(false);
    for (const label of ["Issue / rotate credential", "Revoke credential", "Revoke scope", "Disable user"]) await action(label);
    expect(writes()).toEqual([]);
    vi.mocked(window.confirm).mockReturnValue(true);
    await action("Issue / rotate credential");
    const field = $<HTMLTextAreaElement>("#details-body textarea");
    expect(field.value).toBe("synthetic-once-only"); expect(field.readOnly).toBe(true);
    expect(text("#details-title")).toContain("credential shown once");
    expect(sessionStorage.getItem("credential")).toBeNull();
    click("#close-details"); expect($("#details-body").children.length).toBe(0);
    await action("Revoke credential");
    expect(writes().at(-1)).toMatchObject({ method: "DELETE", path: "devices/device-a/credentials", body: undefined });
    await action("Revoke scope");
    expect(writes().at(-1)).toMatchObject({ method: "DELETE", path: "access/scope-a" });
    await action("Disable user");
    expect(writes().at(-1)).toMatchObject({ method: "POST", path: "users/operator/disable", body: {} });
    const ownRow = $("#access-table tbody tr");
    expect(ownRow.textContent).not.toContain("Disable user");
  });
});

describe("Microsoft profile photo boundaries", () => {
  it("loads validated photos with a separate token, no-store and timeout", async () => {
    graph = { blob: new Blob(["photo"], { type: "image/png" }) };
    await ready();
    expect($("#avatar img").getAttribute("src")).toBe("blob:profile");
    expect($("#avatar").title).toContain("Profile photo loaded");
    const request = fetcher.mock.calls.find(([url]) => url.startsWith("https://graph"))!;
    expect(request[1]).toMatchObject({ cache: "no-store", headers: { Authorization: "Bearer fixture-token" }, signal: expect.any(AbortSignal) });
    expect(auth.sdk.acquireTokenSilent).toHaveBeenCalledWith({ account, scopes: ["https://graph.microsoft.com/User.Read"] });
    click("#account");
    expect(text("#photo-status")).toContain("loaded from your Microsoft identity");
  });
  it.each([
    [{ status: 404 }, "No photo is available"],
    [{ status: 503 }, "HTTP 503"],
    [{ blob: new Blob(["x"], { type: "text/html" }) }, "unsupported profile photo"],
    [{ blob: new Blob([], { type: "image/png" }) }, "unsupported profile photo"],
    [{ blob: new Blob([new Uint8Array(5 * 1024 * 1024 + 1)], { type: "image/png" }) }, "unsupported profile photo"],
  ])("keeps initials for rejected photo responses", async (reply, message) => {
    graph = reply;
    await ready();
    expect(text("#avatar")).toBe("TA");
    expect($("#avatar").title).toContain(message);
    expect($("#workspace").hidden).toBe(false);
  });
  it("revokes unreadable photo URLs and describes decode failure", async () => {
    graph = { blob: new Blob(["corrupt"], { type: "image/jpeg" }) };
    vi.mocked(HTMLImageElement.prototype.decode).mockRejectedValue(new Error("decode"));
    await ready();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:profile");
    expect($("#avatar").title).toContain("unreadable profile photo");
    expect(text("#avatar")).toBe("TA");
  });
  it("explains transport errors without removing application access", async () => {
    auth.sdk.acquireTokenSilent.mockImplementation(async request => {
      if (request.scopes[0].includes("graph.microsoft.com")) throw new Error("Graph unavailable");
      return { accessToken: "fixture-token" };
    });
    await ready();
    expect($("#avatar").title).toContain("refresh the page to retry");
    expect($("#workspace").hidden).toBe(false);
  });
  it("offers explicit consent and reports a lost identity without redirecting", async () => {
    auth.sdk.acquireTokenSilent.mockImplementation(async request => {
      if (request.scopes[0].includes("graph.microsoft.com")) throw new auth.InteractionRequiredAuthError("consent");
      return { accessToken: "fixture-token" };
    });
    await ready(); click("#account");
    expect(text("#photo-status")).toContain("permission is needed");
    await action("Allow Microsoft profile photo");
    expect(auth.sdk.acquireTokenRedirect).toHaveBeenCalledWith({ account, scopes: ["https://graph.microsoft.com/User.Read"] });
    auth.sdk.getActiveAccount.mockReturnValue(null);
    await action("Allow Microsoft profile photo");
    expect(text("#status")).toBe("Sign in first.");
  });
});
