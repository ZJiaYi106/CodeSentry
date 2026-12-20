"""Start the local development server with the same settings as the API."""

import uvicorn

from app.config import get_settings


if __name__ == "__main__":
    settings = get_settings()
    uvicorn.run(
        "app.main:app", host=settings.backend_host, port=settings.backend_port,
        reload=True, reload_dirs=["app"],
    )
