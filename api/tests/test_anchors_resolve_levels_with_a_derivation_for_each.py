from anchor_support import ATR, BOOK, CFG, ROWS, D, anchors

from desk.agents.anchors import resolve


def test_long_levels_come_from_the_anchor_rows_and_carry_their_derivation() -> None:
    out = resolve(anchors(), "buy", ROWS, ATR, CFG)
    assert out.limit_price == D("59970")
    assert out.stop_loss == D("59400")
    assert out.take_profit == D("61110")
    names = [d.level for d in out.derivations]
    assert names == ["limit_price", "stop_loss", "take_profit"]
    entry = out.derivations[0]
    assert entry.ref == BOOK
    assert entry.inputs["best_bid"] == "59990"
    assert entry.inputs["best_ask"] == "60010"
    assert entry.inputs["entry_offset_bps"] == "-5.0"
    assert "mid(best_bid,best_ask)" in entry.formula
    assert out.derivations[1].inputs["atr"] == "400"
    assert D(out.derivations[2].inputs["risk"]) == D("570")


def test_short_levels_mirror_the_long_ones() -> None:
    out = resolve(anchors(entry_offset_bps=5), "sell", ROWS, ATR, CFG)
    assert out.limit_price == D("60030")
    assert out.stop_loss == D("60600")
    assert out.take_profit == D("58890")


def test_take_profit_can_be_an_offset_from_its_own_reference() -> None:
    out = resolve(
        anchors(tp_ref="candle:BTC:15m:t0", tp_mode="offset_bps", tp_value=100), "buy", ROWS, ATR, CFG
    )
    assert out.take_profit == D("60600")
    assert out.derivations[2].ref == "candle:BTC:15m:t0"
    assert out.derivations[2].inputs["close"] == "60000"


def test_stop_can_be_an_offset_in_bps_from_a_candle_close() -> None:
    out = resolve(
        anchors(stop_ref="candle:BTC:15m:t0", stop_mode="offset_bps", stop_value=100), "buy", ROWS, ATR, CFG
    )
    assert out.stop_loss == D("59400")


def test_every_reference_kind_has_its_own_price_rule() -> None:
    for ref, expected in [(BOOK, "60000"), ("candle:BTC:15m:t0", "60000"), ("market_ctx:BTC:t1", "60000")]:
        out = resolve(anchors(entry_ref=ref, entry_offset_bps=0), "buy", ROWS, ATR, CFG)
        assert out.limit_price == D(expected)


def test_levels_serialise_for_the_decisions_table() -> None:
    payload = resolve(anchors(), "buy", ROWS, ATR, CFG).to_json()
    assert D(payload["limit_price"]) == D("59970")
    assert [d["level"] for d in payload["derivations"]] == ["limit_price", "stop_loss", "take_profit"]
