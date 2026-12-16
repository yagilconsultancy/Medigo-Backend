"""Client for communicating with ride-service."""
import logging
from uuid import UUID

import httpx
from mediride_common.auth.internal import internal_headers

logger = logging.getLogger(__name__)
_HEADERS = internal_headers("notification-service")


class RideServiceClient:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    async def get_passenger_contact(self, ride_id: UUID) -> dict | None:
        """Email and name of the person travelling, or None if no email was given."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(
                    f"{self.base_url}/internal/rides/{ride_id}",
                    headers=_HEADERS,
                )
            if resp.status_code != 200:
                logger.warning(
                    "Passenger contact lookup for ride %s returned %s",
                    ride_id,
                    resp.status_code,
                )
                return None
            data = resp.json()
        except Exception as e:
            logger.error(f"Error fetching passenger contact for ride {ride_id}: {e}")
            return None
        return passenger_contact(
            data.get("passenger_email"),
            data.get("passenger_first_name"),
            data.get("passenger_last_name"),
        )


def passenger_contact(
    email: str | None, first_name: str | None, last_name: str | None
) -> dict | None:
    if not email:
        return None
    return {
        "email": email,
        "name": f"{first_name or ''} {last_name or ''}".strip() or "User",
    }
