import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createReportIndicator, createWarningPanel, reportedOutput, updateWarningIndicators,
  type OverrideChoice, type ReportedDevice, type WarningControl,
} from "../../src/warning-control";

const now = Date.parse("2026-01-01T12:00:00Z");
const device: ReportedDevice = {
  deviceId: "unit", unitId: "TEST-UNIT", position: "North entrance",
  outputsJson: '{"red":true,"yellow":false,"green":false}',
  connectivity: "ONLINE", lastSeenAt: new Date(now - 10_000).toISOString(),
  manufacturerSerial: "TEST-FIXTURE", firmwareVersion: "1.0",
};
const automatic: WarningControl = {
  version: 0, deviceVersion: 7, mode: "AUTOMATIC", override: null,
  automaticColor: null, automaticReason: "NWS-to-color rules are not active.", hardwareControlEnabled: false,
};
const operator: WarningControl = {
  ...automatic, version: 1, mode: "OPERATOR",
  override: { color: "RED", reason: "Synthetic observed currents", operator: "Test Operator", expiresAt: new Date(now + 3_600_000).toISOString() },
};
const outputs = (red: boolean, yellow: boolean, green: boolean) => JSON.stringify({ red, yellow, green });
beforeEach(() => {
  document.body.replaceChildren();
  vi.spyOn(Date, "now").mockReturnValue(now);
});
afterEach(() => { vi.restoreAllMocks(); });

describe("truthful reported light indicators", () => {
  it.each([
    [null, "NONE"], ["not json", "INVALID"], ["null", "INVALID"], ["[]", "INVALID"],
    ["true", "INVALID"], ["{}", "INVALID"], ['{"red":true}', "INVALID"],
    ['{"red":false,"yellow":false}', "INVALID"],
    ['{"red":"true","yellow":false,"green":false}', "INVALID"],
    ['{"red":false,"yellow":0,"green":false}', "INVALID"],
    ['{"red":false,"yellow":false,"green":null}', "INVALID"],
    [outputs(false, false, false), "OFF"], [outputs(true, false, false), "RED"],
    [outputs(false, true, false), "YELLOW"], [outputs(false, false, true), "GREEN"],
    [outputs(true, true, false), "MULTIPLE"],
  ])("interprets output report %s as %s without inventing a color", (json, expected) => {
    expect(reportedOutput(json)).toBe(expected);
  });
  it("pulses recent reports and stops when the same snapshot becomes stale", () => {
    const indicator = createReportIndicator(device); document.body.append(indicator);
    expect(indicator.classList.contains("is-current")).toBe(true);
    expect(indicator.textContent).toContain("Device reports RED · 10 seconds ago");
    updateWarningIndicators();
    updateWarningIndicators(document, now + 171_000);
    expect(indicator.classList.contains("is-current")).toBe(false);
    expect(indicator.textContent).toContain("Device not reporting");
    expect(indicator.textContent).toContain("Last reported RED");
  });
  it.each([
    { manufacturerSerial: "SIMULATED-NOT-HARDWARE" }, { firmwareVersion: "SIMULATED" },
    { connectivity: "OFFLINE" }, { lastSeenAt: null }, { lastSeenAt: "invalid" },
    { lastSeenAt: new Date(now + 1000).toISOString() },
  ])("never animates stale, simulated or invalid-time reports (%j)", changes => {
    const indicator = createReportIndicator({ ...device, ...changes });
    expect(indicator.classList.contains("is-current")).toBe(false);
  });
  it.each([
    [null, "No report received"], ["broken", "Invalid device report"],
    [outputs(false, false, false), "All colors reported OFF"],
    [outputs(true, true, false), "Multiple colors reported"],
  ])("does not pulse absent, invalid, off or conflicting outputs", (json, message) => {
    const indicator = createReportIndicator({ ...device, manufacturerSerial: null, firmwareVersion: null, outputsJson: json });
    expect(indicator.textContent).toContain(message);
    expect(indicator.classList.contains("is-current")).toBe(false);
  });
});

function panel(control = automatic, unit = device) {
  const save = vi.fn<(choice: OverrideChoice) => Promise<WarningControl>>().mockResolvedValue(operator);
  const end = vi.fn<() => Promise<WarningControl>>().mockResolvedValue({ ...automatic, version: 2 });
  const host = createWarningPanel(unit, control, { save, end });
  document.body.append(host);
  const form = host.querySelector("form")!;
  const button = (text: string) => Array.from(host.querySelectorAll("button")).find(b => b.textContent === text)!;
  const choose = (color = "RED") => { host.querySelector<HTMLInputElement>(`input[value="${color}"]`)!.checked = true; };
  const fill = (expiry = "2027-01-01T13:00") => {
    choose();
    form.querySelector<HTMLInputElement>('[name="reason"]')!.value = "  Synthetic observed currents  ";
    form.querySelector<HTMLInputElement>('[name="expiresAt"]')!.value = expiry;
  };
  const submit = () => form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  return { host, save, end, button, choose, fill, submit };
}

