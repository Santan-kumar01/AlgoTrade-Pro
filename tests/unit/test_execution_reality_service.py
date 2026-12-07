from decimal import Decimal
import decimal
import pytest
from pydantic import ValidationError

from src.core.exceptions import InvalidTradeAmountError
from src.schemas import (
    ExecutionSimulationRequest,
    ExecutionSimulationResult,
    ExecutionStatus,
    MarketMicrostructureParams,
    TradeCostAnalysisBreakdown,
    TradeType,
)
from src.schemas.execution import (
    ExecutionSimulationRequest as DirectRequest,
    ExecutionSimulationResult as DirectResult,
    ExecutionStatus as DirectStatus,
    MarketMicrostructureParams as DirectParams,
    TradeCostAnalysisBreakdown as DirectTCA,
)
from src.services.execution_reality_service import ExecutionRealityService


@pytest.fixture
def service() -> ExecutionRealityService:
    return ExecutionRealityService()


def test_execution_schema_exports() -> None:
    assert ExecutionSimulationRequest is DirectRequest
    assert ExecutionSimulationResult is DirectResult
    assert ExecutionStatus is DirectStatus
    assert MarketMicrostructureParams is DirectParams
    assert TradeCostAnalysisBreakdown is DirectTCA


# ---------------------------------------------------------------------------
# A. Bid-Ask Spread Simulation
# ---------------------------------------------------------------------------


def test_buy_spread_calculation(service: ExecutionRealityService) -> None:
    bid, ask = service.calculate_bid_ask_spread(
        reference_price=Decimal("100.00000000"),
        spread_bps=Decimal("20.00000000"),
    )
    assert bid == Decimal("99.90000000")
    assert ask == Decimal("100.10000000")

    req = ExecutionSimulationRequest(
        side=TradeType.BUY,
        reference_price=Decimal("100.00000000"),
        requested_quantity=Decimal("10.00000000"),
        microstructure=MarketMicrostructureParams(
            spread_bps=Decimal("20"),
            base_slippage_bps=Decimal("0"),
            slippage_scale_bps=Decimal("0"),
            impact_coefficient_bps=Decimal("0"),
            available_liquidity=Decimal("1000"),
            adv_quantity=Decimal("10000"),
        ),
    )
    res = service.simulate_execution(req)
    assert res.base_execution_price == Decimal("100.10000000")
    assert res.effective_execution_price == Decimal("100.10000000")


def test_sell_spread_calculation(service: ExecutionRealityService) -> None:
    req = ExecutionSimulationRequest(
        side=TradeType.SELL,
        reference_price=Decimal("100.00000000"),
        requested_quantity=Decimal("10.00000000"),
        microstructure=MarketMicrostructureParams(
            spread_bps=Decimal("20"),
            base_slippage_bps=Decimal("0"),
            slippage_scale_bps=Decimal("0"),
            impact_coefficient_bps=Decimal("0"),
            available_liquidity=Decimal("1000"),
            adv_quantity=Decimal("10000"),
        ),
    )
    res = service.simulate_execution(req)
    assert res.bid_price == Decimal("99.90000000")
    assert res.ask_price == Decimal("100.10000000")
    assert res.base_execution_price == Decimal("99.90000000")
    assert res.effective_execution_price == Decimal("99.90000000")


def test_spread_symmetry(service: ExecutionRealityService) -> None:
    ref = Decimal("250.00000000")
    bid, ask = service.calculate_bid_ask_spread(
        reference_price=ref,
        spread_bps=Decimal("16.00000000"),
    )
    assert (ask - ref) == (ref - bid)
    assert (bid + ask) / Decimal("2") == ref


def test_zero_spread(service: ExecutionRealityService) -> None:
    bid, ask = service.calculate_bid_ask_spread(
        reference_price=Decimal("123.45000000"),
        spread_bps=Decimal("0"),
    )
    assert bid == Decimal("123.45000000")
    assert ask == Decimal("123.45000000")


def test_invalid_reference_price_and_negative_spread(
    service: ExecutionRealityService,
) -> None:
    for bad_price in (Decimal("0"), Decimal("-10.00"), Decimal("NaN"), Decimal("Infinity")):
        with pytest.raises(InvalidTradeAmountError):
            service.calculate_bid_ask_spread(
                reference_price=bad_price,
                spread_bps=Decimal("10"),
            )
        with pytest.raises(ValidationError):
            ExecutionSimulationRequest(
                side=TradeType.BUY,
                reference_price=bad_price,
                requested_quantity=Decimal("1"),
            )

    with pytest.raises(InvalidTradeAmountError):
        service.calculate_bid_ask_spread(
            reference_price=Decimal("100"),
            spread_bps=Decimal("-1"),
        )
    with pytest.raises(ValidationError):
        MarketMicrostructureParams(spread_bps=Decimal("-0.01"))


# ---------------------------------------------------------------------------
# B. Slippage Calculation
# ---------------------------------------------------------------------------


