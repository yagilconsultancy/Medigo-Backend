"""The booking keeps the passenger's email and passes it to the ride event."""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.guest_booking import CreateGuestBookingRequest
from app.schemas.ride import CreateRideRequest, RideDetailResponse, RideResponse
from app.services.ride_service import RideService

BASE = dict(
    ride_type="standard",
    pickup_address="1 Main St",
    destination_address="2 Elm St",
    scheduled_at="2030-01-02T16:00:00Z",
)


class _RideRepo:
    async def create(self, ride):
        ride.id = uuid4()
        return ride


class _LogRepo:
    async def create(self, log):
        return log


class _Publisher:
    def __init__(self):
        self.payloads = []

    async def publish(self, exchange, key, payload):
        self.payloads.append(payload)


@pytest.mark.asyncio
async def test_email_is_saved_and_published(monkeypatch):
    publisher = _Publisher()
    service = RideService(
        ride_repo=_RideRepo(),
        request_repo=SimpleNamespace(),
        status_log_repo=_LogRepo(),
        rating_repo=SimpleNamespace(),
        recurring_ride_repo=SimpleNamespace(),
        publisher=publisher,
        user_client=SimpleNamespace(),
    )

    async def _same(data):
        return data

    monkeypatch.setattr(service, "_populate_estimates", _same)
    data = CreateRideRequest(**BASE, passenger_email="patient@example.com").model_dump()
    ride = await service.create_ride(rider_id=uuid4(), **data)

    assert ride.passenger_email == "patient@example.com"
    assert publisher.payloads[0]["passenger_email"] == "patient@example.com"


def test_email_is_optional_and_checked():
    assert CreateRideRequest(**BASE).passenger_email is None
    with pytest.raises(ValidationError):
        CreateRideRequest(**BASE, passenger_email="not-an-email")
    guest = CreateGuestBookingRequest(
        **BASE, session_id=uuid4(), passenger_email="patient@example.com"
    )
    assert guest.passenger_email == "patient@example.com"


def test_email_is_not_in_responses_drivers_receive():
    assert "passenger_email" not in RideResponse.model_fields
    assert "passenger_email" not in RideDetailResponse.model_fields
