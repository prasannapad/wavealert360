import { InteractionRequiredAuthError, PublicClientApplication, type AccountInfo } from "@azure/msal-browser";
import "./style.css";
import { createReportIndicator, createWarningPanel, updateWarningIndicators, type WarningControl } from "./warning-control";

interface Configuration { tenantId: string; clientId: string; apiClientId: string; apiUrl: string; }
interface Me { userId: string; role: "PlatformAdmin" | "Operator"; memberships: { tenantId: string; siteId: string | null }[]; }
interface Tenant { tenantId: string; name: string; }
interface Site { siteId: string; tenantId: string; name: string; latitude: number; longitude: number; sourceStatus: string; sourceFreshness: string; lastSuccessAt: string | null; warningDecision: string; alertsJson: string; errorCode: string | null; }
interface Device { deviceId: string; unitId: string; manufacturerSerial: string | null; factoryMac: string; tenantId: string | null; siteId: string | null; position: string; version: number; connectivity: string; lastSeenAt: string | null; reportedMode: string | null; outputsJson: string | null; faultsJson: string; desiredVersion: number; appliedVersion: number | null; }
interface Access { userId: string; displayName: string; objectId: string; role: string; isEnabled: boolean; accessId: string | null; tenantId: string | null; siteId: string | null; }
interface Audit { occurredAt: string; action: string; detailsJson: string; }
type Cell = string | number | null | HTMLElement;

const element = <T extends HTMLElement>(id: string): T => {
  const found = document.getElementById(id);
  if (!found) throw new Error(`Missing UI element: ${id}`);
  return found as T;
};
let configuration: Configuration;
let msal: PublicClientApplication;
let me: Me | undefined;
let tenants: Tenant[] = [];
let sites: Site[] = [];
let devices: Device[] = [];
let currentTab = "overview";
let busy = false;
let signedInName = "";
let signedInEmail = "";
const profileScope = "https://graph.microsoft.com/User.Read";
let profilePhotoUrl: string | undefined;
let profilePhotoStatus = "Loading your Microsoft profile photo...";
let photoConsentRequired = false;
class ProfilePhotoError extends Error {}
const status = (message: string, error = false) => {
  const target = element("status");
  target.textContent = message;
  target.classList.toggle("error", error);
  target.setAttribute("role", error ? "alert" : "status");
};
const time = (value: string | null) => value ? new Date(value).toLocaleString() : "Never";
const tenantName = (id: string | null) => tenants.find(t => t.tenantId.toLowerCase() === id?.toLowerCase())?.name ?? id ?? "Unassigned";
const siteName = (id: string | null) => sites.find(s => s.siteId.toLowerCase() === id?.toLowerCase())?.name ?? id ?? "Unassigned";
const humanize = (value: string) => {
  const words = value.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/_/g, " ").toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
};
const isCurrent = (site: Site) => site.sourceStatus === "OK" && site.sourceFreshness === "FRESH";

function badge(text: string, kind = ""): HTMLElement {
  const result = document.createElement("span");
  result.className = `badge ${kind ? `badge-${kind}` : ""}`;
  result.textContent = text;
  return result;
}

function showAccount(account: AccountInfo) {
  const email = account.idTokenClaims?.email;
  signedInEmail = typeof email === "string" && email ? email : account.username;
  signedInName = account.name || signedInEmail || "Signed-in Microsoft user";
  element("account-name").textContent = signedInName;
  element("account-email").textContent = signedInEmail || "Email not provided by Microsoft";
  element("avatar").textContent = signedInName.split(/\s+/).slice(0, 2).map(part => part.charAt(0)).join("").toUpperCase();
  element("greeting").textContent = `Welcome back, ${signedInName}. Here is the latest reported state across your workspace.`;
  element("session").hidden = false;
  element("refresh").hidden = false;
  element("welcome").hidden = true;
}

