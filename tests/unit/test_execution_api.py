from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.session import SessionTransactionOrigin

from src.api.deps import get_current_user
from src.api.execution import get_trade_cost_analysis_service
from src.core.database import get_db
from src.core.exceptions import (
    AssetNotFoundError,
    InvalidTradeAmountError,
    WalletNotFoundError,
)
from src.main import app


def _make_persisted_tca(wallet_id, *, asset_id=None, side="BUY"):
    return SimpleNamespace(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset_id,
        transaction_id=None,
        record_type="SIMULATION",
        is_simulated=True,
        side=side,
        execution_status="FILLED",
        benchmark_name="reference_price",
        cost_sign_convention="positive_adverse_cost",
        reference_price=Decimal("100.00000000"),
        bid_price=Decimal("99.95000000"),
        ask_price=Decimal("100.05000000"),
        base_execution_price=Decimal("100.05000000"),
        effective_execution_price=Decimal("100.12000000"),
        requested_quantity=Decimal("2.00000000"),
        filled_quantity=Decimal("2.00000000"),
        remaining_quantity=Decimal("0.00000000"),
        fill_ratio=Decimal("1.00000000"),
        spread_bps=Decimal("10.00000000"),
        base_slippage_bps=Decimal("2.00000000"),
        slippage_scale_bps=Decimal("15.00000000"),
        impact_coefficient_bps=Decimal("25.00000000"),
        available_liquidity=Decimal("1000.00000000"),
        adv_quantity=Decimal("10000.00000000"),
        slippage_bps=Decimal("2.03000000"),
        market_impact_bps=Decimal("0.35355339"),
        reference_notional=Decimal("200.00000000"),
        executed_notional=Decimal("200.24000000"),
        spread_cost=Decimal("0.10000000"),
        slippage_cost=Decimal("0.04062030"),
        market_impact_cost=Decimal("0.00707460"),
        price_rounding_adjustment=Decimal("0.09230510"),
        implementation_shortfall=Decimal("0.24000000"),
        implementation_shortfall_bps=Decimal("12.00000000"),
        created_at=datetime.now(timezone.utc),
    )


@pytest.fixture
def execution_api_setup():
    user = SimpleNamespace(id=uuid4())
    wallet_id = uuid4()

    mock_db = MagicMock()
    mock_db.commit = AsyncMock()
    mock_db.rollback = AsyncMock()

    mock_service = MagicMock()
    mock_service.simulate_and_persist = AsyncMock()
    mock_service.list_tca_records = AsyncMock(return_value=([], 0))
    mock_service.get_tca_record_by_id = AsyncMock(return_value=None)

    async def override_get_db():
        yield mock_db

    async def override_current_user():
        return user

    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides.update(
        {
            get_db: override_get_db,
            get_current_user: override_current_user,
            get_trade_cost_analysis_service: lambda: mock_service,
        }
    )

    yield {
        "user": user,
        "wallet_id": wallet_id,
        "mock_db": mock_db,
        "mock_service": mock_service,
    }

    app.dependency_overrides.clear()
    app.dependency_overrides.update(previous_overrides)


@pytest.mark.asyncio
async def test_execution_endpoints_require_authentication():
    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides.clear()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            post_res = await client.post(
                "/api/v1/execution/simulations",
                json={
                    "side": "BUY",
                    "reference_price": "100.00",
                    "requested_quantity": "1.00",
                },
            )
            list_res = await client.get("/api/v1/execution/tca")
            get_res = await client.get(f"/api/v1/execution/tca/{uuid4()}")
    finally:
        app.dependency_overrides.update(previous_overrides)

    assert post_res.status_code == 401
    assert list_res.status_code == 401
    assert get_res.status_code == 401


