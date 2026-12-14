export type WarningColor = "GREEN" | "YELLOW" | "RED";
export interface ReportedDevice {
  deviceId: string; unitId: string; position: string; outputsJson: string | null;
  connectivity: string; lastSeenAt: string | null; manufacturerSerial: string | null;
  firmwareVersion?: string | null;
}
export interface WarningControl {
  version: number; deviceVersion: number; mode: string;
  override: { color: WarningColor; reason: string; expiresAt: string; operator: string } | null;
  automaticColor: WarningColor | null; automaticReason: string; hardwareControlEnabled: false;
}
interface Version { expectedVersion: number; expectedDeviceVersion: number; }
export interface OverrideChoice extends Version { color: WarningColor; reason: string; expiresAt: string; }
const colors: WarningColor[] = ["GREEN", "YELLOW", "RED"];

export function reportedOutput(json: string | null): string {
  if (json === null) return "NONE";
  let value: unknown;
  try { value = JSON.parse(json); }
  catch { return "INVALID"; }
  if (typeof value !== "object" || value === null || Array.isArray(value) ||
      !("red" in value) || !("yellow" in value) || !("green" in value) ||
      typeof value.red !== "boolean" || typeof value.yellow !== "boolean" || typeof value.green !== "boolean") return "INVALID";
  const active = [value.green ? "GREEN" : "", value.yellow ? "YELLOW" : "", value.red ? "RED" : ""].filter(Boolean);
  return active.length > 1 ? "MULTIPLE" : active[0] ?? "OFF";
}

function isSimulated(device: ReportedDevice): boolean {
  return [device.manufacturerSerial, device.firmwareVersion].some(value => value?.toUpperCase().startsWith("SIMULATED"));
}
function recent(device: Pick<ReportedDevice, "connectivity" | "lastSeenAt">, now: number): boolean {
  const age = now - Date.parse(device.lastSeenAt ?? "");
  return device.connectivity === "ONLINE" && age >= 0 && age < 180_000;
}

export function createReportIndicator(device: ReportedDevice): HTMLElement {
  const host = document.createElement("span"); host.className = "device-report";
  host.dataset.report = reportedOutput(device.outputsJson);
  host.dataset.seen = device.lastSeenAt ?? "";
  host.dataset.online = device.connectivity;
  host.dataset.simulated = String(isSimulated(device));
  const dot = document.createElement("span"); dot.className = "light-dot"; dot.setAttribute("aria-hidden", "true");
  const label = document.createElement("span");
  host.append(dot, label);
  updateWarningIndicators(host);
  return host;
}

export function updateWarningIndicators(root: ParentNode = document, now = Date.now()) {
  const hosts = root instanceof HTMLElement && root.matches(".device-report") ?
    [root] : Array.from(root.querySelectorAll<HTMLElement>(".device-report"));
  for (const host of hosts) {
    const color = host.dataset.report!;
    const age = now - Date.parse(host.dataset.seen!);
    const fresh = recent({ connectivity: host.dataset.online!, lastSeenAt: host.dataset.seen! }, now);
    const simulated = host.dataset.simulated === "true";
    const validColor = colors.includes(color as WarningColor);
    host.classList.toggle("is-current", fresh && !simulated && validColor);
    host.dataset.color = validColor ? color.toLowerCase() : "unknown";
    const description = color === "NONE" ? "No report received" : color === "INVALID" ? "Invalid device report" :
      color === "MULTIPLE" ? "Multiple colors reported" : color === "OFF" ? "All colors reported OFF" :
      `${simulated ? "Simulated report:" : fresh ? "Device reports" : "Last reported"} ${color}`;
    const timing = Number.isFinite(age) && age >= 0 ? `${Math.floor(age / 1000)} seconds ago` : "Report time unavailable";
    host.lastElementChild!.textContent = `${description} · ${timing}${fresh || simulated ? "" : " · Device not reporting"}`;
  }
  for (const panel of root.querySelectorAll<HTMLElement>("[data-override-expires]")) {
    if (Date.parse(panel.dataset.overrideExpires!) <= now && panel.getAttribute("aria-busy") !== "true") {
      panel.dispatchEvent(new Event("override-expired"));
    }
  }
}