function updatePhotoStatus(message: string, requiresConsent = false) {
  profilePhotoStatus = message;
  photoConsentRequired = requiresConsent;
  element("avatar").title = message;
  const note = document.getElementById("photo-status");
  if (note) note.textContent = message;
  const actions = document.getElementById("photo-actions");
  if (actions) {
    actions.replaceChildren();
    if (requiresConsent) actions.append(button("Allow Microsoft profile photo", async () => {
      const account = msal.getActiveAccount();
      if (!account) throw new Error("Sign in first.");
      await msal.acquireTokenRedirect({ account, scopes: [profileScope] });
    }));
  }
}

async function loadProfilePhoto(account: AccountInfo) {
  try {
    const token = await msal.acquireTokenSilent({ account, scopes: [profileScope] });
    const response = await fetch("https://graph.microsoft.com/v1.0/me/photo/$value", {
      headers: { Authorization: `Bearer ${token.accessToken}` }, cache: "no-store",
      signal: AbortSignal.timeout(10000),
    });
    if (response.status === 404) {
      updatePhotoStatus("No photo is available for this Microsoft identity. Showing initials.");
      return;
    }
    if (!response.ok) throw new ProfilePhotoError(`Microsoft could not provide your photo (HTTP ${response.status}). Showing initials.`);
    const photo = await response.blob();
    if (!["image/jpeg", "image/jpg", "image/png", "image/gif", "image/webp", "image/bmp"].includes(photo.type.toLowerCase()) ||
        photo.size === 0 || photo.size > 5 * 1024 * 1024) {
      throw new ProfilePhotoError("Microsoft returned an unsupported profile photo. Showing initials.");
    }
    const url = URL.createObjectURL(photo);
    const image = new Image(); image.alt = ""; image.src = url;
    try { await image.decode(); }
    catch {
      URL.revokeObjectURL(url);
      throw new ProfilePhotoError("Microsoft returned an unreadable profile photo. Showing initials.");
    }
    element("avatar").replaceChildren(image);
    if (profilePhotoUrl) URL.revokeObjectURL(profilePhotoUrl);
    profilePhotoUrl = url;
    updatePhotoStatus("Profile photo loaded from your Microsoft identity.");
  } catch (error) {
    if (error instanceof InteractionRequiredAuthError) {
      updatePhotoStatus("Microsoft permission is needed to load your photo. You can allow it below; initials are shown for now.", true);
    } else {
      updatePhotoStatus(error instanceof ProfilePhotoError ? error.message :
        "Your Microsoft profile photo could not be loaded. Initials are shown; refresh the page to retry.");
    }
  }
}

function definitionList(values: [string, string][]): HTMLDListElement {
  const list = document.createElement("dl"); list.className = "detail-list";
  for (const [label, value] of values) {
    const row = document.createElement("div");
    const term = document.createElement("dt"); term.textContent = label;
    const description = document.createElement("dd"); description.textContent = value;
    row.append(term, description); list.append(row);
  }
  return list;
}

function technicalDetails(value: unknown): HTMLDetailsElement {
  const disclosure = document.createElement("details"); disclosure.className = "technical-details";
  const label = document.createElement("summary"); label.textContent = "Technical details";
  const content = document.createElement("pre"); content.textContent = JSON.stringify(value, null, 2);
  disclosure.append(label, content); return disclosure;
}

function showAccountDetails() {
  const admin = me?.role === "PlatformAdmin";
  element("details-title").textContent = "Your account & access";
  const scope = !me ? "Access has not been verified." : admin ? "All tenants, sites and devices." :
    me.memberships.map(m => `${tenantName(m.tenantId)} / ${m.siteId ? siteName(m.siteId) : "All sites"}`).join("; ") || "No site assignments.";
  const photoNote = document.createElement("p"); photoNote.id = "photo-status";
  const photoActions = document.createElement("div"); photoActions.id = "photo-actions";
  element("details-body").replaceChildren(definitionList([
    ["Signed in as", signedInName], ["Microsoft identity", signedInEmail || "Not provided"],
    ["WaveAlert360 role", me ? admin ? "Platform Admin" : "Operator" : "Access unavailable"],
    ["Access scope", scope], ["Environment", "Development - live light control disabled"],
  ]), photoNote, photoActions, technicalDetails({ applicationUserId: me?.userId, directoryTenant: configuration.tenantId }));
  updatePhotoStatus(profilePhotoStatus, photoConsentRequired);
  element<HTMLDialogElement>("details").showModal();
}

