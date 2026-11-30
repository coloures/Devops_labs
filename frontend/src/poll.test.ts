import { beforeEach, describe, expect, it, vi } from "vitest";

import { getJob } from "./api";
import { computeBackoff, pollJob } from "./poll";
import type { JobStatusResponse } from "./types";

vi.mock("./api", () => ({ getJob: vi.fn() }));

const mockedGetJob = vi.mocked(getJob);

function status(value: JobStatusResponse["status"]): JobStatusResponse {
  return { job_id: "job-1", status: value };
}

beforeEach(() => {
  mockedGetJob.mockReset();
});

describe("computeBackoff", () => {
  it("растёт экспоненциально", () => {
    expect(computeBackoff(0, 1000)).toBe(1000);
    expect(computeBackoff(1, 1000)).toBe(1500);
    expect(computeBackoff(2, 1000)).toBe(2250);
  });

  it("ограничено потолком", () => {
    expect(computeBackoff(20, 1000, 10_000)).toBe(10_000);
  });
});

describe("pollJob", () => {
  it("останавливается на финальном статусе done", async () => {
    mockedGetJob
      .mockResolvedValueOnce(status("queued"))
      .mockResolvedValueOnce(status("running"))
      .mockResolvedValueOnce(status("done"));

    const updates: string[] = [];
    const result = await pollJob("job-1", {
      intervalMs: 1,
      timeoutMs: 1000,
      onUpdate: (value) => updates.push(value.status),
    });

    expect(result.status).toBe("done");
    expect(updates).toEqual(["queued", "running", "done"]);
    expect(mockedGetJob).toHaveBeenCalledTimes(3);
  });

  it("падает по таймауту, если статус не финальный", async () => {
    mockedGetJob.mockResolvedValue(status("running"));

    await expect(pollJob("job-1", { intervalMs: 1, timeoutMs: 5 })).rejects.toThrow(/ожидания/);
  });
});
