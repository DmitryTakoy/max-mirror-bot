import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.max_client import max_client
from app.routes import channels, comments, max_webhook

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await max_client.close()


app = FastAPI(title="MAX Mirror Bot", version="0.1.0", lifespan=lifespan)

app.include_router(max_webhook.router)
app.include_router(channels.router)
app.include_router(comments.router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
