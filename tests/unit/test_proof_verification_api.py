from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest
from httpx import ASGITransport, AsyncClient

from src.api.deps import get_current_user
from src.api.proof import (
    get_proof_verification_service,
    get_wallet_repository,
)
from src.core.config import Settings
from src.core.database import get_db
from src.core.exceptions import (
    ProofSigningConfigurationError,
    TransactionNotFoundError,
)
from src.main import app
from src.models import ProofCheckpoint, Transaction, User, Wallet
from src.schemas.proof import (
    CheckpointPayload,
    LedgerVerificationResponse,
    TradeVerificationResponse,
)
from src.services.ledger_integrity_service import GENESIS_HASH, LedgerIntegrityService
from src.services.proof_signing_service import ProofSigningService
from src.services.proof_verification_service import ProofVerificationService


@contextmanager
def _override_dependencies(overrides: dict):
    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides.update(overrides)
    try:
        yield
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)


def _make_signing_service() -> ProofSigningService:
    private_key = Ed25519PrivateKey.generate()
    priv_hex = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    ).hex()
    settings = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://user:pass@localhost:5432/algotrade",
        secret_key="unit-test-secret",
        proof_signing_private_key=priv_hex,
    )
    return ProofSigningService(settings)


def _build_verified_chain(wallet_id: UUID, count: int) -> list[Transaction]:
    base_time = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
    asset_id = uuid4()
    prev_hash = GENESIS_HASH
    txs: list[Transaction] = []

    for idx in range(count):
        tx = Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_id,
            transaction_type="BUY" if idx % 2 == 0 else "SELL",
            quantity=Decimal("1.50000000"),
            price=Decimal("200.00000000"),
            total_amount=Decimal("300.00000000"),
            idempotency_key=f"api-verify-{idx}",
            created_at=base_time + timedelta(seconds=idx),
        )
        LedgerIntegrityService.prepare_transaction(tx, prev_hash)
        prev_hash = tx.transaction_hash  # type: ignore[assignment]
        txs.append(tx)

    assert LedgerIntegrityService.verify_chain(txs)
    return txs


def _build_checkpoint(
    *,
    wallet_id: UUID,
    sequence_number: int,
    tx_slice: list[Transaction],
    signing_service: ProofSigningService,
) -> ProofCheckpoint:
    cp_time = datetime(2026, 12, 6, 12, 5, sequence_number, tzinfo=timezone.utc)
    payload = CheckpointPayload(
        wallet_id=wallet_id,
        sequence_number=sequence_number,
        first_transaction_id=tx_slice[0].id,
        last_transaction_id=tx_slice[-1].id,
        first_transaction_hash=tx_slice[0].transaction_hash,  # type: ignore[arg-type]
        last_transaction_hash=tx_slice[-1].transaction_hash,  # type: ignore[arg-type]
        transaction_count=len(tx_slice),
        created_at=cp_time,
    )
    signed = signing_service.sign_payload(payload)
    return ProofCheckpoint(
        id=uuid4(),
        wallet_id=wallet_id,
        sequence_number=sequence_number,
        first_transaction_id=tx_slice[0].id,
        last_transaction_id=tx_slice[-1].id,
        first_transaction_hash=tx_slice[0].transaction_hash,  # type: ignore[arg-type]
        last_transaction_hash=tx_slice[-1].transaction_hash,  # type: ignore[arg-type]
        transaction_count=len(tx_slice),
        canonical_payload=signed.canonical_payload,
        payload_hash=signed.payload_hash,
        signature=signed.signature,
        public_key=signed.public_key,
        key_id=signed.key_id,
        signing_algorithm="Ed25519",
        created_at=cp_time,
    )


@pytest.fixture
def verification_api_setup():
    user_id = uuid4()
    wallet_id = uuid4()
    user = User(id=user_id, email="verify-user@example.com", password_hash="hash")
    wallet = Wallet(
        id=wallet_id,
        user_id=user_id,
        balance=Decimal("3000.00000000"),
        currency="USD",
    )

    mock_db = MagicMock()
    mock_db.commit = AsyncMock()
    mock_db.rollback = AsyncMock()

    mock_wallet_repo = MagicMock()
    mock_wallet_repo.get_wallet_by_user_id = AsyncMock(return_value=wallet)

    mock_verification_service = MagicMock()
    mock_verification_service.verify_trade = AsyncMock()
    mock_verification_service.verify_ledger = AsyncMock()

    async def override_get_db():
        yield mock_db

    async def override_current_user():
        return user

    with _override_dependencies(
        {
            get_db: override_get_db,
            get_current_user: override_current_user,
            get_wallet_repository: lambda: mock_wallet_repo,
            get_proof_verification_service: lambda: mock_verification_service,
        }
    ):
        yield {
            "user": user,
            "wallet": wallet,
            "mock_db": mock_db,
            "mock_wallet_repo": mock_wallet_repo,
            "mock_verification_service": mock_verification_service,
        }