def test_buy_and_sell_adverse_slippage(service: ExecutionRealityService) -> None:
    slippage = service.calculate_slippage(
        filled_quantity=Decimal("50"),
        available_liquidity=Decimal("100"),
        base_slippage_bps=Decimal("2"),
        slippage_scale_bps=Decimal("10"),
    )
    # 2 + 10 * (50 / 100) = 7.00000000 bps
    assert slippage == Decimal("7.00000000")

    common_params = MarketMicrostructureParams(
        spread_bps=Decimal("0"),
        base_slippage_bps=Decimal("2"),
        slippage_scale_bps=Decimal("10"),
        impact_coefficient_bps=Decimal("0"),
        available_liquidity=Decimal("100"),
        adv_quantity=Decimal("10000"),
    )
    buy_res = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.BUY,
            reference_price=Decimal("100"),
            requested_quantity=Decimal("50"),
            microstructure=common_params,
        )
    )
    sell_res = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.SELL,
            reference_price=Decimal("100"),
            requested_quantity=Decimal("50"),
            microstructure=common_params,
        )
    )
    assert buy_res.effective_execution_price > Decimal("100.00000000")
    assert sell_res.effective_execution_price < Decimal("100.00000000")
    assert buy_res.effective_execution_price == Decimal("100.07000000")
    assert sell_res.effective_execution_price == Decimal("99.93000000")


def test_slippage_monotonicity(service: ExecutionRealityService) -> None:
    s_small = service.calculate_slippage(
        filled_quantity=Decimal("10"),
        available_liquidity=Decimal("100"),
        base_slippage_bps=Decimal("2"),
        slippage_scale_bps=Decimal("20"),
    )
    s_large = service.calculate_slippage(
        filled_quantity=Decimal("80"),
        available_liquidity=Decimal("100"),
        base_slippage_bps=Decimal("2"),
        slippage_scale_bps=Decimal("20"),
    )
    assert s_large > s_small


def test_invalid_liquidity_rejected(service: ExecutionRealityService) -> None:
    for bad_liq in (Decimal("0"), Decimal("-5"), Decimal("NaN"), Decimal("Infinity")):
        with pytest.raises(InvalidTradeAmountError):
            service.calculate_slippage(
                filled_quantity=Decimal("1"),
                available_liquidity=bad_liq,
                base_slippage_bps=Decimal("2"),
                slippage_scale_bps=Decimal("10"),
            )
        with pytest.raises(ValidationError):
            MarketMicrostructureParams(available_liquidity=bad_liq)


# ---------------------------------------------------------------------------
# C. Square-Root Market Impact
# ---------------------------------------------------------------------------


def test_square_root_market_impact(service: ExecutionRealityService) -> None:
    impact = service.calculate_market_impact(
        filled_quantity=Decimal("2500"),
        adv_quantity=Decimal("10000"),
        impact_coefficient_bps=Decimal("40"),
    )
    # 40 * sqrt(2500 / 10000) = 40 * 0.5 = 20.00000000 bps
    assert impact == Decimal("20.00000000")

    buy_res = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.BUY,
            reference_price=Decimal("100"),
            requested_quantity=Decimal("2500"),
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("0"),
                base_slippage_bps=Decimal("0"),
                slippage_scale_bps=Decimal("0"),
                impact_coefficient_bps=Decimal("40"),
                available_liquidity=Decimal("5000"),
                adv_quantity=Decimal("10000"),
            ),
        )
    )
    sell_res = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.SELL,
            reference_price=Decimal("100"),
            requested_quantity=Decimal("2500"),
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("0"),
                base_slippage_bps=Decimal("0"),
                slippage_scale_bps=Decimal("0"),
                impact_coefficient_bps=Decimal("40"),
                available_liquidity=Decimal("5000"),
                adv_quantity=Decimal("10000"),
            ),
        )
    )
    assert buy_res.effective_execution_price == Decimal("100.20000000")
    assert sell_res.effective_execution_price == Decimal("99.80000000")


def test_impact_monotonicity(service: ExecutionRealityService) -> None:
    i_small = service.calculate_market_impact(
        filled_quantity=Decimal("100"),
        adv_quantity=Decimal("10000"),
        impact_coefficient_bps=Decimal("25"),
    )
    i_large = service.calculate_market_impact(
        filled_quantity=Decimal("900"),
        adv_quantity=Decimal("10000"),
        impact_coefficient_bps=Decimal("25"),
    )
    assert i_large > i_small


def test_invalid_adv_rejected(service: ExecutionRealityService) -> None:
    for bad_adv in (Decimal("0"), Decimal("-100"), Decimal("NaN"), Decimal("Infinity")):
        with pytest.raises(InvalidTradeAmountError):
            service.calculate_market_impact(
                filled_quantity=Decimal("10"),
                adv_quantity=bad_adv,
                impact_coefficient_bps=Decimal("25"),
            )
        with pytest.raises(ValidationError):
            MarketMicrostructureParams(adv_quantity=bad_adv)


# ---------------------------------------------------------------------------
# D. Deterministic Partial Fills
# ---------------------------------------------------------------------------


