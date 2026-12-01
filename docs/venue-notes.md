# Venue notes

## Paper venue

`api/desk/exec/paper.py` implements the same `Venue` protocol as the Lighter adapter, with no keys. Its venue-side state lives in the `paper` schema (account, nonces, txs, orders, positions, fills). The desk's own records (`desk.orders`, `desk.tx_journal`, `desk.fills`, ...) carry `network = 'paper'`, so reconcile compares two independent views exactly as it does on testnet.

Prices come from recorded **mainnet** data in Postgres: `market.market_ctx` (mark, one row per 10 s) and `market.book_top` (best bid/ask, one row per 60 s). Every protocol call first replays every recorded mark since the last call, in time order, so a stop that was crossed between two calls still triggers on the first crossing mark.

| Rule | Paper behaviour |
|---|---|
| Market order, or a marketable limit on arrival | Taker fill. Buy at `max(best_ask, mark) x (1 + slippage)`, sell at `min(best_bid, mark) x (1 - slippage)`, using the latest book at or before the event. If that price is worse than the order's limit (its worst acceptable price), an IOC/market order is cancelled (`ioc_unfilled`) and a GTT order rests. |
| Resting limit | Fills at its limit price, maker fee, when the mark crosses it (buy: mark <= limit, sell: mark >= limit). |
| Stop-loss / take-profit | Rest as `pending`. Trigger on the mark (stop sell: mark <= trigger, stop buy: mark >= trigger, TP the other way), then execute as a taker fill limited by the order's worst price; if the fill would be worse, the order is cancelled (`outside_limit_price`). |
| Reduce-only | Clipped to the position at execution. With no position, or on the wrong side, the order is cancelled (`reduce_only_no_position`) and the nonce is still spent, like Lighter's apply-time failure (21738). |
| Funding | At each hour boundary crossed while a position is open, the venue snapshots the position's base and the latest mark at or before that hour into `paper.funding` (the paper twin of Lighter's per-position funding history). The hour settles only with the recorded rate stamped exactly that hour: `payment = base x mark x rate_per_hour`, so longs pay a positive rate and shorts receive it. If that row is not recorded yet (the recorder heals funding every `recorder.candles_1m_every_s`, so the newest hour usually lands a few minutes late), the hour stays pending (`settled_at` null) and settles on the first call after the row arrives, against the snapshot base. No earlier rate is carried forward, the same rule outcome scoring uses for a funding gap. The payment comes out of the account collateral, and out of the position's isolated margin when the position is still open at settlement. |
| Fees | `fee_bps` in `config/networks.yaml`, the one venue fee schedule that outcome scoring also reads (maker for resting limits, taker otherwise, including liquidation fills). Lighter Standard accounts pay 0/0. |
| Nonces | One lane per API key index (4 service, 5 CLI). Wrong nonce or an expired signed tx is rejected before apply and does not spend the nonce. A duplicate client order index is a failed tx that does spend it. |
| Expiry | Resting orders expire after `execution.order_expiry_days` (Lighter's -1 = 28 days). Signed transactions expire after `execution.signed_tx_ttl_s`. |

The worst-of(touch, mark) rule for taker fills is deliberately conservative: when the recorded book is up to 60 s old, a stop that triggers on a fresh mark does not get filled at a stale, better price.

### Liquidation (isolated margin, closed form)

For a position with signed size `b` (positive long), average entry `e`, isolated margin `M` (initial margin `notional / leverage`, reduced pro rata on partial closes and by funding paid) and maintenance margin fraction `mmf` (per market in `paper.markets`):

```
liquidation when   M + b x (p - e) = mmf x |b| x p

p_liq = (e - M / b) / (1 - s x mmf)          s = sign(b)

long  (b > 0):  p_liq = (e - M / |b|) / (1 - mmf)
short (b < 0):  p_liq = (e + M / |b|) / (1 + mmf)
```

A long at 1x has `M = |b| x e`, so `p_liq = 0` and it is never liquidated. When the replayed mark crosses `p_liq` the paper venue closes the whole position at `p_liq` (fill `liquidity = 'liquidation'`, no client order index, taker fee), and cancels that market's resting reduce-only orders with reason `liquidated`. The same estimate is returned as `liq_px` on every position.

Each mark settles resting orders before the liquidation check. A resting stop sits between the mark and `p_liq` (the price band keeps it within about 1% of the mark), so a protected position reaches liquidation only through a mark that gaps past the stop's worst price: the stop triggers, its fill would be worse than its limit, and it is cancelled (`outside_limit_price`); then the same mark liquidates. At `p_liq` the realized loss is `b x (p_liq - e) = -(M - mmf x |b| x p_liq)`, so the maintenance margin `mmf x |b| x p_liq` stays in the collateral and the account loses the rest of the isolated margin plus the fees. No extra liquidation penalty is modelled; Lighter's own penalty is still to be checked in phase 4b. On the desk side, reconcile moves the stop and take-profit to `cancelled` (source `reconcile`), ingests the liquidation fill with no order id, and the group is closed because every child is terminal.

## Latency

Each order stores `md_ts` (receive time of the mark the gate used), `ack_ts` (when the venue answered the send) and `latency_ms = ack_ts - md_ts`, the figure the brief asks for. The journal stores `tx_journal.sent_at`, the instant just before the send that was acknowledged (the resend, when one was needed). `desk latency` reports p50 and p95 of three numbers over the same orders: `md_to_ack_ms`, `md_age_ms = sent_at - md_ts` and `send_to_ack_ms = ack_ts - sent_at`. On paper the first is almost all mark age, because the recorded mark is written every `recorder.market_ctx_every_s` (10 s) and the gate accepts it up to `stale_mark_s` old; `send_to_ack_ms` is the venue round trip on its own. Orders acknowledged only through `tx_status` or a client order index lookup after a timeout have no measured send-to-ack and are left out. Rows written before this split stored the ack time in `sent_at`, so they read as a 0 ms send-to-ack.

## Testnet experiments

Pending: phase 4b runs the six experiments in PLAN C4 and records the results here.
