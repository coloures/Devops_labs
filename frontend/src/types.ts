export type JobStatus = "queued" | "running" | "done" | "failed";

export interface JobStatusResponse {
  job_id: string;
  url?: string;
  status: JobStatus;
  attempts?: number;
  error?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface ScrapeQuote {
  text: string;
  author: string | null;
  tags: string[];
}

export interface ScrapeLink {
  text: string;
  href: string;
}

export interface ScrapeResult {
  url: string;
  engine?: string;
  status_code?: number;
  title?: string | null;
  description?: string | null;
  headings?: string[];
  links?: ScrapeLink[];
  links_count?: number;
  text_length?: number;
  text_excerpt?: string;
  quotes?: ScrapeQuote[];
  quotes_count?: number;
}

export interface JobResultResponse {
  job_id: string;
  status: "done";
  result: ScrapeResult;
}

export const STATUS_LABELS: Record<JobStatus, string> = {
  queued: "В очереди",
  running: "В работе",
  done: "Готово",
  failed: "Ошибка",
};

export function isFinalStatus(status: JobStatus): boolean {
  return status === "done" || status === "failed";
}
