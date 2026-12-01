from decimal import Decimal

from desk import config
from desk.agents.anchors import BookTopRow, CandleRow, MarketCtxRow
from desk.agents.intent import TradeAnchors

D = Decimal
CFG = config.anchors()
ATR = D("400")

ROWS = {
    "book_top:BTC:t1": BookTopRow(best_bid=D("59990"), best_ask=D("60010")),
    "candle:BTC:15m:t0": CandleRow(open=D("59900"), high=D("60100"), low=D("59800"), close=D("60000")),
    "market_ctx:BTC:t1": MarketCtxRow(mark=D("60000")),
    "market_ctx:BTC:high": MarketCtxRow(mark=D("61000")),
    "candle:BTC:15m:low": CandleRow(open=D("59100"), high=D("59300"), low=D("58900"), close=D("59000")),
}
BOOK = "book_top:BTC:t1"


def anchors(**changes) -> TradeAnchors:
    base = {
        "entry_ref": BOOK,
        "entry_offset_bps": -5,
        "stop_ref": BOOK,
        "stop_mode": "atr_mult",
        "stop_value": 1.5,
        "tp_ref": BOOK,
        "tp_mode": "r_multiple",
        "tp_value": 2,
    }
    return TradeAnchors(**{**base, **changes})
