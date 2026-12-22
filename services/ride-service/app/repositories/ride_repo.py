from datetime import datetime, timedelta
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import (
    Date,
    String,
    and_,
    case,
    cast,
    column,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ride import Ride
from mediride_common.schemas.enums import RideStatus
from app.config import settings
from mediride_common.utils import local_now, start_of_local_day_utc, utc_now


ACTIVE_RIDE_STATUSES = [
    RideStatus.CONFIRMED,
    RideStatus.DRIVER_ASSIGNED,
    RideStatus.DRIVER_EN_ROUTE,
    RideStatus.DRIVER_ARRIVED,
    RideStatus.IN_PROGRESS,
]

# Approved by an admin and not cancelled or missed. A request that was never
# paid for or approved is not a booking yet.
BOOKED_RIDE_STATUSES = [*ACTIVE_RIDE_STATUSES, RideStatus.COMPLETED]

ACTIVE_RIDE_STATUS_PRIORITY = {
    RideStatus.IN_PROGRESS: 5,
    RideStatus.DRIVER_ARRIVED: 4,
    RideStatus.DRIVER_EN_ROUTE: 3,
    RideStatus.DRIVER_ASSIGNED: 2,
    RideStatus.CONFIRMED: 1,
}


def _active_ride_priority_order():
    return case(
        *(
            (Ride.status == status, priority)
            for status, priority in ACTIVE_RIDE_STATUS_PRIORITY.items()
        ),
        else_=0,
    ).desc()


class RiderRef(NamedTuple):
    rider_id: UUID
    email: str | None = None


def _rider_table(riders: list[RiderRef]):
    return func.unnest(
        cast([r.rider_id for r in riders], ARRAY(PGUUID(as_uuid=True))),
        cast([r.email and r.email.lower() for r in riders], ARRAY(String)),
    ).table_valued(
        column("id", PGUUID(as_uuid=True)), column("email", String), name="riders"
    ).render_derived()


def _belongs_to(riders, admin_ids: list[UUID]):
    """The rider booked it, or an admin booked it using the rider's email."""
    return or_(
        Ride.rider_id == riders.c.id,
        and_(
            Ride.rider_id.in_(admin_ids),
            func.lower(Ride.passenger_email) == riders.c.email,
        ),
    )


class RideRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, ride: Ride) -> Ride:
        self.session.add(ride)
        await self.session.flush()
        return ride

    async def get_by_id(self, ride_id: UUID) -> Ride | None:
        result = await self.session.execute(
            select(Ride).where(Ride.id == ride_id, Ride.deleted_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def update(self, ride_id: UUID, **kwargs) -> None:
        await self.session.execute(
            update(Ride).where(Ride.id == ride_id).values(**kwargs)
        )

    async def get_upcoming_by_driver(
        self, driver_id: UUID, offset: int = 0, limit: int = 20
    ) -> tuple[list[Ride], int]:
        base_query = select(Ride).where(
            Ride.driver_id == driver_id,
            Ride.deleted_at.is_(None),
            Ride.status.in_([
                RideStatus.CONFIRMED,
                RideStatus.DRIVER_ASSIGNED,
                RideStatus.DRIVER_EN_ROUTE,
                RideStatus.DRIVER_ARRIVED,
                RideStatus.IN_PROGRESS,
            ]),
        )
        count_result = await self.session.execute(
            select(func.count()).select_from(base_query.subquery())
        )
        total = count_result.scalar_one()

        result = await self.session.execute(
            base_query.offset(offset).limit(limit).order_by(Ride.scheduled_at.asc())
        )
        return list(result.scalars().all()), total

    async def get_by_driver(
        self,
        driver_id: UUID,
        status_filter: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[Ride], int]:
        conditions = [Ride.driver_id == driver_id, Ride.deleted_at.is_(None)]

        if status_filter == "upcoming":
            conditions.append(Ride.status.in_([
                RideStatus.CONFIRMED,
                RideStatus.DRIVER_ASSIGNED, RideStatus.DRIVER_EN_ROUTE,
                RideStatus.DRIVER_ARRIVED, RideStatus.IN_PROGRESS,
            ]))
        elif status_filter == "completed":
            conditions.append(Ride.status == RideStatus.COMPLETED)
        elif status_filter == "cancelled":
            conditions.append(Ride.status.in_([RideStatus.CANCELLED, RideStatus.NO_SHOW]))
        elif status_filter:
            conditions.append(Ride.status == status_filter)

        base_query = select(Ride).where(*conditions)

        count_result = await self.session.execute(
            select(func.count()).select_from(base_query.subquery())
        )
        total = count_result.scalar_one()

        result = await self.session.execute(
            base_query.offset(offset).limit(limit).order_by(Ride.scheduled_at.desc())
        )
        return list(result.scalars().all()), total

    async def get_by_rider(
        self,
        rider_id: UUID,
        status_filter: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[Ride], int]:
        conditions = [Ride.rider_id == rider_id, Ride.deleted_at.is_(None)]

        if status_filter == "upcoming":
            conditions.append(Ride.status.in_([
                RideStatus.REQUESTED,
                RideStatus.CONFIRMED, RideStatus.DRIVER_ASSIGNED,
                RideStatus.DRIVER_EN_ROUTE, RideStatus.DRIVER_ARRIVED,
                RideStatus.IN_PROGRESS,
            ]))
        elif status_filter == "completed":
            conditions.append(Ride.status == RideStatus.COMPLETED)
        elif status_filter == "cancelled":
            conditions.append(Ride.status.in_([RideStatus.CANCELLED, RideStatus.NO_SHOW]))
        elif status_filter:
            conditions.append(Ride.status == status_filter)

        base_query = select(Ride).where(*conditions)

        count_result = await self.session.execute(
            select(func.count()).select_from(base_query.subquery())
        )
        total = count_result.scalar_one()

        result = await self.session.execute(
            base_query.offset(offset).limit(limit).order_by(Ride.scheduled_at.desc())
        )
        return list(result.scalars().all()), total

    async def get_rider_history_summary(self, rider_id: UUID) -> dict:
        miles_expr = func.coalesce(Ride.actual_distance_miles, Ride.estimated_distance_miles, 0)
        result = await self.session.execute(
            select(
                func.count(Ride.id),
                func.sum(
                    case(
                        (Ride.status == RideStatus.COMPLETED, 1),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (Ride.status.in_([RideStatus.CANCELLED, RideStatus.NO_SHOW]), 1),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (Ride.status == RideStatus.COMPLETED, miles_expr),
                        else_=0,
                    )
                ),
            ).where(
                Ride.rider_id == rider_id,
                Ride.deleted_at.is_(None),
            )
        )
        total_rides, completed_rides, cancelled_rides, miles_traveled = result.one()
        return {
            "total_rides": int(total_rides or 0),
            "completed_rides": int(completed_rides or 0),
            "cancelled_rides": int(cancelled_rides or 0),
            "miles_traveled": round(float(miles_traveled or 0), 1),
        }

    async def get_by_share_token(self, share_token: str) -> Ride | None:
        result = await self.session.execute(
            select(Ride).where(Ride.share_token == share_token, Ride.deleted_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def get_by_guest_session_and_ride_id(
        self, guest_session_id: UUID, ride_id: UUID
    ) -> Ride | None:
        result = await self.session.execute(
            select(Ride).where(
                Ride.id == ride_id,
                Ride.guest_session_id == guest_session_id,
                Ride.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

    async def get_all_by_guest_session(self, guest_session_id: UUID) -> list[Ride]:
        result = await self.session.execute(
            select(Ride)
            .where(
                Ride.guest_session_id == guest_session_id,
                Ride.deleted_at.is_(None),
            )
            .order_by(Ride.created_at.desc())
        )
        return list(result.scalars().all())

    async def get_latest_by_guest_session(self, guest_session_id: UUID) -> Ride | None:
        result = await self.session.execute(
            select(Ride)
            .where(
                Ride.guest_session_id == guest_session_id,
                Ride.deleted_at.is_(None),
            )
            .order_by(
                _active_ride_priority_order(),
                Ride.scheduled_at.desc(),
                Ride.created_at.desc(),
            )
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_driver_stats(self, driver_id: UUID) -> dict:
        completed_count = await self.session.execute(
            select(func.count()).where(
                Ride.driver_id == driver_id,
                Ride.status == RideStatus.COMPLETED,
                Ride.deleted_at.is_(None),
            )
        )
        total_trips = completed_count.scalar_one()

        avg_result = await self.session.execute(
            select(func.avg(Ride.final_fare)).where(
                Ride.driver_id == driver_id,
                Ride.status == RideStatus.COMPLETED,
                Ride.final_fare.isnot(None),
                Ride.deleted_at.is_(None),
            )
        )
        avg_fare = avg_result.scalar_one() or 0

        duration_result = await self.session.execute(
            select(func.sum(Ride.actual_duration_minutes)).where(
                Ride.driver_id == driver_id,
                Ride.status == RideStatus.COMPLETED,
                Ride.actual_duration_minutes.isnot(None),
                Ride.deleted_at.is_(None),
            )
        )
        total_minutes = duration_result.scalar_one() or 0

        return {
            "total_trips": total_trips,
            "hours_online": round(float(total_minutes) / 60, 1),
            "average_earnings": round(float(avg_fare), 2),
        }

    async def get_batch_driver_trip_counts(
        self, driver_ids: list[UUID]
    ) -> dict[UUID, int]:
        """Completed-ride counts keyed by driver, zero-filled for the misses."""
        if not driver_ids:
            return {}

        result = await self.session.execute(
            select(Ride.driver_id, func.count())
            .where(
                Ride.driver_id.in_(driver_ids),
                Ride.status == RideStatus.COMPLETED,
                Ride.deleted_at.is_(None),
            )
            .group_by(Ride.driver_id)
        )
        counts = {row[0]: row[1] for row in result.all()}
        return {driver_id: counts.get(driver_id, 0) for driver_id in driver_ids}

    async def get_driver_rides_in_period(
        self, driver_id: UUID, start: datetime, end: datetime
    ) -> list[Ride]:
        result = await self.session.execute(
            select(Ride).where(
                Ride.driver_id == driver_id,
                Ride.status == RideStatus.COMPLETED,
                Ride.dropoff_at >= start,
                Ride.dropoff_at <= end,
                Ride.deleted_at.is_(None),
            ).order_by(Ride.dropoff_at.desc())
        )
        return list(result.scalars().all())

    async def get_driver_earnings_today(self, driver_id: UUID, today_start: datetime) -> float:
        result = await self.session.execute(
            select(func.coalesce(func.sum(Ride.final_fare), 0)).where(
                Ride.driver_id == driver_id,
                Ride.status == RideStatus.COMPLETED,
                Ride.dropoff_at >= today_start,
                Ride.deleted_at.is_(None),
            )
        )
        return float(result.scalar_one())

    # ---- Admin Queries ----

    async def get_pending_admin_review(
        self, offset: int = 0, limit: int = 20
    ) -> tuple[list[Ride], int]:
        base_query = select(Ride).where(
            Ride.status == RideStatus.REQUESTED,
            Ride.deleted_at.is_(None),
        )
        count_result = await self.session.execute(
            select(func.count()).select_from(base_query.subquery())
        )
        total = count_result.scalar_one()

        result = await self.session.execute(
            base_query.offset(offset).limit(limit).order_by(Ride.created_at.asc())
        )
        return list(result.scalars().all()), total

    async def get_all_rides_admin(
        self,
        status_filter: str | None = None,
        ride_type_filter: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[Ride], int]:
        conditions = [Ride.deleted_at.is_(None)]
        if status_filter:
            conditions.append(Ride.status == status_filter)
        if ride_type_filter:
            conditions.append(Ride.ride_type == ride_type_filter)

        base_query = select(Ride).where(*conditions)
        count_result = await self.session.execute(
            select(func.count()).select_from(base_query.subquery())
        )
        total = count_result.scalar_one()

        result = await self.session.execute(
            base_query.offset(offset).limit(limit).order_by(Ride.created_at.desc())
        )
        return list(result.scalars().all()), total

    async def get_active_transit_rides(self) -> list[Ride]:
        """Get all rides in active transit states for admin monitoring."""
        result = await self.session.execute(
            select(Ride).where(
                Ride.status.in_([
                    RideStatus.DRIVER_ASSIGNED,
                    RideStatus.DRIVER_EN_ROUTE,
                    RideStatus.DRIVER_ARRIVED,
                    RideStatus.IN_PROGRESS,
                ]),
                Ride.deleted_at.is_(None),
            ).order_by(Ride.created_at.desc())
        )
        return list(result.scalars().all())

    async def get_active_ride_for_rider(self, rider_id: UUID) -> Ride | None:
        """Get rider's current active ride (not cancelled, completed, or no-show)."""
        result = await self.session.execute(
            select(Ride).where(
                Ride.rider_id == rider_id,
                Ride.status.in_(ACTIVE_RIDE_STATUSES),
                Ride.deleted_at.is_(None),
            )
            .order_by(
                _active_ride_priority_order(),
                Ride.scheduled_at.desc(),
                Ride.created_at.desc(),
            )
            .limit(1)
        )
        return result.scalars().first()

    async def get_active_ride_for_driver(self, driver_id: UUID) -> Ride | None:
        """Get driver's current active ride (not cancelled, completed, or no-show)."""
        result = await self.session.execute(
            select(Ride).where(
                Ride.driver_id == driver_id,
                Ride.status.in_(ACTIVE_RIDE_STATUSES),
                Ride.deleted_at.is_(None),
            )
            .order_by(
                _active_ride_priority_order(),
                Ride.scheduled_at.desc(),
                Ride.created_at.desc(),
            )
            .limit(1)
        )
        return result.scalars().first()

    async def get_completed_today_count(self) -> int:
        """Count rides completed today using the configured local timezone."""
        today_start = start_of_local_day_utc(tz_name=settings.DEFAULT_TIMEZONE)
        result = await self.session.execute(
            select(func.count()).where(
                Ride.status == RideStatus.COMPLETED,
                Ride.dropoff_at >= today_start,
                Ride.deleted_at.is_(None),
            )
        )
        return result.scalar_one()

    # ---- Rider Queries (for admin rider management) ----

    async def get_rider_stats(self, rider_id: UUID) -> dict:
        completed_count = await self.session.execute(
            select(func.count()).where(
                Ride.rider_id == rider_id,
                Ride.status == RideStatus.COMPLETED,
                Ride.deleted_at.is_(None),
            )
        )
        total_trips = completed_count.scalar_one()

        spent_result = await self.session.execute(
            select(func.coalesce(func.sum(Ride.final_fare), 0)).where(
                Ride.rider_id == rider_id,
                Ride.status == RideStatus.COMPLETED,
                Ride.final_fare.isnot(None),
                Ride.deleted_at.is_(None),
            )
        )
        total_spent = float(spent_result.scalar_one())

        avg_result = await self.session.execute(
            select(func.avg(Ride.final_fare)).where(
                Ride.rider_id == rider_id,
                Ride.status == RideStatus.COMPLETED,
                Ride.final_fare.isnot(None),
                Ride.deleted_at.is_(None),
            )
        )
        avg_cost = float(avg_result.scalar_one() or 0)

        last_ride_result = await self.session.execute(
            select(func.max(Ride.dropoff_at)).where(
                Ride.rider_id == rider_id,
                Ride.status == RideStatus.COMPLETED,
                Ride.deleted_at.is_(None),
            )
        )
        last_ride_date = last_ride_result.scalar_one()

        first_ride_result = await self.session.execute(
            select(func.min(Ride.created_at)).where(
                Ride.rider_id == rider_id,
                Ride.deleted_at.is_(None),
            )
        )
        first_ride_date = first_ride_result.scalar_one()

        return {
            "total_trips": total_trips,
            "total_spent": round(total_spent, 2),
            "avg_cost": round(avg_cost, 2),
            "last_ride_date": last_ride_date.isoformat() if last_ride_date else None,
            "first_ride_date": first_ride_date.isoformat() if first_ride_date else None,
        }

    async def get_rider_booked_rides(
        self,
        rider: RiderRef,
        admin_ids: list[UUID],
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[Ride], int]:
        riders = _rider_table([rider])
        base_query = (
            select(Ride)
            .join(riders, _belongs_to(riders, admin_ids))
            .where(
                Ride.status.in_(BOOKED_RIDE_STATUSES),
                Ride.deleted_at.is_(None),
            )
        )
        count_result = await self.session.execute(
            select(func.count()).select_from(base_query.subquery())
        )
        total = count_result.scalar_one()

        result = await self.session.execute(
            base_query.order_by(Ride.scheduled_at.desc(), Ride.id)
            .offset(offset)
            .limit(limit)
        )
        return list(result.scalars().all()), total

    async def get_batch_rider_activity(
        self, riders: list[RiderRef], admin_ids: list[UUID]
    ) -> dict:
        """Booking figures per rider for the back office rider pages.

        Trips are counted from the day an admin approves them, by trip date.
        Booking days are the separate days a rider booked on, so ten rides
        booked in one sitting do not read as a daily customer.

        Rides an admin booked with the rider's email count as the rider's own.
        They are also listed, so payment-service can add what was paid for them.
        """
        if not riders:
            return {}

        now = utc_now()
        week_ago = now - timedelta(days=7)
        month_ago = now - timedelta(days=30)
        month_start = local_now(settings.DEFAULT_TIMEZONE).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        next_month_start = (month_start + timedelta(days=32)).replace(day=1)
        prev_month_start = (month_start - timedelta(days=1)).replace(day=1)

        table = _rider_table(riders)
        booked = Ride.status.in_(BOOKED_RIDE_STATUSES)
        past = and_(booked, Ride.scheduled_at <= now)
        booked_on = cast(
            func.timezone(settings.DEFAULT_TIMEZONE, Ride.created_at), Date
        )
        booking_days = func.count(func.distinct(booked_on))

        result = await self.session.execute(
            select(
                table.c.id.label("rider_id"),
                func.count().filter(booked).label("total_trips"),
                func.max(Ride.scheduled_at).filter(past).label("last_ride_date"),
                func.count()
                .filter(past, Ride.scheduled_at >= week_ago)
                .label("trips_last_7d"),
                func.count()
                .filter(past, Ride.scheduled_at >= month_ago)
                .label("trips_last_30d"),
                func.count()
                .filter(
                    booked,
                    Ride.scheduled_at >= month_start,
                    Ride.scheduled_at < next_month_start,
                )
                .label("trips_current_month"),
                func.count()
                .filter(
                    booked,
                    Ride.scheduled_at >= prev_month_start,
                    Ride.scheduled_at < month_start,
                )
                .label("trips_prev_month"),
                booking_days.filter(booked, Ride.created_at >= week_ago).label(
                    "booking_days_7d"
                ),
                booking_days.filter(booked, Ride.created_at >= month_ago).label(
                    "booking_days_30d"
                ),
                func.array_agg(Ride.id)
                .filter(Ride.rider_id != table.c.id)
                .label("admin_booked_ride_ids"),
            )
            .select_from(table)
            .join(Ride, _belongs_to(table, admin_ids))
            .where(Ride.deleted_at.is_(None))
            .group_by(table.c.id)
        )

        activity = {}
        for row in result.mappings():
            figures = dict(row)
            rider_id = figures.pop("rider_id")
            last_ride = figures["last_ride_date"]
            figures["last_ride_date"] = last_ride.isoformat() if last_ride else None
            figures["admin_booked_ride_ids"] = [
                str(ride_id) for ride_id in figures["admin_booked_ride_ids"] or []
            ]
            activity[str(rider_id)] = figures
        return activity
