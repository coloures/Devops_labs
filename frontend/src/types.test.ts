import { describe, expect, it } from "vitest";

import { isFinalStatus, STATUS_LABELS } from "./types";

describe("isFinalStatus", () => {
  it("done и failed — финальные", () => {
    expect(isFinalStatus("done")).toBe(true);
    expect(isFinalStatus("failed")).toBe(true);
  });

  it("queued и running — не финальные", () => {
    expect(isFinalStatus("queued")).toBe(false);
    expect(isFinalStatus("running")).toBe(false);
  });
});

describe("STATUS_LABELS", () => {
  it("содержит все статусы", () => {
    expect(Object.keys(STATUS_LABELS).sort()).toEqual(["done", "failed", "queued", "running"]);
  });
});
