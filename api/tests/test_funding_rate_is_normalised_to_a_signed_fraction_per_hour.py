from decimal import Decimal

import pytest
from lighter_fake import FakeLighter, fixture, utc

from desk.data.lighter_rest import LighterError, normalise_funding, percent_to_fraction


@pytest.mark.parametrize(
    ("rate", "direction", "expected"),
    [
        ("0.0010", "long", "0.00001"),
        ("0.0009", "long", "0.000009"),
        ("0.2088", "short", "-0.002088"),
        ("0.0000", "long", "0"),
        ("0.0000", "short", "0"),
    ],
)
def test_history_rate_is_percent_per_hour_and_short_direction_is_negative(
    rate: str, direction: str, expected: str
) -> None:
    assert normalise_funding(rate, direction) == Decimal(expected)


def test_ws_current_funding_rate_uses_the_same_unit_as_history() -> None:
    assert percent_to_fraction(Decimal("0.0011")) == Decimal("0.000011")


def test_eight_hours_of_the_hourly_rate_match_the_cross_exchange_figure() -> None:
    assert percent_to_fraction(Decimal("0.0011")) * 8 == Decimal("0.000088")


def test_unknown_direction_is_an_error_not_a_guess() -> None:
    with pytest.raises(LighterError):
        normalise_funding("0.1", "flat")


async def test_real_funding_response_is_stored_as_fractions() -> None:
    body = fixture("lighter/fundings_1h.json")
    fake = FakeLighter(now=utc(2026, 12, 1))
    fake.body_by_path["/api/v1/fundings"] = body
    rows = await fake.rest().fundings("BTC", "1h", utc(2026, 11, 30), utc(2026, 12, 1))
    assert [str(r.rate_per_hour) for r in rows] == [
        "0.000009",
        "0.000005",
        "0.000004",
        "0.000003",
        "0.000007",
        "0.00001",
    ]
    assert rows[0].time.timestamp() == body["fundings"][0]["timestamp"]
