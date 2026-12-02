from __future__ import annotations

import pytest
from sqlalchemy import inspect

from aere.domain.models import RunStatus
from aere.services import InvalidDatasetError, Services
from aere.storage.db import make_engine, upgrade
from aere.storage.repository import ConflictError, NotFoundError
from aere.storage.tables import Base
from tests.conftest import GOOD, mock_config, small_doc

pytestmark = pytest.mark.anyio


def test_migrations_create_schema_matching_models(db_url: str) -> None:
    engine = make_engine(db_url)
    upgrade(engine)
    upgrade(engine)  # idempotent
    tables = set(inspect(engine).get_table_names())
    assert set(Base.metadata.tables) <= tables
    for name, table in Base.metadata.tables.items():
        cols = {c["name"] for c in inspect(engine).get_columns(name)}
        assert {c.name for c in table.columns} == cols, name
    engine.dispose()


def test_dataset_versions_are_immutable_and_deduplicated(services: Services) -> None:
    v1, created, _ = services.import_dataset(small_doc(), actor="alice")
    assert created and v1.version == 1
    again, created2, _ = services.import_dataset(small_doc(), actor="bob")
    assert not created2 and again.id == v1.id
    changed = small_doc(description="new desc")
    raw = changed.model_dump()
    raw["cases"][0]["input"] = "say hello please"
    v2, created3, _ = services.import_dataset(type(changed).model_validate(raw), actor="alice")
    assert created3 and v2.version == 2 and v2.content_hash != v1.content_hash
    _, doc1 = services.repo.get_dataset("demo", 1)
    assert doc1.cases[0].input == "say hello"  # old version untouched
    _, latest = services.repo.get_dataset("demo")
    assert latest.cases[0].input == "say hello please"
    assert [v.version for v in services.repo.list_versions("demo")] == [1, 2]
    assert services.repo.list_datasets() == [{"name": "demo", "description": "new desc", "latest_version": 2}]
    actions = [a["action"] for a in services.repo.list_audit()]
    assert actions.count("dataset.version_created") == 2


def test_invalid_dataset_is_rejected(services: Services) -> None:
    doc = small_doc(cases=[{"id": "a", "input": "x", "evaluators": ["nope"]}])
    with pytest.raises(InvalidDatasetError):
        services.import_dataset(doc, actor="t")
    with pytest.raises(NotFoundError):
        services.repo.get_dataset("demo")


async def test_baselines_require_completed_runs_and_are_audited(services: Services) -> None:
    services.import_dataset(small_doc(), actor="t")
    pending = await services.runner.prepare(mock_config(), actor="t")
    with pytest.raises(ConflictError, match="only completed"):
        services.repo.approve_baseline("main", pending.id, actor="admin")
    done = await services.runner.run(mock_config(**GOOD), actor="t")
    services.repo.approve_baseline("main", done.id, actor="admin", note="first")
    done2 = await services.runner.run(mock_config(**GOOD), actor="t")
    services.repo.approve_baseline("main", done2.id, actor="admin2")
    b = services.repo.get_baseline("main")
    assert b["run_id"] == done2.id and b["approved_by"] == "admin2"
    events = [a for a in services.repo.list_audit() if a["action"] == "baseline.approved"]
    assert events[0]["details"]["previous_run_id"] == done.id
    assert services.resolve_run_ref("baseline:main") == done2.id


def test_list_runs_filters(services: Services) -> None:
    services.import_dataset(small_doc(), actor="t")
    assert services.repo.list_runs(dataset="demo") == []
    with pytest.raises(NotFoundError):
        services.repo.get_run("nope")
    with pytest.raises(NotFoundError):
        services.repo.set_run_status("nope", RunStatus.RUNNING)
