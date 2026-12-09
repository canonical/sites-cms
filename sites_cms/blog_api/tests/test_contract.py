"""The blog operations in the OpenAPI document match the committed copy.

After a deliberate change to the blog API, update the copy and review its
diff:

    UPDATE_OPENAPI_CONTRACT=1 uv run pytest sites_cms/blog_api -k contract
"""

import json
import os
from pathlib import Path

import pytest

from blog_api.tests.helpers import API

CONTRACT = Path(__file__).with_name("openapi-blog.json")
SCHEMA_REF = "#/components/schemas/"


def blog_contract(openapi):
    """The blog paths, and every schema they refer to."""
    paths = {
        path: operations
        for path, operations in openapi["paths"].items()
        if path.startswith(f"{API}/")
    }
    schemas = openapi["components"]["schemas"]
    used = {}
    pending = referenced_schemas(paths)
    while pending:
        name = pending.pop()
        if name not in used:
            used[name] = schemas[name]
            pending |= referenced_schemas(schemas[name])
    return {"paths": paths, "schemas": dict(sorted(used.items()))}


def referenced_schemas(value):
    if isinstance(value, dict):
        found = set()
        for key, item in value.items():
            if key == "$ref" and item.startswith(SCHEMA_REF):
                found.add(item.removeprefix(SCHEMA_REF))
            else:
                found |= referenced_schemas(item)
        return found
    if isinstance(value, list):
        return set().union(*map(referenced_schemas, value))
    return set()


def differences(expected, actual, where=""):
    """Each difference, named by its path in the contract."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        found = []
        for key in sorted(expected.keys() | actual.keys()):
            field = f"{where}.{key}" if where else key
            if key not in actual:
                found.append(f"removed: {field}")
            elif key not in expected:
                found.append(f"added: {field}")
            else:
                found += differences(expected[key], actual[key], field)
        return found
    if expected != actual:
        return [f"changed: {where}: {expected!r} -> {actual!r}"]
    return []


@pytest.fixture
def contract(client):
    return blog_contract(client.get("/api/v3/openapi.json").json())


def test_blog_contract_is_unchanged(contract):
    if os.environ.get("UPDATE_OPENAPI_CONTRACT"):
        CONTRACT.write_text(json.dumps(contract, indent=2) + "\n")

    found = differences(json.loads(CONTRACT.read_text()), contract)

    assert not found, "The blog API contract changed:\n" + "\n".join(found)


def test_differences_name_the_field():
    expected = {"schemas": {"PostOut": {"properties": {"title": 1, "x": 2}}}}
    actual = {"schemas": {"PostOut": {"properties": {"name": 1, "x": 3}}}}

    assert differences(expected, actual) == [
        "added: schemas.PostOut.properties.name",
        "removed: schemas.PostOut.properties.title",
        "changed: schemas.PostOut.properties.x: 2 -> 3",
    ]
