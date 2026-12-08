"""Session fixtures: one pool per test process, schema installed once.

The FastAPI lifespan opens and closes its own pool; tests therefore drive the
ASGI app without lifespan (plain TestClient) and own the pool themselves.
"""
import pytest

from src.database import migrate, pool


@pytest.fixture(scope="session", autouse=True)
def database():
    pool.open(wait=True)
    try:
        migrate()
        from scripts.seed_demo import seed
        seed()
        yield
    finally:
        pool.close()
