create extension if not exists pgcrypto;

create schema if not exists market;
create schema if not exists desk;

create domain desk.network_t as text check (value in ('paper', 'testnet', 'mainnet'));
create domain market.source_network_t as text check (value in ('mainnet', 'testnet'));

create table market.candles (
  source_network market.source_network_t not null,
  symbol text not null,
  interval text not null check (interval in ('1m', '15m', '1h')),
  open_time timestamptz not null,
  close_time timestamptz not null,
  open numeric not null,
  high numeric not null,
  low numeric not null,
  close numeric not null,
  volume_base numeric not null,
  volume_quote numeric,
  primary key (source_network, symbol, interval, open_time)
);

create table market.funding (
  source_network market.source_network_t not null,
  symbol text not null,
  time timestamptz not null,
  rate_per_hour numeric not null,
  primary key (source_network, symbol, time)
);

create table market.oi_hourly (
  source_network market.source_network_t not null,
  symbol text not null,
  hour timestamptz not null,
  oi_base numeric not null,
  oi_usd numeric not null,
  mark numeric not null,
  primary key (source_network, symbol, hour)
);

create table market.market_ctx (
  source_network market.source_network_t not null,
  symbol text not null,
  ts timestamptz not null,
  mark numeric not null,
  index_price numeric,
  funding_rate numeric,
  oi_usd numeric,
  oi_base numeric,
  recv_ts timestamptz not null,
  primary key (source_network, symbol, ts)
);

create table market.book_top (
  source_network market.source_network_t not null,
  symbol text not null,
  ts timestamptz not null,
  best_bid numeric not null,
  best_ask numeric not null,
  bids jsonb not null,
  asks jsonb not null,
  primary key (source_network, symbol, ts)
);

create table market.news (
  id bigserial primary key,
  source text not null,
  url text not null unique,
  title text not null,
  summary text,
  published_at timestamptz,
  fetched_at timestamptz not null default now(),
  content_hash text not null
);
create index news_seen_idx on market.news (greatest(published_at, fetched_at));

create table market.sentiment (
  source text not null,
  ts timestamptz not null,
  value numeric not null,
  label text,
  primary key (source, ts)
);

create table market.feed_status (
  source_network market.source_network_t not null,
  channel text not null,
  symbol text not null default '',
  last_msg_at timestamptz,
  last_error text,
  last_error_at timestamptz,
  primary key (source_network, channel, symbol)
);

create table market.backfill_progress (
  source_network market.source_network_t not null,
  symbol text not null,
  dataset text not null,
  cursor_time timestamptz,
  done boolean not null default false,
  updated_at timestamptz not null default now(),
  primary key (source_network, symbol, dataset)
);

create view market.data_gaps as
with steps as (
  select source_network, symbol, 'candles_' || interval as dataset, open_time as t,
         case interval when '1m' then interval '1 minute' when '15m' then interval '15 minutes' else interval '1 hour' end as step
  from market.candles
  union all
  select source_network, symbol, 'funding', time, interval '1 hour' from market.funding
  union all
  select source_network, symbol, 'oi_hourly', hour, interval '1 hour' from market.oi_hourly
),
ordered as (
  select *, lead(t) over (partition by source_network, symbol, dataset order by t) as next_t from steps
)
select source_network, symbol, dataset, t + step as gap_start, next_t as gap_end
from ordered
where next_t > t + step;

create table desk.desk_state (
  network desk.network_t primary key,
  locked boolean not null,
  killed boolean not null default false,
  mode text not null default 'approval' check (mode in ('approval', 'auto')),
  model_profile text not null default 'free',
  version bigint not null default 0,
  updated_at timestamptz not null default now(),
  updated_by text not null default 'system'
);
insert into desk.desk_state (network, locked) values ('paper', false), ('testnet', false), ('mainnet', true);