export function createWarningPanel(
  device: ReportedDevice, initial: WarningControl,
  actions: { save: (choice: OverrideChoice) => Promise<WarningControl>; end: (version: Version) => Promise<WarningControl> },
): HTMLElement {
  const host = document.createElement("section"); host.className = "warning-control";
  let current = initial;
  let pending = false;
  host.addEventListener("override-expired", () => render({ ...current, mode: "EXPIRED", override: null }));
  function render(control: WarningControl, saved = false) {
    current = control;
    if (control.override) host.dataset.overrideExpires = control.override.expiresAt;
    else delete host.dataset.overrideExpires;
    host.replaceChildren();
    const heading = document.createElement("h3"); heading.textContent = device.position || device.unitId;
    const nws = document.createElement("p"); nws.textContent = `Based on NWS data: ${control.automaticColor ?? "Not available"}`;
    const explanation = document.createElement("p"); explanation.textContent = control.automaticReason;
    const setting = document.createElement("p");
    setting.className = "operator-choice";
    setting.textContent = control.override ? `Operator chose ${control.override.color} · ${control.override.operator}` :
      control.mode === "EXPIRED" ? "The override has ended." :
      control.mode === "ASSIGNMENT_CHANGED" ? "The device moved to another site. Its previous override no longer applies." : "No operator override.";
    const expiry = document.createElement("p");
    expiry.textContent = control.override ?
      `Your override ends at ${new Date(control.override.expiresAt).toLocaleString()}, then WA360 returns to NWS-based automatic control. The color may change. If no automatic color is available, no new color is chosen.` :
      "Automatic color decisions require active NWS-to-color rules.";
    const safety = document.createElement("p"); safety.className = "control-safety";
    safety.textContent = "Software settings only. Physical light control is disabled. A saved override does not change the device report or verify the lamp.";
    const feedback = document.createElement("p"); feedback.className = "control-feedback";
    feedback.setAttribute("role", "status");
    feedback.textContent = saved ? "Saved in software. No command was sent to the physical light." : "";
    const form = document.createElement("form"); form.className = "override-form";
    const fieldset = document.createElement("fieldset");
    const legend = document.createElement("legend"); legend.textContent = "Choose a color, then press Submit";
    fieldset.append(legend);
    for (const color of colors) {
      const label = document.createElement("label"); label.className = "color-choice";
      const radio = document.createElement("input"); radio.type = "radio"; radio.name = "color"; radio.value = color; radio.required = true;
      const dot = document.createElement("span"); dot.className = `color-circle color-${color.toLowerCase()}`; dot.setAttribute("aria-hidden", "true");
      label.append(radio, dot, document.createTextNode(color)); fieldset.append(label);
    }
    const reasonLabel = document.createElement("label"); reasonLabel.textContent = "Why are you changing the color?";
    const reason = document.createElement("input"); reason.name = "reason"; reason.required = true; reason.minLength = 3; reason.maxLength = 500;
    reasonLabel.append(reason);
    const endLabel = document.createElement("label"); endLabel.textContent = "Keep this color until";
    const end = document.createElement("input"); end.type = "datetime-local"; end.name = "expiresAt"; end.required = true;
    endLabel.append(end);
    const submit = document.createElement("button"); submit.type = "submit"; submit.className = "primary-button"; submit.textContent = "Submit override";
    const keep = document.createElement("button"); keep.type = "button"; keep.textContent = "Keep current color";
    const color = reportedOutput(device.outputsJson);
    keep.disabled = !colors.includes(color as WarningColor) || !recent(device, Date.now()) || isSimulated(device);
    keep.addEventListener("click", () => {
      form.querySelector<HTMLInputElement>(`input[value="${color}"]`)!.checked = true;
      feedback.textContent = "Current reported color chosen. Enter a reason and end time, then press Submit.";
      reason.focus();
    });
    const useNws = document.createElement("button"); useNws.type = "button"; useNws.textContent = "Use NWS";
    useNws.disabled = control.override === null || control.automaticColor === null;
    const endOverride = document.createElement("button"); endOverride.type = "button"; endOverride.textContent = "End override";
    endOverride.disabled = control.override === null;
    const version = { expectedVersion: control.version, expectedDeviceVersion: control.deviceVersion };
    async function perform(action: () => Promise<WarningControl>) {
      if (pending) return;
      pending = true;
      host.setAttribute("aria-busy", "true");
      fieldset.disabled = true;
      for (const button of [submit, keep, useNws, endOverride]) button.disabled = true;
      feedback.setAttribute("role", "status"); feedback.textContent = "Saving software settings...";
      try { render(await action(), true); }
      catch (error) {
        feedback.setAttribute("role", "alert");
        feedback.textContent = error instanceof Error ? error.message : "The override could not be saved.";
        fieldset.disabled = false; submit.disabled = false;
        keep.disabled = !colors.includes(color as WarningColor) || !recent(device, Date.now()) || isSimulated(device);
        useNws.disabled = control.override === null || control.automaticColor === null;
        endOverride.disabled = control.override === null;
      } finally { pending = false; host.setAttribute("aria-busy", "false"); }
    }
    useNws.addEventListener("click", () => void perform(() => actions.end(version)));
    endOverride.addEventListener("click", () => void perform(() => actions.end(version)));
    form.addEventListener("submit", event => {
      event.preventDefault();
      const selected = form.querySelector<HTMLInputElement>('input[name="color"]:checked');
      if (!form.reportValidity() || !selected) return;
      const expiry = new Date(end.value);
      if (!Number.isFinite(expiry.getTime()) || expiry.getTime() <= Date.now()) {
        feedback.setAttribute("role", "alert"); feedback.textContent = "Choose an end time in the future."; return;
      }
      void perform(() => actions.save({
        ...version, color: selected.value as WarningColor, reason: reason.value.trim(), expiresAt: expiry.toISOString(),
      }));
    });
    form.append(fieldset, reasonLabel, endLabel, submit);
    host.append(heading, nws, explanation, createReportIndicator(device), setting, expiry, safety, feedback, keep, useNws, endOverride, form);
  }
  render(initial);
  return host;
}
