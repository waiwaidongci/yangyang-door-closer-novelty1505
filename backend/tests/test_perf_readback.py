"""28-way concurrent read-back latency (P95 <= 300 ms) against a live server."""
import asyncio
import statistics
import threading
import time

import httpx
import pytest
import uvicorn

from src.app import app
from src.domain.fixture import sample_rows
from src.services.compute import process_one


PORT = 18999
USER = "analyst"
PASSWORD = "Local-door-2026!"
CONCURRENCY = 28
ROUNDS = 6


@pytest.fixture(scope="module")
def server():
    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning", lifespan="off")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "API did not start"
    yield f"http://127.0.0.1:{PORT}"
    server.should_exit = True
    thread.join(timeout=10)


def _seed_run(base):
    with httpx.Client(base_url=base, timeout=30) as client:
        token = client.post("/api/auth/login", json={"username": USER, "password": PASSWORD}).json()
        headers = {"Authorization": f"Bearer {token['access_token']}"}
        response = client.post("/api/closer-bench",
                               json={"name": f"perf-{time.time_ns()}", "rows": sample_rows()},
                               headers=headers)
        assert response.status_code == 201, response.text
        response = client.post("/api/runs", json={"dataset_id": response.json()["id"]},
                               headers=headers)
        assert response.status_code == 202, response.text
        run_id = response.json()["id"]
        while process_one():
            pass
        token = client.post("/api/auth/login", json={"username": "reviewer", "password": PASSWORD}).json()
        reviewer = {"Authorization": f"Bearer {token['access_token']}"}
        receipt = client.put(f"/api/runs/{run_id}/review",
                             json={"verdict": "approve", "note": "Concurrent read-back baseline."},
                             headers=reviewer).json()
        assert receipt["version"] == 1
    return headers, run_id


async def _read(client, path, headers):
    started = time.perf_counter()
    response = await client.get(path, headers=headers)
    elapsed = time.perf_counter() - started
    assert response.status_code == 200, response.text
    payload = response.json()
    for control in payload.get("controls", payload.get("reference", {}).get("controls", [])):
        assert control["readings"] and control["margin"] is not None
    return elapsed


def test_28_way_read_p95_under_300_ms(server):
    headers, run_id = _seed_run(server)
    paths = [f"/api/runs/{run_id}/review", f"/api/runs/{run_id}/release",
             f"/api/runs/{run_id}/release/pattern-catalog?limit=100",
             f"/api/runs/{run_id}/reference"]

    async def measure():
        timings = []
        async with httpx.AsyncClient(base_url=server, timeout=30,
                                     limits=httpx.Limits(max_connections=CONCURRENCY)) as client:
            for _ in range(ROUNDS):
                tasks = [_read(client, paths[index % len(paths)], headers)
                         for index in range(CONCURRENCY)]
                timings.extend(await asyncio.gather(*tasks))
        return timings

    timings = asyncio.run(measure())
    timings.sort()
    p95 = timings[int(len(timings) * 0.95) - 1]
    assert p95 <= 0.300, f"P95 {p95 * 1000:.0f} ms exceeds 300 ms"
    print(f"samples={len(timings)} p50={statistics.median(timings)*1000:.0f}ms "
          f"p95={p95*1000:.0f}ms max={timings[-1]*1000:.0f}ms")
