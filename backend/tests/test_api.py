import asyncio

import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base, get_db
from app.main import app
from app.models.user import User


@pytest.mark.asyncio
async def test_health():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"


@pytest.mark.asyncio
async def test_detect_endpoint():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/logs/detect",
            data={"sample_content": "Sep 13 10:32:21 server01 sshd: Failed password"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["detected_format"] == "syslog"
        assert data["confidence"] > 0.8


@pytest.mark.asyncio
async def test_parsers_list():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/parsers")
        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 5
        keys = [p["format_key"] for p in data]
        assert "json" in keys
        assert "apache" in keys
        assert "syslog" in keys


@pytest.mark.asyncio
async def test_benchmark_endpoint():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/api/v1/analytics/benchmark?num_records=500")
        assert response.status_code == 200
        data = response.json()
        assert data["total_records_tested"] == 500
        assert data["pipeline_throughput_logs_per_sec"] > 1000
        assert data["success_rate_percent"] == 100.0


@pytest.mark.asyncio
async def test_first_demo_requests_share_one_viewer(tmp_path, monkeypatch):
    database_file = (tmp_path / "fresh-demo.db").as_posix()
    engine = create_async_engine(f"sqlite+aiosqlite:///{database_file}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def isolated_session():
        async with session_factory() as session:
            yield session

    monkeypatch.setattr(settings, "REQUIRE_AUTH", False)
    monkeypatch.setitem(app.dependency_overrides, get_db, isolated_session)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            responses = await asyncio.gather(
                *(client.get("/api/v1/auth/me") for _ in range(6))
            )
        assert all(response.status_code == 200 for response in responses)
        ids = {response.json()["id"] for response in responses}
        assert len(ids) == 1
        async with session_factory() as session:
            viewers = (await session.execute(select(User))).scalars().all()
        assert len(viewers) == 1
        assert viewers[0].role == "viewer"
    finally:
        await engine.dispose()
