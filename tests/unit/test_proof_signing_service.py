from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
import pytest

from src.core.config import Settings
from src.core.exceptions import (
    ProofSignatureVerificationError,
    ProofSigningConfigurationError,
)
from src.schemas.proof import CheckpointPayload, ProofCheckpointResponse
from src.services.proof_signing_service import ProofSigningService


def _build_settings(
    *,
    private_key: str | None = None,
    public_key: str | None = None,
    key_id: str | None = None,
) -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://user:pass@localhost:5432/algotrade",
        secret_key="unit-test-secret",
        proof_signing_private_key=private_key,
        proof_signing_public_key=public_key,
        proof_signing_key_id=key_id,
    )


def _generate_ed25519_hex_pair() -> tuple[str, str]:
    private_key = Ed25519PrivateKey.generate()
    private_hex = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    ).hex()
    public_hex = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    ).hex()
    return private_hex, public_hex


def _generate_ed25519_pem_pair() -> tuple[str, str]:
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return private_pem, public_pem


def _sample_payload() -> CheckpointPayload:
    return CheckpointPayload(
        wallet_id=UUID("11111111-1111-1111-1111-111111111111"),
        sequence_number=1,
        first_transaction_id=UUID("22222222-2222-2222-2222-222222222222"),
        last_transaction_id=UUID("33333333-3333-3333-3333-333333333333"),
        first_transaction_hash="a" * 64,
        last_transaction_hash="b" * 64,
        transaction_count=3,
        created_at=datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc),
    )


def test_canonical_serialization_determinism_across_key_order_and_timezone() -> None:
    wallet_id = UUID("11111111-1111-1111-1111-111111111111")
    tx1 = UUID("22222222-2222-2222-2222-222222222222")
    tx2 = UUID("33333333-3333-3333-3333-333333333333")
    utc_dt = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
    offset_dt = utc_dt.astimezone(timezone(timedelta(hours=5, minutes=30)))

    payload_a = {
        "wallet_id": wallet_id,
        "sequence_number": 1,
        "first_transaction_id": tx1,
        "last_transaction_id": tx2,
        "first_transaction_hash": "a" * 64,
        "last_transaction_hash": "b" * 64,
        "transaction_count": 2,
        "created_at": utc_dt,
    }
    payload_b = {
        "created_at": offset_dt,
        "transaction_count": 2,
        "last_transaction_hash": "b" * 64,
        "first_transaction_hash": "a" * 64,
        "last_transaction_id": tx2,
        "first_transaction_id": tx1,
        "sequence_number": 1,
        "wallet_id": wallet_id,
    }

    canonical_a = ProofSigningService.canonicalize_payload(payload_a)
    canonical_b = ProofSigningService.canonicalize_payload(payload_b)

    assert canonical_a == canonical_b
    assert ProofSigningService.hash_payload(canonical_a) == ProofSigningService.hash_payload(
        canonical_b
    )


def test_sign_and_verify_with_hex_and_pem_keys() -> None:
    priv_hex, pub_hex = _generate_ed25519_hex_pair()
    service = ProofSigningService(
        _build_settings(private_key=priv_hex, public_key=pub_hex)
    )
    payload = _sample_payload()

    signed = service.sign_payload(payload)

    assert signed.signing_algorithm == "Ed25519"
    assert signed.public_key == pub_hex
    assert signed.key_id.startswith("ed25519:")
    assert len(signed.payload_hash) == 64
    assert len(signed.signature) == 128
    assert service.verify_signature(
        canonical_payload=signed.canonical_payload,
        signature=signed.signature,
        public_key=signed.public_key,
        expected_payload_hash=signed.payload_hash,
    )
    service.assert_valid_signature(
        canonical_payload=signed.canonical_payload,
        signature=signed.signature,
        public_key=signed.public_key,
        expected_payload_hash=signed.payload_hash,
    )

    priv_pem, pub_pem = _generate_ed25519_pem_pair()
    pem_service = ProofSigningService(
        _build_settings(
            private_key=priv_pem.replace("\n", "\\n"),
            public_key=pub_pem,
            key_id="prod-key-1",
        )
    )
    pem_signed = pem_service.sign_payload(payload)
    assert pem_signed.key_id == "prod-key-1"
    assert pem_service.verify_signature(
        canonical_payload=pem_signed.canonical_payload,
        signature=pem_signed.signature,
        public_key=pem_signed.public_key,
        expected_payload_hash=pem_signed.payload_hash,
    )


