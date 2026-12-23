-- "Only if..." opinions: the trader would wait for something first. Already applied to the live project. Safe to run again.
alter table trade_feedback add column if not exists conditional boolean not null default false;
