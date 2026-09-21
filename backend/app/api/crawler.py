"""Crawler control plane. No scheduler starts from importing this router."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app import database
from app.config import settings
from app.crawler.adapters import HttpFetcher
from app.crawler.artifacts import LocalArtifactStore
from app.crawler.contracts import RunStatus
from app.crawler.errors import CrawlError
from app.crawler.pipeline import CrawlerPipeline
from app.crawler.registry import SOURCE_REGISTRY, SourcePolicyError, get_source
from app.crawler.repository import SqlAlchemyCrawlerRepository
from app.crawler.tasks import enqueue_run

router = APIRouter(prefix="/api/crawler", tags=["crawler"])


def get_pipeline():
    return CrawlerPipeline(HttpFetcher(), SqlAlchemyCrawlerRepository(database.async_session), LocalArtifactStore(settings.artifact_root))


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str
    target: str = Field(min_length=1, max_length=2048)
    schedule_slot: str = Field(min_length=1, max_length=128)


class ReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observation_id: str
    parser_version: str | None = None
    schema_version: str | None = None


def _client_error(exc):
    if isinstance(exc, SourcePolicyError):
        raise HTTPException(403, detail={"category": "policy", "message": "Target is not permitted by source policy"})
    if isinstance(exc, CrawlError):
        raise HTTPException(403 if exc.category.value == "policy" else 409,
                            detail={"category": exc.category.value, "message": "Evidence cannot be replayed under current policy"})
    raise HTTPException(400, detail="Invalid crawler source, target, version or run state")


@router.get("/sources")
async def sources():
    return [get_source(name) for name in SOURCE_REGISTRY]


@router.get("/runs")
async def runs(pipeline=Depends(get_pipeline)):
    return await pipeline.repository.list_runs()


@router.get("/runs/{run_id}")
async def run_detail(run_id: str, pipeline=Depends(get_pipeline)):
    run = await pipeline.repository.get_run(run_id)
    if run is None:
        raise HTTPException(404, "Crawler run not found")
    return run


@router.get("/incidents")
async def incidents(pipeline=Depends(get_pipeline)):
    return await pipeline.repository.list_incidents()


async def _enqueue(run, pipeline):
    token = await pipeline.repository.claim_dispatch(run.id, pipeline.clock())
    if token is None:
        return
    try:
        # Eager mode runs synchronously inside Celery; use a thread so its async
        # task runtime does not nest asyncio.run in FastAPI's running event loop.
        await asyncio.to_thread(enqueue_run, run)
    except Exception:
        await pipeline.repository.finish_dispatch(run.id, token, False)
        # The deterministic queued row remains available for a client retry.
        raise HTTPException(503, "Crawler queue is unavailable; retry the same job identity") from None
    await pipeline.repository.finish_dispatch(run.id, token, True)
    return True


@router.post("/jobs", status_code=status.HTTP_202_ACCEPTED)
async def create_job(body: JobRequest, pipeline=Depends(get_pipeline)):
    try:
        run = await pipeline.prepare(body.source_id, body.target, body.schedule_slot)
    except (ValueError, CrawlError) as exc:
        _client_error(exc)
    expired = (run.status == RunStatus.RUNNING and run.lease_expires_at is not None
               and run.lease_expires_at <= pipeline.clock())
    if run.status == RunStatus.QUEUED or expired:
        if await _enqueue(run, pipeline):
            run.status = RunStatus.QUEUED
    return {"run_id": run.id, "status": run.status.value}


@router.post("/runs/{run_id}/replay")
async def replay(run_id: str, body: ReplayRequest, pipeline=Depends(get_pipeline)):
    observation = await pipeline.repository.get_observation(body.observation_id)
    if observation is None or observation.run_id != run_id:
        raise HTTPException(404, "Observation not found for this run")
    try:
        return await pipeline.replay(body.observation_id, body.parser_version, body.schema_version)
    except (ValueError, CrawlError) as exc:
        _client_error(exc)
    except OSError:
        raise HTTPException(409, "Replay evidence is unavailable") from None


@router.post("/runs/{run_id}/requeue", status_code=status.HTTP_202_ACCEPTED)
async def requeue(run_id: str, pipeline=Depends(get_pipeline)):
    if await pipeline.repository.get_run(run_id) is None:
        raise HTTPException(404, "Crawler run not found")
    try:
        run = await pipeline.repository.requeue(run_id)
    except ValueError:
        raise HTTPException(409, "Only failed or blocked runs can be requeued") from None
    await _enqueue(run, pipeline)
    return {"run_id": run.id, "status": run.status.value}


@router.get("/metrics", include_in_schema=False)
async def metrics():
    if not settings.crawler_metrics_enabled:
        raise HTTPException(404, "Metrics disabled")
    from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
    return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})
