"""The My Rides page works for an admin and lists only rides they booked."""
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.v1 import rider_endpoints as endpoints


class _FakeService:
    def __init__(self):
        self.asked_for = []

    async def get_rider_history_overview(self, user_id, status, offset, limit):
        self.asked_for.append(user_id)
        return {
            "summary": {
                "total_rides": 0,
                "completed_rides": 0,
                "cancelled_rides": 0,
                "miles_traveled": 0,
            },
            "rides": [],
            "filtered_total": 0,
            "page": 1,
            "limit": limit,
            "total_pages": 0,
            "status_filter": "all",
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["admin", "rider"])
async def test_overview_returns_only_the_callers_own_rides(role):
    service = _FakeService()
    app = FastAPI()
    app.include_router(endpoints.router)
    app.dependency_overrides[endpoints._get_ride_service] = lambda: service
    user_id = uuid4()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            "/rider/me/overview",
            headers={"X-User-ID": str(user_id), "X-User-Role": role},
        )

    assert response.status_code == 200, response.text
    assert service.asked_for == [user_id]
