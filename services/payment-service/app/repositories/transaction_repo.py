from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.transaction import Transaction
from mediride_common.schemas.enums import PaymentStatus, TransactionType


class TransactionRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, transaction: Transaction) -> Transaction:
        self.session.add(transaction)
        await self.session.flush()
        return transaction

    async def get_by_id(self, tx_id: UUID) -> Transaction | None:
        result = await self.session.execute(
            select(Transaction).where(Transaction.id == tx_id)
        )
        return result.scalar_one_or_none()

    async def get_by_ride_id(self, ride_id: UUID) -> list[Transaction]:
        result = await self.session.execute(
            select(Transaction).where(Transaction.ride_id == ride_id)
        )
        return list(result.scalars().all())

    async def get_by_reference_id(self, reference_id: str) -> Transaction | None:
        result = await self.session.execute(
            select(Transaction).where(Transaction.reference_id == reference_id)
        )
        return result.scalar_one_or_none()

    async def get_by_order_id(self, order_id: str) -> Transaction | None:
        result = await self.session.execute(
            select(Transaction)
            .where(Transaction.description == f"Mobile PaymentIntent order_id={order_id}")
            .order_by(Transaction.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def update(self, transaction: Transaction, **kwargs) -> Transaction:
        for key, value in kwargs.items():
            if hasattr(transaction, key):
                setattr(transaction, key, value)
        await self.session.flush()
        return transaction

    async def get_by_user(
        self, user_id: UUID, offset: int = 0, limit: int = 20,
        tx_type: str | None = None,
    ) -> tuple[list[Transaction], int]:
        conditions = [Transaction.user_id == user_id]
        if tx_type:
            conditions.append(Transaction.transaction_type == tx_type)

        base_query = select(Transaction).where(*conditions)

        count_result = await self.session.execute(
            select(func.count()).select_from(base_query.subquery())
        )
        total = count_result.scalar_one()

        result = await self.session.execute(
            base_query.offset(offset).limit(limit).order_by(Transaction.created_at.desc())
        )
        return list(result.scalars().all()), total

    async def get_rider_spending(
        self, riders: dict[UUID, list[UUID]], admin_ids: list[UUID]
    ) -> dict[str, dict]:
        """Money received per rider: completed ride payments less refunds.

        ``riders`` maps each rider to the rides an admin booked for them. Those
        were paid from the admin's account. Matching on admin_ids as well keeps
        the driver's earnings for the same ride out of the total.
        """
        own = await self._sum_payments(
            Transaction.user_id, Transaction.user_id.in_(list(riders))
        )
        ride_ids = [ride_id for rides in riders.values() for ride_id in rides]
        by_ride = {}
        if ride_ids and admin_ids:
            by_ride = await self._sum_payments(
                Transaction.ride_id,
                Transaction.ride_id.in_(ride_ids),
                Transaction.user_id.in_(admin_ids),
            )

        spending = {}
        for rider_id, rides in riders.items():
            sums = [own.get(rider_id), *(by_ride.get(ride_id) for ride_id in rides)]
            sums = [s for s in sums if s]
            if sums:
                spending[str(rider_id)] = {
                    "total_spent": float(sum(s.total for s in sums)),
                    "paid_trips": sum(s.paid_trips for s in sums),
                }
        return spending

    async def _sum_payments(self, key, *conditions) -> dict:
        paid = Transaction.transaction_type == TransactionType.RIDE_PAYMENT
        result = await self.session.execute(
            select(
                key.label("key"),
                func.sum(
                    case((paid, Transaction.amount), else_=-Transaction.amount)
                ).label("total"),
                func.count(func.distinct(Transaction.ride_id))
                .filter(paid)
                .label("paid_trips"),
            )
            .where(
                *conditions,
                Transaction.status == PaymentStatus.COMPLETED,
                Transaction.transaction_type.in_(
                    [TransactionType.RIDE_PAYMENT, TransactionType.REFUND]
                ),
            )
            .group_by(key)
        )
        return {row.key: row for row in result.all()}