function showDevice(device: Device) {
  element("details-title").textContent = device.unitId;
  const note = document.createElement("p");
  note.textContent = "Inventory and last reported state only. Registration does not connect hardware, and reported outputs are not physical lamp verification.";
  element("details-body").replaceChildren(note, definitionList([
    ["Tenant", tenantName(device.tenantId)], ["Site", siteName(device.siteId)],
    ["Position", device.position || "Not specified"],
    ["Connection", device.connectivity === "ONLINE" ? "Online (recent check-in)" : humanize(device.connectivity)],
    ["Last check-in", time(device.lastSeenAt)],
    ["Reported mode", device.reportedMode ? humanize(device.reportedMode) : "No report received"],
    ["Control mode", "Commissioning only - live light control disabled"],
    ["Manufacturer S/N", device.manufacturerSerial || "Not recorded"], ["Factory MAC", device.factoryMac],
  ]), technicalDetails(device));
  element<HTMLDialogElement>("details").showModal();
}

async function api<T>(path: string, method = "GET", data?: unknown): Promise<T> {
  const account = msal.getActiveAccount();
  if (!account) throw new Error("Sign in first.");
  const request = { account, scopes: [`api://${configuration.apiClientId}/access_as_user`] };
  let token;
  try { token = await msal.acquireTokenSilent(request); }
  catch (error) {
    if (!(error instanceof InteractionRequiredAuthError)) throw error;
    await msal.acquireTokenRedirect(request);
    throw new Error("Redirecting to Microsoft sign-in.");
  }
  const response = await fetch(`${configuration.apiUrl}/api/v1/${path}`, {
    method, headers: { Authorization: `Bearer ${token.accessToken}`, "Content-Type": "application/json" },
    body: data === undefined ? undefined : JSON.stringify(data), cache: "no-store",
  });
  const value = await response.json();
  if (!response.ok) throw new Error(`${value.error?.code ?? response.status}: ${value.error?.message ?? "Request failed"}`);
  return value as T;
}

