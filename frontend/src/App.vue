<script setup lang="ts">
import { computed, ref } from "vue";

import { createJob, getResult } from "./api";
import JobForm from "./components/JobForm.vue";
import ResultView from "./components/ResultView.vue";
import StatusBadge from "./components/StatusBadge.vue";
import { pollJob } from "./poll";
import { captureError, captureJobTrace, resetJobTrace, setJobId, setJobStatus, withJobTraceSpan, withSpan } from "./sentry";
import type { JobStatus, ScrapeResult } from "./types";

type Phase = "idle" | "submitting" | "polling" | "done" | "failed" | "error";

const POLL_INTERVAL = Number(import.meta.env.VITE_POLL_INTERVAL_MS ?? 3000);
const POLL_TIMEOUT = Number(import.meta.env.VITE_POLL_TIMEOUT_MS ?? 600_000);
const DEFAULT_URL = "https://quotes.toscrape.com/scroll";

const url = ref(DEFAULT_URL);
const phase = ref<Phase>("idle");
const jobId = ref<string | null>(null);
const status = ref<JobStatus | null>(null);
const attempts = ref<number | null>(null);
const result = ref<ScrapeResult | null>(null);
const error = ref<string | null>(null);
let controller: AbortController | null = null;

const busy = computed(() => phase.value === "submitting" || phase.value === "polling");
const finished = computed(
  () => phase.value === "done" || phase.value === "failed" || phase.value === "error",
);

async function run(targetUrl: string) {
  controller?.abort();
  controller = new AbortController();
  const { signal } = controller;

  phase.value = "submitting";
  jobId.value = null;
  status.value = null;
  attempts.value = null;
  result.value = null;
  error.value = null;
  resetJobTrace();

  try {
    // Лабораторная 5: собственные спаны на отправку задачи и ожидание результата.
    // captureJobTrace() снимает sentry-trace/baggage с активного span'а, пока он
    // ещё открыт, — этот контекст продолжит ui.poll_result в том же trace.
    const created = await withSpan("ui.submit_job", "ui", async () => {
      const response = await createJob(targetUrl);
      // Теги ставим до окончания span'а: иначе транзакция ui.submit_job уйдёт
      // без job_id (сервер выдаёт его только в ответе).
      setJobId(response.job_id);
      setJobStatus("queued");
      captureJobTrace();
      return response;
    });
    jobId.value = created.job_id;
    setJobId(created.job_id);
    status.value = "queued";
    setJobStatus("queued");
    phase.value = "polling";

    const finalStatus = await withJobTraceSpan("ui.poll_result", "ui", () =>
      pollJob(created.job_id, {
        intervalMs: POLL_INTERVAL,
        timeoutMs: POLL_TIMEOUT,
        signal,
        onUpdate: (update) => {
          status.value = update.status;
          attempts.value = update.attempts ?? null;
          setJobStatus(update.status);
        },
      }),
    );

    if (finalStatus.status === "failed") {
      error.value = finalStatus.error ?? "Скрапер завершился с ошибкой";
      setJobStatus("failed");
      phase.value = "failed";
      return;
    }

    const completed = await getResult(created.job_id, signal);
    result.value = completed.result;
    setJobStatus("done");
    phase.value = "done";
  } catch (err) {
    if (signal.aborted) {
      return;
    }
    // Необработанная ошибка frontend уходит в GlitchTip с job_id и компонентом.
    captureError(err);
    error.value = err instanceof Error ? err.message : String(err);
    phase.value = "error";
    setJobStatus("error");
  }
}
</script>

<template>
  <div class="app">
    <header class="app__header">
      <h1>Асинхронный скрапер</h1>
      <p class="app__subtitle">
        Лабораторная 4 · frontend опрашивает API, задача проходит через очередь pgmq и отдельный воркер.
      </p>
    </header>

    <JobForm v-model="url" :busy="busy" @submit="run" />

    <section v-if="phase !== 'idle'" class="card status">
      <div class="status__row">
        <span class="status__label">Статус:</span>
        <StatusBadge v-if="status" :status="status" />
        <span v-else class="badge badge--idle">Отправка…</span>
        <span v-if="attempts !== null" class="chip">попытка №{{ attempts }}</span>
      </div>
      <p v-if="jobId" class="status__job">
        job_id: <code>{{ jobId }}</code>
      </p>
      <p v-if="busy" class="status__hint">
        Опрашиваем сервер каждые {{ Math.round(POLL_INTERVAL / 1000) }} с…
      </p>
    </section>

    <section v-if="phase === 'failed'" class="card alert alert--error">
      <h2>Задача завершилась с ошибкой</h2>
      <p>{{ error }}</p>
      <button class="button" type="button" @click="run(url)">Повторить</button>
    </section>

    <section v-if="phase === 'error'" class="card alert alert--error">
      <h2>Не удалось получить результат</h2>
      <p>{{ error }}</p>
      <button class="button" type="button" @click="run(url)">Повторить</button>
    </section>

    <ResultView v-if="phase === 'done' && result" :result="result" />

    <p v-if="finished" class="app__footer">
      Опрос остановлен после финального статуса. Страницу обновлять не нужно.
    </p>
  </div>
</template>
