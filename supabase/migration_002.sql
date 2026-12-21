-- Adds the chart data (index candles + scan/setup/entry points). Run ONCE in the Supabase SQL Editor.
-- Safe to run again. Also included at the end of schema.sql for fresh installs.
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
