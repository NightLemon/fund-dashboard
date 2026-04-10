import asyncio
import json
import logging
from datetime import datetime

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.services.estimation_engine import estimation_engine
from app.utils.market_calendar import is_market_open

logger = logging.getLogger(__name__)
router = APIRouter()

# Connected WebSocket clients
_clients: set[WebSocket] = set()
_MAX_WS_CLIENTS = 20


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    if len(_clients) >= _MAX_WS_CLIENTS:
        await ws.close(code=1013, reason="Too many connections")
        return
    await ws.accept()
    _clients.add(ws)
    logger.info("WebSocket client connected, total: %d", len(_clients))
    try:
        while True:
            # Keep connection alive, receive pings
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.warning("WebSocket error, removing client")
    finally:
        _clients.discard(ws)
        logger.info("WebSocket client disconnected, total: %d", len(_clients))


async def broadcast_estimations():
    if not _clients:
        return

    estimations = estimation_engine.get_all_estimations()
    payload = json.dumps({
        "type": "estimation_update",
        "timestamp": datetime.now().isoformat(),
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
            }
            for est in estimations.values()
        ],
    })

    dead = set()
    for ws in list(_clients):
        try:
            await ws.send_text(payload)
        except Exception:
            dead.add(ws)
    for ws in dead:
        _clients.discard(ws)