describe("operator software choices", () => {
  it("shows NWS and reported color separately and does not invent an automatic color", () => {
    const p = panel();
    expect(p.host.textContent).toContain("Based on NWS data: Not available");
    expect(p.host.textContent).toContain("Device reports RED");
    expect(p.host.textContent).toContain("Physical light control is disabled");
    expect(p.button("Use NWS").disabled).toBe(true);
    expect(p.button("End override").disabled).toBe(true);
    p.choose("GREEN");
    expect(p.save).not.toHaveBeenCalled();
    expect(p.host.querySelector(".device-report")!.textContent).toContain("RED");
  });
  it("keeps the reported color only after reason, end time and Submit", async () => {
    const p = panel(); p.button("Keep current color").click();
    expect(p.host.querySelector<HTMLInputElement>('input[value="RED"]')!.checked).toBe(true);
    expect(p.host.textContent).toContain("Enter a reason and end time");
    expect(p.save).not.toHaveBeenCalled();
    p.fill(); p.submit();
    await vi.waitFor(() => expect(p.host.textContent).toContain("Saved in software"));
    expect(p.save).toHaveBeenCalledWith({
      expectedVersion: 0, expectedDeviceVersion: 7, color: "RED",
      reason: "Synthetic observed currents", expiresAt: new Date("2027-01-01T13:00").toISOString(),
    });
    expect(p.host.textContent).toContain("Operator chose RED");
    expect(p.host.textContent).toContain("then WA360 returns to NWS-based automatic control");
    expect(p.host.querySelector(".device-report")!.textContent).toContain("Device reports RED");
  });
  it.each(["GREEN", "YELLOW"] as const)("submits %s without changing the report", async color => {
    const p = panel(); p.fill(); p.choose(color); p.submit();
    await vi.waitFor(() => expect(p.save).toHaveBeenCalledOnce());
    expect(p.save.mock.calls[0][0].color).toBe(color);
    expect(p.host.querySelector(".device-report")!.textContent).toContain("RED");
  });
  it.each([
    { connectivity: "OFFLINE" }, { outputsJson: outputs(false, false, false) },
    { outputsJson: "invalid" }, { manufacturerSerial: "SIMULATED" }, { lastSeenAt: null },
  ])("cannot keep an unknown or untrusted current color (%j)", changes => {
    expect(panel(automatic, { ...device, ...changes }).button("Keep current color").disabled).toBe(true);
  });
  it("rejects incomplete or expired form submissions before writing", () => {
    const p = panel(); p.submit(); expect(p.save).not.toHaveBeenCalled();
    p.fill("2025-01-01T00:00"); p.submit();
    expect(p.host.textContent).toContain("Choose an end time in the future");
    expect(p.host.querySelector('[role="alert"]')).not.toBeNull();
    expect(p.save).not.toHaveBeenCalled();
  });
  it("does not submit missing choices or invalid dates even if native validation is bypassed", () => {
    const p = panel();
    vi.spyOn(p.host.querySelector("form")!, "reportValidity").mockReturnValue(true);
    p.submit(); expect(p.save).not.toHaveBeenCalled();
    p.choose(); p.submit();
    expect(p.host.textContent).toContain("Choose an end time in the future");
    updateWarningIndicators(p.host);
    expect(p.save).not.toHaveBeenCalled();
  });
  it.each(["VERSION_CONFLICT: Reload before saving.", "non-error rejection"])("shows failed saves explicitly (%s)", async message => {
    const p = panel(); p.save.mockRejectedValueOnce(message.startsWith("VERSION") ? new Error(message) : message);
    p.fill(); p.submit();
    await vi.waitFor(() => expect(p.host.querySelector('[role="alert"]')).not.toBeNull());
    expect(p.host.textContent).toContain(message.startsWith("VERSION") ? message : "The override could not be saved.");
    expect(p.button("Submit override").disabled).toBe(false);
    expect(p.host.querySelector("fieldset")!.disabled).toBe(false);
    expect(p.host.textContent).not.toContain("Saved in software.");
  });
  it.each(["Use NWS", "End override"])("can %s with optimistic versions", async label => {
    const p = panel({ ...operator, automaticColor: "YELLOW" });
    p.button(label).click();
    await vi.waitFor(() => expect(p.host.textContent).toContain("No operator override"));
    expect(p.end).toHaveBeenCalledWith({ expectedVersion: 1, expectedDeviceVersion: 7 });
    expect(p.save).not.toHaveBeenCalled();
  });
  it("preserves the current override and unavailable NWS action when cancellation fails", async () => {
    const p = panel(operator);
    p.end.mockRejectedValueOnce(new Error("VERSION_CONFLICT: Reload before ending."));
    p.button("End override").click();
    await vi.waitFor(() => expect(p.host.querySelector('[role="alert"]')).not.toBeNull());
    expect(p.host.textContent).toContain("Operator chose RED");
    expect(p.button("Use NWS").disabled).toBe(true);
    expect(p.button("End override").disabled).toBe(false);
  });
  it("expires the display without changing the reported physical state", () => {
    const p = panel(operator);
    updateWarningIndicators(document, now + 3_600_001);
    expect(p.host.textContent).toContain("The override has ended.");
    expect(p.host.querySelector(".device-report")!.textContent).toContain("RED");
    expect(p.host.dataset.overrideExpires).toBeUndefined();
    expect(p.end).not.toHaveBeenCalled();
  });
  it("shows reassignment and missing-position states without an old override", () => {
    const p = panel({ ...automatic, mode: "ASSIGNMENT_CHANGED" }, { ...device, position: "" });
    expect(p.host.textContent).toContain("TEST-UNIT");
    expect(p.host.textContent).toContain("Its previous override no longer applies");
  });
  it("prevents duplicate submissions and does not expire an in-flight save", async () => {
    const p = panel(operator);
    let resolve!: (value: WarningControl) => void;
    p.save.mockImplementationOnce(() => new Promise<WarningControl>(done => { resolve = done; }));
    p.fill(); p.submit(); p.submit();
    expect(p.save).toHaveBeenCalledOnce();
    updateWarningIndicators(document, now + 3_600_001);
    expect(p.host.textContent).not.toContain("The override has ended.");
    resolve(operator);
    await vi.waitFor(() => expect(p.host.getAttribute("aria-busy")).toBe("false"));
  });
});
