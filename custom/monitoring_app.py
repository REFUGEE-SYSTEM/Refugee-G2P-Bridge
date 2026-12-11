"""Custom uvicorn entrypoint for bridge-partner-api with monitoring summary route.

Wraps the unmodified vendor Initializer and PingInitializer and registers
MonitoringSummaryService + MonitoringSummaryController from /opt/bridge-custom.
"""

# ruff: noqa: I001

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


@app.on_event("startup")
async def _ensure_delivery_table_on_startup():
    await ensure_delivery_confirmations_table()

if __name__ == "__main__":
    initializer.main()
