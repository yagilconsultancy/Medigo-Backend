"""Bookings an admin makes for a client show the client in the back office."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.models.ride import Ride
from app.services.admin_booking_service import AdminBookingService
from app.services.analytics_service import AnalyticsService
from app.services.dispatch_service import DispatchService
from app.services.ride_service import RideService

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


def _ride(**overrides):
    values = {
        "id": uuid4(),
        "rider_id": uuid4(),
        "ride_type": "ambulatory",
        "trip_type": "transport_only",
        "trip_structure": "one_way",
        "pickup_address": "A",
        "destination_address": "B",
        "scheduled_at": NOW,
        "created_at": NOW,
        "status": "requested",
        "use_highway_407": False,
        "is_dialysis_trip": False,
        "booking_channel": "website",
        "passenger_first_name": "Abby",
        "passenger_last_name": "Client",
        "passenger_phone": "+14165550100",
        **overrides,
    }
    return Ride(**values)


def _account(ride, role):
    return {
        "id": str(ride.rider_id),
        "first_name": "Valerie",
        "last_name": "Staff",
        "phone": "+19055550199",
        "role": role,
    }


def _booking_service(ride, role):
    account = _account(ride, role)
    repo = MagicMock()
    for name in (
        "get_all_bookings",
        "get_pending_bookings",
        "get_scheduled_trips",
        "get_cancelled_trips",
    ):
        setattr(repo, name, AsyncMock(return_value=([ride], 1)))
    return AdminBookingService(
        booking_repo=repo,
        note_repo=MagicMock(get_by_ride=AsyncMock(return_value=[])),
        ride_repo=MagicMock(get_by_id=AsyncMock(return_value=ride)),
        status_log_repo=MagicMock(),
        ride_service=MagicMock(),
        user_client=MagicMock(
            get_user_profile=AsyncMock(return_value=account),
            batch_get_users=AsyncMock(return_value=[account]),
        ),
        payment_client=MagicMock(),
    )


async def _names(service, ride):
    everything, _ = await service.get_all_bookings(None, None, None, 0, 10)
    pending, _ = await service.get_pending_bookings(0, 10)
    scheduled, _ = await service.get_scheduled_trips(0, 10)
    cancelled, _ = await service.get_cancelled_trips(0, 10)
    detail = await service.get_booking_detail(ride.id)
    return {
        everything[0]["rider_name"],
        pending[0].rider_name,
        scheduled[0].rider_name,
        cancelled[0].rider_name,
        detail.rider_name,
    }, {pending[0].rider_phone, detail.rider_phone}


@pytest.mark.asyncio
async def test_admin_booking_shows_the_client_on_every_booking_page():
    ride = _ride()
    names, phones = await _names(_booking_service(ride, "admin"), ride)
    assert names == {"Abby Client"}
    assert phones == {"+14165550100"}


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["rider", "facility", "business"])
async def test_other_accounts_are_unchanged(role):
    ride = _ride()
    names, phones = await _names(_booking_service(ride, role), ride)
    assert names == {"Valerie Staff"}
    assert phones == {"+19055550199"}


@pytest.mark.asyncio
async def test_admin_booking_without_passenger_name_keeps_the_account_name():
    ride = _ride(passenger_first_name=None, passenger_last_name=None)
    names, _ = await _names(_booking_service(ride, "admin"), ride)
    assert names == {"Valerie Staff"}


@pytest.mark.asyncio
async def test_dispatch_shows_the_client():
    ride = _ride()
    client = MagicMock(batch_get_users=AsyncMock(return_value=[_account(ride, "admin")]))
    repo = MagicMock(
        get_unassigned_rides=AsyncMock(return_value=([ride], 1)),
        get_active_trips=AsyncMock(return_value=[ride]),
    )
    service = DispatchService(repo, client, MagicMock())
    assert (await service.get_unassigned_rides())["rides"][0].rider_name == "Abby Client"
    trip = (await service.get_active_trips())[0]
    assert (trip["rider_name"], trip["rider_role"]) == ("Abby Client", "admin")


@pytest.mark.asyncio
async def test_recent_activity_shows_the_client():
    ride = _ride()
    row = {
        "id": uuid4(),
        "ride_id": ride.id,
        "to_status": "requested",
        "timestamp": NOW,
        "notes": None,
        "rider_id": ride.rider_id,
        "passenger_first_name": "Abby",
        "passenger_last_name": "Client",
    }
    service = AnalyticsService.__new__(AnalyticsService)
    service.repo = MagicMock(get_recent_activity=AsyncMock(return_value=[row]))
    service.user_client = MagicMock(
        batch_get_users=AsyncMock(return_value=[_account(ride, "admin")])
    )
    result = await service.get_recent_activity()
    assert result.activities[0].rider_name == "Abby Client"


@pytest.mark.asyncio
async def test_ride_detail_shows_the_client():
    ride = _ride()
    service = RideService.__new__(RideService)
    service.ride_repo = MagicMock(get_by_id=AsyncMock(return_value=ride))
    service.user_client = MagicMock(
        get_user_profile=AsyncMock(return_value=_account(ride, "admin"))
    )
    service.rating_repo = MagicMock(get_by_ride_and_type=AsyncMock(return_value=None))
    service.status_log_repo = MagicMock(get_by_ride=AsyncMock(return_value=[]))
    service.admin_note_repo = None
    assert (await service.get_ride_detail(ride.id))["rider_name"] == "Abby Client"
