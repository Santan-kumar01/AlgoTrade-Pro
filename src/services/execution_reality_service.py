from decimal import Decimal, ROUND_HALF_UP, localcontext

from src.core.exceptions import InvalidTradeAmountError
from src.schemas.execution import (
    ExecutionSimulationRequest,
    ExecutionSimulationResult,
    ExecutionStatus,
    TradeCostAnalysisBreakdown,
)
from src.schemas.trading import TradeType

_ZERO = Decimal("0")
_ONE = Decimal("1")
_TWO = Decimal("2")
_BPS_DIVISOR = Decimal("10000")
_QUANT_8 = Decimal("0.00000001")
_HALF_QUANT_8 = Decimal("0.000000005")
_MAX_DECIMAL_PLACES = 8
_MAX_PRICE_QTY_INTEGER_DIGITS = 16
_MAX_NOTIONAL_INTEGER_DIGITS = 20


class ExecutionRealityService:
    """Deterministic, pure-Decimal market microstructure and TCA simulation engine.

    Note: Models spread, slippage, square-root market impact, and liquidity-bounded
    partial fills strictly for simulated execution analysis. Simulated outcomes are
    not equivalent to live exchange order routing or real-time order-book matching.
    """

    @staticmethod
    def _validate_decimal(
        value: Decimal,
        field_name: str,
        *,
        strictly_positive: bool = False,
        allow_negative: bool = False,
        max_integer_digits: int = _MAX_PRICE_QTY_INTEGER_DIGITS,
        enforce_scale: bool = True,
    ) -> Decimal:
        """Reject floats, booleans, non-finite Decimals, sign violations, and overflow."""
        if isinstance(value, (bool, float)) or not isinstance(value, Decimal):
            raise InvalidTradeAmountError(
                f"{field_name} must be a finite Decimal value (floats and booleans are not permitted)."
            )

        if not value.is_finite():
            raise InvalidTradeAmountError(
                f"{field_name} must be a finite Decimal value."
            )

        if strictly_positive and value <= _ZERO:
            raise InvalidTradeAmountError(
                f"{field_name} must be greater than zero."
            )
        if not strictly_positive and not allow_negative and value < _ZERO:
            raise InvalidTradeAmountError(
                f"{field_name} cannot be negative."
            )

        if value.is_zero():
            integer_digits = 0
            decimal_places = 0
        else:
            _, digits, exponent = value.as_tuple()
            trailing_zeros = 0
            for digit in reversed(digits):
                if digit != 0:
                    break
                trailing_zeros += 1
            effective_exponent = exponent + trailing_zeros
            decimal_places = max(-effective_exponent, 0)
            integer_digits = max(value.adjusted() + 1, 0)

        if enforce_scale and decimal_places > _MAX_DECIMAL_PLACES:
            raise InvalidTradeAmountError(
                f"{field_name} cannot exceed {_MAX_DECIMAL_PLACES} decimal places."
            )

        if integer_digits > max_integer_digits:
            raise InvalidTradeAmountError(
                f"{field_name} exceeds the supported integer digit limit."
            )

        return value

    @staticmethod
    def _quantize_8(value: Decimal) -> Decimal:
        """Quantize a Decimal value to 8 decimal places using ROUND_HALF_UP."""
        with localcontext() as ctx:
            ctx.prec = 60
            return value.quantize(_QUANT_8, rounding=ROUND_HALF_UP)

    def _reconcile_tca_costs(
        self,
        *,
        implementation_shortfall: Decimal,
        spread_cost: Decimal,
        slippage_cost: Decimal,
        market_impact_cost: Decimal,
        spread_bps: Decimal,
        slippage_bps: Decimal,
        market_impact_bps: Decimal,
        price_quant_effect: Decimal = _ZERO,
    ) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        """Verify and reconcile exact ROUND_HALF_UP residuals without distorting cost components.

        Mathematical bound derivation:
        Let P_eff_raw be the unrounded effective price and P_eff = quantize_8(P_eff_raw).
        Multiplying by filled_quantity Q propagates an explicit price-rounding term
        ``price_quant_effect = +/- Q * (P_eff - P_eff_raw)``, reported transparently as
        ``price_rounding_adjustment = quantize_8(price_quant_effect)`` rather than inflating
        modeled spread, slippage, or market impact costs.
        After accounting for ``price_quant_effect``, the remaining notional rounding error
        from the 2 notional quantizations plus 1 quantization per active (bps > 0) cost term
        is bounded strictly by the constant ``(2 + active_cost_terms) * 0.5e-8`` (<= 2.5e-8).
        Only the unexplained notional rounding residual (never ``price_quant_effect``) is
        reconciled into active cost components, preserving zero-bps components at 0 and
        preventing any negative cost component.
        """
        with localcontext() as ctx:
            ctx.prec = 60
            if implementation_shortfall < _ZERO:
                raise InvalidTradeAmountError(
                    "Implementation shortfall cannot be negative."
                )

            price_rounding_adjustment = self._quantize_8(price_quant_effect)
            attributed_total = self._quantize_8(
                spread_cost + slippage_cost + market_impact_cost
            )
            residual = self._quantize_8(implementation_shortfall - attributed_total)
            notional_residual = self._quantize_8(
                implementation_shortfall - attributed_total - price_rounding_adjustment
            )

            if residual == _ZERO and price_rounding_adjustment == _ZERO:
                return spread_cost, slippage_cost, market_impact_cost, _QUANT_8 * _ZERO

            active_cost_terms = (
                int(spread_bps > _ZERO)
                + int(slippage_bps > _ZERO)
                + int(market_impact_bps > _ZERO)
            )
            if active_cost_terms == 0:
                if residual != _ZERO or price_rounding_adjustment != _ZERO:
                    raise InvalidTradeAmountError(
                        "TCA cost components cannot reconcile with non-zero shortfall when all cost bps are zero."
                    )
                return spread_cost, slippage_cost, market_impact_cost, price_rounding_adjustment

            max_notional_rounding_error = Decimal(2 + active_cost_terms) * _HALF_QUANT_8
            unexplained_residual = abs(residual - price_quant_effect)
            if unexplained_residual > max_notional_rounding_error:
                raise InvalidTradeAmountError(
                    "TCA cost components do not reconcile with implementation shortfall."
                )

            if notional_residual == _ZERO:
                return (
                    spread_cost,
                    slippage_cost,
                    market_impact_cost,
                    price_rounding_adjustment,
                )

            if notional_residual > _ZERO:
                if market_impact_bps > _ZERO:
                    market_impact_cost = self._quantize_8(
                        market_impact_cost + notional_residual
                    )
                elif slippage_bps > _ZERO:
                    slippage_cost = self._quantize_8(slippage_cost + notional_residual)
                else:
                    spread_cost = self._quantize_8(spread_cost + notional_residual)
                return (
                    spread_cost,
                    slippage_cost,
                    market_impact_cost,
                    price_rounding_adjustment,
                )

            # Deduct negative notional residual only from active non-negative components
            # so no cost component can become negative and zero-bps terms stay 0.
            remaining_to_deduct = -notional_residual
            if market_impact_bps > _ZERO and market_impact_cost > _ZERO:
                deduct = min(market_impact_cost, remaining_to_deduct)
                market_impact_cost = self._quantize_8(market_impact_cost - deduct)
                remaining_to_deduct = self._quantize_8(remaining_to_deduct - deduct)
            if remaining_to_deduct > _ZERO and slippage_bps > _ZERO and slippage_cost > _ZERO:
                deduct = min(slippage_cost, remaining_to_deduct)
                slippage_cost = self._quantize_8(slippage_cost - deduct)
                remaining_to_deduct = self._quantize_8(remaining_to_deduct - deduct)
            if remaining_to_deduct > _ZERO and spread_bps > _ZERO and spread_cost > _ZERO:
                deduct = min(spread_cost, remaining_to_deduct)
                spread_cost = self._quantize_8(spread_cost - deduct)
                remaining_to_deduct = self._quantize_8(remaining_to_deduct - deduct)

            if remaining_to_deduct != _ZERO:
                raise InvalidTradeAmountError(
                    "TCA cost reconciliation cannot produce negative cost components."
                )

            return (
                spread_cost,
                slippage_cost,
                market_impact_cost,
                price_rounding_adjustment,
            )

    def calculate_bid_ask_spread(
        self,
        *,
        reference_price: Decimal,
        spread_bps: Decimal,
    ) -> tuple[Decimal, Decimal]:
        """Calculate deterministic symmetric bid and ask prices around reference_price."""
        self._validate_decimal(
            reference_price,
            "Reference price",
            strictly_positive=True,
        )
        self._validate_decimal(
            spread_bps,
            "Spread basis points",
            strictly_positive=False,
        )

        with localcontext() as ctx:
            ctx.prec = 60
            half_spread_rate = (spread_bps / _BPS_DIVISOR) / _TWO
            bid_price = self._quantize_8(reference_price * (_ONE - half_spread_rate))
            ask_price = self._quantize_8(reference_price * (_ONE + half_spread_rate))

        self._validate_decimal(bid_price, "Simulated bid price", strictly_positive=True)
        self._validate_decimal(ask_price, "Simulated ask price", strictly_positive=True)
        return bid_price, ask_price

    def compute_partial_fill(
        self,
        *,
        requested_quantity: Decimal,
        available_liquidity: Decimal,
    ) -> tuple[Decimal, Decimal, Decimal, ExecutionStatus]:
        """Compute deterministic filled quantity, remaining quantity, fill ratio, and status."""
        self._validate_decimal(
            requested_quantity,
            "Requested quantity",
            strictly_positive=True,
        )
        self._validate_decimal(
            available_liquidity,
            "Available liquidity",
            strictly_positive=True,
        )

        with localcontext() as ctx:
            ctx.prec = 60
            filled_quantity = self._quantize_8(
                min(requested_quantity, available_liquidity)
            )
            self._validate_decimal(
                filled_quantity,
                "Filled quantity",
                strictly_positive=True,
            )
            remaining_quantity = self._quantize_8(requested_quantity - filled_quantity)
            fill_ratio = self._quantize_8(filled_quantity / requested_quantity)

        status = (
            ExecutionStatus.FILLED
            if remaining_quantity == _ZERO
            else ExecutionStatus.PARTIAL_FILL
        )
        return filled_quantity, remaining_quantity, fill_ratio, status

    def calculate_slippage(
        self,
        *,
        filled_quantity: Decimal,
        available_liquidity: Decimal,
        base_slippage_bps: Decimal,
        slippage_scale_bps: Decimal,
    ) -> Decimal:
        """Compute deterministic participation-based adverse slippage in basis points."""
        self._validate_decimal(
            filled_quantity,
            "Filled quantity",
            strictly_positive=True,
        )
        self._validate_decimal(
            available_liquidity,
            "Available liquidity",
            strictly_positive=True,
        )
        self._validate_decimal(
            base_slippage_bps,
            "Base slippage basis points",
            strictly_positive=False,
        )
        self._validate_decimal(
            slippage_scale_bps,
            "Slippage scale basis points",
            strictly_positive=False,
        )

        with localcontext() as ctx:
            ctx.prec = 60
            participation = filled_quantity / available_liquidity
            slippage_bps = self._quantize_8(
                base_slippage_bps + (slippage_scale_bps * participation)
            )

        self._validate_decimal(
            slippage_bps,
            "Slippage basis points",
            strictly_positive=False,
        )
        return slippage_bps

    def calculate_market_impact(
        self,
        *,
        filled_quantity: Decimal,
        adv_quantity: Decimal,
        impact_coefficient_bps: Decimal,
    ) -> Decimal:
        """Compute deterministic square-root market impact in basis points using Decimal.sqrt()."""
        self._validate_decimal(
            filled_quantity,
            "Filled quantity",
            strictly_positive=True,
        )
        self._validate_decimal(
            adv_quantity,
            "Average daily volume (ADV)",
            strictly_positive=True,
        )
        self._validate_decimal(
            impact_coefficient_bps,
            "Market impact coefficient basis points",
            strictly_positive=False,
        )

        with localcontext() as ctx:
            ctx.prec = 60
            adv_participation = filled_quantity / adv_quantity
            impact_bps = self._quantize_8(
                impact_coefficient_bps * adv_participation.sqrt()
            )

        self._validate_decimal(
            impact_bps,
            "Market impact basis points",
            strictly_positive=False,
        )
        return impact_bps

    def build_tca_report(
        self,
        *,
        side: TradeType,
        reference_price: Decimal,
        bid_price: Decimal,
        ask_price: Decimal,
        effective_execution_price: Decimal,
        requested_quantity: Decimal,
        filled_quantity: Decimal,
        remaining_quantity: Decimal,
        fill_ratio: Decimal,
        execution_status: ExecutionStatus,
        executed_notional: Decimal,
        spread_bps: Decimal,
        slippage_bps: Decimal,
        market_impact_bps: Decimal,
    ) -> TradeCostAnalysisBreakdown:
        """Validate execution figures and build a reconciled TCA breakdown without double-counting."""
        if not isinstance(side, TradeType):
            raise InvalidTradeAmountError("Order side must be a valid TradeType.")
        if not isinstance(execution_status, ExecutionStatus):
            raise InvalidTradeAmountError("Execution status must be a valid ExecutionStatus.")

        self._validate_decimal(reference_price, "Reference price", strictly_positive=True)
        self._validate_decimal(bid_price, "Bid price", strictly_positive=True)
        self._validate_decimal(ask_price, "Ask price", strictly_positive=True)
        self._validate_decimal(
            effective_execution_price,
            "Effective execution price",
            strictly_positive=True,
        )
        self._validate_decimal(requested_quantity, "Requested quantity", strictly_positive=True)
        self._validate_decimal(filled_quantity, "Filled quantity", strictly_positive=True)
        self._validate_decimal(remaining_quantity, "Remaining quantity", strictly_positive=False)
        self._validate_decimal(fill_ratio, "Fill ratio", strictly_positive=True)
        self._validate_decimal(
            executed_notional,
            "Executed notional",
            strictly_positive=True,
            max_integer_digits=_MAX_NOTIONAL_INTEGER_DIGITS,
        )
        self._validate_decimal(spread_bps, "Spread basis points", strictly_positive=False)
        self._validate_decimal(slippage_bps, "Slippage basis points", strictly_positive=False)
        self._validate_decimal(
            market_impact_bps,
            "Market impact basis points",
            strictly_positive=False,
        )

        # Validate quantity, fill ratio, and status consistency.
        if filled_quantity > requested_quantity:
            raise InvalidTradeAmountError(
                "Filled quantity cannot exceed requested quantity."
            )

        with localcontext() as ctx:
            ctx.prec = 60
            expected_remaining = self._quantize_8(requested_quantity - filled_quantity)
            if remaining_quantity != expected_remaining:
                raise InvalidTradeAmountError(
                    "Remaining quantity is inconsistent with requested and filled quantities."
                )

            expected_fill_ratio = self._quantize_8(filled_quantity / requested_quantity)
            if fill_ratio != expected_fill_ratio:
                raise InvalidTradeAmountError(
                    "Fill ratio is inconsistent with requested and filled quantities."
                )

            expected_status = (
                ExecutionStatus.FILLED
                if remaining_quantity == _ZERO
                else ExecutionStatus.PARTIAL_FILL
            )
            if execution_status != expected_status:
                raise InvalidTradeAmountError(
                    "Execution status is inconsistent with remaining quantity."
                )

            # Validate bid/ask, effective execution price, and executed notional consistency.
            expected_bid, expected_ask = self.calculate_bid_ask_spread(
                reference_price=reference_price,
                spread_bps=spread_bps,
            )
            if bid_price != expected_bid or ask_price != expected_ask:
                raise InvalidTradeAmountError(
                    "Bid/ask prices are inconsistent with reference price and spread basis points."
                )

            adverse_rate = (slippage_bps + market_impact_bps) / _BPS_DIVISOR
            if side == TradeType.BUY:
                base_quote_price = ask_price
                spread_delta = ask_price - reference_price
                expected_effective_price_raw = ask_price * (_ONE + adverse_rate)
                expected_effective_price = self._quantize_8(expected_effective_price_raw)
            else:
                base_quote_price = bid_price
                spread_delta = reference_price - bid_price
                expected_effective_price_raw = bid_price * (_ONE - adverse_rate)
                expected_effective_price = self._quantize_8(expected_effective_price_raw)

            if effective_execution_price != expected_effective_price:
                raise InvalidTradeAmountError(
                    "Effective execution price is inconsistent with spread, slippage, and market impact inputs."
                )

            expected_executed_notional = self._quantize_8(
                filled_quantity * effective_execution_price
            )
            if executed_notional != expected_executed_notional:
                raise InvalidTradeAmountError(
                    "Executed notional is inconsistent with filled quantity and effective execution price."
                )

            reference_notional = self._quantize_8(filled_quantity * reference_price)
            self._validate_decimal(
                reference_notional,
                "Reference notional",
                strictly_positive=True,
                max_integer_digits=_MAX_NOTIONAL_INTEGER_DIGITS,
            )

            if side == TradeType.BUY:
                implementation_shortfall = self._quantize_8(
                    executed_notional - reference_notional
                )
                price_quant_effect = filled_quantity * (
                    effective_execution_price - expected_effective_price_raw
                )
            else:
                implementation_shortfall = self._quantize_8(
                    reference_notional - executed_notional
                )
                price_quant_effect = filled_quantity * (
                    expected_effective_price_raw - effective_execution_price
                )

            spread_cost = self._quantize_8(spread_delta * filled_quantity)
            slippage_cost = self._quantize_8(
                base_quote_price * (slippage_bps / _BPS_DIVISOR) * filled_quantity
            )
            market_impact_cost = self._quantize_8(
                base_quote_price * (market_impact_bps / _BPS_DIVISOR) * filled_quantity
            )

            # Enforce non-negative adverse-cost model across all components.
            self._validate_decimal(
                spread_cost,
                "Spread cost",
                strictly_positive=False,
                max_integer_digits=_MAX_NOTIONAL_INTEGER_DIGITS,
            )
            self._validate_decimal(
                slippage_cost,
                "Slippage cost",
                strictly_positive=False,
                max_integer_digits=_MAX_NOTIONAL_INTEGER_DIGITS,
            )
            self._validate_decimal(
                market_impact_cost,
                "Market impact cost",
                strictly_positive=False,
                max_integer_digits=_MAX_NOTIONAL_INTEGER_DIGITS,
            )
            self._validate_decimal(
                implementation_shortfall,
                "Implementation shortfall",
                strictly_positive=False,
                max_integer_digits=_MAX_NOTIONAL_INTEGER_DIGITS,
            )

            (
                spread_cost,
                slippage_cost,
                market_impact_cost,
                price_rounding_adjustment,
            ) = self._reconcile_tca_costs(
                implementation_shortfall=implementation_shortfall,
                spread_cost=spread_cost,
                slippage_cost=slippage_cost,
                market_impact_cost=market_impact_cost,
                spread_bps=spread_bps,
                slippage_bps=slippage_bps,
                market_impact_bps=market_impact_bps,
                price_quant_effect=price_quant_effect,
            )

            self._validate_decimal(
                spread_cost,
                "Spread cost",
                strictly_positive=False,
                max_integer_digits=_MAX_NOTIONAL_INTEGER_DIGITS,
            )
            self._validate_decimal(
                slippage_cost,
                "Slippage cost",
                strictly_positive=False,
                max_integer_digits=_MAX_NOTIONAL_INTEGER_DIGITS,
            )
            self._validate_decimal(
                market_impact_cost,
                "Market impact cost",
                strictly_positive=False,
                max_integer_digits=_MAX_NOTIONAL_INTEGER_DIGITS,
            )
            self._validate_decimal(
                price_rounding_adjustment,
                "Price rounding adjustment",
                strictly_positive=False,
                allow_negative=True,
                max_integer_digits=_MAX_NOTIONAL_INTEGER_DIGITS,
            )

            implementation_shortfall_bps = self._quantize_8(
                (implementation_shortfall / reference_notional) * _BPS_DIVISOR
            )
            self._validate_decimal(
                implementation_shortfall_bps,
                "Implementation shortfall basis points",
                strictly_positive=False,
                max_integer_digits=_MAX_NOTIONAL_INTEGER_DIGITS,
            )

        return TradeCostAnalysisBreakdown(
            side=side,
            reference_price=self._quantize_8(reference_price),
            bid_price=bid_price,
            ask_price=ask_price,
            effective_execution_price=effective_execution_price,
            requested_quantity=self._quantize_8(requested_quantity),
            filled_quantity=filled_quantity,
            remaining_quantity=remaining_quantity,
            fill_ratio=fill_ratio,
            execution_status=execution_status,
            reference_notional=reference_notional,
            executed_notional=executed_notional,
            spread_bps=self._quantize_8(spread_bps),
            slippage_bps=self._quantize_8(slippage_bps),
            market_impact_bps=self._quantize_8(market_impact_bps),
            spread_cost=spread_cost,
            slippage_cost=slippage_cost,
            market_impact_cost=market_impact_cost,
            price_rounding_adjustment=price_rounding_adjustment,
            implementation_shortfall=implementation_shortfall,
            implementation_shortfall_bps=implementation_shortfall_bps,
            is_simulated=True,
        )

    def simulate_execution(
        self,
        request: ExecutionSimulationRequest,
    ) -> ExecutionSimulationResult:
        """Simulate realistic execution pricing, partial fill, and reconciled TCA report."""
        if not isinstance(request, ExecutionSimulationRequest):
            raise TypeError(
                "request must be a validated ExecutionSimulationRequest instance."
            )

        params = request.microstructure

        filled_quantity, remaining_quantity, fill_ratio, execution_status = (
            self.compute_partial_fill(
                requested_quantity=request.requested_quantity,
                available_liquidity=params.available_liquidity,
            )
        )

        bid_price, ask_price = self.calculate_bid_ask_spread(
            reference_price=request.reference_price,
            spread_bps=params.spread_bps,
        )

        slippage_bps = self.calculate_slippage(
            filled_quantity=filled_quantity,
            available_liquidity=params.available_liquidity,
            base_slippage_bps=params.base_slippage_bps,
            slippage_scale_bps=params.slippage_scale_bps,
        )

        market_impact_bps = self.calculate_market_impact(
            filled_quantity=filled_quantity,
            adv_quantity=params.adv_quantity,
            impact_coefficient_bps=params.impact_coefficient_bps,
        )

        base_execution_price = ask_price if request.side == TradeType.BUY else bid_price

        with localcontext() as ctx:
            ctx.prec = 60
            adverse_rate = (slippage_bps + market_impact_bps) / _BPS_DIVISOR
            if request.side == TradeType.BUY:
                effective_price = self._quantize_8(
                    ask_price * (_ONE + adverse_rate)
                )
            else:
                effective_price = self._quantize_8(
                    bid_price * (_ONE - adverse_rate)
                )

            self._validate_decimal(
                effective_price,
                "Effective execution price",
                strictly_positive=True,
            )

            executed_notional = self._quantize_8(filled_quantity * effective_price)
            self._validate_decimal(
                executed_notional,
                "Executed notional",
                strictly_positive=True,
                max_integer_digits=_MAX_NOTIONAL_INTEGER_DIGITS,
            )

        tca = self.build_tca_report(
            side=request.side,
            reference_price=self._quantize_8(request.reference_price),
            bid_price=bid_price,
            ask_price=ask_price,
            effective_execution_price=effective_price,
            requested_quantity=self._quantize_8(request.requested_quantity),
            filled_quantity=filled_quantity,
            remaining_quantity=remaining_quantity,
            fill_ratio=fill_ratio,
            execution_status=execution_status,
            executed_notional=executed_notional,
            spread_bps=self._quantize_8(params.spread_bps),
            slippage_bps=slippage_bps,
            market_impact_bps=market_impact_bps,
        )

        return ExecutionSimulationResult(
            side=request.side,
            reference_price=self._quantize_8(request.reference_price),
            bid_price=bid_price,
            ask_price=ask_price,
            base_execution_price=base_execution_price,
            effective_execution_price=effective_price,
            requested_quantity=self._quantize_8(request.requested_quantity),
            filled_quantity=filled_quantity,
            remaining_quantity=remaining_quantity,
            fill_ratio=fill_ratio,
            execution_status=execution_status,
            executed_notional=executed_notional,
            spread_bps=self._quantize_8(params.spread_bps),
            slippage_bps=slippage_bps,
            market_impact_bps=market_impact_bps,
            tca=tca,
            is_simulated=True,
        )