def test_full_order_fill_and_partial_order_fill_and_liquidity_exhaustion(
    service: ExecutionRealityService,
) -> None:
    # Full fill when liquidity >= requested
    filled, rem, ratio, status = service.compute_partial_fill(
        requested_quantity=Decimal("50"),
        available_liquidity=Decimal("100"),
    )
    assert filled == Decimal("50.00000000")
    assert rem == Decimal("0.00000000")
    assert ratio == Decimal("1.00000000")
    assert status == ExecutionStatus.FILLED

    # Exact liquidity match
    filled_eq, rem_eq, ratio_eq, status_eq = service.compute_partial_fill(
        requested_quantity=Decimal("100"),
        available_liquidity=Decimal("100"),
    )
    assert filled_eq == Decimal("100.00000000")
    assert rem_eq == Decimal("0.00000000")
    assert ratio_eq == Decimal("1.00000000")
    assert status_eq == ExecutionStatus.FILLED

    # Partial fill / liquidity exhaustion when requested > available_liquidity
    res = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.BUY,
            reference_price=Decimal("100"),
            requested_quantity=Decimal("250"),
            microstructure=MarketMicrostructureParams(
                available_liquidity=Decimal("100"),
                adv_quantity=Decimal("10000"),
            ),
        )
    )
    assert res.filled_quantity == Decimal("100.00000000")
    assert res.remaining_quantity == Decimal("150.00000000")
    assert res.fill_ratio == Decimal("0.40000000")
    assert res.execution_status == ExecutionStatus.PARTIAL_FILL
    assert res.tca.remaining_quantity == Decimal("150.00000000")
    assert res.tca.fill_ratio == Decimal("0.40000000")
    assert res.tca.execution_status == ExecutionStatus.PARTIAL_FILL


def test_zero_and_negative_quantity_rejected(service: ExecutionRealityService) -> None:
    for bad_qty in (Decimal("0"), Decimal("-1.5")):
        with pytest.raises(InvalidTradeAmountError):
            service.compute_partial_fill(
                requested_quantity=bad_qty,
                available_liquidity=Decimal("100"),
            )
        with pytest.raises(ValidationError):
            ExecutionSimulationRequest(
                side=TradeType.BUY,
                reference_price=Decimal("100"),
                requested_quantity=bad_qty,
            )


# ---------------------------------------------------------------------------
# E, F, G. Effective Price, Notional, Precision, Determinism & TCA
# ---------------------------------------------------------------------------


def test_decimal_precision_and_no_global_context_mutation(
    service: ExecutionRealityService,
) -> None:
    original_prec = decimal.getcontext().prec
    req = ExecutionSimulationRequest(
        side=TradeType.BUY,
        reference_price=Decimal("123.45678912"),
        requested_quantity=Decimal("3.33333333"),
        microstructure=MarketMicrostructureParams(
            spread_bps=Decimal("7.12345678"),
            base_slippage_bps=Decimal("1.11111111"),
            slippage_scale_bps=Decimal("11.22222222"),
            impact_coefficient_bps=Decimal("19.33333333"),
            available_liquidity=Decimal("9.99999999"),
            adv_quantity=Decimal("1000.12345678"),
        ),
    )
    res = service.simulate_execution(req)

    assert decimal.getcontext().prec == original_prec
    for val in (
        res.bid_price,
        res.ask_price,
        res.effective_execution_price,
        res.filled_quantity,
        res.remaining_quantity,
        res.fill_ratio,
        res.executed_notional,
        res.tca.reference_notional,
        res.tca.spread_cost,
        res.tca.slippage_cost,
        res.tca.market_impact_cost,
        res.tca.implementation_shortfall,
        res.tca.implementation_shortfall_bps,
    ):
        assert isinstance(val, Decimal)
        assert val.as_tuple().exponent == -8


def test_deterministic_repeated_execution(service: ExecutionRealityService) -> None:
    req = ExecutionSimulationRequest(
        side=TradeType.SELL,
        reference_price=Decimal("420.50000000"),
        requested_quantity=Decimal("75.25000000"),
        microstructure=MarketMicrostructureParams(
            spread_bps=Decimal("12.5"),
            base_slippage_bps=Decimal("3.2"),
            slippage_scale_bps=Decimal("18.4"),
            impact_coefficient_bps=Decimal("30.0"),
            available_liquidity=Decimal("50.0"),
            adv_quantity=Decimal("5000.0"),
        ),
    )
    first = service.simulate_execution(req)
    second = service.simulate_execution(req)
    assert first == second
    assert first.model_dump_json() == second.model_dump_json()


