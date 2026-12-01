create schema if not exists paper;

create table paper.account (
  id smallint primary key default 1 check (id = 1),
  collateral numeric not null,
  marked_through timestamptz not null,
  funding_through timestamptz not null
);

create table paper.nonces (
  api_key_index integer primary key,
  next_nonce bigint not null default 0
);

create table paper.txs (
  tx_hash text primary key,
  api_key_index integer not null,
  nonce bigint not null,
  tx_info text not null,
  status text not null check (status in ('executed', 'failed')),
  error text,
  ts timestamptz not null default now(),
  unique (api_key_index, nonce)
);

create table paper.orders (
  venue_order_index bigserial primary key,
  client_order_index bigint not null unique,
  symbol text not null,
  side text not null check (side in ('buy', 'sell')),
  order_type text not null check (order_type in ('market', 'limit', 'stop_loss', 'take_profit')),
  tif text not null check (tif in ('ioc', 'gtt', 'post_only')),
  reduce_only boolean not null,
  base numeric not null check (base > 0),
  filled_base numeric not null default 0,
  avg_fill_px numeric,
  price numeric not null,
  trigger_price numeric,
  status text not null check (status in ('open', 'pending', 'filled', 'cancelled', 'expired')),
  reason text,
  expires_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index paper_orders_live_idx on paper.orders (symbol) where status in ('open', 'pending');

create table paper.positions (
  symbol text primary key,
  base numeric not null default 0,
  entry_px numeric not null default 0,
  margin numeric not null default 0,
  leverage numeric not null default 1 check (leverage > 0),
  realized_pnl numeric not null default 0,
  funding_paid numeric not null default 0
);

create table paper.fills (
  id bigserial primary key,
  client_order_index bigint,
  symbol text not null,
  side text not null check (side in ('buy', 'sell')),
  base numeric not null check (base > 0),
  price numeric not null,
  fee numeric not null,
  liquidity text not null check (liquidity in ('maker', 'taker', 'liquidation')),
  ts timestamptz not null
);

alter table desk.order_groups
  add column leverage numeric,
  add column stop_px numeric,
  add column tp_px numeric;

alter table desk.tx_journal drop constraint tx_journal_network_api_key_index_nonce_key;
create unique index tx_journal_live_nonce_idx on desk.tx_journal (network, api_key_index, nonce)
  where status not in ('failed', 'expired');

create table desk.venue_cursors (
  network desk.network_t not null,
  name text not null,
  value text not null,
  updated_at timestamptz not null default now(),
  primary key (network, name)
);
