from pathlib import Path

import jsonschema
import pytest
import yaml
from fastapi.testclient import TestClient

from app.coordinator.main import SPEC_PATH, create_app

SPEC = yaml.safe_load(Path(SPEC_PATH).read_text(encoding="utf-8"))


def assert_matches(body, schema_name: str) -> None:
    """Перевірити тіло відповіді проти схеми з api/openapi.yaml (components/schemas/<name>)."""
    schema = dict(SPEC)
    schema["$ref"] = f"#/components/schemas/{schema_name}"
    jsonschema.Draft202012Validator(schema).validate(body)


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as c:
        yield c
    app.state.coordinator.tables.close()
    app.state.coordinator.local.store.close()


@pytest.fixture
def orders(client):
    """Таблиця зі складеним ключем customer_id + created_at."""
    r = client.post("/tables", json={"name": "orders", "partition_key": "customer_id", "sort_key": "created_at"})
    assert r.status_code == 201
    return "orders"


@pytest.fixture
def users(client):
    """Таблиця лише з partition key."""
    r = client.post("/tables", json={"name": "users", "partition_key": "user_id"})
    assert r.status_code == 201
    return "users"
