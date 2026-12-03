import base64
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import hmac
import json
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from src.core.config import Settings, settings
from src.core.exceptions import (
    ProofSignatureVerificationError,
    ProofSigningConfigurationError,
)
from src.schemas.proof import CheckpointPayload


@dataclass(frozen=True, slots=True)
class SignedCheckpointResult:
    """Deterministic canonical payload and Ed25519 signature metadata."""

    canonical_payload: str
    payload_hash: str
    signature: str
    public_key: str
    key_id: str
    signing_algorithm: str = "Ed25519"


def _normalize_canonical_value(value: Any) -> Any:
    """Normalize domain types deterministically before canonical JSON encoding."""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        dt = (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )
        return dt.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _normalize_canonical_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_canonical_value(item) for item in value]
    return value


class ProofSigningService:
    """Ed25519 cryptographic signing and verification for Proof-of-Trade checkpoints."""

    SIGNING_ALGORITHM = "Ed25519"

    def __init__(self, app_settings: Settings | None = None) -> None:
        self._settings = app_settings or settings

    @staticmethod
    def canonicalize_payload(payload: CheckpointPayload | Mapping[str, Any]) -> str:
        """Serialize a checkpoint payload into deterministic canonical UTF-8 JSON."""
        raw_dict: dict[str, Any]
        if isinstance(payload, CheckpointPayload):
            raw_dict = payload.model_dump()
        elif isinstance(payload, Mapping):
            raw_dict = dict(payload)
        else:
            raise TypeError(
                "Payload must be a CheckpointPayload instance or mapping."
            )

        normalized = _normalize_canonical_value(raw_dict)
        return json.dumps(
            normalized,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )

    @staticmethod
    def hash_payload(canonical_payload: str) -> str:
        """Compute lowercase SHA-256 hex digest of a canonical payload string."""
        return hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _decode_raw_32_byte_key(raw_value: str) -> bytes:
        """Parse 32-byte key material encoded as 64-char hex or base64."""
        stripped = raw_value.strip()
        if len(stripped) == 64:
            try:
                decoded = bytes.fromhex(stripped)
            except ValueError as exc:
                raise ProofSigningConfigurationError(
                    "Invalid hex encoding for Ed25519 key material."
                ) from exc
            if len(decoded) == 32:
                return decoded

        try:
            decoded_b64 = base64.b64decode(stripped, validate=True)
        except Exception as exc:
            raise ProofSigningConfigurationError(
                "Ed25519 key must be PEM, 64-char hex, or base64 encoded 32-byte key material."
            ) from exc

        if len(decoded_b64) != 32:
            raise ProofSigningConfigurationError(
                "Raw Ed25519 key material must decode to exactly 32 bytes."
            )
        return decoded_b64

    @classmethod
    def _parse_private_key(cls, raw_key: str) -> Ed25519PrivateKey:
        normalized = raw_key.strip().replace("\\n", "\n")
        if not normalized:
            raise ProofSigningConfigurationError(
                "Proof-of-Trade Ed25519 private signing key is empty."
            )

        if "BEGIN " in normalized:
            try:
                loaded = serialization.load_pem_private_key(
                    normalized.encode("utf-8"),
                    password=None,
                )
            except Exception as exc:
                raise ProofSigningConfigurationError(
                    "Malformed PEM private key for Proof-of-Trade signing."
                ) from exc
            if not isinstance(loaded, Ed25519PrivateKey):
                raise ProofSigningConfigurationError(
                    "Configured PEM private key is not an Ed25519 key."
                )
            return loaded

        raw_bytes = cls._decode_raw_32_byte_key(normalized)
        try:
            return Ed25519PrivateKey.from_private_bytes(raw_bytes)
        except Exception as exc:
            raise ProofSigningConfigurationError(
                "Malformed raw Ed25519 private key bytes."
            ) from exc

    @classmethod
    def _parse_public_key(cls, raw_key: str) -> Ed25519PublicKey:
        normalized = raw_key.strip().replace("\\n", "\n")
        if not normalized:
            raise ProofSigningConfigurationError(
                "Proof-of-Trade Ed25519 public key is empty."
            )

        if "BEGIN " in normalized:
            try:
                loaded = serialization.load_pem_public_key(
                    normalized.encode("utf-8"),
                )
            except Exception as exc:
                raise ProofSigningConfigurationError(
                    "Malformed PEM public key for Proof-of-Trade verification."
                ) from exc
            if not isinstance(loaded, Ed25519PublicKey):
                raise ProofSigningConfigurationError(
                    "Configured PEM public key is not an Ed25519 key."
                )
            return loaded

        raw_bytes = cls._decode_raw_32_byte_key(normalized)
        try:
            return Ed25519PublicKey.from_public_bytes(raw_bytes)
        except Exception as exc:
            raise ProofSigningConfigurationError(
                "Malformed raw Ed25519 public key bytes."
            ) from exc

    @staticmethod
    def _public_key_to_hex(public_key: Ed25519PublicKey) -> str:
        raw_bytes = public_key.public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return raw_bytes.hex()

    @staticmethod
    def _derive_key_id(public_key_hex: str, configured_key_id: str | None) -> str:
        if configured_key_id is not None:
            cleaned = configured_key_id.strip()
            if not cleaned:
                raise ProofSigningConfigurationError(
                    "Configured proof_signing_key_id cannot be blank."
                )
            if len(cleaned) > 64:
                raise ProofSigningConfigurationError(
                    "Configured proof_signing_key_id exceeds maximum length of 64 characters."
                )
            return cleaned

        fingerprint = hashlib.sha256(bytes.fromhex(public_key_hex)).hexdigest()[:16]
        return f"ed25519:{fingerprint}"

    def _load_validated_signing_key(
        self,
    ) -> tuple[Ed25519PrivateKey, str, str]:
        """Load the configured Ed25519 keypair, failing loudly on invalid config."""
        secret_private_key = self._settings.proof_signing_private_key
        if secret_private_key is None:
            raise ProofSigningConfigurationError(
                "PROOF_SIGNING_PRIVATE_KEY is not configured."
            )

        private_key = self._parse_private_key(secret_private_key.get_secret_value())
        derived_public_key = private_key.public_key()
        derived_public_hex = self._public_key_to_hex(derived_public_key)

        configured_public = self._settings.proof_signing_public_key
        if configured_public is not None and configured_public.strip():
            parsed_public = self._parse_public_key(configured_public)
            configured_public_hex = self._public_key_to_hex(parsed_public)
            if not hmac.compare_digest(derived_public_hex, configured_public_hex):
                raise ProofSigningConfigurationError(
                    "Configured PROOF_SIGNING_PUBLIC_KEY does not match PROOF_SIGNING_PRIVATE_KEY."
                )

        key_id = self._derive_key_id(
            derived_public_hex,
            self._settings.proof_signing_key_id,
        )
        return private_key, derived_public_hex, key_id

    def get_signing_identity(self) -> tuple[str, str]:
        """Return validated public key hex and key ID without exposing private key material."""
        _, public_key_hex, key_id = self._load_validated_signing_key()
        return public_key_hex, key_id

    def sign_payload(
        self,
        payload: CheckpointPayload | Mapping[str, Any],
    ) -> SignedCheckpointResult:
        """Canonicalize, hash, and sign a checkpoint payload using Ed25519."""
        private_key, public_key_hex, key_id = self._load_validated_signing_key()
        canonical_payload = self.canonicalize_payload(payload)
        payload_hash = self.hash_payload(canonical_payload)
        signature_bytes = private_key.sign(canonical_payload.encode("utf-8"))

        return SignedCheckpointResult(
            canonical_payload=canonical_payload,
            payload_hash=payload_hash,
            signature=signature_bytes.hex(),
            public_key=public_key_hex,
            key_id=key_id,
            signing_algorithm=self.SIGNING_ALGORITHM,
        )

    def verify_signature(
        self,
        *,
        canonical_payload: str,
        signature: str,
        public_key: str,
        expected_payload_hash: str | None = None,
    ) -> bool:
        """Verify canonical payload hash (if provided) and Ed25519 signature."""
        if expected_payload_hash is not None:
            actual_hash = self.hash_payload(canonical_payload)
            if not hmac.compare_digest(actual_hash, expected_payload_hash):
                return False

        try:
            parsed_public_key = self._parse_public_key(public_key)
        except ProofSigningConfigurationError:
            return False

        stripped_sig = signature.strip()
        if len(stripped_sig) != 128:
            return False

        try:
            signature_bytes = bytes.fromhex(stripped_sig)
        except ValueError:
            return False

        if len(signature_bytes) != 64:
            return False

        try:
            parsed_public_key.verify(
                signature_bytes,
                canonical_payload.encode("utf-8"),
            )
        except InvalidSignature:
            return False

        return True

    def assert_valid_signature(
        self,
        *,
        canonical_payload: str,
        signature: str,
        public_key: str,
        expected_payload_hash: str | None = None,
    ) -> None:
        """Verify signature and raise ProofSignatureVerificationError when invalid."""
        if not self.verify_signature(
            canonical_payload=canonical_payload,
            signature=signature,
            public_key=public_key,
            expected_payload_hash=expected_payload_hash,
        ):
            raise ProofSignatureVerificationError()
