from fastapi import APIRouter, Depends, Request, Response
from prometheus_client import generate_latest

from app.auth.deps import require_metrics_access
from app.metrics import CONTENT_TYPE

router = APIRouter()


@router.get("/metrics", include_in_schema=False, dependencies=[Depends(require_metrics_access)])
async def metrics(request: Request) -> Response:
    return Response(generate_latest(request.app.state.metrics.registry), media_type=CONTENT_TYPE)