create table desk.runs (
  id uuid primary key default gen_random_uuid(),
  network desk.network_t not null,
  kind text not null check (kind in ('live', 'historical')),
  symbol text not null,
  as_of timestamptz not null,
  model_profile text not null,
  status text not null default 'running' check (status in ('running', 'completed', 'failed', 'budget_exhausted')),
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  tokens_in integer not null default 0,
  tokens_out integer not null default 0,
  cost_usd numeric not null default 0,
  latency_ms integer,
  error text,
  created_by text not null
);
create index runs_network_started_idx on desk.runs (network, started_at desc);

create table desk.run_events (
  run_id uuid not null references desk.runs (id) on delete cascade,
  seq integer not null,
  ts timestamptz not null default now(),
  node text not null,
  type text not null,
  payload jsonb not null default '{}',
  primary key (run_id, seq)
);

create table desk.run_reads (
  id bigserial primary key,
  run_id uuid not null references desk.runs (id) on delete cascade,
  ref text not null,
  table_name text not null,
  row_key jsonb not null,
  data_ts timestamptz not null,
  read_at timestamptz not null default now()
);
create index run_reads_run_idx on desk.run_reads (run_id);

create table desk.signals (
  run_id uuid not null references desk.runs (id) on delete cascade,
  name text not null,
  symbol text not null,
  as_of timestamptz not null,
  value numeric,
  status text not null check (status in ('ok', 'insufficient_history')),
  details jsonb not null default '{}',
  primary key (run_id, name)
);

create table desk.llm_calls (
  id bigserial primary key,
  run_id uuid references desk.runs (id) on delete cascade,
  chat_session text,
  node text not null,
  provider text not null,
  model text not null,
  attempt integer not null,
  output_mode text not null,
  request jsonb not null,
  response text,
  ok boolean not null,
  error text,
  tokens_in integer not null default 0,
  tokens_out integer not null default 0,
  cost_usd numeric not null default 0,
  latency_ms integer not null,
  started_at timestamptz not null default now()
);
create index llm_calls_run_idx on desk.llm_calls (run_id);

create table desk.decisions (
  id uuid primary key default gen_random_uuid(),
  run_id uuid not null unique references desk.runs (id) on delete cascade,
  network desk.network_t not null,
  symbol text not null,
  as_of timestamptz not null,
  stance text not null check (stance in ('long', 'short', 'none')),
  proposal jsonb not null,
  pm_action text not null check (pm_action in ('approve', 'resize', 'reject', 'no_trade')),
  intent jsonb,
  derivation jsonb not null default '{}',
  created_at timestamptz not null default now()
);

create table desk.decision_outcomes (
  decision_id uuid primary key references desk.decisions (id) on delete cascade,
  horizon_end timestamptz not null,
  status text not null check (status in ('scored', 'not_filled', 'no_data')),
  filled boolean not null default false,
  net_bps numeric,
  hit boolean,
  details jsonb not null default '{}',
  scored_at timestamptz not null default now()
);

create table desk.order_groups (
  id uuid primary key default gen_random_uuid(),
  network desk.network_t not null,
  decision_id uuid references desk.decisions (id),
  symbol text not null,
  side text not null check (side in ('buy', 'sell')),
  created_at timestamptz not null default now()
);

create sequence desk.client_order_index_seq maxvalue 281474976710655;
select setval('desk.client_order_index_seq', (extract(epoch from clock_timestamp()) * 1000)::bigint);

create table desk.orders (
  id uuid primary key default gen_random_uuid(),
  network desk.network_t not null,
  group_id uuid references desk.order_groups (id),
  client_order_index bigint not null default nextval('desk.client_order_index_seq'),
  symbol text not null,
  market_index integer,
  side text not null check (side in ('buy', 'sell')),
  role text not null check (role in ('entry', 'stop', 'tp', 'reduce', 'flatten')),
  order_type text not null check (order_type in ('market', 'limit', 'stop_loss', 'take_profit')),
  tif text not null check (tif in ('ioc', 'gtt', 'post_only')),
  reduce_only boolean not null,
  base_amount numeric not null check (base_amount > 0),
  price numeric,
  trigger_price numeric,
  ref_px numeric,
  target_px numeric,
  state text not null default 'intent' check (state in ('intent', 'checked', 'submitted', 'acknowledged', 'partially_filled', 'filled', 'cancelled', 'rejected', 'expired')),
  approval_status text not null default 'not_required' check (approval_status in ('not_required', 'pending', 'approved', 'rejected', 'expired')),
  venue_order_index bigint,
  filled_base numeric not null default 0,
  avg_fill_px numeric,
  md_ts timestamptz,
  ack_ts timestamptz,
  latency_ms integer,
  actor text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (network, client_order_index)
);
create index orders_open_idx on desk.orders (network, state) where state not in ('filled', 'cancelled', 'rejected', 'expired');