function button(text: string, action: () => Promise<void>): HTMLButtonElement {
  const result = document.createElement("button");
  result.type = "button"; result.className = "small"; result.textContent = text;
  result.addEventListener("click", () => void run(action));
  return result;
}
async function run(action: () => Promise<void>) {
  if (busy) return;
  busy = true;
  const previous = new Map(Array.from(document.querySelectorAll<HTMLButtonElement>("button"), b => [b, b.disabled]));
  previous.forEach((_, b) => b.disabled = true);
  try { await action(); }
  catch (error) { status(error instanceof Error ? error.message : "Unexpected application error.", true); }
  finally {
    busy = false;
    previous.forEach((disabled, b) => b.disabled = disabled);
  }
}
function table(id: string, headings: string[], data: Cell[][]) {
  if (!data.length) {
    const empty = document.createElement("div"); empty.className = "empty-state";
    const title = document.createElement("h3"); title.textContent = "No records yet";
    const note = document.createElement("p"); note.textContent = "There are no records to display within your assigned access.";
    empty.append(title, note); element(id).replaceChildren(empty); return;
  }
  const wrap = document.createElement("div"); wrap.className = "table-wrap";
  const result = document.createElement("table");
  const header = result.createTHead().insertRow();
  for (const heading of headings) { const th = document.createElement("th"); th.textContent = heading; header.append(th); }
  const body = result.createTBody();
  for (const record of data) {
    const row = body.insertRow();
    for (const value of record) { const td = row.insertCell(); if (value instanceof HTMLElement) td.append(value); else td.textContent = String(value ?? "—"); }
  }
  wrap.append(result);
  const note = document.createElement("p"); note.className = "table-note";
  note.textContent = `Showing ${data.length} ${data.length === 1 ? "record" : "records"} · Up to 100 per view`;
  element(id).replaceChildren(wrap, note);
}
function details(title: string, value: unknown) {
  element("details-title").textContent = title;
  const content = document.createElement("pre"); content.textContent = JSON.stringify(value, null, 2);
  element("details-body").replaceChildren(content);
  element<HTMLDialogElement>("details").showModal();
}
function options(selector: string, choices: [string, string][]) {
  document.querySelectorAll<HTMLSelectElement>(selector).forEach(select => {
    const previous = select.value;
    select.replaceChildren();
    if (select.hasAttribute("data-optional")) select.add(new Option(
      select.name === "tenantId" ? "None (Platform Admin only)" :
        select.closest("form")?.id === "assignment-form" ? "Unassigned (inventory)" :
          "All sites in selected tenant", ""));
    for (const [value, text] of choices) select.add(new Option(text, value));
    if (choices.some(([value]) => value === previous)) select.value = previous;
  });
}
function syncAccessScopes() {
  for (const id of ["invite-form", "access-form"]) {
    const target = element<HTMLFormElement>(id);
    const tenant = target.elements.namedItem("tenantId") as HTMLSelectElement;
    const site = target.elements.namedItem("siteId") as HTMLSelectElement;
    const role = target.elements.namedItem("role") as HTMLSelectElement | null;
    const global = role?.value === "PlatformAdmin";
    tenant.disabled = global;
    tenant.required = !global;
    if (tenant.hasAttribute("data-optional")) tenant.options[0].text = global ? "Not applicable (platform-wide)" : "Select a tenant";
    if (global) tenant.value = "";
    const previous = site.value;
    site.replaceChildren(new Option(global ? "All sites (platform-wide)" : tenant.value ? "All sites in selected tenant" : "Choose a tenant first", ""));
    const available = global ? [] : sites.filter(s => s.tenantId.toLowerCase() === tenant.value.toLowerCase());
    for (const entry of available) site.add(new Option(entry.name, entry.siteId));
    if (available.some(s => s.siteId === previous)) site.value = previous;
    site.disabled = global || !tenant.value;
  }
}
function selectTab(name: string) {
  if (["access", "tenants", "audit"].includes(name) && me?.role !== "PlatformAdmin") name = "overview";
  if (currentTab !== name) window.scrollTo(0, 0);
  currentTab = name;
  document.querySelectorAll<HTMLElement>(".panel").forEach(panel => panel.hidden = panel.id !== name);
  document.querySelectorAll<HTMLButtonElement>("nav [data-tab]").forEach(b => {
    const selected = b.dataset.tab === name;
    b.classList.toggle("selected", selected);
    if (selected) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
  document.title = `${({ overview: "Dashboard", sites: "Sites", devices: "Devices", tenants: "Tenants", access: "People & access", audit: "Activity" } as Record<string, string>)[name] ?? "Workspace"} | WaveAlert360`;
}
function form(id: string, submit: (values: Record<string, string>) => Promise<void>) {
  const target = element<HTMLFormElement>(id);
  target.addEventListener("submit", event => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(target).entries()) as Record<string, string>;
    void run(async () => {
      await submit(values); target.reset(); await refresh();
      const disclosure = target.closest("details"); if (disclosure) disclosure.open = false;
      status("Changes saved. Workspace data refreshed. No hardware commands were issued.");
    });
  });
}

