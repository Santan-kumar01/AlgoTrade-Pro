from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import IntegrityError

from src.api.deps import get_current_user
from src.api.proof import (
    get_proof_checkpoint_repository,
    get_proof_checkpoint_service,
    get_wallet_repository,
)
from src.core.config import Settings
from src.core.database import get_db
from src.core.exceptions import (
    CheckpointIntegrityError,
    DuplicateCheckpointError,
    EmptyCheckpointRangeError,
    InvalidCheckpointSequenceError,
    ProofOfTradeError,
    ProofSignatureVerificationError,
    ProofSigningConfigurationError,
)
from src.main import app
from src.models import ProofCheckpoint, Transaction, User, Wallet
from src.schemas import ProofCheckpointVerificationResponse
from src.services.ledger_integrity_service import GENESIS_HASH, LedgerIntegrityService
from src.services.proof_checkpoint_service import ProofCheckpointService
from src.services.proof_signing_service import ProofSigningService


def _make_signing_service() -> tuple[ProofSigningService, str]:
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
    return ProofSigningService(settings), priv_hex


def _build_verified_chain(wallet_id: UUID, count: int) -> list[Transaction]:
    base_time = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)
    asset_id = uuid4()
    prev_hash = GENESIS_HASH
    txs: list[Transaction] = []

    for idx in range(count):
        tx = Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_id,
            transaction_type="BUY" if idx % 2 == 0 else "SELL",
            quantity=Decimal("1.00000000"),
            price=Decimal("100.00"),
            total_amount=Decimal("100.00"),
            idempotency_key=f"api-idem-{idx}",
            created_at=base_time + timedelta(seconds=idx),
        )
        LedgerIntegrityService.prepare_transaction(tx, prev_hash)
        prev_hash = tx.transaction_hash  # type: ignore[assignment]
        txs.append(tx)

    assert LedgerIntegrityService.verify_chain(txs)
    return txs


def _make_checkpoint(wallet_id: UUID, *, sequence_number: int = 1) -> ProofCheckpoint:
    return ProofCheckpoint(
        id=uuid4(),
        wallet_id=wallet_id,
        sequence_number=sequence_number,
        first_transaction_id=uuid4(),
        last_transaction_id=uuid4(),
        first_transaction_hash="a" * 64,
        last_transaction_hash="b" * 64,
        transaction_count=3,
        canonical_payload='{"sequence_number":1}',
        payload_hash="c" * 64,
        signature="d" * 128,
        public_key="e" * 64,
        key_id="ed25519:1234567890abcdef",
        signing_algorithm="Ed25519",
        created_at=datetime(2026, 12, 4, 10, 5, 0, tzinfo=timezone.utc),
    )


@contextmanager
def _override_dependencies(overrides: dict):
    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides.update(overrides)
    try:
        yield
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)


@pytest.fixture
def proof_api_setup():
    user_id = uuid4()
    wallet_id = uuid4()

    user = User(
        id=user_id,
        email="proof-user@example.com",
        password_hash="argon2-hash",
    )
    wallet = Wallet(
        id=wallet_id,
        user_id=user_id,
        balance=Decimal("5000.00000000"),
        currency="USD",
    )

    mock_db = MagicMock()
    mock_db.commit = AsyncMock()
    mock_db.rollback = AsyncMock()

    mock_wallet_repo = MagicMock()
    mock_wallet_repo.get_wallet_by_user_id = AsyncMock(return_value=wallet)

    mock_checkpoint_repo = MagicMock()
    mock_checkpoint_repo.get_by_id = AsyncMock(return_value=None)

    mock_service = MagicMock()
    mock_service.generate_checkpoint = AsyncMock()
    mock_service.verify_checkpoint = AsyncMock()

    async def override_get_db():
        yield mock_db

    async def override_current_user():
        return user

    overrides = {
        get_db: override_get_db,
        get_current_user: override_current_user,
        get_wallet_repository: lambda: mock_wallet_repo,
        get_proof_checkpoint_repository: lambda: mock_checkpoint_repo,
        get_proof_checkpoint_service: lambda: mock_service,
    }

    with _override_dependencies(overrides):
        yield {
            "user": user,
            "wallet": wallet,
            "mock_db": mock_db,
            "mock_wallet_repo": mock_wallet_repo,
            "mock_checkpoint_repo": mock_checkpoint_repo,
            "mock_service": mock_service,
        }


