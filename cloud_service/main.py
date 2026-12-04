"""Cloud service HTTP endpoints."""

from fastapi import FastAPI

app = FastAPI()


@app.get("/health")
async def health() -> dict[str, str]:
    """Return the cloud service's liveness status."""
    return {"status": "ok"}