async function editPolicy(site: Site) {
  const policy = await api<{ version: number; documentJson: string }>(`sites/${site.siteId}/policy`);
  const dialog = element<HTMLDialogElement>("details");
  element("details-title").textContent = `Draft policy — ${site.name}`;
  const note = document.createElement("p"); note.textContent = "Draft storage only. Saving does not enable warning decisions or control lights.";
  const editor = document.createElement("textarea");
  editor.value = JSON.stringify(JSON.parse(policy.documentJson), null, 2);
  const save = button("Save draft", async () => {
    await api(`sites/${site.siteId}/policy`, "PUT", { expectedVersion: policy.version, document: JSON.parse(editor.value) });
    dialog.close(); status("Draft policy saved. It is not active.");
  });
  element("details-body").replaceChildren(note, editor, save); dialog.showModal();
}

async function refresh() {
  status("Refreshing your authorized workspace...");
  try { me = await api<Me>("me"); }
  catch (error) {
    me = undefined;
    element("workspace").hidden = true;
    element("account-role").textContent = "Access unavailable - retry Refresh data";
    throw error;
  }
  const admin = me.role === "PlatformAdmin";
  const currentUserId = me.userId;
  element("account-role").textContent = admin ? "Platform Admin" : "Operator";
  document.querySelectorAll<HTMLElement>("[data-admin]").forEach(item => item.hidden = !admin);
  [tenants, sites, devices] = await Promise.all([api<Tenant[]>("tenants"), api<Site[]>("sites"), api<Device[]>("devices")]);
  element("identity").textContent = admin ? "Platform-wide access. All tenants, sites and devices." : "Operator access. Only your assigned tenants and sites.";
  options("[data-tenants]", tenants.map(t => [t.tenantId, t.name]));
  options("[data-sites]", sites.map(s => [s.siteId, `${tenantName(s.tenantId)} / ${s.name}`]));
  options("[data-devices]", devices.map(d => [d.deviceId, d.unitId]));
  syncAccessScopes();
  const summary = element("summary"); summary.replaceChildren();
  const online = devices.filter(d => d.connectivity === "ONLINE").length;
  const currentSources = sites.filter(isCurrent).length;
  const metrics: [string, number | string, string, string][] = [
    ["Tenants", tenants.length, admin ? "Customer workspaces" : "Within your assigned access", "tenant"],
    ["Sites", sites.length, "Beaches & installation locations", "site"],
    ["Devices", devices.length, `${online} online / ${devices.length - online} not connected`, "device"],
    ["Current NWS feeds", `${currentSources} / ${sites.length}`, "Data freshness, not beach safety", "activity"],
  ];
  for (const [label, value, note, icon] of metrics) {
    const card = document.createElement("article"); card.className = "metric";
    const caption = document.createElement("div"); caption.className = "metric-label"; caption.textContent = label;
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use"); use.setAttribute("href", `#i-${icon}`);
    svg.setAttribute("aria-hidden", "true"); svg.append(use); caption.append(svg);
    const number = document.createElement("div"); number.className = "metric-value"; number.textContent = String(value);
    const description = document.createElement("div"); description.className = "metric-note"; description.textContent = note;
    card.append(caption, number, description); summary.append(card);
  }
  const attention = element("attention"); attention.replaceChildren();
  const addAttention = (title: string, description: string, action: string, tab: string) => {
    const item = document.createElement("div"); item.className = "attention-item";
    const heading = document.createElement("strong"); heading.textContent = title;
    const text = document.createElement("p"); text.textContent = description;
    const link = document.createElement("button"); link.textContent = action; link.addEventListener("click", () => selectTab(tab));
    item.append(heading, text, link); attention.append(item);
  };
  if (admin && !tenants.length) addAttention("Create your first tenant", "A tenant is a customer workspace. Add its beaches and equipment next.", "Set up a tenant", "tenants");
  else if (!sites.length) addAttention("Start with a site", admin ? "Sites group devices by beach or installation location." : "Your administrator can assign sites to your account.", "Go to sites", "sites");
  if (admin && sites.length && !devices.length) addAttention("Register your first device", "Create an inventory record, then assign it to a site. This does not connect physical hardware.", "Go to devices", "devices");
  if (devices.length > online) addAttention(`${devices.length - online} ${devices.length - online === 1 ? "device is" : "devices are"} not connected`, "Includes any offline or simulated units. Their last reports are not live.", "Review devices", "devices");
  if (sites.length > currentSources) addAttention(`${sites.length - currentSources} NWS ${sites.length - currentSources === 1 ? "feed needs" : "feeds need"} attention`, "Missing, stale or unsuccessful observations must not be treated as a safety clearance.", "Review sites", "sites");
  if (sites.length) addAttention("Human review is required", "Source alerts are informational. No automatic warning decision or light command is issued.", "Review observations", "sites");
  const cards = element("site-cards"); cards.replaceChildren();
  if (!sites.length) {
    const empty = document.createElement("div"); empty.className = "empty-state";
    const title = document.createElement("h3"); title.textContent = "Your coastline starts here";
    const text = document.createElement("p"); text.textContent = admin ? "Create a tenant, then add a site to start collecting NWS observations." : "Your administrator can assign sites to your account.";
    empty.append(title, text); cards.append(empty);
  }
  for (const site of sites) {
    const card = document.createElement("article"); card.className = "site-card";
    const tenant = document.createElement("div"); tenant.className = "site-tenant"; tenant.textContent = tenantName(site.tenantId);
    const title = document.createElement("h4"); title.textContent = site.name;
    const state = document.createElement("div"); state.className = "site-state";
    state.append(badge(isCurrent(site) ? "NWS data current" : "NWS data needs attention", isCurrent(site) ? "current" : "review"), badge("Human review required", "review"));
    const last = document.createElement("div"); last.className = "site-updated"; last.textContent = `Last successful retrieval: ${time(site.lastSuccessAt)}`;
    card.append(tenant, title, state, last, button("View NWS observations", async () => {
      details(`${site.name} — NWS observations, not safety clearance`, {
        sourceStatus: site.sourceStatus, freshness: site.sourceFreshness,
        lastSuccessAt: site.lastSuccessAt, errorCode: site.errorCode,
        alerts: JSON.parse(site.alertsJson),
      });
    }));
    cards.append(card);
  }
  table("tenants-table", ["Tenant", "Sites", "Devices", "Details"], tenants.map(t => [
    t.name, sites.filter(s => s.tenantId === t.tenantId).length, devices.filter(d => d.tenantId === t.tenantId).length,
    button("View details", async () => details(t.name, t)),
  ]));
  table("sites-table", ["Site", "Tenant", "Location", "Source", "Actions"], sites.map(s => {
    const actions = document.createElement("div");
    actions.append(button("Fetch history", async () => details(`${s.name} — retrieval history`, await api(`sites/${s.siteId}/history`))));
    if (admin) actions.append(button("Draft policy", () => editPolicy(s)));
    return [s.name, tenantName(s.tenantId), `${s.latitude}, ${s.longitude}`, badge(isCurrent(s) ? "Data current" : "Needs attention", isCurrent(s) ? "current" : "review"), actions];
  }));
  table("devices-table", ["Unit", "Site / position", "Connection", "Device-reported light", "Control / reported mode", "Last check-in", "Actions"], devices.map(d => {
    const actions = document.createElement("details"); actions.className = "row-actions";
    const label = document.createElement("summary"); label.textContent = "Manage unit"; actions.append(label);
    actions.append(button("Details", async () => showDevice(d)));
    actions.append(button("Warning control", async () => {
      const path = `devices/${d.deviceId}/warning-control`;
      const control = await api<WarningControl>(path);
      element("details-title").textContent = `${d.unitId} - warning control`;
      element("details-body").replaceChildren(createWarningPanel(d, control, {
        save: choice => api<WarningControl>(path, "PUT", choice),
        end: version => api<WarningControl>(path, "DELETE", version),
      }));
      element<HTMLDialogElement>("details").showModal();
    }));
    actions.append(button("Acknowledge fault", async () => {
      const reason = window.prompt("Acknowledgement reason (does not clear a physical fault):");
      if (!reason) return;
      await api(`devices/${d.deviceId}/acknowledgements`, "POST", { reason });
      status("Acknowledgement recorded; hardware fault state was not cleared.");
    }));
    if (admin) {
      actions.append(button("Assignment history", async () => details(`${d.unitId} — assignment history`, await api(`devices/${d.deviceId}/history`))));
      actions.append(button("Issue / rotate credential", async () => {
        if (!window.confirm(`Issue a credential for ${d.unitId}? Any existing credential will stop working. This does not provision the physical unit.`)) return;
        const result = await api<{ credential: string }>(`devices/${d.deviceId}/credentials`, "POST", {});
        element("details-title").textContent = `${d.unitId} — credential shown once`;
        const note = document.createElement("p"); note.textContent = "Copy directly to your USB provisioning workflow. Do not put this in QR labels, source control, screenshots or support messages.";
        const field = document.createElement("textarea"); field.readOnly = true; field.value = result.credential;
        element("details-body").replaceChildren(note, field);
        element<HTMLDialogElement>("details").showModal();
        field.select(); status("Credential issued. It is not stored in browser local storage.");
      }));
      actions.append(button("Revoke credential", async () => {
        if (!window.confirm(`Revoke ${d.unitId}'s active credential?`)) return;
        await api(`devices/${d.deviceId}/credentials`, "DELETE"); status("Credential revoked.");
      }));
    }
    const unit = document.createElement("span"); unit.textContent = d.unitId;
    if (d.manufacturerSerial === "SIMULATED-NOT-HARDWARE") unit.append(badge("Simulated", "simulation"));
    return [unit, `${siteName(d.siteId)} / ${d.position || "Position not set"}`,
      badge(d.connectivity === "ONLINE" ? "Online" : humanize(d.connectivity), d.connectivity === "ONLINE" ? "current" : "offline"),
      createReportIndicator(d),
      `Commissioning only / ${d.reportedMode ? humanize(d.reportedMode) : "No report received"}`, time(d.lastSeenAt), actions];
  }));
  if (admin) {
    const [access, audit] = await Promise.all([api<Access[]>("access"), api<Audit[]>("audit")]);
    table("access-table", ["Person", "Role", "Status", "Access scope", "Actions"], access.map(a => {
      const actions = document.createElement("div");
      if (a.accessId) actions.append(button("Revoke scope", async () => {
        if (!window.confirm("Revoke this scope assignment?")) return;
        await api(`access/${a.accessId}`, "DELETE"); await refresh();
      }));
      if (a.userId.toLowerCase() !== currentUserId.toLowerCase()) actions.append(button("Disable user", async () => {
        if (!window.confirm(`Disable all WaveAlert access for ${a.displayName}?`)) return;
        await api(`users/${a.userId}/disable`, "POST", {}); await refresh();
      }));
      return [a.displayName, a.role === "PlatformAdmin" ? "Platform Admin" : "Operator",
        badge(a.isEnabled ? "Enabled" : "Disabled", a.isEnabled ? "current" : "offline"),
        a.role === "PlatformAdmin" ? "All tenants and sites" : `${tenantName(a.tenantId)} / ${a.siteId ? siteName(a.siteId) : "All sites"}`, actions];
    }));
    table("audit-table", ["When", "Activity", "Change"], audit.map(a => [time(a.occurredAt), humanize(a.action),
      button("View details", async () => details(humanize(a.action), JSON.parse(a.detailsJson)))]));
  } else if (["access", "tenants", "audit"].includes(currentTab)) currentTab = "overview";
  selectTab(currentTab);
  element("workspace").hidden = false;
  status(`Last refreshed ${new Date().toLocaleTimeString()}. Snapshot only - use Refresh data to update.`);
}

