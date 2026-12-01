from datetime import timedelta

import pytest
from gate_support import NOW, D, ctx, order, protective_order

from desk import config
from desk.risk.gate import ProtectiveOrder, approve, check
from desk.risk.models import Position


def _approved(ttl: int | None = None):
    changes = {} if ttl is None else {"approved_order_ttl_s": ttl}
    context = ctx(mode="auto", limit_changes=changes)
    return approve(check(order(), context), order(), context, 1, NOW)


def test_ttl_is_the_configured_thirty_seconds() -> None:
    ttl = config.networks().networks["testnet"].limits.approved_order_ttl_s
    assert ttl == 30
    assert _approved().expires_at == NOW + timedelta(seconds=30)


def test_an_order_is_fresh_until_its_ttl_and_stale_from_then_on() -> None:
    approved = _approved()
    assert approved.is_fresh(NOW)
    assert approved.is_fresh(NOW + timedelta(seconds=30) - timedelta(milliseconds=1))
    assert not approved.is_fresh(NOW + timedelta(seconds=30))
    assert not approved.is_fresh(NOW + timedelta(seconds=31))


def test_the_ttl_follows_the_limit_in_config() -> None:
    approved = _approved(ttl=5)
    assert approved.expires_at == NOW + timedelta(seconds=5)
    assert not approved.is_fresh(NOW + timedelta(seconds=5))


def test_freshness_needs_a_timezone_aware_clock() -> None:
    with pytest.raises(ValueError, match="timezone"):
        _approved().is_fresh(NOW.replace(tzinfo=None))


def test_approve_needs_a_timezone_aware_clock() -> None:
    context = ctx(mode="auto")
    with pytest.raises(ValueError, match="timezone"):
        approve(check(order(), context), order(), context, 1, NOW.replace(tzinfo=None))


def test_a_protective_order_expires_on_the_same_clock() -> None:
    context = ctx(positions=(Position(symbol="BTC", base=D("0.002")),))
    request = protective_order()
    protective = ProtectiveOrder.build(check(request, context), request, context, 1, "watchdog", NOW)
    assert protective.is_fresh(NOW + timedelta(seconds=29))
    assert not protective.is_fresh(NOW + timedelta(seconds=30))
