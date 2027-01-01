from fastapi import APIRouter, Depends

from backend.api.v1 import audit, health, incidents, internal, overview, slack
from backend.config import get_settings
from backend.security.dashboard import require_dashboard_auth, require_internal_key

api_router = APIRouter()

# Root health check
api_router.include_router(health.router)

# v1 routes — auth will be added here when JWT is implemented
v1 = APIRouter(prefix=get_settings().api_v1_prefix)
signed_in = [Depends(require_dashboard_auth)]
v1.include_router(overview.router, dependencies=signed_in)
v1.include_router(incidents.router, dependencies=signed_in)
v1.include_router(slack.router, dependencies=signed_in)
v1.include_router(audit.router, dependencies=signed_in)
v1.include_router(slack.webhook_router)
v1.include_router(internal.router, dependencies=[Depends(require_internal_key)])

api_router.include_router(v1)
