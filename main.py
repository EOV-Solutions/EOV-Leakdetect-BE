"""ASGI entrypoint — EOV LeakDetect Backend API.

    uvicorn main:app --host 0.0.0.0 --port 8000
"""

from app.core.factory import create_app

app = create_app()