def test_buy_and_sell_effective_price_and_executed_notional_consistency(
    service: ExecutionRealityService,
) -> None:
    params = MarketMicrostructureParams(
        spread_bps=Decimal("20"),      # half = 10 bps
        base_slippage_bps=Decimal("5"),
        slippage_scale_bps=Decimal("10"),  # qty=10 / liq=100 -> +1 bps -> total slip=6 bps
        impact_coefficient_bps=Decimal("40"),  # sqrt(10/1000)=0.1 -> impact=4 bps
        available_liquidity=Decimal("100"),
        adv_quantity=Decimal("1000"),
    )

    buy_res = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.BUY,
            reference_price=Decimal("100.00000000"),
            requested_quantity=Decimal("10.00000000"),
            microstructure=params,
        )
    )
    # ask = 100.10, adverse_bps = 6 + 4 = 10 bps -> 100.10 * 1.001 = 100.20010000
    assert buy_res.ask_price == Decimal("100.10000000")
    assert buy_res.slippage_bps == Decimal("6.00000000")
    assert buy_res.market_impact_bps == Decimal("4.00000000")
    assert buy_res.effective_execution_price == Decimal("100.20010000")
    assert buy_res.executed_notional == Decimal("1002.00100000")
    assert buy_res.executed_notional == (
        buy_res.filled_quantity * buy_res.effective_execution_price
    ).quantize(Decimal("0.00000001"))

    sell_res = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.SELL,
            reference_price=Decimal("100.00000000"),
            requested_quantity=Decimal("10.00000000"),
            microstructure=params,
        )
    )
    # bid = 99.90, adverse_bps = 10 bps -> 99.90 * 0.999 = 99.80010000
    assert sell_res.bid_price == Decimal("99.90000000")
    assert sell_res.effective_execution_price == Decimal("99.80010000")
    assert sell_res.executed_notional == Decimal("998.00100000")


def test_tca_calculation_and_reconciliation_without_double_counting(
    service: ExecutionRealityService,
) -> None:
    params = MarketMicrostructureParams(
        spread_bps=Decimal("20"),
        base_slippage_bps=Decimal("5"),
        slippage_scale_bps=Decimal("10"),
        impact_coefficient_bps=Decimal("40"),
        available_liquidity=Decimal("100"),
        adv_quantity=Decimal("1000"),
    )

    for side in (TradeType.BUY, TradeType.SELL):
        res = service.simulate_execution(
            ExecutionSimulationRequest(
                side=side,
                reference_price=Decimal("100.00000000"),
                requested_quantity=Decimal("10.00000000"),
                microstructure=params,
            )
        )
        tca = res.tca
        assert tca.is_simulated is True
        assert tca.benchmark_name == "reference_price"
        assert tca.cost_sign_convention == "positive_adverse_cost"
        assert tca.reference_notional == Decimal("1000.00000000")
        assert tca.spread_cost == Decimal("1.00000000")
        assert tca.slippage_cost > Decimal("0")
        assert tca.market_impact_cost > Decimal("0")
        assert tca.price_rounding_adjustment == Decimal("0.00000000")
        assert tca.implementation_shortfall > Decimal("0")
        assert (
            tca.spread_cost
            + tca.slippage_cost
            + tca.market_impact_cost
            + tca.price_rounding_adjustment
            == tca.implementation_shortfall
        )

    # Zero-impact run must keep market_impact_cost strictly 0 and still reconcile
    no_impact = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.BUY,
            reference_price=Decimal("100.12345678"),
            requested_quantity=Decimal("7.00000000"),
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("15"),
                base_slippage_bps=Decimal("3"),
                slippage_scale_bps=Decimal("7"),
                impact_coefficient_bps=Decimal("0"),
                available_liquidity=Decimal("10"),
                adv_quantity=Decimal("1000"),
            ),
        )
    )
    assert no_impact.tca.market_impact_cost == Decimal("0.00000000")
    assert (
        no_impact.tca.spread_cost
        + no_impact.tca.slippage_cost
        + no_impact.tca.market_impact_cost
        + no_impact.tca.price_rounding_adjustment
        == no_impact.tca.implementation_shortfall
    )


def test_non_positive_sell_execution_price_and_extreme_bps_boundary_cases(
    service: ExecutionRealityService,
) -> None:
    # Spread >= 20000 bps drives bid <= 0 -> rejected
    with pytest.raises(InvalidTradeAmountError):
        service.calculate_bid_ask_spread(
            reference_price=Decimal("100"),
            spread_bps=Decimal("20000"),
        )

    # Valid spread but extreme slippage + impact >= 10000 bps drives SELL price <= 0 -> rejected
    with pytest.raises(InvalidTradeAmountError, match="greater than zero"):
        service.simulate_execution(
            ExecutionSimulationRequest(
                side=TradeType.SELL,
                reference_price=Decimal("100.00000000"),
                requested_quantity=Decimal("100.00000000"),
                microstructure=MarketMicrostructureParams(
                    spread_bps=Decimal("20"),
                    base_slippage_bps=Decimal("6000"),
                    slippage_scale_bps=Decimal("0"),
                    impact_coefficient_bps=Decimal("4000"),
                    available_liquidity=Decimal("100"),
                    adv_quantity=Decimal("100"),
                ),
            )
        )

    # Just under 10000 bps on SELL stays strictly positive
    boundary_sell = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.SELL,
            reference_price=Decimal("100.00000000"),
            requested_quantity=Decimal("1.00000000"),
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("10"),
                base_slippage_bps=Decimal("9990"),
                slippage_scale_bps=Decimal("0"),
                impact_coefficient_bps=Decimal("0"),
                available_liquidity=Decimal("100"),
                adv_quantity=Decimal("1000"),
            ),
        )
    )
    assert boundary_sell.effective_execution_price > Decimal("0")


