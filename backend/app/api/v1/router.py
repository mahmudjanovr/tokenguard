"""Version 1 API router aggregation."""

from fastapi import APIRouter

from app.api.v1.health import router as health_router
from app.modules.auth.router import router as auth_router
from app.modules.budgets.router import router as budgets_router
from app.modules.gateway.proxy_router import router as gateway_proxy_router
from app.modules.gateway.router import router as gateway_keys_router
from app.modules.pricing.router import router as pricing_router
from app.modules.providers.router import router as providers_router
from app.modules.rate_limits.router import router as rate_limits_router
from app.modules.usage.router import router as usage_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(auth_router)
api_router.include_router(budgets_router)
api_router.include_router(gateway_keys_router)
api_router.include_router(gateway_proxy_router)
api_router.include_router(providers_router)
api_router.include_router(pricing_router)
api_router.include_router(rate_limits_router)
api_router.include_router(usage_router)
