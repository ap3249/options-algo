-- Adds the "details" column the bot now fills (the AI verdict, the 30-second box, the price the bot saw)
-- so the dashboard can show the chart behind every activity-log line.
-- Run ONCE in Supabase: SQL Editor -> New query -> paste -> Run. Safe to run again.
-- It also creates the chart tables from migration_002 if they are missing.

create table if not exists candles (
  trade_date date not null,
  symbol     text not null,
  ts         timestamptz not null,
  open numeric, high numeric, low numeric, close numeric,
  primary key (trade_date, symbol, ts)
);
create table if not exists signals (
  id         bigint generated always as identity primary key,
  trade_date date not null,
  ts         timestamptz not null,
  symbol     text not null,
  kind       text not null,
  side       text,
  price      numeric,
  note       text
);
create index if not exists signals_day_idx on signals (trade_date desc, ts);

alter table events  add column if not exists meta jsonb;
alter table signals add column if not exists meta jsonb;

alter table candles enable row level security;
alter table signals enable row level security;
drop policy if exists "signed-in read" on candles;
drop policy if exists "signed-in read" on signals;
create policy "signed-in read" on candles for select to authenticated using (true);
create policy "signed-in read" on signals for select to authenticated using (true);
