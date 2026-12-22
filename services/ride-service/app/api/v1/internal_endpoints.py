"""Internal API endpoints for inter-service communication."""
import logging
from typing import List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from mediride_common.auth.internal import require_internal_service as _require_internal_service
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from sqlalchemy import func, select

from app.dependencies import get_db
from app.models.ride import Ride
from app.models.ride_rating import RideRating
from app.repositories.ride_repo import RideRepository, RiderRef
from app.schemas.ride import RideResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal")


class UpdateFareRequest(BaseModel):
    final_fare: float


@router.get("/rides/active")
async def get_active_rides_internal(
    _service: str = Depends(_require_internal_service),
    session: AsyncSession = Depends(get_db),
):
    """Get all active transit rides. Called by tracking-service for admin dashboard."""
    repo = RideRepository(session)
    rides = await repo.get_active_transit_rides()
    return {
        "rides": [
            {
                "id": str(r.id),
                "rider_id": str(r.rider_id),
                "driver_id": str(r.driver_id) if r.driver_id else None,
                "status": r.status,
                "ride_type": r.ride_type,
                "trip_type": r.trip_type,
                "pickup_address": r.pickup_address,
                "destination_address": r.destination_address,
                "pickup_latitude": float(r.pickup_latitude) if r.pickup_latitude else None,
                "pickup_longitude": float(r.pickup_longitude) if r.pickup_longitude else None,
                "destination_latitude": float(r.destination_latitude) if r.destination_latitude else None,
                "destination_longitude": float(r.destination_longitude) if r.destination_longitude else None,
                "estimated_distance_miles": float(r.estimated_distance_miles) if r.estimated_distance_miles else None,
                "estimated_duration_minutes": r.estimated_duration_minutes,
                "special_instructions": r.special_instructions,
                "mobility_level": r.mobility_level,
                "passenger_first_name": r.passenger_first_name,
                "passenger_last_name": r.passenger_last_name,
                "scheduled_at": r.scheduled_at.isoformat() if r.scheduled_at else None,
                "pickup_at": r.pickup_at.isoformat() if r.pickup_at else None,
            }
            for r in rides
        ]
    }


@router.get("/rides/completed-today-count")
async def get_completed_today_count_internal(
    _service: str = Depends(_require_internal_service),
    session: AsyncSession = Depends(get_db),
):
    """Get count of rides completed today. Called by tracking-service for KPI."""
    repo = RideRepository(session)
    count = await repo.get_completed_today_count()
    return {"count": count}


@router.get("/rides/{ride_id}")
async def get_ride_internal(
    ride_id: UUID,
    _service: str = Depends(_require_internal_service),
    session: AsyncSession = Depends(get_db),
):
    repo = RideRepository(session)
    ride = await repo.get_by_id(ride_id)
    if not ride:
        raise HTTPException(status_code=404, detail="Ride not found")

    data = RideResponse.model_validate(ride).model_dump(mode="json")

    # Enrich with fields needed by payment-service fare calculation
    data["timeline"] = [
        {
            "to_status": log.to_status,
            "timestamp": log.timestamp.isoformat() if log.timestamp else None,
        }
        for log in (ride.status_logs or [])
    ]
    data["use_highway_407"] = ride.use_highway_407
    data["highway_407_route"] = ride.highway_407_route
    data["is_dialysis_trip"] = ride.is_dialysis_trip
    data["actual_distance_miles"] = float(ride.actual_distance_miles) if ride.actual_distance_miles else None
    data["estimated_distance_miles"] = float(ride.estimated_distance_miles) if ride.estimated_distance_miles else None
    data["pickup_at"] = ride.pickup_at.isoformat() if ride.pickup_at else None
    data["pickup_address"] = ride.pickup_address
    data["destination_address"] = ride.destination_address
    # Internal only: notification-service sends the ride emails here.
    data["passenger_email"] = ride.passenger_email

    return data


@router.get("/rides/driver/{driver_id}/completed")
async def get_driver_completed_rides(
    driver_id: UUID,
    page: int = 1,
    limit: int = 50,
    status: str | None = None,
    _service: str = Depends(_require_internal_service),
    session: AsyncSession = Depends(get_db),
):
    repo = RideRepository(session)
    offset = (page - 1) * limit
    # Defaults to completed rides for existing callers; "all" drops the status
    # filter so admins can see past, current and upcoming assignments together.
    status_filter = None if status == "all" else (status or "completed")
    rides, total = await repo.get_by_driver(driver_id, status_filter, offset, limit)
    return {
        "rides": [RideResponse.model_validate(r).model_dump(mode="json") for r in rides],
        "total": total,
    }


@router.put("/rides/{ride_id}/fare")
async def update_ride_fare(
    ride_id: UUID,
    request: UpdateFareRequest,
    _service: str = Depends(_require_internal_service),
    session: AsyncSession = Depends(get_db),
):
    repo = RideRepository(session)
    ride = await repo.get_by_id(ride_id)
    if not ride:
        raise HTTPException(status_code=404, detail="Ride not found")
    await repo.update(ride_id, final_fare=request.final_fare)
    return {"updated": True, "ride_id": str(ride_id), "final_fare": request.final_fare}


@router.get("/drivers/{driver_id}/stats")
async def get_driver_stats_internal(
    driver_id: UUID,
    _service: str = Depends(_require_internal_service),
    session: AsyncSession = Depends(get_db),
):
    """Get driver trip stats. Called by user-service for admin driver detail."""
    repo = RideRepository(session)
    stats = await repo.get_driver_stats(driver_id)
    return stats


