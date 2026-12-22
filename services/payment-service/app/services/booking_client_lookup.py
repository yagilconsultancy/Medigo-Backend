"""Name the client, not the admin, on payments an admin made for a booking."""

import asyncio
from uuid import UUID

from app.clients.ride_service_client import RideServiceClient
from mediride_common.utils import booking_client


async def clients_by_ride(
    ride_client: RideServiceClient | None,
    account_by_ride: dict[UUID, dict | None],
) -> dict[UUID, dict]:
    """Account to show per ride. Only rides booked by an admin are looked up."""

    async def _resolve(ride_id: UUID, account: dict | None) -> dict:
        if ride_client and account and account.get("role") == "admin":
            ride = await ride_client.get_ride(ride_id) or {}
            account = booking_client(
                account,
                ride.get("passenger_first_name"),
                ride.get("passenger_last_name"),
                ride.get("passenger_phone"),
            )
        return account or {}

    clients = await asyncio.gather(
        *[_resolve(ride_id, account) for ride_id, account in account_by_ride.items()]
    )
    return dict(zip(account_by_ride, clients))