form("tenant-form", async values => { await api("tenants", "POST", values); });
form("site-form", async values => { await api("sites", "POST", { ...values, latitude: Number(values.latitude), longitude: Number(values.longitude) }); });
form("device-form", async values => { await api("devices", "POST", { ...values, manufacturerSerial: values.manufacturerSerial || null }); });
form("assignment-form", async values => {
  const device = devices.find(d => d.deviceId === values.deviceId);
  if (!device) throw new Error("Select an accessible device.");
  await api(`devices/${device.deviceId}/assignment`, "PUT", { siteId: values.siteId || null, position: values.position, expectedVersion: device.version });
});
form("invite-form", async values => {
  await api("access/invite", "POST", { ...values, role: "Operator", siteId: values.siteId || null });
});
form("access-form", async values => {
  await api("access", "POST", { ...values, tenantId: values.tenantId || null, siteId: values.siteId || null });
});
document.querySelectorAll<HTMLButtonElement>("[data-tab]").forEach(b => b.addEventListener("click", () => selectTab(b.dataset.tab ?? "overview")));
document.querySelectorAll<HTMLSelectElement>("#invite-form [name=tenantId], #access-form [name=tenantId], #access-form [name=role]").forEach(select => select.addEventListener("change", syncAccessScopes));
element("refresh").addEventListener("click", () => void run(refresh));
element("account").addEventListener("click", showAccountDetails);
element("close-details").addEventListener("click", () => element<HTMLDialogElement>("details").close());
element<HTMLDialogElement>("details").addEventListener("close", () => element("details-body").replaceChildren());
element("login").addEventListener("click", () => void run(async () => {
  await msal.loginRedirect({
    prompt: "select_account", scopes: [`api://${configuration.apiClientId}/access_as_user`],
    extraScopesToConsent: [profileScope],
  });
}));
element("logout").addEventListener("click", () => void run(async () => { await msal.logoutRedirect({ account: msal.getActiveAccount() }); }));

