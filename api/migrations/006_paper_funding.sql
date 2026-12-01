create table paper.funding (
  symbol text not null,
  hour timestamptz not null,
  base numeric not null,
  mark numeric,
  mark_ts timestamptz,
  rate_per_hour numeric,
  payment numeric,
  settled_at timestamptz,
  primary key (symbol, hour)
);
create index paper_funding_pending_idx on paper.funding (hour) where settled_at is null;
