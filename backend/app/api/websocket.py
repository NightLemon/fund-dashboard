import asyncio
import json
import logging
from datetime import datetime

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.services.estimation_engine import estimation_engine
from app.utils.market_calendar import is_market_open, market_now

logger = logging.getLogger(__name__)
router = APIRouter()

# Only accepted sockets are broadcast targets; handshakes reserve quota separately.
_clients: set[WebSocket] = set()
_pending_clients: set[WebSocket] = set()
_MAX_WS_CLIENTS = 20


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    if len(_clients) + len(_pending_clients) >= _MAX_WS_CLIENTS:
        await ws.close(code=1013, reason="Too many connections")
        return
    # Reserve a slot before the first await so simultaneous handshakes cannot
    # all pass the capacity check. Pending sockets must never receive broadcasts.
    _pending_clients.add(ws)
    try:
        await ws.accept()
        _pending_clients.discard(ws)
        _clients.add(ws)
        logger.info("WebSocket client connected, total: %d", len(_clients))
        while True:
            # Keep connection alive, receive pings
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.warning("WebSocket error, removing client")
    finally:
        _pending_clients.discard(ws)
        _clients.discard(ws)
        logger.info("WebSocket client disconnected, total: %d", len(_clients))


async def broadcast_estimations():
    if not _clients:
        return

    estimations = estimation_engine.get_all_estimations()
    payload = json.dumps({
        "type": "estimation_update",
        "timestamp": market_now().isoformat(),
        "market_open": is_market_open(),
        "funds": [
            {
                "code": est.fund_code,
                "base_nav": est.base_nav,
                "estimated_nav": est.estimated_nav,
                "estimated_change_pct": est.estimated_change_pct,
                "disclosed_stock_weight": est.disclosed_stock_weight,
                "is_index_fund": est.is_index_fund,
                "tracking_index_name": est.tracking_index_name,
                "method": est.method,
                "input_run_ids": est.input_run_ids,
                "as_of": est.timestamp.isoformat(),
                "coverage_pct": est.disclosed_stock_weight,
                "quality_flags": est.quality_flags,
            }
            for est in estimations.values()
        ],
    })

    async def send(ws):
        try:
            await asyncio.wait_for(ws.send_text(payload), timeout=5)
        except Exception:
            _clients.discard(ws)

    await asyncio.gather(*(send(ws) for ws in list(_clients)))
