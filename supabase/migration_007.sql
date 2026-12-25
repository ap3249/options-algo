-- Every tick of the strikes the bot is likely to trade: one row per instrument per minute.
create table if not exists option_ticks (
  trade_date date not null,
  key        text not null,
  minute     timestamptz not null,
  symbol     text not null,
  side       text,
  strike     numeric,
  expiry     date,
  ticks      jsonb not null,  -- [[second_in_minute, ltp, bid, ask, volume], ...]
  primary key (key, minute)
);
alter table option_ticks enable row level security;
revoke all on option_ticks from anon;
grant select on option_ticks to authenticated;
grant select, insert, update on option_ticks to service_role;
drop policy if exists "signed-in read" on option_ticks;
create policy "signed-in read" on option_ticks for select to authenticated using (true);
