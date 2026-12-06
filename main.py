"""FastAPI application entry point."""

import os

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import config
from app.routers import image, pages, video

app = FastAPI(title="BOS Image Analysis")
os.makedirs(config.VIDEOS_DIR, exist_ok=True)

app.include_router(pages.router)
app.include_router(image.router)
app.include_router(video.router)
app.mount("/static", StaticFiles(directory="static"), name="static")
