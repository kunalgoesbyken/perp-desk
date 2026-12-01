from decimal import Decimal

from desk.exec.units import MarketMeta

D = Decimal

BTC = MarketMeta(
    symbol="BTC",
    market_index=1,
    size_decimals=5,
    price_decimals=1,
    min_base_amount=D("0.0002"),
    min_quote_amount=D("10"),
)
ETH = MarketMeta(
    symbol="ETH",
    market_index=0,
    size_decimals=4,
    price_decimals=2,
    min_base_amount=D("0.005"),
    min_quote_amount=D("10"),
)
SOL = MarketMeta(
    symbol="SOL",
    market_index=2,
    size_decimals=3,
    price_decimals=3,
    min_base_amount=D("0.05"),
    min_quote_amount=D("10"),
)