@pytest.mark.asyncio
async def test_create_simulation_success_commits_and_returns_contract(
    execution_api_setup,
):
    setup = execution_api_setup
    persisted = _make_persisted_tca(setup["wallet_id"])
    setup["mock_service"].simulate_and_persist.return_value = persisted

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/v1/execution/simulations",
            json={
                "side": "BUY",
                "reference_price": "100.00000000",
                "requested_quantity": "2.00000000",
            },
        )

    assert response.status_code == 201
    data = response.json()
    assert data["id"] == str(persisted.id)
    assert data["wallet_id"] == str(setup["wallet_id"])
    assert data["transaction_id"] is None
    assert data["record_type"] == "SIMULATION"
    assert data["is_simulated"] is True
    assert Decimal(data["price_rounding_adjustment"]) == Decimal("0.09230510")
    assert "created_at" in data
    setup["mock_db"].commit.assert_awaited_once()
    setup["mock_db"].rollback.assert_not_called()


@pytest.mark.asyncio
async def test_create_simulation_rollback_on_errors(execution_api_setup):
    setup = execution_api_setup
    payload = {
        "side": "BUY",
        "reference_price": "100.00",
        "requested_quantity": "2.00",
    }

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        setup["mock_service"].simulate_and_persist.side_effect = WalletNotFoundError(
            setup["user"].id
        )
        res_404_wallet = await client.post("/api/v1/execution/simulations", json=payload)
        assert res_404_wallet.status_code == 404

        setup["mock_service"].simulate_and_persist.side_effect = AssetNotFoundError(
            uuid4()
        )
        res_404_asset = await client.post("/api/v1/execution/simulations", json=payload)
        assert res_404_asset.status_code == 404

        setup["mock_service"].simulate_and_persist.side_effect = InvalidTradeAmountError(
            "Invalid simulation amount"
        )
        res_400 = await client.post("/api/v1/execution/simulations", json=payload)
        assert res_400.status_code == 400

        setup["mock_service"].simulate_and_persist.side_effect = IntegrityError(
            "stmt", {}, Exception("unique")
        )
        res_409 = await client.post("/api/v1/execution/simulations", json=payload)
        assert res_409.status_code == 409

        setup["mock_service"].simulate_and_persist.side_effect = RuntimeError("boom")
        res_500 = await client.post("/api/v1/execution/simulations", json=payload)
        assert res_500.status_code == 500

        res_422 = await client.post(
            "/api/v1/execution/simulations",
            json={
                "side": "BUY",
                "reference_price": 100.25,
                "requested_quantity": "2.00",
            },
        )
        assert res_422.status_code == 422

    assert setup["mock_db"].rollback.await_count == 5


@pytest.mark.asyncio
async def test_list_tca_records_filters_pagination_and_timestamps(
    execution_api_setup,
):
    setup = execution_api_setup
    asset_id = uuid4()
    persisted = _make_persisted_tca(setup["wallet_id"], asset_id=asset_id, side="SELL")
    setup["mock_service"].list_tca_records.return_value = ([persisted], 1)

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        res_ok = await client.get(
            "/api/v1/execution/tca",
            params={
                "record_type": "SIMULATION",
                "asset_id": str(asset_id),
                "side": "SELL",
                "start_at": "2026-12-01T00:00:00Z",
                "end_at": "2026-12-07T23:59:59Z",
                "limit": 20,
                "offset": 5,
            },
        )
        assert res_ok.status_code == 200
        body = res_ok.json()
        assert body["total"] == 1
        assert body["limit"] == 20
        assert body["offset"] == 5
        assert len(body["items"]) == 1
        assert body["items"][0]["id"] == str(persisted.id)

        res_naive_start = await client.get(
            "/api/v1/execution/tca",
            params={"start_at": "2026-12-01T00:00:00"},
        )
        assert res_naive_start.status_code == 422

        res_naive_end = await client.get(
            "/api/v1/execution/tca",
            params={"end_at": "2026-12-07T00:00:00"},
        )
        assert res_naive_end.status_code == 422

        res_inverted = await client.get(
            "/api/v1/execution/tca",
            params={
                "start_at": "2026-12-07T00:00:00Z",
                "end_at": "2026-12-01T00:00:00Z",
            },
        )
        assert res_inverted.status_code == 422

        setup["mock_service"].list_tca_records.side_effect = WalletNotFoundError(
            setup["user"].id
        )
        res_missing_wallet = await client.get("/api/v1/execution/tca")
        assert res_missing_wallet.status_code == 404