@pytest.mark.asyncio
async def test_verify_trade_endpoint_success_and_readonly(verification_api_setup):
    setup = verification_api_setup
    tx_id = uuid4()
    wallet_id = setup["wallet"].id
    setup["mock_verification_service"].verify_trade.return_value = TradeVerificationResponse(
        transaction_id=tx_id,
        wallet_id=wallet_id,
        is_valid=True,
        hash_valid=True,
        chain_link_valid=True,
        chronological_order_valid=True,
        expected_hash="a" * 64,
        actual_hash="a" * 64,
        previous_hash="0" * 64,
        checkpoint_id=None,
        checkpoint_sequence_number=None,
        checkpoint_valid=None,
        findings=[],
        reason=None,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/proof/trades/{tx_id}/verify",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["transaction_id"] == str(tx_id)
    assert body["wallet_id"] == str(wallet_id)
    assert body["is_valid"] is True
    assert body["findings"] == []
    setup["mock_verification_service"].verify_trade.assert_awaited_once_with(
        transaction_id=tx_id,
        wallet_id=wallet_id,
        session=setup["mock_db"],
    )
    setup["mock_db"].commit.assert_not_awaited()
    setup["mock_db"].rollback.assert_not_awaited()


@pytest.mark.asyncio
async def test_verify_trade_and_ledger_reject_unauthenticated_requests():
    tx_id = uuid4()
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        trade_missing = await client.get(f"/api/v1/proof/trades/{tx_id}/verify")
        trade_invalid = await client.get(
            f"/api/v1/proof/trades/{tx_id}/verify",
            headers={"Authorization": "Bearer bad-token"},
        )
        ledger_missing = await client.get("/api/v1/proof/ledger/verify")
        ledger_invalid = await client.get(
            "/api/v1/proof/ledger/verify",
            headers={"Authorization": "Bearer bad-token"},
        )

    assert trade_missing.status_code == 401
    assert trade_invalid.status_code == 401
    assert ledger_missing.status_code == 401
    assert ledger_invalid.status_code == 401


@pytest.mark.asyncio
async def test_verify_trade_missing_wallet_and_cross_user_tx_return_identical_404(
    verification_api_setup,
):
    setup = verification_api_setup
    foreign_tx_id = uuid4()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        # Case 1: Transaction belongs to another wallet (service raises TransactionNotFoundError)
        setup["mock_verification_service"].verify_trade.side_effect = TransactionNotFoundError(
            foreign_tx_id
        )
        cross_user_resp = await client.get(
            f"/api/v1/proof/trades/{foreign_tx_id}/verify",
            headers={"Authorization": "Bearer valid-test-token"},
        )

        # Case 2: Caller has no wallet
        setup["mock_wallet_repo"].get_wallet_by_user_id.return_value = None
        no_wallet_resp = await client.get(
            f"/api/v1/proof/trades/{uuid4()}/verify",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert cross_user_resp.status_code == 404
    assert no_wallet_resp.status_code == 404
    assert cross_user_resp.json() == no_wallet_resp.json() == {
        "detail": "Transaction not found."
    }
    setup["mock_db"].commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_verify_ledger_missing_and_cross_user_wallet_return_identical_404(
    verification_api_setup,
):
    setup = verification_api_setup
    other_wallet_id = uuid4()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        cross_user_resp = await client.get(
            "/api/v1/proof/ledger/verify",
            params={"wallet_id": str(other_wallet_id)},
            headers={"Authorization": "Bearer valid-test-token"},
        )

        setup["mock_wallet_repo"].get_wallet_by_user_id.return_value = None
        no_wallet_resp = await client.get(
            "/api/v1/proof/ledger/verify",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert cross_user_resp.status_code == 404
    assert no_wallet_resp.status_code == 404
    assert cross_user_resp.json() == no_wallet_resp.json() == {
        "detail": "Wallet not found."
    }
    setup["mock_verification_service"].verify_ledger.assert_not_awaited()
    setup["mock_db"].commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_detail", "forbidden"),
    [
        (
            ProofSigningConfigurationError("secret key value leaked"),
            503,
            "Proof-of-Trade signing service is unavailable.",
            "secret key value leaked",
        ),
        (
            RuntimeError("sql internal failure"),
            500,
            "Unable to verify trade record.",
            "sql internal failure",
        ),
    ],
)
async def test_verify_trade_failure_handling_sanitized(
    verification_api_setup,
    exc,
    expected_status,
    expected_detail,
    forbidden,
):
    setup = verification_api_setup
    setup["mock_verification_service"].verify_trade.side_effect = exc

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/proof/trades/{uuid4()}/verify",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == expected_status
    assert response.json()["detail"] == expected_detail
    assert forbidden not in response.text
    setup["mock_db"].commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_verify_ledger_failure_handling_sanitized(verification_api_setup):
    setup = verification_api_setup
    setup["mock_verification_service"].verify_ledger.side_effect = RuntimeError(
        "internal postgresql traceback"
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            "/api/v1/proof/ledger/verify",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 500
    assert response.json()["detail"] == "Unable to verify wallet ledger."
    assert "internal postgresql traceback" not in response.text

    setup["mock_wallet_repo"].get_wallet_by_user_id.side_effect = RuntimeError(
        "wallet repo internal secret"
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        repo_err = await client.get(
            "/api/v1/proof/ledger/verify",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert repo_err.status_code == 500
    assert repo_err.json()["detail"] == "Unable to verify wallet ledger."
    assert "wallet repo internal secret" not in repo_err.text


@pytest.mark.asyncio
async def test_verify_ledger_endpoint_success_with_explicit_wallet_id(
    verification_api_setup,
):
    setup = verification_api_setup
    wallet_id = setup["wallet"].id
    setup["mock_verification_service"].verify_ledger.return_value = LedgerVerificationResponse(
        wallet_id=wallet_id,
        is_valid=True,
        ledger_chain_valid=True,
        checkpoints_valid=True,
        transactions_checked=4,
        checkpoints_checked=1,
        latest_checkpoint_sequence=1,
        findings=[],
        reason=None,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            "/api/v1/proof/ledger/verify",
            params={"wallet_id": str(wallet_id)},
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 200
    assert response.json()["is_valid"] is True
    assert response.json()["transactions_checked"] == 4
    assert response.json()["checkpoints_checked"] == 1
    setup["mock_db"].commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_verification_service_through_api_detects_tampering():
    user_id = uuid4()
    wallet_id = uuid4()
    user = User(id=user_id, email="e2e-verify@example.com", password_hash="hash")
    wallet = Wallet(
        id=wallet_id,
        user_id=user_id,
        balance=Decimal("4000.00000000"),
        currency="USD",
    )
    signing = _make_signing_service()
    txs = _build_verified_chain(wallet_id, 3)
    cp1 = _build_checkpoint(
        wallet_id=wallet_id,
        sequence_number=1,
        tx_slice=txs,
        signing_service=signing,
    )

    mock_db = MagicMock()
    mock_db.commit = AsyncMock()
    mock_db.rollback = AsyncMock()

    wallet_repo = MagicMock()
    wallet_repo.get_wallet_by_user_id = AsyncMock(return_value=wallet)

    trading_repo = MagicMock()
    trading_repo.get_transactions_for_wallet = AsyncMock(return_value=txs)

    checkpoint_repo = MagicMock()
    checkpoint_repo.list_for_wallet = AsyncMock(return_value=[cp1])

    real_verification_service = ProofVerificationService(
        trading_repo=trading_repo,
        checkpoint_repo=checkpoint_repo,
        signing_service=signing,
    )

    async def override_get_db():
        yield mock_db

    async def override_current_user():
        return user

    with _override_dependencies(
        {
            get_db: override_get_db,
            get_current_user: override_current_user,
            get_wallet_repository: lambda: wallet_repo,
            get_proof_verification_service: lambda: real_verification_service,
        }
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            # 1. Valid trade & valid ledger
            ok_trade = await client.get(
                f"/api/v1/proof/trades/{txs[1].id}/verify",
                headers={"Authorization": "Bearer valid-test-token"},
            )
            ok_ledger = await client.get(
                "/api/v1/proof/ledger/verify",
                headers={"Authorization": "Bearer valid-test-token"},
            )
            assert ok_trade.status_code == 200
            assert ok_trade.json()["is_valid"] is True
            assert ok_ledger.status_code == 200
            assert ok_ledger.json()["is_valid"] is True

            # 2. Tamper trade quantity -> both trade and ledger report MODIFIED_RECORD
            orig_qty = txs[1].quantity
            txs[1].quantity = Decimal("99.00000000")
            tampered_trade = await client.get(
                f"/api/v1/proof/trades/{txs[1].id}/verify",
                headers={"Authorization": "Bearer valid-test-token"},
            )
            tampered_ledger = await client.get(
                "/api/v1/proof/ledger/verify",
                headers={"Authorization": "Bearer valid-test-token"},
            )
            assert tampered_trade.status_code == 200
            assert tampered_trade.json()["is_valid"] is False
            assert tampered_trade.json()["hash_valid"] is False
            assert any(
                f["code"] == "MODIFIED_RECORD" and f["transaction_id"] == str(txs[1].id)
                for f in tampered_trade.json()["findings"]
            )
            assert tampered_ledger.status_code == 200
            assert tampered_ledger.json()["is_valid"] is False
            assert tampered_ledger.json()["ledger_chain_valid"] is False
            txs[1].quantity = orig_qty

            # 3. Corrupt checkpoint signature -> detected as INVALID_SIGNATURE
            cp1.signature = ("0" if cp1.signature[0] != "0" else "1") + cp1.signature[1:]
            bad_cp_ledger = await client.get(
                "/api/v1/proof/ledger/verify",
                headers={"Authorization": "Bearer valid-test-token"},
            )
            assert bad_cp_ledger.status_code == 200
            assert bad_cp_ledger.json()["is_valid"] is False
            assert bad_cp_ledger.json()["checkpoints_valid"] is False
            assert any(
                f["code"] == "INVALID_SIGNATURE" and f["checkpoint_id"] == str(cp1.id)
                for f in bad_cp_ledger.json()["findings"]
            )

        mock_db.commit.assert_not_awaited()
        mock_db.rollback.assert_not_awaited()