def test_verify_rejects_invalid_signature_and_wrong_public_key() -> None:
    priv_hex, pub_hex = _generate_ed25519_hex_pair()
    _, other_pub_hex = _generate_ed25519_hex_pair()
    service = ProofSigningService(_build_settings(private_key=priv_hex))

    signed = service.sign_payload(_sample_payload())

    tampered_sig = ("0" if signed.signature[0] != "0" else "1") + signed.signature[1:]
    assert not service.verify_signature(
        canonical_payload=signed.canonical_payload,
        signature=tampered_sig,
        public_key=pub_hex,
        expected_payload_hash=signed.payload_hash,
    )
    assert not service.verify_signature(
        canonical_payload=signed.canonical_payload,
        signature="not-hex",
        public_key=pub_hex,
    )
    assert not service.verify_signature(
        canonical_payload=signed.canonical_payload,
        signature=signed.signature,
        public_key=other_pub_hex,
        expected_payload_hash=signed.payload_hash,
    )
    with pytest.raises(ProofSignatureVerificationError):
        service.assert_valid_signature(
            canonical_payload=signed.canonical_payload,
            signature=tampered_sig,
            public_key=pub_hex,
        )


def test_verify_detects_modified_payload() -> None:
    priv_hex, _ = _generate_ed25519_hex_pair()
    service = ProofSigningService(_build_settings(private_key=priv_hex))
    signed = service.sign_payload(_sample_payload())

    modified_canonical = signed.canonical_payload.replace(
        '"transaction_count":3',
        '"transaction_count":4',
    )

    assert not service.verify_signature(
        canonical_payload=modified_canonical,
        signature=signed.signature,
        public_key=signed.public_key,
    )
    assert not service.verify_signature(
        canonical_payload=modified_canonical,
        signature=signed.signature,
        public_key=signed.public_key,
        expected_payload_hash=signed.payload_hash,
    )


def test_missing_malformed_or_mismatched_keys_fail_loudly() -> None:
    payload = _sample_payload()

    missing_service = ProofSigningService(_build_settings(private_key=None))
    with pytest.raises(ProofSigningConfigurationError, match="not configured"):
        missing_service.sign_payload(payload)

    blank_service = ProofSigningService(_build_settings(private_key="   "))
    with pytest.raises(ProofSigningConfigurationError, match="empty"):
        blank_service.sign_payload(payload)

    malformed_service = ProofSigningService(_build_settings(private_key="not-a-valid-key"))
    with pytest.raises(ProofSigningConfigurationError):
        malformed_service.sign_payload(payload)

    rsa_pem = generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    wrong_alg_service = ProofSigningService(_build_settings(private_key=rsa_pem))
    with pytest.raises(ProofSigningConfigurationError, match="Ed25519"):
        wrong_alg_service.sign_payload(payload)

    priv_hex, _ = _generate_ed25519_hex_pair()
    _, other_pub_hex = _generate_ed25519_hex_pair()
    mismatch_service = ProofSigningService(
        _build_settings(private_key=priv_hex, public_key=other_pub_hex)
    )
    with pytest.raises(ProofSigningConfigurationError, match="does not match"):
        mismatch_service.sign_payload(payload)


def test_response_schema_and_signing_identity_never_expose_private_key() -> None:
    priv_hex, pub_hex = _generate_ed25519_hex_pair()
    service = ProofSigningService(_build_settings(private_key=priv_hex))
    signed = service.sign_payload(_sample_payload())

    returned_pub, returned_key_id = service.get_signing_identity()
    assert returned_pub == pub_hex
    assert priv_hex not in returned_pub
    assert priv_hex not in returned_key_id

    response = ProofCheckpointResponse(
        id=uuid4(),
        wallet_id=UUID("11111111-1111-1111-1111-111111111111"),
        sequence_number=1,
        first_transaction_id=UUID("22222222-2222-2222-2222-222222222222"),
        last_transaction_id=UUID("33333333-3333-3333-3333-333333333333"),
        first_transaction_hash="a" * 64,
        last_transaction_hash="b" * 64,
        transaction_count=3,
        canonical_payload=signed.canonical_payload,
        payload_hash=signed.payload_hash,
        signature=signed.signature,
        public_key=signed.public_key,
        key_id=signed.key_id,
        signing_algorithm=signed.signing_algorithm,
        created_at=datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc),
    )
    dumped = response.model_dump_json()
    assert "private" not in dumped.lower()
    assert priv_hex not in dumped
