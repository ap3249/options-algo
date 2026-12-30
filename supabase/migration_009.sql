-- Compounding paper balance. The first rows are the trade-by-trade figures agreed on 30 Dec 2026
-- (strategy B's 28-29 Dec come from the tick replay). Later days follow from the saved trades.
create table if not exists paper_balance_seed (
  strategy text not null, trade_date date not null,
  start_balance numeric not null, pnl numeric not null, end_balance numeric not null, note text,
  primary key (strategy, trade_date));
alter table paper_balance_seed enable row level security;
grant select on paper_balance_seed to authenticated;
grant all on paper_balance_seed to service_role;
drop policy if exists "signed-in read" on paper_balance_seed;
create policy "signed-in read" on paper_balance_seed for select to authenticated using (true);

insert into paper_balance_seed values
  ('A', '2026-12-28', 100000,    522, 100522, 'compounded trade by trade'),
  ('A', '2026-12-29', 100522,   -332, 100190, 'compounded trade by trade'),
  ('A', '2026-12-30', 100190,   9384, 109574, 'compounded trade by trade'),
  ('B', '2026-12-28', 100000,   9313, 109313, 'tick replay, 20% zone'),
  ('B', '2026-12-29', 109313,    789, 110102, 'tick replay, 20% zone'),
  ('B', '2026-12-30', 110102,    739, 110841, 'live')
on conflict (strategy, trade_date) do nothing;

create or replace view paper_balance with (security_invoker = true) as
with days as (
  select 'A' as strategy, trade_date, sum(net_pnl) as pnl from trades
   where phase = 'official' and trade_date > '2026-12-30' group by trade_date
  union all
  select 'B', trade_date, sum(net_pnl) from trades_b
   where phase = 'official' and trade_date > '2026-12-30' group by trade_date
), later as (
  select d.strategy, d.trade_date, d.pnl,
         s.end_balance + sum(d.pnl) over (partition by d.strategy order by d.trade_date) as end_balance
    from days d join paper_balance_seed s on s.strategy = d.strategy and s.trade_date = '2026-12-30'
)
select strategy, trade_date, start_balance, pnl, end_balance from paper_balance_seed
union all
select strategy, trade_date, end_balance - pnl, pnl, end_balance from later;
grant select on paper_balance to authenticated, service_role;