@pytest.mark.asyncio
async def test_get_tca_record_by_id_enforces_ownership(execution_api_setup):
    setup = execution_api_setup
    persisted = _make_persisted_tca(setup["wallet_id"])

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        setup["mock_service"].get_tca_record_by_id.return_value = persisted
        res_ok = await client.get(f"/api/v1/execution/tca/{persisted.id}")
        assert res_ok.status_code == 200
        assert res_ok.json()["id"] == str(persisted.id)

        setup["mock_service"].get_tca_record_by_id.return_value = None
        res_not_found = await client.get(f"/api/v1/execution/tca/{uuid4()}")
        assert res_not_found.status_code == 404

        setup["mock_service"].get_tca_record_by_id.side_effect = WalletNotFoundError(
            setup["user"].id
        )
        res_missing_wallet = await client.get(f"/api/v1/execution/tca/{uuid4()}")
        assert res_missing_wallet.status_code == 404


@pytest.mark.asyncio
async def test_get_endpoints_remain_strictly_read_only(execution_api_setup):
    setup = execution_api_setup
    persisted = _make_persisted_tca(setup["wallet_id"])
    setup["mock_service"].list_tca_records.return_value = ([persisted], 1)
    setup["mock_service"].get_tca_record_by_id.return_value = persisted

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        res_list = await client.get("/api/v1/execution/tca")
        res_get = await client.get(f"/api/v1/execution/tca/{persisted.id}")

        setup["mock_service"].list_tca_records.side_effect = RuntimeError("read fail")
        res_err = await client.get("/api/v1/execution/tca")

    assert res_list.status_code == 200
    assert res_get.status_code == 200
    assert res_err.status_code == 500
    setup["mock_db"].commit.assert_not_called()
    setup["mock_db"].rollback.assert_not_called()
    setup["mock_db"].add.assert_not_called()
    setup["mock_db"].flush.assert_not_called()


@pytest.mark.asyncio
async def test_client_cannot_supply_or_override_server_controlled_tca_fields(
    execution_api_setup,
):
    setup = execution_api_setup
    persisted = _make_persisted_tca(setup["wallet_id"])
    setup["mock_service"].simulate_and_persist.return_value = persisted

    spoofed_wallet_id = uuid4()
    spoofed_tx_id = uuid4()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/v1/execution/simulations",
            json={
                "side": "BUY",
                "reference_price": "100.00000000",
                "requested_quantity": "2.00000000",
                "wallet_id": str(spoofed_wallet_id),
                "transaction_id": str(spoofed_tx_id),
                "record_type": "EXECUTED_TRADE",
                "is_simulated": False,
            },
        )

    assert response.status_code == 201
    passed_req = setup["mock_service"].simulate_and_persist.await_args.kwargs["request"]
    assert not hasattr(passed_req, "wallet_id")
    assert not hasattr(passed_req, "transaction_id")
    assert not hasattr(passed_req, "record_type")
    assert not hasattr(passed_req, "is_simulated")
    data = response.json()
    assert data["wallet_id"] == str(setup["wallet_id"])
    assert data["transaction_id"] is None
    assert data["record_type"] == "SIMULATION"
    assert data["is_simulated"] is True