@pytest.mark.asyncio
async def test_generate_checkpoint_success_commits_and_serializes(proof_api_setup):
    setup = proof_api_setup
    wallet_id = setup["wallet"].id
    checkpoint = _make_checkpoint(wallet_id, sequence_number=2)
    setup["mock_service"].generate_checkpoint.return_value = checkpoint

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/v1/proof/checkpoints",
            json={"wallet_id": str(wallet_id), "sequence_number": 2},
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 201
    data = response.json()
    assert data["id"] == str(checkpoint.id)
    assert data["wallet_id"] == str(wallet_id)
    assert data["sequence_number"] == 2
    assert data["first_transaction_id"] == str(checkpoint.first_transaction_id)
    assert data["last_transaction_id"] == str(checkpoint.last_transaction_id)
    assert data["first_transaction_hash"] == checkpoint.first_transaction_hash
    assert data["last_transaction_hash"] == checkpoint.last_transaction_hash
    assert data["transaction_count"] == 3
    assert data["canonical_payload"] == checkpoint.canonical_payload
    assert data["payload_hash"] == checkpoint.payload_hash
    assert data["signature"] == checkpoint.signature
    assert data["public_key"] == checkpoint.public_key
    assert data["key_id"] == checkpoint.key_id
    assert data["signing_algorithm"] == "Ed25519"
    assert "private" not in response.text.lower()

    setup["mock_wallet_repo"].get_wallet_by_user_id.assert_awaited_once_with(
        setup["user"].id,
        setup["mock_db"],
    )
    setup["mock_service"].generate_checkpoint.assert_awaited_once_with(
        wallet_id=wallet_id,
        sequence_number=2,
        session=setup["mock_db"],
    )
    setup["mock_db"].commit.assert_awaited_once()
    setup["mock_db"].rollback.assert_not_awaited()


@pytest.mark.asyncio
async def test_generate_checkpoint_rejects_unauthenticated_requests():
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        missing_auth = await client.post(
            "/api/v1/proof/checkpoints",
            json={"wallet_id": str(uuid4())},
        )
        invalid_auth = await client.post(
            "/api/v1/proof/checkpoints",
            json={"wallet_id": str(uuid4())},
            headers={"Authorization": "Bearer invalid.token.value"},
        )

    assert missing_auth.status_code == 401
    assert invalid_auth.status_code == 401


@pytest.mark.asyncio
async def test_generate_checkpoint_nonexistent_and_cross_user_wallet_return_identical_404(
    proof_api_setup,
):
    setup = proof_api_setup
    other_wallet_id = uuid4()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        cross_user_resp = await client.post(
            "/api/v1/proof/checkpoints",
            json={"wallet_id": str(other_wallet_id)},
            headers={"Authorization": "Bearer valid-test-token"},
        )

        setup["mock_wallet_repo"].get_wallet_by_user_id.return_value = None
        missing_wallet_resp = await client.post(
            "/api/v1/proof/checkpoints",
            json={"wallet_id": str(uuid4())},
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert cross_user_resp.status_code == 404
    assert missing_wallet_resp.status_code == 404
    assert cross_user_resp.json() == missing_wallet_resp.json() == {
        "detail": "Wallet not found."
    }
    setup["mock_service"].generate_checkpoint.assert_not_awaited()
    setup["mock_db"].commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_detail"),
    [
        (
            EmptyCheckpointRangeError("No new verified transactions are available to checkpoint."),
            400,
            "No new verified transactions are available to checkpoint.",
        ),
        (
            InvalidCheckpointSequenceError("Expected sequential checkpoint 2, got 5."),
            400,
            "Expected sequential checkpoint 2, got 5.",
        ),
        (
            DuplicateCheckpointError("Checkpoint sequence 1 already exists."),
            409,
            "Checkpoint sequence 1 already exists.",
        ),
        (
            CheckpointIntegrityError("Wallet transaction hash chain verification failed."),
            409,
            "Wallet transaction hash chain verification failed.",
        ),
        (
            IntegrityError("INSERT INTO proof_checkpoints", {}, Exception("uq_wallet_seq")),
            409,
            "A checkpoint already exists for this wallet and sequence number.",
        ),
        (
            ProofSigningConfigurationError("PROOF_SIGNING_PRIVATE_KEY raw secret leaked here"),
            503,
            "Proof-of-Trade signing service is unavailable.",
        ),
        (
            RuntimeError("unexpected internal database driver failure"),
            500,
            "Unable to generate Proof-of-Trade checkpoint.",
        ),
    ],
)
async def test_generate_checkpoint_error_mapping_and_rollback(
    proof_api_setup,
    exc,
    expected_status,
    expected_detail,
):
    setup = proof_api_setup
    setup["mock_service"].generate_checkpoint.side_effect = exc

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/v1/proof/checkpoints",
            json={"wallet_id": str(setup["wallet"].id)},
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == expected_status
    assert response.json()["detail"] == expected_detail
    assert "raw secret leaked" not in response.text
    assert "unexpected internal database" not in response.text
    setup["mock_db"].commit.assert_not_awaited()
    setup["mock_db"].rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_generate_checkpoint_rejects_nonpositive_sequence_with_422(proof_api_setup):
    setup = proof_api_setup
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/v1/proof/checkpoints",
            json={"wallet_id": str(setup["wallet"].id), "sequence_number": 0},
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 422
    setup["mock_service"].generate_checkpoint.assert_not_awaited()


