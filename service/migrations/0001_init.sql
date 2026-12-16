-- Лабораторная 4: таблица заданий + очередь pgmq.
-- Файл идемпотентен: его можно применять повторно (`make migrate`) без ошибок.

-- Очередь Supabase Queues основана на расширении pgmq.
create extension if not exists pgmq;

create table if not exists public.jobs (
    job_id      uuid        primary key,
    url         text        not null,
    status      text        not null default 'queued'
                check (status in ('queued', 'running', 'done', 'failed')),
    attempts    integer     not null default 0,
    error       text,
    result      jsonb,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now(),
    started_at  timestamptz,
    finished_at timestamptz
);

create index if not exists jobs_status_idx on public.jobs (status);
create index if not exists jobs_created_at_idx on public.jobs (created_at desc);

-- Доступ к таблице есть только у backend (роль postgres/service_role). Включаем
-- RLS без политик, чтобы anon/authenticated через Data API гарантированно ничего
-- не увидели. Backend ходит по прямому подключению и RLS не затрагивает.
alter table public.jobs enable row level security;