create table desk.tx_journal (
  id bigserial primary key,
  network desk.network_t not null,
  api_key_index integer not null,
  nonce bigint not null,
  order_id uuid references desk.orders (id),
  tx_type integer not null,
  tx_info text not null,
  tx_hash text not null,
  signed_at timestamptz not null default now(),
  expires_at timestamptz not null,
  sent_at timestamptz,
  status text not null default 'signed' check (status in ('signed', 'sent', 'confirmed', 'failed', 'expired', 'unknown')),
  last_error text,
  unique (network, api_key_index, nonce)
);

create table desk.order_events (
  id bigserial primary key,
  order_id uuid not null references desk.orders (id),
  ts timestamptz not null default now(),
  from_state text,
  to_state text not null,
  source text not null,
  details jsonb not null default '{}'
);
create index order_events_order_idx on desk.order_events (order_id, id);

create table desk.fills (
  id bigserial primary key,
  network desk.network_t not null,
  order_id uuid references desk.orders (id),
  venue_trade_id text not null,
  symbol text not null,
  side text not null check (side in ('buy', 'sell')),
  base numeric not null,
  price numeric not null,
  fee numeric not null default 0,
  ts timestamptz not null,
  unique (network, venue_trade_id)
);

create table desk.position_snapshots (
  network desk.network_t not null,
  ts timestamptz not null,
  symbol text not null,
  base numeric not null,
  entry_px numeric,
  mark numeric,
  liq_px numeric,
  upnl numeric,
  funding_paid numeric,
  primary key (network, ts, symbol)
);

create table desk.equity_snapshots (
  network desk.network_t not null,
  ts timestamptz not null,
  equity numeric not null,
  primary key (network, ts)
);

create table desk.gate_audit (
  id bigserial primary key,
  network desk.network_t not null,
  ts timestamptz not null default now(),
  subject_type text not null,
  subject_id text not null,
  order_class text not null check (order_class in ('opening', 'reduce_only', 'protective')),
  passed boolean not null,
  checks jsonb not null,
  actor text not null
);

create function desk.forbid_change() returns trigger language plpgsql as $$
begin
  raise exception '% is append-only', tg_table_name;
end;
$$;
create trigger gate_audit_append_only before update or delete on desk.gate_audit for each row execute function desk.forbid_change();
create trigger order_events_append_only before update or delete on desk.order_events for each row execute function desk.forbid_change();

create table desk.pending_actions (
  id uuid primary key default gen_random_uuid(),
  network desk.network_t not null,
  kind text not null check (kind in ('start_analysis', 'reduce_position', 'kill_all', 'approve_order')),
  args jsonb not null,
  status text not null default 'pending' check (status in ('pending', 'executing', 'done', 'failed', 'expired', 'cancelled')),
  created_by text not null,
  chat_session text,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  claimed_at timestamptz,
  result jsonb
);

create table desk.reconcile_reports (
  id bigserial primary key,
  network desk.network_t not null,
  ts timestamptz not null default now(),
  trigger text not null,
  diffs jsonb not null,
  applied jsonb not null
);

create table desk.alerts_outbox (
  id bigserial primary key,
  network desk.network_t not null,
  ts timestamptz not null default now(),
  kind text not null,
  severity text not null check (severity in ('info', 'warn', 'critical')),
  message text not null,
  sent_at timestamptz,
  attempts integer not null default 0,
  last_error text
);
create index alerts_unsent_idx on desk.alerts_outbox (id) where sent_at is null;
