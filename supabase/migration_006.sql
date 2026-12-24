-- My trades (docs/desk.html): the trader's own paper trades with reasons. Separate from the bot's tables.
-- Safe to run again.
create table if not exists my_trades (
  id           bigint generated always as identity primary key,
  user_id      uuid not null default auth.uid() references auth.users (id) on delete cascade,
  created_at   timestamptz not null default now(),
  trade_date   date not null,
  status       text not null check (status in ('pending', 'open', 'closed', 'cancelled', 'skipped')),
  symbol       text not null check (symbol in ('NIFTY', 'SENSEX')),
  side         text not null check (side in ('CE', 'PE')),
  strike       numeric not null,
  expiry       date not null,
  opt_key      text not null,
  lots         int not null check (lots > 0),
  qty          int not null check (qty > 0),
  order_type   text not null check (order_type in ('limit', 'market')),
  limit_price  numeric,
  sl           numeric,
  tp           numeric,
  entry_reason text not null default '',
  entry_ts     timestamptz,
  entry_price  numeric,
  entry_snap   jsonb,
  exit_ts      timestamptz,
  exit_price   numeric,
  exit_kind    text check (exit_kind in ('SL', 'TP', 'MANUAL', 'EOD')),
  exit_reason  text not null default '',
  exit_snap    jsonb,
  gross        numeric,
  charges      numeric,
  net          numeric,
  changes      jsonb not null default '[]'::jsonb,   -- every later change of SL / target
  from_candles boolean not null default false,       -- a fill was worked out from 1-minute candles (page was closed)
  checked_at   timestamptz not null default now()    -- prices were watched until here
);
create index if not exists my_trades_user_idx on my_trades (user_id, trade_date desc);

-- Whole-day 1-minute candles of every option and index traded or skipped, for finding the rules later.
create table if not exists my_candles (
  user_id    uuid not null default auth.uid() references auth.users (id) on delete cascade,
  trade_date date not null,
  key        text not null,
  bars       jsonb not null,                         -- [[unix seconds, open, high, low, close], ...]
  primary key (user_id, trade_date, key)
);

alter table my_trades  enable row level security;
alter table my_candles enable row level security;
revoke all on my_trades, my_candles from anon;
grant select, insert, update on my_trades, my_candles to authenticated;
grant select on my_trades, my_candles to service_role;
drop policy if exists "own rows" on my_trades;
drop policy if exists "own rows" on my_candles;
create policy "own rows" on my_trades  for all to authenticated using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
create policy "own rows" on my_candles for all to authenticated using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
