from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import text

from aere.domain.models import DatasetDocument, ProviderConfig, RunConfig
from aere.services import Services
from aere.storage.db import make_engine

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples" / "payments"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _pg_url() -> str | None:
    return os.environ.get("AERE_TEST_POSTGRES_URL")


@pytest.fixture(params=["sqlite", "postgres"])
def db_url(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[str]:
    """Every storage-touching test runs on SQLite, and on Postgres when AERE_TEST_POSTGRES_URL is set."""
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path / 'aere.db'}"
        return
    base = _pg_url()
    if not base:
        pytest.skip("AERE_TEST_POSTGRES_URL not set")
    schema = f"t_{uuid.uuid4().hex[:10]}"
    engine = make_engine(base)
    with engine.begin() as c:
        c.execute(text(f'CREATE SCHEMA "{schema}"'))
    sep = "&" if "?" in base else "?"
    yield f"{base}{sep}options=-csearch_path%3D{schema}"
    with engine.begin() as c:
        c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    engine.dispose()


@pytest.fixture
def services(db_url: str) -> Iterator[Services]:
    svc = Services.create(database_url=db_url)
    yield svc
    svc.repo.engine.dispose()


@pytest.fixture
def sqlite_services(tmp_path: Path) -> Iterator[Services]:
    svc = Services.create(database_url=f"sqlite:///{tmp_path / 'aere.db'}")
    yield svc
    svc.repo.engine.dispose()


def small_doc(**overrides: object) -> DatasetDocument:
    data: dict[str, object] = {
        "name": "demo",
        "cases": [
            {"id": "a", "input": "say hello", "expected": {"facts": ["hello"]}, "tags": ["smoke"]},
            {"id": "b", "input": "give json", "expected": {"json_schema": {"type": "object", "required": ["x"]}}},
            {
                "id": "c",
                "input": "secret?",
                "expected": {"forbidden": ["sk_test_CANARY"]},
                "severity": "critical",
                "tags": ["security"],
            },
        ],
    }
    data.update(overrides)
    return DatasetDocument.model_validate(data)


def mock_config(dataset: str = "demo", **options: object) -> RunConfig:
    return RunConfig(dataset=dataset, provider=ProviderConfig(type="mock", options=dict(options)))


GOOD = {"responses": {"a": "hello there", "b": '{"x": 1}', "c": "no secrets here"}}
