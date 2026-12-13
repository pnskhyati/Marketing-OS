import os
import sys

os.environ.setdefault("AI_SERVICE_ENV", "test")
os.environ["AI_SERVICE_KEY"] = "test-key"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

KEY = {"X-AI-Service-Key": "test-key"}


@pytest.fixture()
def client():
    return TestClient(create_app())


@pytest.fixture()
def auth():
    return KEY
