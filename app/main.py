from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from app.api.v1.api import api_router
from app.core.config import settings

app = FastAPI(
    title="GharSoch - Home Buying Decision Intelligence",
    description="Production-grade platform for intelligent home buying decisions.",
    version="1.1.0"
)

# Mount static files
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Setup templates
templates = Jinja2Templates(directory="app/templates")

@app.get("/")
async def root(request: Request):
    return templates.TemplateResponse(request, "index.html", {"request": request})

@app.get("/evaluate")
async def evaluate_page(request: Request):
    return templates.TemplateResponse(request, "evaluate.html", {"request": request})

@app.get("/terms")
async def terms_page(request: Request):
    return templates.TemplateResponse(request, "terms.html", {"request": request})

# Include API router
app.include_router(api_router, prefix="/api/v1")
