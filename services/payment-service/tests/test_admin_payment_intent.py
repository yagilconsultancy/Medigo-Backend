"""An admin who books on the web booking site can pay for that ride."""
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.v1 import mobile_payment_endpoints as endpoints
from app.services.mobile_payment_service import MobilePaymentService
from mediride_common.exceptions import MediRideError
from tests.test_mobile_payment_service import (
    RIDE_ID,
    _DummyPmRepo,
    _DummyRideClient,
    _DummyStripeClient,
    _DummyTxRepo,
    _ride,
)


async def _post(role, user_id, ride_owner):
    stripe = _DummyStripeClient()
    service = MobilePaymentService(
        pm_repo=_DummyPmRepo(),
        tx_repo=_DummyTxRepo(),
        stripe_client=stripe,
        ride_client=_DummyRideClient(_ride(ride_owner)),
    )
    app = FastAPI()
    app.include_router(endpoints.router)
    app.dependency_overrides[endpoints._get_mobile_payment_service] = lambda: service

    @app.exception_handler(MediRideError)
    async def _handle(request, exc):
        from fastapi.responses import JSONResponse

        return JSONResponse({"error": exc.message}, status_code=exc.status_code)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/payment-intent",
            json={
                "amount": 40.0,
                "currency": "CAD",
                "order_id": str(RIDE_ID),
                "setup_future_usage": "on_session",
            },
            headers={
                "X-User-ID": str(user_id),
                "X-User-Role": role,
                "X-User-Email": "someone@example.com",
            },
        )
    return response, stripe


@pytest.mark.asyncio
async def test_admin_can_pay_for_a_ride_they_booked_without_saving_the_card():
    admin = uuid4()
    response, stripe = await _post("admin", admin, admin)
    assert response.status_code == 200, response.text
    assert stripe.calls[0]["amount"] == 40.0
    assert stripe.calls[0]["setup_future_usage"] is None


@pytest.mark.asyncio
async def test_admin_cannot_pay_for_someone_elses_ride():
    response, stripe = await _post("admin", uuid4(), uuid4())
    assert response.status_code == 404
    assert stripe.calls == []


@pytest.mark.asyncio
async def test_rider_payment_is_unchanged():
    rider = uuid4()
    response, stripe = await _post("rider", rider, rider)
    assert response.status_code == 200, response.text
    assert stripe.calls[0]["setup_future_usage"] == "on_session"


@pytest.mark.asyncio
async def test_business_is_still_refused():
    user = uuid4()
    response, stripe = await _post("business", user, user)
    assert response.status_code == 403
    assert stripe.calls == []