def test_invalid_decimal_inputs_nan_infinity_floats_and_overflow_rejected(
    service: ExecutionRealityService,
) -> None:
    for bad_val in (Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity"), 100.5, True, False):
        with pytest.raises(InvalidTradeAmountError):
            service.calculate_bid_ask_spread(
                reference_price=bad_val,  # type: ignore[arg-type]
                spread_bps=Decimal("10"),
            )

    # Reject NaN, Infinity, float, bool, negative, and excessive scale/precision at Pydantic schema boundary
    for bad_schema_price in (
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        100.5,
        True,
        False,
        Decimal("-1.0"),
        Decimal("0.000000001"),
        Decimal("1" + "0" * 17),
    ):
        with pytest.raises(ValidationError):
            ExecutionSimulationRequest(
                side=TradeType.BUY,
                reference_price=bad_schema_price,  # type: ignore[arg-type]
                requested_quantity=Decimal("1"),
            )

    for bad_bps in (
        Decimal("NaN"),
        Decimal("Infinity"),
        10.5,
        True,
        Decimal("-0.1"),
        Decimal("0.000000001"),
        Decimal("1" + "0" * 17),
    ):
        with pytest.raises(ValidationError):
            MarketMicrostructureParams(spread_bps=bad_bps)  # type: ignore[arg-type]

    # Notional overflow (exceeds 20 whole digits) rejected cleanly
    with pytest.raises(InvalidTradeAmountError, match="integer digit limit"):
        service.simulate_execution(
            ExecutionSimulationRequest(
                side=TradeType.BUY,
                reference_price=Decimal("1000000000000"),   # 10^12
                requested_quantity=Decimal("1000000000"),   # 10^9 -> 10^21 (>20 integer digits)
                microstructure=MarketMicrostructureParams(
                    available_liquidity=Decimal("1000000000"),
                    adv_quantity=Decimal("10000000000"),
                ),
            )
        )


def test_zero_cost_components_individually_and_together(
    service: ExecutionRealityService,
) -> None:
    # 1. All zero bps -> exact reference_price execution and zero costs
    all_zero = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.BUY,
            reference_price=Decimal("100.00000000"),
            requested_quantity=Decimal("10.00000000"),
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("0"),
                base_slippage_bps=Decimal("0"),
                slippage_scale_bps=Decimal("0"),
                impact_coefficient_bps=Decimal("0"),
                available_liquidity=Decimal("100"),
                adv_quantity=Decimal("1000"),
            ),
        )
    )
    assert all_zero.effective_execution_price == Decimal("100.00000000")
    assert all_zero.tca.spread_cost == Decimal("0.00000000")
    assert all_zero.tca.slippage_cost == Decimal("0.00000000")
    assert all_zero.tca.market_impact_cost == Decimal("0.00000000")
    assert all_zero.tca.implementation_shortfall == Decimal("0.00000000")
    assert all_zero.tca.implementation_shortfall_bps == Decimal("0.00000000")

    # 2. Zero spread only (slippage + impact active)
    zero_spread = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.SELL,
            reference_price=Decimal("100.00000000"),
            requested_quantity=Decimal("10.00000000"),
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("0"),
                base_slippage_bps=Decimal("5"),
                slippage_scale_bps=Decimal("10"),
                impact_coefficient_bps=Decimal("20"),
                available_liquidity=Decimal("100"),
                adv_quantity=Decimal("1000"),
            ),
        )
    )
    assert zero_spread.tca.spread_cost == Decimal("0.00000000")
    assert zero_spread.tca.slippage_cost > Decimal("0")
    assert zero_spread.tca.market_impact_cost > Decimal("0")
    assert (
        zero_spread.tca.spread_cost
        + zero_spread.tca.slippage_cost
        + zero_spread.tca.market_impact_cost
        == zero_spread.tca.implementation_shortfall
    )

    # 3. Zero slippage only (spread + impact active)
    zero_slip = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.BUY,
            reference_price=Decimal("100.00000000"),
            requested_quantity=Decimal("10.00000000"),
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("20"),
                base_slippage_bps=Decimal("0"),
                slippage_scale_bps=Decimal("0"),
                impact_coefficient_bps=Decimal("20"),
                available_liquidity=Decimal("100"),
                adv_quantity=Decimal("1000"),
            ),
        )
    )
    assert zero_slip.tca.slippage_cost == Decimal("0.00000000")
    assert zero_slip.tca.spread_cost > Decimal("0")
    assert zero_slip.tca.market_impact_cost > Decimal("0")
    assert (
        zero_slip.tca.spread_cost
        + zero_slip.tca.slippage_cost
        + zero_slip.tca.market_impact_cost
        == zero_slip.tca.implementation_shortfall
    )


