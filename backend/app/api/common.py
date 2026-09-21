import asyncio
from typing import Annotated
from weakref import WeakValueDictionary

from fastapi import HTTPException, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.fund import Fund
from app.schemas.fund import FUND_CODE_PATTERN


FundCodePath = Annotated[
    str, Path(pattern=FUND_CODE_PATTERN, min_length=6, max_length=6)
]


class SafeValidationRoute(APIRoute):
    """Do not echo rejected NaN/Infinity inputs into a strict JSON response."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def validated(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # Python's JSON parser also accepts NaN/Infinity (or 1e309).
                # Pydantic rejects them, but echoing the original `input` in the
                # default error response would make JSON serialization fail.
                errors = [
                    {key: error[key] for key in ("loc", "msg", "type")}
                    for error in exc.errors()
                ]
                raise HTTPException(422, detail=errors) from exc

        return validated


# Serialize fund/position mutations for a code in this process. Weak references
# avoid retaining locks for every unsuccessful lookup for the life of the server.
_fund_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def fund_lock(code: str) -> asyncio.Lock:
    lock = _fund_locks.get(code)
    if lock is None:
        lock = asyncio.Lock()
        _fund_locks[code] = lock
    return lock


async def require_active_fund(code: str, db: AsyncSession) -> Fund:
    # Do not trust a previously loaded identity-map entry after an awaited fetch.
    fund = await db.get(Fund, code, populate_existing=True)
    if fund is None or not fund.is_active:
        raise HTTPException(404, f"Fund {code} is not tracked")
    return fund