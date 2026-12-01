import pytest
from gate_support import D, ctx, limits, order

from desk import config
from desk.risk.gate import check

MAINNET_SMALL = {"size": D("0.00075"), "network": "mainnet"}


def _failed(result) -> list[str]:
    return [c.name for c in result.checks if not c.passed]


def test_mainnet_context_carries_the_tighter_limits_from_the_yaml() -> None:
    mainnet = ctx("mainnet")
    assert mainnet.limits == config.networks().networks["mainnet"].limits
    assert mainnet.limits.max_order_notional_usd == 50
    assert mainnet.limits.symbol_allowlist == ("BTC", "ETH")
    assert mainnet.force_approval


def test_an_order_under_the_mainnet_cap_passes_and_one_over_it_is_rejected() -> None:
    assert check(order(**MAINNET_SMALL), ctx("mainnet")).passed
    assert _failed(check(order(**{**MAINNET_SMALL, "size": D("0.001")}), ctx("mainnet"))) == [
        "max_order_notional"
    ]


def test_the_same_order_passes_on_testnet_where_the_cap_is_looser() -> None:
    assert check(order(size=D("0.001")), ctx("testnet")).passed


def test_sol_is_allowed_on_testnet_and_refused_on_mainnet() -> None:
    sol = {"symbol": "SOL", "size": D("0.2"), "price": D("150"), "stop_loss": D("140"), "ref_px": D("150")}
    assert check(order(**sol), ctx("testnet")).passed
    assert _failed(check(order(**sol, network="mainnet"), ctx("mainnet"))) == ["symbol_allowlist"]


def test_mainnet_forces_approval_even_if_the_stored_mode_says_auto() -> None:
    result = check(order(**MAINNET_SMALL), ctx("mainnet", mode="auto"))
    assert _failed(result) == ["mode"]
    assert check(order(**MAINNET_SMALL), ctx("mainnet")).requires_approval


def test_mainnet_has_no_rebase_slack_and_a_tighter_reference_age() -> None:
    drifted = order(**{**MAINNET_SMALL, "ref_px": D("60001")})
    assert _failed(check(drifted, ctx("mainnet"))) == ["rebase_sanity"]
    assert _failed(check(order(**MAINNET_SMALL), ctx("mainnet", ref_mark_age_s=D("11")))) == ["rebase_sanity"]


def test_mainnet_leverage_and_daily_loss_limits_apply() -> None:
    assert _failed(check(order(**MAINNET_SMALL, leverage=D("3")), ctx("mainnet"))) == ["max_leverage"]
    assert _failed(check(order(**MAINNET_SMALL), ctx("mainnet", daily_pnl=D("-25")))) == ["max_daily_loss"]


def test_a_high_chop_score_on_mainnet_halves_a_cap_that_is_already_tight() -> None:
    result = check(order(**MAINNET_SMALL), ctx("mainnet", chop_score=71))
    assert _failed(result) == ["max_order_notional"]


@pytest.mark.parametrize(
    ("field", "value", "failed"),
    [
        ("max_order_notional_usd", 100, "max_order_notional"),
        ("max_position_usd_per_symbol", 100, "max_position_per_symbol"),
        ("max_total_exposure_usd", 100, "max_total_exposure"),
        ("price_band_bps", 1, "price_band"),
        ("stale_mark_s", 0.5, "stale_data"),
    ],
)
def test_changing_a_limit_in_config_changes_the_verdict_with_no_other_edit(field, value, failed) -> None:
    probe = order(price=D("60010"), ref_px=D("60010"))
    assert check(probe, ctx()).passed
    assert _failed(check(probe, ctx(limit_changes={field: value}))) == [failed]


def test_limits_helper_reads_the_network_it_is_asked_for() -> None:
    assert limits("mainnet").max_leverage != limits("testnet").max_leverage