def test_build_tca_report_rejects_inconsistent_direct_inputs_and_cost_sign_violations(
    service: ExecutionRealityService,
) -> None:
    valid_kwargs = {
        "side": TradeType.BUY,
        "reference_price": Decimal("100.00000000"),
        "bid_price": Decimal("99.90000000"),
        "ask_price": Decimal("100.10000000"),
        "effective_execution_price": Decimal("100.20010000"),
        "requested_quantity": Decimal("10.00000000"),
        "filled_quantity": Decimal("10.00000000"),
        "remaining_quantity": Decimal("0.00000000"),
        "fill_ratio": Decimal("1.00000000"),
        "execution_status": ExecutionStatus.FILLED,
        "executed_notional": Decimal("1002.00100000"),
        "spread_bps": Decimal("20.00000000"),
        "slippage_bps": Decimal("6.00000000"),
        "market_impact_bps": Decimal("4.00000000"),
    }

    # Baseline direct call succeeds
    tca = service.build_tca_report(**valid_kwargs)
    assert tca.implementation_shortfall == Decimal("2.00100000")

    # 1. Forged executed_notional rejected
    with pytest.raises(InvalidTradeAmountError, match="Executed notional"):
        service.build_tca_report(
            **{**valid_kwargs, "executed_notional": Decimal("999.00000000")}
        )

    # 2. Favorable price (negative shortfall under BUY) rejected
    with pytest.raises(InvalidTradeAmountError, match="Effective execution price"):
        service.build_tca_report(
            **{
                **valid_kwargs,
                "effective_execution_price": Decimal("99.00000000"),
                "executed_notional": Decimal("990.00000000"),
            }
        )

    # 3. Inconsistent bid/ask rejected
    with pytest.raises(InvalidTradeAmountError, match="Bid/ask prices"):
        service.build_tca_report(
            **{**valid_kwargs, "ask_price": Decimal("100.50000000")}
        )

    # 4. Inconsistent remaining_quantity / fill_ratio / status rejected
    with pytest.raises(InvalidTradeAmountError, match="Remaining quantity"):
        service.build_tca_report(
            **{**valid_kwargs, "remaining_quantity": Decimal("1.00000000")}
        )

    with pytest.raises(InvalidTradeAmountError, match="Fill ratio"):
        service.build_tca_report(
            **{**valid_kwargs, "fill_ratio": Decimal("0.50000000")}
        )

    with pytest.raises(InvalidTradeAmountError, match="Execution status"):
        service.build_tca_report(
            **{**valid_kwargs, "execution_status": ExecutionStatus.PARTIAL_FILL}
        )

    with pytest.raises(InvalidTradeAmountError, match="Filled quantity cannot exceed"):
        service.build_tca_report(
            **{**valid_kwargs, "filled_quantity": Decimal("11.00000000")}
        )

    # 5. Float / NaN / bad scale passed directly to build_tca_report rejected
    with pytest.raises(InvalidTradeAmountError):
        service.build_tca_report(
            **{**valid_kwargs, "reference_price": 100.0}  # type: ignore[dict-item]
        )


def test_rounding_half_up_and_numeric_24_8_max_boundary(
    service: ExecutionRealityService,
) -> None:
    # Check exact ROUND_HALF_UP behavior at the 9th decimal boundary:
    # reference_price=1.00000001, spread_bps=1 -> half_spread=0.00005 -> ask=1.00005001 (exact)
    # reference_price=100, spread_bps=0.0001 -> half_spread_rate=0.000000005 -> ask=100.00000050
    bid, ask = service.calculate_bid_ask_spread(
        reference_price=Decimal("100.00000000"),
        spread_bps=Decimal("0.00010000"),
    )
    assert bid == Decimal("99.99999950")
    assert ask == Decimal("100.00000050")

    # Test 9th-decimal half-up rounding on effective price:
    # ask = 1.00000000, adverse = 0.00005 bps (5e-9) -> 1.000000005 -> rounds HALF_UP to 1.00000001
    half_up_res = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.BUY,
            reference_price=Decimal("1.00000000"),
            requested_quantity=Decimal("1.00000000"),
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("0"),
                base_slippage_bps=Decimal("0.00005000"),
                slippage_scale_bps=Decimal("0"),
                impact_coefficient_bps=Decimal("0"),
                available_liquidity=Decimal("10"),
                adv_quantity=Decimal("100"),
            ),
        )
    )
    assert half_up_res.effective_execution_price == Decimal("1.00000001")
    assert half_up_res.tca.spread_cost == Decimal("0.00000000")
    assert half_up_res.tca.market_impact_cost == Decimal("0.00000000")
    assert half_up_res.tca.slippage_cost == Decimal("0.00000000")
    assert half_up_res.tca.price_rounding_adjustment == Decimal("0.00000001")
    assert half_up_res.tca.implementation_shortfall == Decimal("0.00000001")
    assert (
        half_up_res.tca.spread_cost
        + half_up_res.tca.slippage_cost
        + half_up_res.tca.market_impact_cost
        + half_up_res.tca.price_rounding_adjustment
        == half_up_res.tca.implementation_shortfall
    )

    # Max 16-integer-digit price with zero bps remains valid within Numeric(24, 8) & Numeric(28, 8)
    max_boundary = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.BUY,
            reference_price=Decimal("9" * 16 + ".99999999"),
            requested_quantity=Decimal("1.00000000"),
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("0"),
                base_slippage_bps=Decimal("0"),
                slippage_scale_bps=Decimal("0"),
                impact_coefficient_bps=Decimal("0"),
                available_liquidity=Decimal("10"),
                adv_quantity=Decimal("100"),
            ),
        )
    )
    assert max_boundary.executed_notional == Decimal("9" * 16 + ".99999999")


