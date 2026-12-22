"""Payments an admin makes for a client show the client, not the admin."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.services.admin_refund_service import AdminRefundService
from app.services.admin_transaction_service import AdminTransactionService

RIDE = {
    "passenger_first_name": "Abby",
    "passenger_last_name": "Client",
    "passenger_phone": "+14165550100",
}


def _clients(role):
    account = {
        "first_name": "Valerie",
        "last_name": "Staff",
        "phone": "+19055550199",
        "role": role,
    }
    return (
        MagicMock(get_user_profile=AsyncMock(return_value=account)),
        MagicMock(get_ride=AsyncMock(return_value=RIDE)),
    )


def _record(**extra):
    return SimpleNamespace(
        id=uuid4(),
        ride_id=uuid4(),
        amount=10,
        status="completed",
        created_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
        **extra,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "name", "lookups"), [("admin", "Abby Client", 1), ("rider", "Valerie Staff", 0)]
)
async def test_transactions(role, name, lookups):
    users, rides = _clients(role)
    tx = _record(user_id=uuid4(), transaction_type="ride_payment")
    service = AdminTransactionService(
        tx_repo=MagicMock(
            get_all_transactions=AsyncMock(return_value=([tx], 1)),
            get_default_payment_methods_batch=AsyncMock(return_value={}),
            get_by_id=AsyncMock(return_value=tx),
            get_payment_method_for_user=AsyncMock(return_value=None),
        ),
        fare_repo=MagicMock(get_by_ride_id=AsyncMock(return_value=None)),
        user_client=users,
        ride_client=rides,
    )
    items, _ = await service.get_all_transactions(None, None, 1, 10)
    assert items[0]["rider_name"] == name
    assert rides.get_ride.await_count == lookups
    assert (await service.get_transaction_detail(tx.id))["rider_name"] == name


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "name", "phone"),
    [("admin", "Abby Client", "+14165550100"), ("rider", "Valerie Staff", "+19055550199")],
)
async def test_refunds(role, name, phone):
    users, rides = _clients(role)
    refund = MagicMock(**vars(_record(rider_id=uuid4(), driver_id=None, refund_amount=None)))
    service = AdminRefundService(
        refund_repo=MagicMock(
            get_all=AsyncMock(return_value=([refund], 1)),
            get_by_id=AsyncMock(return_value=refund),
        ),
        tx_repo=MagicMock(),
        stripe_client=MagicMock(),
        user_client=users,
        publisher=MagicMock(),
        ride_client=rides,
    )
    items, _ = await service.get_refund_requests(None, None, 1, 10)
    detail = await service.get_refund_detail(refund.id)
    assert (items[0]["rider_name"], detail["rider_name"]) == (name, name)
    assert detail["rider_phone"] == phone
