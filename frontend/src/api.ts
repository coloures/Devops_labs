import type { JobResultResponse, JobStatusResponse } from "./types";

export const API_BASE = (import.meta.env.VITE_API_BASE ?? "http://localhost:8000").replace(/\/$/, "");

/** Ошибка с HTTP-статусом и «человеческим» сообщением (в т.ч. из FastAPI detail). */
export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

function extractMessage(detail: unknown, status: number): string {
  if (typeof detail === "string") {
    return detail;
  }
  if (detail && typeof detail === "object") {
    const record = detail as Record<string, unknown>;
    const nested = record.detail;
    if (typeof nested === "string") {
      return nested;
    }
    if (nested && typeof nested === "object") {
      const inner = nested as Record<string, unknown>;
      if (typeof inner.error === "string" && inner.error) {
        return inner.error;
      }
      if (typeof inner.status === "string") {
        return `Задача ещё не завершена (${inner.status})`;
      }
    }
    if (Array.isArray(nested) && nested.length > 0) {
      const first = nested[0] as Record<string, unknown>;
      if (typeof first.msg === "string") {
        return first.msg;
      }
    }
  }
  return `Запрос завершился с ошибкой (HTTP ${status})`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      headers: { "Content-Type": "application/json" },
      ...init,
    });
  } catch {
    throw new ApiError(
      `Не удалось связаться с API (${API_BASE}). Проверьте, что бэкенд запущен и доступен.`,
      0,
    );
  }

  if (!response.ok) {
    let payload: unknown;
    try {
      payload = await response.json();
    } catch {
      payload = undefined;
    }
    throw new ApiError(extractMessage(payload, response.status), response.status);
  }

  return (await response.json()) as T;
}

export function createJob(url: string): Promise<JobStatusResponse> {
  return request<JobStatusResponse>("/jobs", {
    method: "POST",
    body: JSON.stringify({ url }),
  });
}

export function getJob(jobId: string, signal?: AbortSignal): Promise<JobStatusResponse> {
  return request<JobStatusResponse>(`/jobs/${encodeURIComponent(jobId)}`, { signal });
}

export function getResult(jobId: string, signal?: AbortSignal): Promise<JobResultResponse> {
  return request<JobResultResponse>(`/jobs/${encodeURIComponent(jobId)}/result`, { signal });
}
