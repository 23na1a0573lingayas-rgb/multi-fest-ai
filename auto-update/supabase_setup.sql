-- Run once in the Supabase SQL editor. Safe to re-run.
-- Lets the collector upsert rows without creating duplicates, and lets the page
-- tell automatic rows apart from rows posted by college admins.
alter table public.events
  add column if not exists ext_id   text,
  add column if not exists auto     boolean not null default false,
  add column if not exists verified boolean not null default false,
  add column if not exists lat      double precision,
  add column if not exists lng      double precision;

create unique index if not exists events_ext_id_key on public.events (ext_id) where ext_id is not null;
create index if not exists events_auto_end_idx on public.events (auto, end_date);

-- The collector uses the service_role key, which bypasses row level security.
-- Do not change your existing policies: visitors keep read access to approved rows only.
