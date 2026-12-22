"""Trips, spending, frequency and KYC on the back office rider pages."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.repositories.admin_rider_repo import effective_kyc_status
from app.services.admin_rider_service import AdminRiderService
from mediride_common.schemas.enums import KYCStatus

ADMIN_ID = uuid4()

ACTIVITY = {
    "total_trips": 6,
    "last_ride_date": "2026-12-20T15:00:00+00:00",
    "trips_last_7d": 2,
    "trips_last_30d": 5,
    "trips_current_month": 4,
    "trips_prev_month": 1,
    "booking_days_7d": 2,
    "booking_days_30d": 4,
    "admin_booked_ride_ids": ["ride-1"],
}


def _service(activity=ACTIVITY, spending=None, all_ids=None):
    rider_id = uuid4()
    row = {
        "user_id": rider_id,
        "first_name": "Abby",
        "last_name": "Client",
        "status": "active",
        "kyc_status": KYCStatus.VERIFIED,
    }
    by_id = {str(rider_id): activity} if activity else activity
    service = AdminRiderService(
        repo=MagicMock(
            get_rider_kpis=AsyncMock(
                return_value={"total_riders": 1, "active_count": 1, "suspended_count": 0}
            ),
            list_riders_for_admin=AsyncMock(return_value=([row], 1)),
            get_rider_detail=AsyncMock(return_value=row),
            get_rider_ids=AsyncMock(return_value=([row], 1)),
            get_rider_directory=AsyncMock(
                return_value=(
                    [
                        {"rider_id": str(rid), "email": None}
                        for rid in [rider_id, *(all_ids or [])]
                    ],
                    [ADMIN_ID],
                )
            ),
        ),
        issue_repo=MagicMock(
            count_open_batch=AsyncMock(return_value={}),
            count_open=AsyncMock(return_value=9),
        ),
        ride_client=MagicMock(
            get_batch_rider_activity=AsyncMock(return_value=by_id),
        ),
        payment_client=MagicMock(
            get_batch_rider_spending=AsyncMock(
                return_value=spending
                and {str(rider_id): spending}
            ),
            get_rider_payment_methods=AsyncMock(return_value=[]),
        ),
        auth_client=MagicMock(),
        publisher=MagicMock(),
    )
    return service, rider_id


@pytest.mark.asyncio
async def test_list_shows_real_trips_spending_and_frequency():
    service, rider_id = _service(spending={"total_spent": 130.05, "paid_trips": 2})
    result = await service.list_riders()
    rider = result.riders[0]
    assert (rider.total_trips, rider.total_spent, rider.frequency) == (6, 130.05, "2x/week")
    assert result.kpis.open_tickets == 9
    kwargs = service.repo.list_riders_for_admin.await_args.kwargs
    assert kwargs["repeat_rider_ids"] == {rider_id}
    # Rides an admin booked for the client are paid for from the admin's account.
    service.payment_client.get_batch_rider_spending.assert_awaited_once_with(
        {str(rider_id): ["ride-1"]}, [ADMIN_ID]
    )


@pytest.mark.asyncio
async def test_list_still_loads_when_other_services_are_down():
    service, _ = _service(activity=None)
    rider = (await service.list_riders()).riders[0]
    assert (rider.total_trips, rider.total_spent, rider.frequency) == (0, 0.0, "Inactive")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trips", "expected"), [(1, KYCStatus.NOT_STARTED), (2, KYCStatus.VERIFIED)]
)
async def test_detail_matches_the_list(trips, expected):
    service, rider_id = _service(
        activity={**ACTIVITY, "total_trips": trips},
        spending={"total_spent": 130.05, "paid_trips": 2},
    )
    detail = await service.get_rider_detail(rider_id)
    assert detail.trip_stats.total_rides == trips
    assert detail.trip_stats.total_spent == 130.05
    assert detail.trip_stats.avg_cost == 65.03
    assert detail.kyc.kyc_status == expected


@pytest.mark.asyncio
async def test_activity_cards_cover_every_rider():
    service, _ = _service(all_ids=[uuid4(), uuid4(), uuid4()])
    result = await service.get_rider_activity()
    assert result.kpis.daily_active_riders == 1
    assert result.kpis.inactive_30_days == 3
    assert result.kpis.avg_trips_per_week == 0.5
    assert result.riders[0].monthly_trips == 4


@pytest.mark.parametrize(
    ("stored", "repeat", "expected"),
    [
        (None, False, KYCStatus.NOT_STARTED),
        (None, True, KYCStatus.VERIFIED),
        (KYCStatus.SUBMITTED, True, KYCStatus.VERIFIED),
        (KYCStatus.REJECTED, True, KYCStatus.REJECTED),
        (KYCStatus.VERIFIED, False, KYCStatus.VERIFIED),
    ],
)
def test_kyc_rule(stored, repeat, expected):
    assert effective_kyc_status(stored, repeat) == expected
