"""Ephemeral Playwright rendering for the explicitly allowlisted local lab only."""

import asyncio

import httpx

from app.crawler.adapters import HttpFetcher, HttpFetchResult
from app.crawler.contracts import ErrorCategory, SourceMode
from app.crawler.errors import CrawlError, response_error
from app.crawler.registry import canonicalize_target


class PlaywrightFetcher:
    def __init__(self, *, playwright_factory=None, http_client: httpx.AsyncClient | None = None, limiter=None, limiter_factory=None):
        self.playwright_factory, self.http_client, self.limiter = playwright_factory, http_client, limiter
        self.limiter_factory = limiter_factory

    async def fetch(self, source, target):
        if source.mode != SourceMode.BROWSER or not source.local_only:
            raise CrawlError(ErrorCategory.POLICY, "Browser execution requires an approved local browser source", blocked=True)
        target = canonicalize_target(source, target)
        from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout
        factory = self.playwright_factory or async_playwright
        context = browser = None
        try:
            async with asyncio.timeout(source.timeout_seconds):
                async with factory() as runtime:
                    browser = await runtime.chromium.launch(headless=True)
                    try:
                        context = await browser.new_context(accept_downloads=False, service_workers="block")
                        async with httpx.AsyncClient(trust_env=False) as owned_client:
                            client = self.http_client or owned_client
                            return await self._render(context, source, target, client)
                    finally:
                        if context is not None:
                            await context.close()
                        await browser.close()
        except (TimeoutError, PlaywrightTimeout) as exc:
            raise CrawlError(ErrorCategory.TIMEOUT, "Browser rendering timed out", retryable=True) from exc

    async def _render(self, context, source, target, client):
        blocked = []
        total = [0]
        responses = {}

        async def route_request(route):
            request = route.request
            try:
                approved = canonicalize_target(source, request.url)
                if request.method not in ("GET", "HEAD"):
                    raise CrawlError(ErrorCategory.POLICY, "Browser writes are forbidden", blocked=True)
                from urllib.parse import urlsplit
                resource_limiter = self.limiter_factory(urlsplit(approved).hostname) if self.limiter_factory else self.limiter
                if resource_limiter is not None:
                    await resource_limiter.acquire()
                # A bounded streaming transport fulfills every browser request.
                # It forwards no cookies/authentication and never follows redirects.
                result = await HttpFetcher(client).fetch(source, approved)
                resource_error = response_error(result.status_code, result.body, result.headers)
                if approved != target and resource_error and resource_error.blocked:
                    raise resource_error
                total[0] += len(result.body)
                if total[0] > source.max_body_bytes:
                    raise CrawlError(ErrorCategory.POLICY, "Browser response budget exceeded", blocked=True)
                if 300 <= result.status_code < 400:
                    location = next((v for k, v in result.headers.items() if k.lower() == "location"), "")
                    from urllib.parse import urljoin
                    canonicalize_target(source, urljoin(approved, location))
                if any(k.lower() == "content-disposition" and "attachment" in v.lower() for k, v in result.headers.items()):
                    raise CrawlError(ErrorCategory.POLICY, "Browser downloads are forbidden", blocked=True)
                responses[approved] = result
                # Strip state-setting and authentication headers before browser exposure.
                headers = {k: v for k, v in result.headers.items() if k.lower() not in (
                    "set-cookie", "set-cookie2", "www-authenticate", "proxy-authenticate", "content-encoding", "content-length")}
                await route.fulfill(status=result.status_code, body=result.body, headers=headers)
            except Exception as exc:
                blocked.append(exc if isinstance(exc, CrawlError) else CrawlError(ErrorCategory.POLICY, "Browser request rejected by source policy", blocked=True))
                await route.abort("blockedbyclient")

        await context.route("**/*", route_request)
        # WebSockets bypass ordinary HTTP routing in Chromium unless explicitly blocked.
        await context.route_web_socket("**/*", lambda socket: socket.close())
        page = await context.new_page()
        page.set_default_timeout(source.timeout_seconds * 1000)
        page.on("download", lambda _: blocked.append(CrawlError(ErrorCategory.POLICY, "Download attempt blocked", blocked=True)))
        try:
            response = await page.goto(target, wait_until="domcontentloaded", timeout=source.timeout_seconds * 1000)
            if blocked:
                raise blocked[0]
            initial = responses.get(target)
            if initial is None or response is None:
                raise CrawlError(ErrorCategory.POLICY, "Browser navigation produced no approved response", blocked=True)
            failure = response_error(initial.status_code, initial.body, initial.headers)
            if failure:
                return initial
            # The local fixture's stable data-test selectors survive its deliberate id mutation.
            await page.locator('[data-test="quote-card"]').wait_for(state="visible")
            await page.locator("#load-more").click()
            await page.locator('[data-test="lazy-record"]').first.wait_for(state="visible")
            frame = page.frame_locator('iframe[title="embedded crawler target"]')
            await frame.locator('[data-test="iframe-record"]').wait_for(state="visible")
            snapshots = [await page.content()]
            for child in page.frames:
                if child != page.main_frame:
                    canonicalize_target(source, child.url)
                    snapshots.append('<template data-crawler-frame="captured">' + await child.content() + '</template>')
            if blocked:
                raise blocked[0]
            final_url = canonicalize_target(source, page.url)
            if final_url != target:
                raise CrawlError(ErrorCategory.POLICY, "Browser navigation changed the approved target", blocked=True)
            body = "\n".join(snapshots).encode("utf-8")
            if len(body) > source.max_body_bytes:
                raise CrawlError(ErrorCategory.POLICY, "Rendered snapshot exceeds size limit", blocked=True)
            return HttpFetchResult(initial.status_code, body, {"content-type": "text/html; charset=utf-8"}, final_url)
        except Exception:
            if blocked:
                raise blocked[0]
            raise
