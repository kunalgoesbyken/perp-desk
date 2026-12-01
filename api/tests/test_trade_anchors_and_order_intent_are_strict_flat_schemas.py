import json
from decimal import Decimal

import pytest
from anchor_support import anchors
from pydantic import ValidationError

from desk.agents.intent import OrderIntent, TradeAnchors

D = Decimal

INTENT_FIELDS = {
    "symbol",
    "side",
    "notional_usd",
    "order_type",
    "limit_price",
    "leverage",
    "stop_loss",
    "take_profit",
    "reduce_only",
    "tif",
    "thesis",
    "invalidation",
}


def _intent(**changes) -> OrderIntent:
    base = {
        "symbol": "BTC",
        "side": "buy",
        "notional_usd": "100",
        "order_type": "limit",
        "limit_price": "60000",
        "leverage": "2",
        "stop_loss": "59000",
        "take_profit": "62000",
        "reduce_only": False,
        "tif": "gtt",
        "thesis": "funding is crowded short",
        "invalidation": "closes below 59000",
    }
    return OrderIntent(**{**base, **changes})


def _walk(node):
    if isinstance(node, dict):
        yield from node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


@pytest.mark.parametrize("model", [TradeAnchors, OrderIntent])
def test_json_schema_has_no_anyof_defs_or_refs(model) -> None:
    schema = model.model_json_schema()
    keys = set(_walk(schema))
    assert not keys & {"anyOf", "oneOf", "allOf", "$defs", "$ref"}
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    json.dumps(schema)


def test_order_intent_carries_every_field_the_brief_lists() -> None:
    assert set(OrderIntent.model_fields) == INTENT_FIELDS


def test_extra_fields_are_rejected_on_both_models() -> None:
    with pytest.raises(ValidationError):
        _intent(thesis_extra="x")
    with pytest.raises(ValidationError):
        anchors(surprise=1)


@pytest.mark.parametrize(
    "changes",
    [
        {"stop_value": 0},
        {"stop_value": -1},
        {"stop_value": float("nan")},
        {"tp_value": float("inf")},
        {"entry_ref": ""},
        {"stop_mode": "percent"},
        {"entry_offset_bps": float("nan")},
    ],
)
def test_bad_anchor_values_are_rejected(changes) -> None:
    with pytest.raises(ValidationError):
        anchors(**changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"stop_loss": "61000"},
        {"stop_loss": "60000"},
        {"take_profit": "59500"},
        {"side": "sell"},
        {"order_type": "market", "tif": "gtt"},
        {"notional_usd": "0"},
        {"limit_price": "-1"},
        {"leverage": "0"},
        {"thesis": ""},
        {"invalidation": ""},
        {"notional_usd": "NaN"},
        {"tif": "fok"},
    ],
)
def test_inconsistent_intents_are_rejected(changes) -> None:
    with pytest.raises(ValidationError):
        _intent(**changes)


def test_a_short_intent_needs_the_stop_above_and_the_target_below() -> None:
    short = _intent(side="sell", stop_loss="61000", take_profit="58000")
    assert short.side == "sell"


def test_a_market_intent_must_be_immediate_or_cancel() -> None:
    assert _intent(order_type="market", tif="ioc").tif == "ioc"


def test_intent_round_trips_through_json_without_losing_decimal_precision() -> None:
    intent = _intent(limit_price="60000.123456789")
    again = OrderIntent.model_validate_json(intent.model_dump_json())
    assert again == intent
    assert again.limit_price == D("60000.123456789")
