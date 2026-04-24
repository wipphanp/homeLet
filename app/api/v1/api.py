from fastapi import APIRouter
from .endpoints import evaluation

api_router = APIRouter()
api_router.include_router(evaluation.router, prefix="/evaluate", tags=["evaluation"])
