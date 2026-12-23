-- The trader's own opinion on each paper trade, given on review.html before the result is shown.
-- Already applied to the live project. Safe to run again.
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
