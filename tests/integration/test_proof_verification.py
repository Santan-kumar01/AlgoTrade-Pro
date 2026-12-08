from decimal import Decimal
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest
from sqlalchemy import select, update

from src.core.config import Settings
from src.core.exceptions import TransactionNotFoundError
from src.models import ProofCheckpoint, Transaction, Wallet
from src.repositories.trading_repository import TradingRepository
from src.services.proof_checkpoint_service import ProofCheckpointService
from src.services.proof_signing_service import ProofSigningService
from src.services.proof_verification_service import ProofVerificationService
from src.services.trading_service import TradingService


def _make_signing_service() -> ProofSigningService:
    private_key = Ed25519PrivateKey.generate()
    priv_hex = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    ).hex()
    test_settings = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://user:pass@localhost:5432/algotrade",
        secret_key="integration-test-secret",
        proof_signing_private_key=priv_hex,
    )
    return ProofSigningService(test_settings)


@pytest.mark.asyncio
async def test_postgres_trade_and_ledger_verification_readonly_and_tamper_detection(
    db_session_factory,
    trading_user,
    trading_asset,
):
    """Verify real BUY/SELL trades, sequential checkpoints, tamper detection, and read-only safety."""
    user, wallet = trading_user
    signing_service = _make_signing_service()
    trading_service = TradingService()
    checkpoint_service = ProofCheckpointService(signing_service=signing_service)
    verification_service = ProofVerificationService(signing_service=signing_service)
    trading_repo = TradingRepository()

    # 1. Execute real BUY and SELL trades against PostgreSQL
    async with db_session_factory() as session:
        buy_tx = await trading_service.execute_buy(
            user_id=user.id,
            asset_id=trading_asset.id,
            quantity=Decimal("4.00000000"),
            price=Decimal("100.00000000"),
            session=session,
        )
        sell_tx = await trading_service.execute_sell(
            user_id=user.id,
            asset_id=trading_asset.id,
            quantity=Decimal("1.50000000"),
            price=Decimal("120.00000000"),
            session=session,
        )
        buy_tx_id = buy_tx.id
        sell_tx_id = sell_tx.id

    # 2. Generate checkpoint covering persisted hash-chained transactions
    async with db_session_factory() as session:
        cp1 = await checkpoint_service.generate_checkpoint(
            wallet_id=wallet.id,
            session=session,
        )
        await session.commit()
        cp1_id = cp1.id

    # Snapshot expected balance, holdings, and transaction count
    async with db_session_factory() as session:
        wallet_before = await session.get(Wallet, wallet.id)
        assert wallet_before is not None
        balance_before = wallet_before.balance
        holdings_before = await trading_repo.get_all_net_holdings(wallet.id, session)
        tx_count_before = len(
            await trading_repo.get_transactions_for_wallet(wallet.id, session)
        )

    # 3. Verify individual trade & full ledger (must be valid and non-mutating)
    async with db_session_factory() as session:
        buy_verify = await verification_service.verify_trade(
            transaction_id=buy_tx_id,
            wallet_id=wallet.id,
            session=session,
        )
        sell_verify = await verification_service.verify_trade(
            transaction_id=sell_tx_id,
            wallet_id=wallet.id,
            session=session,
        )
        ledger_verify = await verification_service.verify_ledger(
            wallet_id=wallet.id,
            session=session,
        )

        assert buy_verify.is_valid is True
        assert buy_verify.checkpoint_id == cp1_id
        assert buy_verify.checkpoint_valid is True
        assert sell_verify.is_valid is True
        assert ledger_verify.is_valid is True
        assert ledger_verify.transactions_checked == 2
        assert ledger_verify.checkpoints_checked == 1
        assert ledger_verify.findings == []

        # Cross-wallet access check
        with pytest.raises(TransactionNotFoundError):
            await verification_service.verify_trade(
                transaction_id=buy_tx_id,
                wallet_id=uuid4(),
                session=session,
            )

    # Confirm verification did not mutate wallet balance, holdings, or transactions
    async with db_session_factory() as session:
        wallet_after = await session.get(Wallet, wallet.id)
        assert wallet_after is not None
        assert wallet_after.balance == balance_before
        assert await trading_repo.get_all_net_holdings(wallet.id, session) == holdings_before
        assert (
            len(await trading_repo.get_transactions_for_wallet(wallet.id, session))
            == tx_count_before
        )

    # 4. Tamper with persisted checkpoint signature in PostgreSQL -> verify detection
    async with db_session_factory() as session:
        saved_cp = await session.scalar(
            select(ProofCheckpoint).where(ProofCheckpoint.id == cp1_id)
        )
        assert saved_cp is not None
        tampered_sig = ("0" if saved_cp.signature[0] != "0" else "1") + saved_cp.signature[1:]
        await session.execute(
            update(ProofCheckpoint)
            .where(ProofCheckpoint.id == cp1_id)
            .values(signature=tampered_sig)
        )
        await session.commit()

    async with db_session_factory() as session:
        tampered_ledger = await verification_service.verify_ledger(
            wallet_id=wallet.id,
            session=session,
        )
        tampered_trade = await verification_service.verify_trade(
            transaction_id=buy_tx_id,
            wallet_id=wallet.id,
            session=session,
        )
        assert tampered_ledger.is_valid is False
        assert tampered_ledger.checkpoints_valid is False
        assert any(
            f.code == "INVALID_SIGNATURE" and f.checkpoint_id == cp1_id
            for f in tampered_ledger.findings
        )
        assert tampered_trade.is_valid is False
        assert tampered_trade.checkpoint_valid is False
