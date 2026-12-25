from fastapi import APIRouter, Depends

from csf_downloader.web.deps import require_api_key
from csf_downloader.web.routes.v1.collection import collection_router
from csf_downloader.web.routes.v1.config_routes import config_router
from csf_downloader.web.routes.v1.jobs import jobs_router
from csf_downloader.web.routes.v1.operations import operations_router
from csf_downloader.web.routes.v1.system import system_router

api_v1_router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_api_key)])
api_v1_router.include_router(system_router)
api_v1_router.include_router(collection_router)
api_v1_router.include_router(operations_router)
api_v1_router.include_router(config_router)
api_v1_router.include_router(jobs_router)

__all__ = ["api_v1_router"]
