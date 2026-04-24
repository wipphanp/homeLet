from fastapi import APIRouter, HTTPException
from app.models.schemas.evaluation import EvaluationRequest, EvaluationResult
from app.services.evaluator import HomeBuyingEvaluator

router = APIRouter()

@router.post("/", response_model=EvaluationResult)
async def evaluate_home_purchase(
    request: EvaluationRequest
):
    try:
        result = HomeBuyingEvaluator.evaluate(request)
        return result
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
