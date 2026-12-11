"""Custom uvicorn entrypoint for bridge-partner-api with monitoring summary route.

Wraps the unmodified vendor Initializer and PingInitializer and registers
MonitoringSummaryService + MonitoringSummaryController from /opt/bridge-custom.
"""

# ruff: noqa: I001

from contextlib import asynccontextmanager

from openg2p_g2p_bridge_partner_api.app import Initializer
from openg2p_fastapi_common.ping import PingInitializer

from monitoring_summary import MonitoringSummaryController, MonitoringSummaryService
from delivery_confirmation import (
    DeliveryConfirmationController,
    DeliveryConfirmationService,
    ensure_delivery_confirmations_table,
)

initializer = Initializer()
PingInitializer()
MonitoringSummaryService()
MonitoringSummaryController().post_init()
DeliveryConfirmationService()
DeliveryConfirmationController().post_init()

app = initializer.return_app()

_orig_lifespan = app.router.lifespan_context


@asynccontextmanager
async def _lifespan_with_delivery_table(fastapi_app):
    async with _orig_lifespan(fastapi_app):
        await ensure_delivery_confirmations_table()
        yield


app.router.lifespan_context = _lifespan_with_delivery_table

if __name__ == "__main__":
    initializer.main()
