"""All Bookings (back office) is listed by trip date, latest first."""

from datetime import datetime

import pytest
from sqlalchemy import Column, DateTime, MetaData, String, Table, create_engine, insert
from sqlalchemy.dialects import postgresql

from app.repositories.admin_booking_repo import AdminBookingRepository


class _Result:
    def scalar_one(self):
        return 0

    def scalars(self):
        return self

    def all(self):
        return []


class _RecordingSession:
    def __init__(self):
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        return _Result()


async def _list_statement(**kwargs):
    session = _RecordingSession()
    await AdminBookingRepository(session).get_all_bookings(**kwargs)
    return session.statements[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [None, "pending", "approved", "completed", "declined"])
async def test_every_tab_is_sorted_by_trip_date_latest_first(status):
    statement = await _list_statement(status_filter=status, offset=10, limit=10)
    sql = " ".join(str(statement.compile(dialect=postgresql.dialect())).split())

    assert (
        "ORDER BY rides.scheduled_at DESC, rides.created_at DESC, rides.id DESC LIMIT"
        in sql
    )


@pytest.mark.asyncio
async def test_order_holds_across_pages():
    """Run the real ORDER BY on rows whose creation order differs from trip order."""
    statement = await _list_statement()
    engine = create_engine("sqlite://")
    metadata = MetaData()
    rides = Table(
        "rides",
        metadata,
        Column("id", String),
        Column("scheduled_at", DateTime),
        Column("created_at", DateTime),
    )
    metadata.create_all(engine)

    trips = [
        ("mar-05", datetime(2027, 3, 5), datetime(2026, 12, 1)),
        ("jan-01-older", datetime(2027, 1, 1), datetime(2026, 12, 2)),
        ("dec-25", datetime(2026, 12, 25), datetime(2026, 12, 20)),
        ("jan-01-newer", datetime(2027, 1, 1), datetime(2026, 12, 3)),
    ]
    order_by = ", ".join(str(clause) for clause in statement._order_by_clauses)

    with engine.begin() as connection:
        connection.execute(
            insert(rides),
            [{"id": i, "scheduled_at": s, "created_at": c} for i, s, c in trips],
        )
        pages = [
            connection.exec_driver_sql(
                f"SELECT id FROM rides ORDER BY {order_by} LIMIT 2 OFFSET {offset}"
            ).scalars().all()
            for offset in (0, 2)
        ]

    assert pages == [["mar-05", "jan-01-newer"], ["jan-01-older", "dec-25"]]
