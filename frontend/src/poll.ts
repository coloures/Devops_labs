import { getJob } from "./api";
import { isFinalStatus, type JobStatusResponse } from "./types";

export interface PollOptions {
  intervalMs: number;
  timeoutMs: number;
  maxIntervalMs?: number;
  onUpdate?: (status: JobStatusResponse) => void;
  signal?: AbortSignal;
}

export const sleep = (ms: number): Promise<void> =>
  new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));

/** Экспоненциальный «backoff» с потолком — вынесен отдельно для тестов. */
export function computeBackoff(attempt: number, baseMs: number, maxMs = 10_000): number {
  const value = baseMs * Math.pow(1.5, Math.max(0, attempt));
  return Math.min(Math.round(value), maxMs);
}

/**
 * Опрашивать статус задачи до финального состояния или общего таймаута.
 * Бросает Error при таймауте и ApiError при сетевой/HTTP-ошибке.
 */
export async function pollJob(jobId: string, options: PollOptions): Promise<JobStatusResponse> {
  const { intervalMs, timeoutMs, maxIntervalMs = 10_000, onUpdate, signal } = options;
  const startedAt = Date.now();
  let attempt = 0;

  for (;;) {
    if (signal?.aborted) {
      throw new Error("Опрос остановлен");
    }

    const status = await getJob(jobId, signal);
    onUpdate?.(status);
    if (isFinalStatus(status.status)) {
      return status;
    }

    const elapsed = Date.now() - startedAt;
    if (elapsed >= timeoutMs) {
      throw new Error(
        `Превышено время ожидания результата (${Math.round(timeoutMs / 1000)} с). Попробуйте ещё раз.`,
      );
    }

    const delay = computeBackoff(attempt, intervalMs, maxIntervalMs);
    await sleep(Math.min(delay, timeoutMs - elapsed));
    attempt += 1;
  }
}
