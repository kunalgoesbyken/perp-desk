from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st
from support import BTC, ETH, SOL

from desk.exec.units import UnitsError, scale_price, scale_size

prices = st.decimals(min_value=Decimal("0.0001"), max_value=Decimal("400000000"), places=9)
sizes = st.decimals(min_value=Decimal("0.000001"), max_value=Decimal("1000000"), places=9)
metas = st.sampled_from([BTC, ETH, SOL])
sides = st.sampled_from(["buy", "sell"])
roles = st.sampled_from(["limit", "stop_loss", "take_profit"])
EARLY = {
    ("buy", "limit"): -1,
    ("sell", "limit"): 1,
    ("sell", "stop_loss"): -1,
    ("buy", "stop_loss"): 1,
    ("sell", "take_profit"): 1,
    ("buy", "take_profit"): -1,
}


@given(meta=metas, px=prices, side=sides, role=roles)
def test_scaled_price_never_crosses_and_is_within_one_tick(meta, px, side, role) -> None:
    try:
        scaled = scale_price(meta, px, side, role)
    except UnitsError:
        return
    tick = Decimal(1).scaleb(-meta.price_decimals)
    back = Decimal(scaled).scaleb(-meta.price_decimals)
    direction = EARLY[(side, role)]
    assert abs(back - px) < tick
    assert (back - px) * direction >= 0


@given(meta=metas, size=sizes)
def test_scaled_size_never_exceeds_the_request_and_is_within_one_lot(meta, size) -> None:
    try:
        base = scale_size(meta, size)
    except UnitsError:
        return
    lot = Decimal(1).scaleb(-meta.size_decimals)
    back = Decimal(base).scaleb(-meta.size_decimals)
    assert back <= size
    assert size - back < lot
