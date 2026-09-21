"""Read-only live probes. Run manually; never touches the application database."""
import argparse
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.akshare_client import akshare_client, INDEX_NAME_TO_SECID
from app.utils.market_calendar import market_now


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Allow read-only requests to public sources")
    args = parser.parse_args()
    if not args.live:
        parser.error("Pass --live to explicitly enable external network requests")
    failed = []

    def probe(name, operation):
        start = time.monotonic()
        try:
            result = operation()
            print(json.dumps({"probe": name, "ok": True,
                              "seconds": round(time.monotonic() - start, 2), "result": result},
                             ensure_ascii=True, default=lambda value: value.isoformat() if isinstance(value, datetime) else str(value)))
        except Exception as exc:
            failed.append(name)
            print(json.dumps({"probe": name, "ok": False, "error": str(exc)}, ensure_ascii=True))

    def holdings():
        rows = akshare_client.fetch_fund_holdings("110011", str(market_now().year))
        if not rows:
            raise ValueError("Expected disclosed stock holdings for 110011")
        return {"count": len(rows), "quarter": rows[0].quarter}

    def history():
        rows = akshare_client.fetch_fund_nav_history("110011")
        if not rows or rows[-1].cumulative_nav is None:
            raise ValueError("Missing NAV history/cumulative NAV")
        return {"count": len(rows), "latest": asdict(rows[-1])}

    def stocks():
        expected = {"600519", "000001", "00700", "920002"}
        rows = akshare_client.fetch_stock_prices_batch(expected)
        if expected - rows.keys():
            raise ValueError(f"Missing quotes: {sorted(expected - rows.keys())}")
        return {code: asdict(row) for code, row in rows.items()}

    def indices():
        expected = {row.secid for row in INDEX_NAME_TO_SECID.values()}
        rows = akshare_client.fetch_index_prices(sorted(expected))
        required = {"1.000300", "0.399006", "100.HSI", "100.HSTECH", "100.NDX", "100.SPX"}
        if required - rows.keys():
            raise ValueError(f"Missing representative indices: {sorted(required - rows.keys())}")
        return {"available": len(rows), "total": len(expected),
                "unsupported_or_unavailable": sorted(expected - rows.keys())}

    probe("fund_catalog", lambda: {"count": len(akshare_client.fetch_fund_list())})
    probe("holdings", holdings)
    probe("nav_history", history)
    probe("tracking_index", lambda: asdict(akshare_client.fetch_fund_tracking_index("000961")))
    probe("stock_quotes", stocks)
    probe("index_quotes", indices)
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())