@pytest.mark.asyncio
async def test_post_transaction_ownership_autobegin_vs_caller_managed_transaction():
    user = SimpleNamespace(id=uuid4())
    wallet_id = uuid4()
    persisted = _make_persisted_tca(wallet_id)

    class _NestedSavepoint:
        def __init__(self):
            self.entered = False
            self.exited_with_exc = None

        async def __aenter__(self):
            self.entered = True
            return self

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            self.exited_with_exc = exc_type
            return False

    def _make_async_session_spy(
        origin: SessionTransactionOrigin | None,
        *,
        nested_tx=None,
    ):
        session = MagicMock(spec=AsyncSession)
        sync_session = MagicMock()
        if origin is None:
            sync_session.get_transaction.return_value = None
        else:
            tx = MagicMock()
            tx.origin = origin
            sync_session.get_transaction.return_value = tx
        sync_session.get_nested_transaction.return_value = nested_tx
        session.sync_session = sync_session
        session.commit = AsyncMock()
        session.rollback = AsyncMock()
        savepoint = _NestedSavepoint()
        session.begin_nested = MagicMock(return_value=savepoint)
        return session, savepoint

    mock_service = MagicMock()
    mock_service.simulate_and_persist = AsyncMock(return_value=persisted)

    previous_overrides = app.dependency_overrides.copy()
    try:
        # 1. AUTOBEGIN (normal get_db + get_current_user): router commits on success, rolls back on error
        autobegin_db, autobegin_sp = _make_async_session_spy(
            SessionTransactionOrigin.AUTOBEGIN
        )

        async def override_autobegin_db():
            yield autobegin_db

        app.dependency_overrides.update(
            {
                get_db: override_autobegin_db,
                get_current_user: lambda: user,
                get_trade_cost_analysis_service: lambda: mock_service,
            }
        )

        payload = {
            "side": "BUY",
            "reference_price": "100.00000000",
            "requested_quantity": "2.00000000",
        }
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            ok_res = await client.post("/api/v1/execution/simulations", json=payload)
            assert ok_res.status_code == 201
            autobegin_db.commit.assert_awaited_once()
            autobegin_db.rollback.assert_not_called()
            assert autobegin_sp.entered is False

            mock_service.simulate_and_persist.side_effect = RuntimeError("flush err")
            err_res = await client.post("/api/v1/execution/simulations", json=payload)
            assert err_res.status_code == 500
            autobegin_db.rollback.assert_awaited_once()

        # 2. Caller-managed BEGIN transaction: router uses savepoint only, never commits/rolls back outer TX
        mock_service.simulate_and_persist.side_effect = None
        mock_service.simulate_and_persist.return_value = persisted
        caller_db, caller_sp = _make_async_session_spy(SessionTransactionOrigin.BEGIN)

        async def override_caller_db():
            yield caller_db

        app.dependency_overrides[get_db] = override_caller_db

        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            ok_caller = await client.post("/api/v1/execution/simulations", json=payload)
            assert ok_caller.status_code == 201
            assert caller_sp.entered is True
            assert caller_sp.exited_with_exc is None
            caller_db.commit.assert_not_called()
            caller_db.rollback.assert_not_called()

            caller_db.begin_nested.return_value = _NestedSavepoint()
            err_sp = caller_db.begin_nested.return_value
            mock_service.simulate_and_persist.side_effect = IntegrityError(
                "stmt", {}, Exception("constraint")
            )
            err_caller = await client.post("/api/v1/execution/simulations", json=payload)
            assert err_caller.status_code == 409
            assert err_sp.entered is True
            assert err_sp.exited_with_exc is IntegrityError
            caller_db.commit.assert_not_called()
            caller_db.rollback.assert_not_called()

        # 3. Query triggers AUTOBEGIN, then caller opens begin_nested():
        # _has_caller_managed_transaction returns True and API uses savepoint only
        from src.api.execution import _has_caller_managed_transaction

        mock_service.simulate_and_persist.side_effect = None
        mock_service.simulate_and_persist.return_value = persisted
        outer_nested_tx = MagicMock()
        outer_nested_tx.origin = SessionTransactionOrigin.BEGIN_NESTED
        nested_autobegin_db, _ = _make_async_session_spy(
            SessionTransactionOrigin.AUTOBEGIN,
            nested_tx=None,
        )

        # Step A: Initial query starts AUTOBEGIN (root=AUTOBEGIN, nested=None) -> False
        assert _has_caller_managed_transaction(nested_autobegin_db) is False

        # Step B: Caller opens begin_nested() -> root still AUTOBEGIN, nested active -> True
        nested_autobegin_db.sync_session.get_nested_transaction.return_value = (
            outer_nested_tx
        )
        assert _has_caller_managed_transaction(nested_autobegin_db) is True

        async def override_nested_autobegin_db():
            yield nested_autobegin_db

        app.dependency_overrides[get_db] = override_nested_autobegin_db

        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            ok_sp = _NestedSavepoint()
            nested_autobegin_db.begin_nested.return_value = ok_sp
            ok_nested_res = await client.post("/api/v1/execution/simulations", json=payload)
            assert ok_nested_res.status_code == 201
            assert ok_sp.entered is True
            assert ok_sp.exited_with_exc is None
            nested_autobegin_db.commit.assert_not_called()
            nested_autobegin_db.rollback.assert_not_called()

            fail_sp = _NestedSavepoint()
            nested_autobegin_db.begin_nested.return_value = fail_sp
            mock_service.simulate_and_persist.side_effect = RuntimeError("savepoint failure")
            err_nested_res = await client.post("/api/v1/execution/simulations", json=payload)
            assert err_nested_res.status_code == 500
            assert fail_sp.entered is True
            assert fail_sp.exited_with_exc is RuntimeError
            nested_autobegin_db.commit.assert_not_called()
            nested_autobegin_db.rollback.assert_not_called()

        nested_autobegin_db.sync_session.get_nested_transaction.return_value = None
        assert _has_caller_managed_transaction(nested_autobegin_db) is False
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)


