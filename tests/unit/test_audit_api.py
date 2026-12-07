from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from unittest.mock import AsyncMock, MagicMock

from src.api.audit import (
    get_ledger_audit_execution_service,
    get_ledger_audit_repository,
    get_wallet_repository,
)
from src.api.deps import get_current_user
from src.core.database import get_db
from src.main import app


def _make_audit(wallet_id, *, status="passed"):
    now = datetime.now(timezone.utc)

    return SimpleNamespace(
        id=uuid4(),
        wallet_id=wallet_id,
        status=status,
        transactions_checked=12,
        failure_details=None,
        started_at=now,
        completed_at=now,
    )


@pytest.fixture
def audit_api_setup():
    user = SimpleNamespace(id=uuid4())
    wallet = SimpleNamespace(id=uuid4())

    mock_db = MagicMock()
    mock_db.commit = AsyncMock()
    mock_db.rollback = AsyncMock()

    mock_wallet_repo = MagicMock()
    mock_wallet_repo.get_wallet_by_user_id = AsyncMock(
        return_value=wallet
    )

    mock_audit_repo = MagicMock()
    mock_audit_repo.list_for_wallet = AsyncMock(return_value=[])
    mock_audit_repo.get_by_id = AsyncMock(return_value=None)

    mock_service = MagicMock()
    mock_service.execute_audit = AsyncMock()

    async def override_get_db():
        yield mock_db

    async def override_current_user():
        return user

    previous_overrides = app.dependency_overrides.copy()

    app.dependency_overrides.update({
        get_db: override_get_db,
        get_current_user: override_current_user,
        get_wallet_repository: lambda: mock_wallet_repo,
        get_ledger_audit_repository: lambda: mock_audit_repo,
        get_ledger_audit_execution_service: lambda: mock_service,
    })

    yield {
        "user": user,
        "wallet": wallet,
        "mock_db": mock_db,
        "mock_wallet_repo": mock_wallet_repo,
        "mock_audit_repo": mock_audit_repo,
        "mock_service": mock_service,
    }

    app.dependency_overrides.clear()
    app.dependency_overrides.update(previous_overrides)


