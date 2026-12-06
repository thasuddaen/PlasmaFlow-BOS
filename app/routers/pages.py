"""HTML page routes."""

from fastapi import APIRouter
from fastapi.responses import FileResponse

router = APIRouter()


@router.get("/")
async def root():
    """Landing page."""
    return FileResponse("static/home.html")


@router.get("/reftest")
async def reftest_page():
    """Ref/Test photo analysis page."""
    return FileResponse("static/index.html")


@router.get("/video")
async def video_page():
    """Video mode page."""
    return FileResponse("static/video.html")