@router.get("/drivers/{driver_id}/ratings")
async def get_driver_ratings_internal(
    driver_id: UUID,
    limit: int = 10,
    _service: str = Depends(_require_internal_service),
    session: AsyncSession = Depends(get_db),
):
    """Get driver ratings. Called by user-service for admin driver detail."""
    # Get individual ratings
    result = await session.execute(
        select(RideRating)
        .where(
            RideRating.rated_user_id == driver_id,
            RideRating.rating_type == "rider_to_driver",
        )
        .order_by(RideRating.created_at.desc())
        .limit(limit)
    )
    ratings = list(result.scalars().all())

    # Get aggregate
    agg_result = await session.execute(
        select(
            func.avg(RideRating.rating),
            func.count(RideRating.id),
        ).where(
            RideRating.rated_user_id == driver_id,
            RideRating.rating_type == "rider_to_driver",
        )
    )
    row = agg_result.one()
    avg_rating = float(row[0]) if row[0] else 0.0
    total_ratings = row[1]

    return {
        "ratings": [
            {
                "ride_id": str(r.ride_id),
                "rated_by_user_id": str(r.rated_by_user_id),
                "rating": r.rating,
                "comment": r.comment,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in ratings
        ],
        "average_rating": round(avg_rating, 2),
        "total_ratings": total_ratings,
    }


# ---- Rider Endpoints (for admin rider management) ----


@router.get("/riders/{rider_id}/stats")
async def get_rider_stats_internal(
    rider_id: UUID,
    _service: str = Depends(_require_internal_service),
    session: AsyncSession = Depends(get_db),
):
    """Get rider trip stats. Called by user-service for admin rider detail."""
    repo = RideRepository(session)
    stats = await repo.get_rider_stats(rider_id)
    return stats


class RiderRefBody(BaseModel):
    rider_id: UUID
    email: str | None = None

    def to_ref(self) -> RiderRef:
        return RiderRef(self.rider_id, self.email)


class RiderRidesRequest(BaseModel):
    rider: RiderRefBody
    admin_ids: List[UUID] = []
    page: int = 1
    limit: int = 20


@router.post("/riders/rides")
async def get_rider_rides_internal(
    body: RiderRidesRequest,
    _service: str = Depends(_require_internal_service),
    session: AsyncSession = Depends(get_db),
):
    """Get rider ride history (approved bookings). Called by user-service for admin rider detail."""
    repo = RideRepository(session)
    offset = (body.page - 1) * body.limit
    rides, total = await repo.get_rider_booked_rides(
        body.rider.to_ref(), body.admin_ids, offset, body.limit
    )
    return {
        "rides": [
            {
                "ride_id": str(r.id),
                "date": (r.dropoff_at or r.scheduled_at).isoformat(),
                "pickup": r.pickup_address,
                "destination": r.destination_address,
                "status": r.status,
                "fare": float(r.final_fare) if r.final_fare else None,
            }
            for r in rides
        ],
        "total": total,
    }


class BatchRiderActivityRequest(BaseModel):
    riders: List[RiderRefBody]
    admin_ids: List[UUID] = []


@router.post("/riders/batch-activity")
async def get_batch_rider_activity_internal(
    body: BatchRiderActivityRequest,
    _service: str = Depends(_require_internal_service),
    session: AsyncSession = Depends(get_db),
):
    """Batch rider activity metrics. Called by user-service for admin rider activity page."""
    repo = RideRepository(session)
    result = await repo.get_batch_rider_activity(
        [r.to_ref() for r in body.riders], body.admin_ids
    )
    return result


class BatchDriverTripCountsRequest(BaseModel):
    driver_ids: List[UUID]


@router.post("/drivers/batch-trip-counts")
async def get_batch_driver_trip_counts_internal(
    body: BatchDriverTripCountsRequest,
    _service: str = Depends(_require_internal_service),
    session: AsyncSession = Depends(get_db),
):
    """
    Completed-ride count per driver. Called by user-service's
    reconcile_driver_trips script to resync the denormalized total_trips
    counter against this service's authoritative ride table.

    Drivers with no completed rides are returned with a count of 0.
    """
    repo = RideRepository(session)
    counts = await repo.get_batch_driver_trip_counts(body.driver_ids)
    return {"trip_counts": {str(k): v for k, v in counts.items()}}


# ---- Driver Dashboard Stats (for admin service provider page) ----

ACTIVE_RIDE_STATUSES = [
    "driver_assigned", "driver_en_route", "driver_arrived", "in_progress",
]


@router.get("/drivers/dashboard-stats")
async def get_driver_dashboard_stats(
    _service: str = Depends(_require_internal_service),
    session: AsyncSession = Depends(get_db),
):
    """Get on-trip driver count, on-trip driver IDs, and total mileage."""
    # Drivers currently on a trip
    on_trip_result = await session.execute(
        select(Ride.driver_id)
        .where(
            Ride.status.in_(ACTIVE_RIDE_STATUSES),
            Ride.driver_id.isnot(None),
        )
        .distinct()
    )
    on_trip_ids = [str(row[0]) for row in on_trip_result.all()]

    # Total mileage from completed rides (use actual if available, fallback to estimated)
    mileage_result = await session.execute(
        select(
            func.coalesce(
                func.sum(func.coalesce(Ride.actual_distance_miles, Ride.estimated_distance_miles)),
                0,
            )
        ).where(Ride.status == "completed")
    )
    total_mileage = float(mileage_result.scalar_one())

    return {
        "on_trip_count": len(on_trip_ids),
        "on_trip_driver_ids": on_trip_ids,
        "total_mileage_miles": round(total_mileage, 1),
    }
