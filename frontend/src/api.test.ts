import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, createJob, getResult } from "./api";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("createJob", () => {
  it("возвращает job_id при 202", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ job_id: "abc", status: "queued" }, 202)),
    );

    await expect(createJob("https://example.com")).resolves.toMatchObject({ job_id: "abc" });
  });

  it("бросает ApiError с сообщением из detail", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(() => jsonResponse({ detail: "job not found" }, 404)),
    );

    const error = await getResult("missing").catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as Error).message).toBe("job not found");
  });

  it("превращает сетевую ошибку в понятный ApiError", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    await expect(createJob("https://example.com")).rejects.toThrow(/Не удалось связаться с API/);
  });
});