def test_tca_derived_reconciliation_bound_small_and_max_quantities(
    service: ExecutionRealityService,
) -> None:
    # 1. Smallest supported quantity (1e-8) with active spread/slippage/impact
    small_res = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.SELL,
            reference_price=Decimal("100.12345678"),
            requested_quantity=Decimal("0.00000001"),
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("15"),
                base_slippage_bps=Decimal("3"),
                slippage_scale_bps=Decimal("7"),
                impact_coefficient_bps=Decimal("25"),
                available_liquidity=Decimal("10"),
                adv_quantity=Decimal("1000"),
            ),
        )
    )
    assert small_res.filled_quantity == Decimal("0.00000001")
    assert small_res.tca.spread_cost >= Decimal("0")
    assert small_res.tca.slippage_cost >= Decimal("0")
    assert small_res.tca.market_impact_cost >= Decimal("0")
    assert (
        small_res.tca.spread_cost
        + small_res.tca.slippage_cost
        + small_res.tca.market_impact_cost
        + small_res.tca.price_rounding_adjustment
        == small_res.tca.implementation_shortfall
    )

    # 2. Materially large price_quant_effect at Q = 10^11:
    # modeled slippage_cost stays exact at 500.00000000 while price_rounding_adjustment captures +500.00000000
    large_qty = Decimal("100000000000.00000000")  # 10^11
    large_qty_res = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.BUY,
            reference_price=Decimal("1.00000000"),
            requested_quantity=large_qty,
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("0"),
                base_slippage_bps=Decimal("0.00005000"),
                slippage_scale_bps=Decimal("0"),
                impact_coefficient_bps=Decimal("0"),
                available_liquidity=large_qty,
                adv_quantity=large_qty,
            ),
        )
    )
    assert large_qty_res.tca.spread_cost == Decimal("0.00000000")
    assert large_qty_res.tca.market_impact_cost == Decimal("0.00000000")
    assert large_qty_res.tca.slippage_cost == Decimal("500.00000000")
    assert large_qty_res.tca.price_rounding_adjustment == Decimal("500.00000000")
    assert large_qty_res.tca.implementation_shortfall == Decimal("1000.00000000")
    assert (
        large_qty_res.tca.spread_cost
        + large_qty_res.tca.slippage_cost
        + large_qty_res.tca.market_impact_cost
        + large_qty_res.tca.price_rounding_adjustment
        == large_qty_res.tca.implementation_shortfall
    )

    # Negative price_rounding_adjustment (when effective_price rounds DOWN on BUY) also reconciles
    # without making any cost component negative or distorting slippage_cost
    down_round_qty = Decimal("10000000000.00000000")  # 10^10
    down_round_res = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.BUY,
            reference_price=Decimal("1.00000000"),
            requested_quantity=down_round_qty,
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("20"),
                base_slippage_bps=Decimal("0.00004000"),
                slippage_scale_bps=Decimal("0"),
                impact_coefficient_bps=Decimal("0"),
                available_liquidity=down_round_qty,
                adv_quantity=down_round_qty,
            ),
        )
    )
    assert down_round_res.ask_price == Decimal("1.00100000")
    assert down_round_res.effective_execution_price == Decimal("1.00100000")
    assert down_round_res.tca.market_impact_cost == Decimal("0.00000000")
    assert down_round_res.tca.spread_cost == Decimal("10000000.00000000")
    assert down_round_res.tca.slippage_cost > Decimal("0")
    assert down_round_res.tca.price_rounding_adjustment < Decimal("0")
    assert (
        down_round_res.tca.spread_cost
        + down_round_res.tca.slippage_cost
        + down_round_res.tca.market_impact_cost
        + down_round_res.tca.price_rounding_adjustment
        == down_round_res.tca.implementation_shortfall
    )

    # 3. Maximum 16-integer-digit quantity (Numeric(24, 8)) with legitimate ROUND_HALF_UP price rounding
    max_qty = Decimal("9" * 16 + ".00000000")
    max_qty_res = service.simulate_execution(
        ExecutionSimulationRequest(
            side=TradeType.BUY,
            reference_price=Decimal("1.00000000"),
            requested_quantity=max_qty,
            microstructure=MarketMicrostructureParams(
                spread_bps=Decimal("0"),
                base_slippage_bps=Decimal("0.00005000"),
                slippage_scale_bps=Decimal("0"),
                impact_coefficient_bps=Decimal("0"),
                available_liquidity=max_qty,
                adv_quantity=max_qty,
            ),
        )
    )
    assert max_qty_res.filled_quantity == max_qty
    assert max_qty_res.tca.spread_cost == Decimal("0.00000000")
    assert max_qty_res.tca.market_impact_cost == Decimal("0.00000000")
    assert max_qty_res.tca.slippage_cost == Decimal("49999999.99999999")
    assert max_qty_res.tca.price_rounding_adjustment == Decimal("50000000.00000000")
    assert (
        max_qty_res.tca.spread_cost
        + max_qty_res.tca.slippage_cost
        + max_qty_res.tca.market_impact_cost
        + max_qty_res.tca.price_rounding_adjustment
        == max_qty_res.tca.implementation_shortfall
    )

    # 4. Verify derived constant notional bound rejects discrepancies just beyond 2.5e-8
    # and never inflates modeled cost components with price_quant_effect
    s, sl, mi, pra = service._reconcile_tca_costs(
        implementation_shortfall=Decimal("100.00000002"),
        spread_cost=Decimal("50.00000000"),
        slippage_cost=Decimal("30.00000000"),
        market_impact_cost=Decimal("20.00000000"),
        spread_bps=Decimal("10"),
        slippage_bps=Decimal("5"),
        market_impact_bps=Decimal("5"),
        price_quant_effect=Decimal("0"),
    )
    assert s + sl + mi + pra == Decimal("100.00000002")
    assert pra == Decimal("0.00000000")

    with pytest.raises(InvalidTradeAmountError, match="do not reconcile"):
        service._reconcile_tca_costs(
            implementation_shortfall=Decimal("100.00000003"),
            spread_cost=Decimal("50.00000000"),
            slippage_cost=Decimal("30.00000000"),
            market_impact_cost=Decimal("20.00000000"),
            spread_bps=Decimal("10"),
            slippage_bps=Decimal("5"),
            market_impact_bps=Decimal("5"),
            price_quant_effect=Decimal("0"),
        )

    # Legitimate large price_quant_effect at Q = 10^11 is accepted and placed into price_rounding_adjustment,
    # keeping slippage_cost uninflated, while an extra 3e-8 unexplained discrepancy is rejected.
    exact_large = service._reconcile_tca_costs(
        implementation_shortfall=Decimal("1000.00000000"),
        spread_cost=Decimal("0.00000000"),
        slippage_cost=Decimal("500.00000000"),
        market_impact_cost=Decimal("0.00000000"),
        spread_bps=Decimal("0"),
        slippage_bps=Decimal("0.00005000"),
        market_impact_bps=Decimal("0"),
        price_quant_effect=Decimal("500.00000000"),
    )
    assert exact_large[0] == Decimal("0.00000000")
    assert exact_large[1] == Decimal("500.00000000")
    assert exact_large[2] == Decimal("0.00000000")
    assert exact_large[3] == Decimal("500.00000000")
    assert sum(exact_large) == Decimal("1000.00000000")

    with pytest.raises(InvalidTradeAmountError, match="do not reconcile"):
        service._reconcile_tca_costs(
            implementation_shortfall=Decimal("1000.00000003"),
            spread_cost=Decimal("0.00000000"),
            slippage_cost=Decimal("500.00000000"),
            market_impact_cost=Decimal("0.00000000"),
            spread_bps=Decimal("0"),
            slippage_bps=Decimal("0.00005000"),
            market_impact_bps=Decimal("0"),
            price_quant_effect=Decimal("500.00000000"),
        )

    # 5. Zero-bps components must remain zero, negative residual cannot turn components negative,
    # and negative implementation shortfall is rejected cleanly.
    s2, sl2, mi2, pra2 = service._reconcile_tca_costs(
        implementation_shortfall=Decimal("1.00000000"),
        spread_cost=Decimal("1.00000001"),
        slippage_cost=Decimal("0.00000000"),
        market_impact_cost=Decimal("0.00000000"),
        spread_bps=Decimal("10"),
        slippage_bps=Decimal("0"),
        market_impact_bps=Decimal("1"),
        price_quant_effect=Decimal("0"),
    )
    assert s2 == Decimal("1.00000000")
    assert sl2 == Decimal("0.00000000")
    assert mi2 == Decimal("0.00000000")
    assert pra2 == Decimal("0.00000000")

    with pytest.raises(InvalidTradeAmountError, match="Implementation shortfall cannot be negative"):
        service._reconcile_tca_costs(
            implementation_shortfall=Decimal("-0.00000001"),
            spread_cost=Decimal("0.00000001"),
            slippage_cost=Decimal("0.00000000"),
            market_impact_cost=Decimal("0.00000000"),
            spread_bps=Decimal("10"),
            slippage_bps=Decimal("0"),
            market_impact_bps=Decimal("0"),
            price_quant_effect=Decimal("-0.00000002"),
        )

    with pytest.raises(InvalidTradeAmountError, match="cannot produce negative cost components"):
        service._reconcile_tca_costs(
            implementation_shortfall=Decimal("0.00000000"),
            spread_cost=Decimal("0.00000000"),
            slippage_cost=Decimal("0.00000000"),
            market_impact_cost=Decimal("0.00000000"),
            spread_bps=Decimal("10"),
            slippage_bps=Decimal("0"),
            market_impact_bps=Decimal("0"),
            price_quant_effect=Decimal("0.00000001"),
        )

    with pytest.raises(InvalidTradeAmountError, match="when all cost bps are zero"):
        service._reconcile_tca_costs(
            implementation_shortfall=Decimal("0.00000001"),
            spread_cost=Decimal("0.00000000"),
            slippage_cost=Decimal("0.00000000"),
            market_impact_cost=Decimal("0.00000000"),
            spread_bps=Decimal("0"),
            slippage_bps=Decimal("0"),
            market_impact_bps=Decimal("0"),
            price_quant_effect=Decimal("0"),
        )
