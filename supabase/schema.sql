-- Options paper trader: database schema.
-- Run this ONCE in Supabase: SQL Editor -> New query -> paste -> Run.
-- Safe to run again; it only creates what is missing.

-- ---------------------------------------------------------------- settings (edited from the dashboard)
create table if not exists settings (
  id         int primary key default 1 check (id = 1),
  data       jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now()
);

insert into settings (id, data) values (1, '{
  "enabled": true,
  "symbols": ["NIFTY"],
  "capital": 100000,
  "daily_target_pct": 10,
  "daily_max_loss_pct": 8,
  "continue_after_limit": true,
  "max_trades_per_day": 8,
  "max_shadow_trades": 20,
  "tp_pct": 2,
  "sl_pct": 2.75,
  "vix_min": 12,
  "vix_max": 22,
  "bar_range_min_pct": 0.03,
  "bar_range_max_pct": 0.12,
  "leg_min_pct": 0.30,
  "max_spread_pct": 1.0,
  "min_opt_volume": 1000,
  "entry_start": "10:15",
  "entry_end": "14:30"
}'::jsonb)
on conflict (id) do nothing;

-- ---------------------------------------------------------------- one row per GitHub Actions run
create table if not exists runs (
  id             bigint generated always as identity primary key,
  trade_date     date not null,
  started_at     timestamptz not null default now(),
  finished_at    timestamptz,
  status         text not null default 'running',
  github_run_url text,
  params         jsonb
);
create index if not exists runs_trade_date_idx on runs (trade_date desc);

-- ---------------------------------------------------------------- every paper trade
create table if not exists trades (
  id            bigint generated always as identity primary key,
  run_id        bigint references runs (id) on delete set null,
  trade_date    date not null,
  phase         text not null check (phase in ('official', 'after_limit')),
  symbol        text not null,
  side          text not null,
  strike        numeric,
  expiry        date,
  entry_ts      timestamptz not null,
  exit_ts       timestamptz,
  entry_premium numeric,
  exit_premium  numeric,
  lots          int,
  qty           int,
  gross_pnl     numeric,
  charges       numeric,
  net_pnl       numeric,
  exit_reason   text,
  vix           numeric,
  leg_pct       numeric,
  unique (trade_date, symbol, entry_ts)
);
create index if not exists trades_trade_date_idx on trades (trade_date desc);

-- ---------------------------------------------------------------- log lines (scans, entries, exits, limits)
create table if not exists events (
  id      bigint generated always as identity primary key,
  run_id  bigint,
  ts      timestamptz not null,
  kind    text not null default 'info',
  message text not null
);
create index if not exists events_ts_idx on events (ts desc);

-- ---------------------------------------------------------------- one row per day
create table if not exists daily_summary (
  trade_date         date primary key,
  run_id             bigint,
  status             text,
  official_pnl       numeric,
  official_pnl_pct   numeric,
  official_trades    int,
  after_limit_pnl    numeric,
  after_limit_trades int,
  wins               int,
  losses             int,
  charges            numeric,
  skips              jsonb,
  updated_at         timestamptz not null default now()
);

-- ---------------------------------------------------------------- live status (single row the dashboard polls)
create table if not exists live_status (
  id                 int primary key default 1 check (id = 1),
  updated_at         timestamptz,
  run_id             bigint,
  trade_date         date,
  state              text,
  limit_status       text,
  equity             numeric,
  official_pnl       numeric,
  after_limit_pnl    numeric,
  official_trades    int,
  after_limit_trades int,
  vix                numeric,
  last_scan          text,
  position           jsonb
);

-- ---------------------------------------------------------------- security
-- The bot writes with the service/secret key (it bypasses these rules).
-- The dashboard signs in as a logged-in user: it may READ everything and EDIT settings only.
alter table settings      enable row level security;
alter table runs          enable row level security;
alter table trades        enable row level security;
alter table events        enable row level security;
alter table daily_summary enable row level security;
alter table live_status   enable row level security;

drop policy if exists "signed-in read" on settings;
drop policy if exists "signed-in read" on runs;
drop policy if exists "signed-in read" on trades;
drop policy if exists "signed-in read" on events;
drop policy if exists "signed-in read" on daily_summary;
drop policy if exists "signed-in read" on live_status;
drop policy if exists "signed-in insert settings" on settings;
drop policy if exists "signed-in update settings" on settings;

create policy "signed-in read" on settings      for select to authenticated using (true);
create policy "signed-in read" on runs          for select to authenticated using (true);
create policy "signed-in read" on trades        for select to authenticated using (true);
create policy "signed-in read" on events        for select to authenticated using (true);
create policy "signed-in read" on daily_summary for select to authenticated using (true);
create policy "signed-in read" on live_status   for select to authenticated using (true);
create policy "signed-in insert settings" on settings for insert to authenticated with check (true);
create policy "signed-in update settings" on settings for update to authenticated using (true) with check (true);

-- ---------------------------------------------------------------- chart data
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
  kind       text not null,   -- scan | setup | confirm | entry | exit
  side       text,
  price      numeric,
  note       text
);
create index if not exists signals_day_idx on signals (trade_date desc, ts);
alter table candles enable row level security;
alter table signals enable row level security;
drop policy if exists "signed-in read" on candles;
drop policy if exists "signed-in read" on signals;
create policy "signed-in read" on candles for select to authenticated using (true);
create policy "signed-in read" on signals for select to authenticated using (true);

-- ---------------------------------------------------------------- details column (see migration_003.sql)
alter table events  add column if not exists meta jsonb;
alter table signals add column if not exists meta jsonb;

-- The trader's own opinion on each paper trade, given on review.html before the result is shown.
create table if not exists trade_feedback (
  trade_id   bigint primary key references trades (id) on delete cascade,
  trade_date date not null,
  take       boolean not null,
  tags       text[] not null default '{}',
  note       text not null default '',
  blind      boolean not null default true,   -- false = the result was already known
  created_at timestamptz not null default now()
);
create index if not exists trade_feedback_date_idx on trade_feedback (trade_date desc);
alter table trade_feedback enable row level security;
grant select, insert on trade_feedback to authenticated;
grant select on trade_feedback to service_role;
drop policy if exists "signed-in read" on trade_feedback;
drop policy if exists "signed-in insert" on trade_feedback;
create policy "signed-in read" on trade_feedback for select to authenticated using (true);
create policy "signed-in insert" on trade_feedback for insert to authenticated with check (true);

alter table trade_feedback add column if not exists conditional boolean not null default false;