@pytest.mark.asyncio
async def test_execute_audit_success_commits_and_serializes(
    audit_api_setup,
):
    setup = audit_api_setup
    wallet_id = setup["wallet"].id
    audit = _make_audit(wallet_id)

    setup["mock_service"].execute_audit.return_value = audit

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            f"/api/v1/wallets/{wallet_id}/audits",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 201

    data = response.json()
    assert data["id"] == str(audit.id)
    assert data["wallet_id"] == str(wallet_id)
    assert data["status"] == "passed"
    assert data["transactions_checked"] == 12
    assert data["failure_details"] is None

    setup["mock_wallet_repo"].get_wallet_by_user_id.assert_awaited_once_with(
        setup["user"].id,
        setup["mock_db"],
    )

    setup["mock_service"].execute_audit.assert_awaited_once_with(
        wallet_id=wallet_id,
        session=setup["mock_db"],
    )

    setup["mock_db"].commit.assert_awaited_once()
    setup["mock_db"].rollback.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_audit_rejects_unauthenticated_request():
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            f"/api/v1/wallets/{uuid4()}/audits",
        )

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_execute_audit_rejects_another_users_wallet(
    audit_api_setup,
):
    setup = audit_api_setup
    foreign_wallet_id = uuid4()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            f"/api/v1/wallets/{foreign_wallet_id}/audits",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 404
    setup["mock_service"].execute_audit.assert_not_awaited()
    setup["mock_db"].commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_audit_rolls_back_on_service_failure(
    audit_api_setup,
):
    setup = audit_api_setup
    wallet_id = setup["wallet"].id

    setup["mock_service"].execute_audit.side_effect = RuntimeError(
        "Simulated audit failure"
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            f"/api/v1/wallets/{wallet_id}/audits",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 500
    assert response.json()["detail"] == (
        "Unable to execute wallet ledger audit."
    )

    setup["mock_db"].rollback.assert_awaited_once()
    setup["mock_db"].commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_list_audits_returns_history_with_pagination(
    audit_api_setup,
):
    setup = audit_api_setup
    wallet_id = setup["wallet"].id
    audits = [
        _make_audit(wallet_id),
        _make_audit(wallet_id, status="failed"),
    ]

    setup["mock_audit_repo"].list_for_wallet.return_value = audits

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/wallets/{wallet_id}/audits?limit=10&offset=5",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 200

    data = response.json()
    assert len(data["items"]) == 2
    assert data["limit"] == 10
    assert data["offset"] == 5

    setup["mock_audit_repo"].list_for_wallet.assert_awaited_once_with(
        wallet_id,
        setup["mock_db"],
        status=None,
        limit=10,
        offset=5,
    )

    setup["mock_db"].commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_list_audits_applies_status_filter(
    audit_api_setup,
):
    setup = audit_api_setup
    wallet_id = setup["wallet"].id

    failed_audit = _make_audit(wallet_id, status="failed")
    setup["mock_audit_repo"].list_for_wallet.return_value = [
        failed_audit
    ]

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/wallets/{wallet_id}/audits?status=failed",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 200
    assert response.json()["items"][0]["status"] == "failed"

    setup["mock_audit_repo"].list_for_wallet.assert_awaited_once_with(
        wallet_id,
        setup["mock_db"],
        status="failed",
        limit=50,
        offset=0,
    )


@pytest.mark.asyncio
async def test_list_audits_rejects_invalid_status(audit_api_setup):
    setup = audit_api_setup
    wallet_id = setup["wallet"].id

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/wallets/{wallet_id}/audits?status=unknown",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 422
    setup["mock_audit_repo"].list_for_wallet.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=501",
        "offset=-1",
    ],
)
async def test_list_audits_rejects_invalid_pagination(
    audit_api_setup,
    query,
):
    setup = audit_api_setup
    wallet_id = setup["wallet"].id

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/wallets/{wallet_id}/audits?{query}",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 422
    setup["mock_audit_repo"].list_for_wallet.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_audit_returns_audit_details(audit_api_setup):
    setup = audit_api_setup
    wallet_id = setup["wallet"].id
    audit = _make_audit(wallet_id)

    setup["mock_audit_repo"].get_by_id.return_value = audit

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/wallets/{wallet_id}/audits/{audit.id}",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 200
    assert response.json()["id"] == str(audit.id)
    assert response.json()["wallet_id"] == str(wallet_id)

    setup["mock_audit_repo"].get_by_id.assert_awaited_once_with(
        audit.id,
        setup["mock_db"],
    )


@pytest.mark.asyncio
async def test_get_audit_returns_404_when_audit_does_not_exist(
    audit_api_setup,
):
    setup = audit_api_setup
    wallet_id = setup["wallet"].id

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/wallets/{wallet_id}/audits/{uuid4()}",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 404
    assert response.json()["detail"] == "Ledger audit not found."


@pytest.mark.asyncio
async def test_get_audit_rejects_audit_from_another_wallet(
    audit_api_setup,
):
    setup = audit_api_setup
    wallet_id = setup["wallet"].id
    foreign_audit = _make_audit(uuid4())

    setup["mock_audit_repo"].get_by_id.return_value = foreign_audit

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/wallets/{wallet_id}/audits/{foreign_audit.id}",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 404
    assert response.json()["detail"] == "Ledger audit not found."


@pytest.mark.asyncio
async def test_list_audits_rejects_another_users_wallet(
    audit_api_setup,
):
    setup = audit_api_setup
    foreign_wallet_id = uuid4()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/wallets/{foreign_wallet_id}/audits",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 404
    setup["mock_audit_repo"].list_for_wallet.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_audit_rejects_another_users_wallet(
    audit_api_setup,
):
    setup = audit_api_setup
    foreign_wallet_id = uuid4()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            f"/api/v1/wallets/{foreign_wallet_id}/audits/{uuid4()}",
            headers={"Authorization": "Bearer valid-test-token"},
        )

    assert response.status_code == 404
    setup["mock_audit_repo"].get_by_id.assert_not_awaited()