@pytest.mark.asyncio
async def test_generate_checkpoint_wallet_lookup_failure_rolls_back_and_returns_sanitized_500(
    proof_api_setup,
):
    setup = proof_api_setup
    setup["mock_wallet_repo"].get_wallet_by_user_id.side_effect = RuntimeError(
        "postgresql+asyncpg://secret-dsn-leaked"
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/v1/proof/checkpoints",
            json={"wallet_id": str(setup["wallet"].id)},
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 500
    assert response.json()["detail"] == "Unable to generate Proof-of-Trade checkpoint."
    assert "secret-dsn-leaked" not in response.text
    setup["mock_service"].generate_checkpoint.assert_not_awaited()
    setup["mock_db"].commit.assert_not_awaited()
    setup["mock_db"].rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_verify_checkpoint_success_and_readonly(proof_api_setup):
    setup = proof_api_setup
    wallet_id = setup["wallet"].id
    checkpoint = _make_checkpoint(wallet_id, sequence_number=1)
    setup["mock_checkpoint_repo"].get_by_id.return_value = checkpoint
    setup["mock_service"].verify_checkpoint.return_value = (
        ProofCheckpointVerificationResponse(
            checkpoint_id=checkpoint.id,
            wallet_id=wallet_id,
            sequence_number=1,
            is_valid=True,
            signature_valid=True,
            payload_hash_valid=True,
            ledger_chain_valid=True,
            reason=None,
        )
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/proof/checkpoints/{checkpoint.id}/verify",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 200
    assert response.json() == {
        "checkpoint_id": str(checkpoint.id),
        "wallet_id": str(wallet_id),
        "sequence_number": 1,
        "is_valid": True,
        "signature_valid": True,
        "payload_hash_valid": True,
        "ledger_chain_valid": True,
        "reason": None,
    }
    setup["mock_service"].verify_checkpoint.assert_awaited_once_with(
        checkpoint_id=checkpoint.id,
        session=setup["mock_db"],
        verify_ledger=True,
    )
    setup["mock_db"].commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_verify_checkpoint_rejects_unauthenticated_requests():
    checkpoint_id = uuid4()
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        missing_auth = await client.get(
            f"/api/v1/proof/checkpoints/{checkpoint_id}/verify",
        )
        invalid_auth = await client.get(
            f"/api/v1/proof/checkpoints/{checkpoint_id}/verify",
            headers={"Authorization": "Bearer invalid.token.value"},
        )

    assert missing_auth.status_code == 401
    assert invalid_auth.status_code == 401


@pytest.mark.asyncio
async def test_verify_checkpoint_nonexistent_and_cross_user_return_identical_404(
    proof_api_setup,
):
    setup = proof_api_setup
    other_wallet_checkpoint = _make_checkpoint(uuid4(), sequence_number=1)

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        # Case 1: Checkpoint does not exist
        setup["mock_checkpoint_repo"].get_by_id.return_value = None
        missing_resp = await client.get(
            f"/api/v1/proof/checkpoints/{uuid4()}/verify",
            headers={"Authorization": "Bearer valid-test-token"},
        )

        # Case 2: Checkpoint belongs to another user's wallet
        setup["mock_checkpoint_repo"].get_by_id.return_value = other_wallet_checkpoint
        cross_user_resp = await client.get(
            f"/api/v1/proof/checkpoints/{other_wallet_checkpoint.id}/verify",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert missing_resp.status_code == 404
    assert cross_user_resp.status_code == 404
    assert missing_resp.json() == cross_user_resp.json() == {
        "detail": "Checkpoint not found."
    }
    setup["mock_service"].verify_checkpoint.assert_not_awaited()
    setup["mock_db"].commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_detail", "forbidden_substring"),
    [
        (
            ProofSigningConfigurationError("PROOF_SIGNING_PRIVATE_KEY raw secret leaked here"),
            503,
            "Proof-of-Trade signing service is unavailable.",
            "raw secret leaked",
        ),
        (
            ProofOfTradeError("Checkpoint private id leaked", error_code="CHECKPOINT_NOT_FOUND"),
            404,
            "Checkpoint not found.",
            "private id leaked",
        ),
        (
            ProofOfTradeError("unexpected internal proof engine state", error_code="INTERNAL_PROOF_ERROR"),
            500,
            "Unable to verify Proof-of-Trade checkpoint.",
            "unexpected internal proof engine state",
        ),
        (
            ProofSignatureVerificationError("internal crypto implementation detail"),
            500,
            "Unable to verify Proof-of-Trade checkpoint.",
            "internal crypto implementation detail",
        ),
        (
            RuntimeError("db timeout secret"),
            500,
            "Unable to verify Proof-of-Trade checkpoint.",
            "db timeout secret",
        ),
    ],
)
async def test_verify_checkpoint_exception_mapping_never_leaks_internal_details(
    proof_api_setup,
    exc,
    expected_status,
    expected_detail,
    forbidden_substring,
):
    setup = proof_api_setup
    checkpoint = _make_checkpoint(setup["wallet"].id, sequence_number=1)
    setup["mock_checkpoint_repo"].get_by_id.return_value = checkpoint
    setup["mock_service"].verify_checkpoint.side_effect = exc

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/proof/checkpoints/{checkpoint.id}/verify",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == expected_status
    assert response.json()["detail"] == expected_detail
    assert forbidden_substring not in response.text
    setup["mock_db"].commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_verify_checkpoint_repository_lookup_failure_returns_sanitized_500(
    proof_api_setup,
):
    setup = proof_api_setup
    setup["mock_checkpoint_repo"].get_by_id.side_effect = RuntimeError(
        "SELECT proof_checkpoints internal SQL leaked"
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/proof/checkpoints/{uuid4()}/verify",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 500
    assert response.json()["detail"] == "Unable to verify Proof-of-Trade checkpoint."
    assert "internal SQL leaked" not in response.text
    setup["mock_service"].verify_checkpoint.assert_not_awaited()
    setup["mock_db"].commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_service_end_to_end_generation_and_tamper_verification():
    """Exercise full FastAPI -> ProofCheckpointService -> ProofSigningService flow."""
    user_id = uuid4()
    wallet_id = uuid4()
    user = User(id=user_id, email="real-proof@example.com", password_hash="hash")
    wallet = Wallet(
        id=wallet_id,
        user_id=user_id,
        balance=Decimal("2000.00"),
        currency="USD",
    )
    txs = _build_verified_chain(wallet_id, 3)
    signing_service, priv_hex = _make_signing_service()

    stored: dict[UUID, ProofCheckpoint] = {}

    mock_db = MagicMock()
    mock_db.commit = AsyncMock()
    mock_db.rollback = AsyncMock()

    wallet_repo = MagicMock()
    wallet_repo.get_wallet_by_user_id = AsyncMock(return_value=wallet)
    wallet_repo.get_wallet_for_update = AsyncMock(return_value=wallet)

    checkpoint_repo = MagicMock()
    checkpoint_repo.get_latest_for_wallet = AsyncMock(return_value=None)
    checkpoint_repo.get_by_wallet_and_sequence = AsyncMock(return_value=None)

    async def save_cp(cp: ProofCheckpoint, _sess):
        stored[cp.id] = cp
        return cp

    checkpoint_repo.create = AsyncMock(side_effect=save_cp)
    checkpoint_repo.get_by_id = AsyncMock(side_effect=lambda cid, _sess: stored.get(cid))

    trading_repo = MagicMock()
    trading_repo.get_transactions_for_wallet = AsyncMock(return_value=txs)

    real_service = ProofCheckpointService(
        checkpoint_repo=checkpoint_repo,
        trading_repo=trading_repo,
        wallet_repo=wallet_repo,
        signing_service=signing_service,
    )

    async def override_get_db():
        yield mock_db

    async def override_current_user():
        return user

    overrides = {
        get_db: override_get_db,
        get_current_user: override_current_user,
        get_wallet_repository: lambda: wallet_repo,
        get_proof_checkpoint_repository: lambda: checkpoint_repo,
        get_proof_checkpoint_service: lambda: real_service,
    }

    with _override_dependencies(overrides):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            # 1. Generate valid checkpoint
            gen_resp = await client.post(
                "/api/v1/proof/checkpoints",
                json={"wallet_id": str(wallet_id)},
                headers={"Authorization": "Bearer valid-test-token"},
            )
            assert gen_resp.status_code == 201
            assert priv_hex not in gen_resp.text
            cp_id = UUID(gen_resp.json()["id"])

            # 2. Valid verification
            valid_resp = await client.get(
                f"/api/v1/proof/checkpoints/{cp_id}/verify",
                headers={"Authorization": "Bearer valid-test-token"},
            )
            assert valid_resp.status_code == 200
            assert valid_resp.json()["is_valid"] is True
            assert valid_resp.json()["signature_valid"] is True
            assert valid_resp.json()["payload_hash_valid"] is True
            assert valid_resp.json()["ledger_chain_valid"] is True

            # 3. Invalid payload hash detected
            cp = stored[cp_id]
            orig_payload_hash = cp.payload_hash
            cp.payload_hash = ("0" if orig_payload_hash[0] != "0" else "1") + orig_payload_hash[1:]
            bad_hash_resp = await client.get(
                f"/api/v1/proof/checkpoints/{cp_id}/verify",
                headers={"Authorization": "Bearer valid-test-token"},
            )
            assert bad_hash_resp.status_code == 200
            assert bad_hash_resp.json()["is_valid"] is False
            assert bad_hash_resp.json()["payload_hash_valid"] is False
            assert bad_hash_resp.json()["signature_valid"] is False
            cp.payload_hash = orig_payload_hash

            # 4. Invalid signature detected
            orig_sig = cp.signature
            cp.signature = ("0" if orig_sig[0] != "0" else "1") + orig_sig[1:]
            bad_sig_resp = await client.get(
                f"/api/v1/proof/checkpoints/{cp_id}/verify",
                headers={"Authorization": "Bearer valid-test-token"},
            )
            assert bad_sig_resp.status_code == 200
            assert bad_sig_resp.json()["is_valid"] is False
            assert bad_sig_resp.json()["payload_hash_valid"] is True
            assert bad_sig_resp.json()["signature_valid"] is False
            cp.signature = orig_sig

            # 5. Tampered canonical payload detected
            orig_canonical = cp.canonical_payload
            cp.canonical_payload = orig_canonical.replace(
                '"transaction_count":3',
                '"transaction_count":99',
            )
            tampered_payload_resp = await client.get(
                f"/api/v1/proof/checkpoints/{cp_id}/verify",
                headers={"Authorization": "Bearer valid-test-token"},
            )
            assert tampered_payload_resp.status_code == 200
            assert tampered_payload_resp.json()["is_valid"] is False
            assert tampered_payload_resp.json()["payload_hash_valid"] is False
            assert tampered_payload_resp.json()["signature_valid"] is False
            cp.canonical_payload = orig_canonical

            # 6. Invalid ledger chain / tampered transaction range detected
            txs[1].price = Decimal("999.00")
            bad_ledger_resp = await client.get(
                f"/api/v1/proof/checkpoints/{cp_id}/verify",
                headers={"Authorization": "Bearer valid-test-token"},
            )
            assert bad_ledger_resp.status_code == 200
            assert bad_ledger_resp.json()["is_valid"] is False
            assert bad_ledger_resp.json()["signature_valid"] is True
            assert bad_ledger_resp.json()["payload_hash_valid"] is True
            assert bad_ledger_resp.json()["ledger_chain_valid"] is False

        # Commit happened once on POST, never on GET verify calls
        mock_db.commit.assert_awaited_once()