async function start() {
  const response = await fetch("/config.json", { cache: "no-store" });
  if (!response.ok) throw new Error("Portal configuration is missing.");
  configuration = await response.json() as Configuration;
  if (!configuration.tenantId || !configuration.clientId || !configuration.apiClientId) throw new Error("Portal configuration is invalid.");
  const apiAddress = new URL(configuration.apiUrl);
  const loopback = (hostname: string) => ["localhost", "127.0.0.1", "[::1]"].includes(hostname);
  const localHttp = apiAddress.protocol === "http:" && loopback(window.location.hostname) && loopback(apiAddress.hostname);
  if ((apiAddress.protocol !== "https:" && !localHttp) || !apiAddress.hostname) throw new Error("Portal API address must be HTTPS (HTTP is allowed only between loopback hosts).");
  msal = new PublicClientApplication({
    auth: { clientId: configuration.clientId, authority: `https://login.microsoftonline.com/${configuration.tenantId}`, redirectUri: window.location.origin + "/", postLogoutRedirectUri: window.location.origin + "/" },
    cache: { cacheLocation: "sessionStorage" },
  });
  await msal.initialize();
  const result = await msal.handleRedirectPromise();
  const accounts = msal.getAllAccounts();
  const account = result?.account ?? msal.getActiveAccount() ?? (accounts.length === 1 ? accounts[0] : null);
  if (!account) { status("Sign in with Microsoft. Access is invitation-only."); return; }
  msal.setActiveAccount(account);
  showAccount(account);
  await run(refresh);
  void loadProfilePhoto(account);
}
void start().catch(error => status(error instanceof Error ? error.message : "Application initialization failed.", true));
const reportClock = window.setInterval(updateWarningIndicators, 1000);
window.addEventListener("pagehide", () => window.clearInterval(reportClock), { once: true });
