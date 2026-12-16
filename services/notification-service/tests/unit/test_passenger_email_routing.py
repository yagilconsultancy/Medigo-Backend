"""Ride emails go to the email given on the booking, not to whoever booked it."""
from uuid import uuid4

import pytest

from app.clients import ride_service_client
from app.clients.ride_service_client import RideServiceClient
from app.events import consumers
from mediride_common.events.constants import RoutingKeys
from mediride_common.events.schemas import EventEnvelope

ACCOUNT = "admin@example.com"
PATIENT = "patient@example.com"
CONTACT = {"email": PATIENT, "name": "Pat Ient"}
RIDER_ID, DRIVER_ID, RIDE_ID = uuid4(), uuid4(), uuid4()

RIDER_STATUS_EVENTS = [
    RoutingKeys.RIDE_CONFIRMED,
    RoutingKeys.RIDE_DRIVER_ASSIGNED,
    RoutingKeys.RIDE_DRIVER_EN_ROUTE,
    RoutingKeys.RIDE_DRIVER_ARRIVED,
    RoutingKeys.RIDE_IN_PROGRESS,
    RoutingKeys.RIDE_COMPLETED,
    RoutingKeys.RIDE_CANCELLED,
    RoutingKeys.RIDE_NO_SHOW,
    RoutingKeys.RIDE_UPDATED,
]


class _Session:
    async def commit(self):
        return None

    async def rollback(self):
        return None


class _SessionFactory:
    def __call__(self):
        return self

    async def __aenter__(self):
        return _Session()

    async def __aexit__(self, *args):
        return False


class _Outbox:
    def __init__(self):
        self.emails = []
        self.push_to = []
        self.settings = {}


@pytest.fixture
def outbox(monkeypatch):
    box = _Outbox()

    class Notifications:
        async def create_notification(self, **kwargs):
            box.push_to.append(kwargs["user_id"])

    class Users:
        async def get_user_email(self, user_id):
            if user_id == DRIVER_ID:
                return {"email": "driver@example.com", "name": "Driver"}
            return {"email": ACCOUNT, "name": "Admin"}

        async def get_driver_profile(self, driver_id):
            return {"first_name": "Dee", "last_name": "River"}

        async def get_user_settings(self, user_id):
            return box.settings

    class Payments:
        async def get_receipt(self, ride_id, user_id):
            return {
                "trip_number": "TRIP-1",
                "total_fare": 26.42,
                "payment_method_type": "visa",
                "payment_method_last_four": "4242",
            }

    async def send(**kwargs):
        box.emails.append(kwargs)
        return True

    async def alert(**kwargs):
        return True

    monkeypatch.setattr(consumers, "NotificationRepository", lambda session: object())
    monkeypatch.setattr(consumers, "NotificationService", lambda repo: Notifications())
    monkeypatch.setattr(consumers, "UserServiceClient", lambda url: Users())
    monkeypatch.setattr(consumers, "PaymentServiceClient", lambda url: Payments())
    monkeypatch.setattr(consumers, "send_ride_notification_email", send)
    monkeypatch.setattr(consumers, "send_payment_receipt_email", send)
    monkeypatch.setattr(consumers, "send_admin_ride_booking_email", alert)
    return box


def _rides(monkeypatch, contact):
    class Rides:
        async def get_passenger_contact(self, ride_id):
            assert str(ride_id) == str(RIDE_ID)
            return contact

    monkeypatch.setattr(consumers, "RideServiceClient", lambda url: Rides())


async def _ride_event(event_type, **extra):
    payload = {"ride_id": str(RIDE_ID), "rider_id": str(RIDER_ID), **extra}
    await consumers.RideEventConsumer(object(), _SessionFactory()).handle(
        EventEnvelope(event_type=event_type, payload=payload)
    )


def _created(**extra):
    return dict(
        ride_type="standard",
        pickup_address="1 Main St",
        destination_address="2 Elm St",
        scheduled_at="2026-12-17T16:00:00Z",
        passenger_first_name="Pat",
        passenger_last_name="Ient",
        **extra,
    )


async def _payment_event():
    await consumers.PaymentEventConsumer(object(), _SessionFactory()).handle(
        EventEnvelope(
            event_type=RoutingKeys.PAYMENT_COMPLETED,
            payload={
                "transaction_id": str(uuid4()),
                "ride_id": str(RIDE_ID),
                "user_id": str(RIDER_ID),
                "amount": 26.42,
                "status": "completed",
            },
        )
    )


@pytest.mark.asyncio
async def test_booking_received_uses_the_email_in_the_event(outbox, monkeypatch):
    # The lookup would miss a ride that is not committed yet.
    _rides(monkeypatch, None)
    await _ride_event(RoutingKeys.RIDE_CREATED, **_created(passenger_email=PATIENT))
    assert [(e["to"], e["name"]) for e in outbox.emails] == [(PATIENT, "Pat Ient")]
    assert outbox.push_to == [RIDER_ID]


@pytest.mark.asyncio
async def test_booking_received_falls_back_to_the_account(outbox, monkeypatch):
    _rides(monkeypatch, None)
    await _ride_event(RoutingKeys.RIDE_CREATED, **_created())
    assert [e["to"] for e in outbox.emails] == [ACCOUNT]


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", RIDER_STATUS_EVENTS)
@pytest.mark.parametrize("contact,expected", [(CONTACT, PATIENT), (None, ACCOUNT)])
async def test_every_ride_update(outbox, monkeypatch, event_type, contact, expected):
    _rides(monkeypatch, contact)
    await _ride_event(event_type)
    assert [e["to"] for e in outbox.emails] == [expected]
    assert outbox.push_to == [RIDER_ID]


@pytest.mark.asyncio
async def test_driver_email_is_not_redirected(outbox, monkeypatch):
    _rides(monkeypatch, CONTACT)
    await _ride_event(RoutingKeys.RIDE_DRIVER_ASSIGNED, driver_id=str(DRIVER_ID))
    assert [e["to"] for e in outbox.emails] == [PATIENT, "driver@example.com"]


@pytest.mark.asyncio
async def test_receipt_goes_to_passenger_without_the_bookers_card(outbox, monkeypatch):
    _rides(monkeypatch, CONTACT)
    outbox.settings = {"email_ride_receipts": False}
    await _payment_event()
    assert [e["to"] for e in outbox.emails] == [PATIENT]
    assert outbox.emails[0]["receipt"]["total_fare"] == 26.42
    assert outbox.emails[0]["receipt"]["payment_method_last_four"] == ""


@pytest.mark.asyncio
async def test_receipt_without_passenger_email_is_unchanged(outbox, monkeypatch):
    _rides(monkeypatch, None)
    await _payment_event()
    assert [e["to"] for e in outbox.emails] == [ACCOUNT]
    assert outbox.emails[0]["receipt"]["payment_method_last_four"] == "4242"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,body,expected",
    [
        (200, {"passenger_email": PATIENT, "passenger_first_name": "Pat", "passenger_last_name": "Ient"}, CONTACT),
        (200, {"passenger_email": None}, None),
        (404, {}, None),
    ],
)
async def test_contact_lookup(monkeypatch, status, body, expected):
    import httpx

    real = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=body))
    monkeypatch.setattr(
        ride_service_client.httpx, "AsyncClient", lambda **kw: real(transport=transport)
    )
    assert await RideServiceClient("http://ride").get_passenger_contact(RIDE_ID) == expected
