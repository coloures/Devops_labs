import * as Sentry from "@sentry/vue";
import type { App } from "vue";

/**
 * Наблюдаемость frontend (лабораторная 5).
 *
 * Компонент `frontend` шлёт ошибки и performance-события в GlitchTip напрямую:
 * браузер исполняется на машине разработчика, поэтому ему доступен
 * `http://localhost:8080` (localhost считается secure origin, mixed content
 * не блокируется). DSN, environment, release и sampling — из переменных
 * окружения сборки Vite, секретов в коде нет.
 */

const DSN = (import.meta.env.VITE_SENTRY_DSN ?? "") as string;
const ENVIRONMENT = (import.meta.env.VITE_SENTRY_ENVIRONMENT ?? "local") as string;
const RELEASE = (import.meta.env.VITE_SENTRY_RELEASE ?? "") as string;
const TRACES_SAMPLE_RATE = Number(import.meta.env.VITE_SENTRY_TRACES_SAMPLE_RATE ?? 1.0);
// Базовый URL API. Нужен, чтобы SDK сам помечал запросы frontend → api
// заголовками sentry-trace/baggage (tracePropagationTargets + browserTracing):
// так трейс задачи продолжается в API и дальше уезжает в очередь.
const API_BASE = (import.meta.env.VITE_API_BASE ?? "http://localhost:8000").replace(/\/$/, "");

export const sentryEnabled = DSN.length > 0;

// Заголовки трассировки, снятые с ui.submit_job. Их использует ui.poll_result:
// обе операции попадают в один trace_id, поэтому в GlitchTip видна цепочка
// «отправка формы → API → очередь → worker → результат → опрос».
let jobTrace: { sentryTrace: string; baggage: string | undefined } | null = null;

/** Инициализация SDK. Без DSN просто выключает отправку (и пишет warning). */
export function initSentry(app: App): void {
  if (!sentryEnabled) {
    console.warn("[sentry] VITE_SENTRY_DSN не задан — события в GlitchTip не отправляются");
    return;
  }

  Sentry.init({
    app,
    dsn: DSN,
    environment: ENVIRONMENT,
    release: RELEASE || undefined,
    // Персональные данные не отправляем: только то, что нужно для диагностики.
    sendDefaultPii: false,
    tracesSampleRate: TRACES_SAMPLE_RATE,
    integrations: [Sentry.browserTracingIntegration()],
    // Запросы к API помечаются sentry-trace/baggage автоматически
    // (DevTools → Network → Headers), поэтому трейс не рвётся на границе HTTP.
    tracePropagationTargets: [API_BASE],
    beforeSend(event) {
      // Cookies, тело запроса и заголовки авторизации — не уходят в GlitchTip.
      if (event.request) {
        delete event.request.cookies;
        delete event.request.data;
        if (event.request.headers) {
          for (const key of Object.keys(event.request.headers)) {
            if (["authorization", "cookie", "set-cookie"].includes(key.toLowerCase())) {
              event.request.headers[key] = "[Filtered]";
            }
          }
        }
      }
      return event;
    },
  });

  Sentry.setTag("component", "frontend");
}

/** Тег job_id: по нему задача ищется в GlitchTip (лабораторная 5). */
export function setJobId(jobId: string | null): void {
  if (!sentryEnabled) {
    return;
  }
  if (jobId) {
    Sentry.setTag("job_id", jobId);
  }
}

/** Статус задачи в тегах: queued/running/done/failed. */
export function setJobStatus(status: string | null): void {
  if (!sentryEnabled || !status) {
    return;
  }
  Sentry.setTag("job_status", status);
}

/** Забыть trace прошлой задачи (перед новым запуском формы). */
export function resetJobTrace(): void {
  jobTrace = null;
}

/**
 * Снять sentry-trace/baggage с активного span'а. Вызывать ВНУТРИ ui.submit_job:
 * позже активного span уже нет, а контекст нужен для ui.poll_result.
 */
export function captureJobTrace(): void {
  if (!sentryEnabled) {
    return;
  }
  const span = Sentry.getActiveSpan();
  if (!span) {
    return;
  }
  jobTrace = {
    sentryTrace: Sentry.spanToTraceHeader(span),
    baggage: Sentry.spanToBaggageHeader(span),
  };
}

/** Явная отправка ошибки (например, из catch) — с текущими тегами. */
export function captureError(error: unknown): void {
  if (!sentryEnabled) {
    return;
  }
  Sentry.captureException(error);
}

/** Обёртка вокруг операции с собственным span (ui.submit_job, ui.poll_result). */
export function withSpan<T>(name: string, op: string, fn: () => Promise<T>): Promise<T> {
  if (!sentryEnabled) {
    return fn();
  }
  Sentry.setTag("operation_type", name);
  return Sentry.startSpan({ name, op }, fn);
}

/**
 * Span, продолжающий trace отправленной задачи. Если контекст не снят —
 * деградируем до обычного span'а (лучше трейс без связи, чем потеря события).
 */
export function withJobTraceSpan<T>(
  name: string,
  op: string,
  fn: () => Promise<T>,
): Promise<T> {
  if (!sentryEnabled || !jobTrace) {
    return withSpan(name, op, fn);
  }
  Sentry.setTag("operation_type", name);
  return Sentry.continueTrace(jobTrace, () => Sentry.startSpan({ name, op }, fn));
}