@pytest.mark.asyncio
async def test_post_end_to_end_with_real_service_persistence_and_flush_rollback():
    from src.services.trade_cost_analysis_service import TradeCostAnalysisService

    user = SimpleNamespace(id=uuid4())
    owned_wallet = SimpleNamespace(id=uuid4(), user_id=user.id, currency="USD")
    mock_db = MagicMock()
    mock_db.commit = AsyncMock()
    mock_db.rollback = AsyncMock()

    mock_wallet_repo = MagicMock()
    mock_wallet_repo.get_wallet_by_user_id = AsyncMock(return_value=owned_wallet)
    mock_tca_repo = MagicMock()
    mock_tca_repo.create = AsyncMock(side_effect=lambda rec, session: rec)

    real_service = TradeCostAnalysisService(
        wallet_repo=mock_wallet_repo,
        tca_repo=mock_tca_repo,
    )

    previous_overrides = app.dependency_overrides.copy()

    async def override_db():
        yield mock_db

    app.dependency_overrides.update(
        {
            get_db: override_db,
            get_current_user: lambda: user,
            get_trade_cost_analysis_service: lambda: real_service,
        }
    )

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            ok_res = await client.post(
                "/api/v1/execution/simulations",
                json={
                    "side": "BUY",
                    "reference_price": "100.00",
                    "requested_quantity": "2.00",
                    "wallet_id": str(uuid4()),
                    "transaction_id": str(uuid4()),
                    "record_type": "EXECUTED_TRADE",
                    "is_simulated": False,
                },
            )
            assert ok_res.status_code == 201
            body = ok_res.json()
            assert body["wallet_id"] == str(owned_wallet.id)
            assert body["transaction_id"] is None
            assert body["record_type"] == "SIMULATION"
            assert body["is_simulated"] is True
            mock_db.commit.assert_awaited_once()
            mock_db.rollback.assert_not_called()

            mock_tca_repo.create.side_effect = RuntimeError("flush failed")
            err_res = await client.post(
                "/api/v1/execution/simulations",
                json={
                    "side": "SELL",
                    "reference_price": "100.00",
                    "requested_quantity": "2.00",
                },
            )
            assert err_res.status_code == 500
            mock_db.rollback.assert_awaited_once()
            assert mock_db.commit.await_count == 1
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
