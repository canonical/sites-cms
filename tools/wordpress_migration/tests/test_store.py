from datetime import UTC, datetime

import psycopg
import pytest
from django.core.management import call_command
from django.db import connection, transaction

from blog.models import Tag
from tools.wordpress_migration.store import (
    LOCK_KEY,
    SCHEMA,
    SCHEMA_VERSION,
    Store,
    StoreError,
    drop_schema,
    judge,
    provision,
    schema_version,
    single_writer,
)

T1 = datetime(2026, 11, 19, tzinfo=UTC)
T2 = datetime(2026, 11, 24, tzinfo=UTC)
T3 = datetime(2026, 11, 28, tzinfo=UTC)


def tag(name, wp_id=1304):
    return {"id": wp_id, "name": name, "slug": "maas"}


def test_provisioning_is_explicit_and_repeatable(no_job_schema):
    assert schema_version(connection) is None
    assert provision(connection) == SCHEMA_VERSION
    assert provision(connection) == SCHEMA_VERSION
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT count(*) FROM {SCHEMA}.schema_version")
        assert cursor.fetchone()[0] == 1


def test_dry_run_and_verify_never_create_the_schema(no_job_schema):
    store = Store(connection, dry_run=True)
    store.accept("tag", tag("MAAS"), T1, "s1")
    assert store.get("tag", 1304).title == "MAAS"
    assert schema_version(connection) is None
    with pytest.raises(StoreError, match="not provisioned"):
        Store(connection)


def test_cms_migrations_do_not_create_the_schema(no_job_schema):
    call_command("migrate", verbosity=0)
    assert schema_version(connection) is None


def test_a_newer_schema_is_refused(store):
    with connection.cursor() as cursor:
        cursor.execute(f"UPDATE {SCHEMA}.schema_version SET version = 99")
    with pytest.raises(StoreError, match="version 99"):
        provision(connection)


def test_one_record_per_kind_and_id(store):
    store.accept("tag", tag("MAAS"), T1, "s1")
    store.accept("tag", tag("Metal"), T2, "s2")
    store.accept("group", {"id": 1304, "name": "Other"}, T1, "s1")
    assert [(r.kind, r.wp_id) for r in store.all()] == [
        ("group", 1304),
        ("tag", 1304),
    ]
    assert store.get("tag", 1304).title == "Metal"


def test_legacy_id_points_at_a_differently_numbered_target(store):
    record = store.accept("tag", tag("MAAS"), T1, "s1").record
    cms_tag = Tag.objects.create(name="MAAS", slug="maas")
    record.target_model, record.target_pk = "blog.Tag", cms_tag.pk
    store.save(record)
    assert store.get("tag", 1304).target_pk == cms_tag.pk != 1304
    assert store.owner_of("blog.Tag", cms_tag.pk).wp_id == 1304


def test_deleting_the_target_keeps_the_record(store):
    record = store.accept("tag", tag("MAAS"), T1, "s1").record
    cms_tag = Tag.objects.create(name="MAAS", slug="maas")
    record.target_model, record.target_pk = "blog.Tag", cms_tag.pk
    store.save(record)
    deleted_pk = cms_tag.pk
    cms_tag.delete()
    kept = store.get("tag", 1304)
    assert kept.payload["name"] == "MAAS" and kept.target_pk == deleted_pk


def test_working_records_are_closed_to_other_roles(store):
    with connection.cursor() as cursor:
        cursor.execute("DROP ROLE IF EXISTS cms_web_test")
        cursor.execute("CREATE ROLE cms_web_test NOLOGIN")
        cursor.execute(
            "SELECT has_schema_privilege('cms_web_test', %s, 'USAGE')",
            [SCHEMA],
        )
        assert cursor.fetchone()[0] is False


def test_cms_write_and_marker_roll_back_together(store):
    record = store.accept("tag", tag("MAAS"), T1, "s1").record
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            cms_tag = Tag.objects.create(name="MAAS", slug="maas")
            record.target_model, record.target_pk = "blog.Tag", cms_tag.pk
            store.save(record)
            raise RuntimeError("crash before commit")
    assert not Tag.objects.exists()
    assert store.get("tag", 1304).target_pk is None


@pytest.mark.parametrize(
    ("stored", "incoming", "verdict"),
    [
        ((T2, "a"), (T1, "b"), "older"),
        ((T2, "a"), (T2, "a"), "unchanged"),
        ((T2, "a"), (T2, "b"), "conflict"),
        ((T2, "a"), (T3, "a"), "observed"),
        ((T2, "a"), (T3, "b"), "newer"),
    ],
)
def test_version_judgement(stored, incoming, verdict):
    class Existing:
        source_time, payload_digest = stored

    assert judge(Existing, *incoming) == verdict


def test_an_older_post_never_replaces_a_newer_one(store):
    post = {"id": 132735, "status": "publish", "title": {"raw": "New"}}
    store.accept("post", post, T2, "s2")
    older = {**post, "title": {"raw": "Old"}}
    assert store.accept("post", older, T1, "s1").verdict == "older"
    assert store.get("post", 132735).title == "New"


def test_same_time_different_content_is_a_conflict(store):
    post = {"id": 7, "status": "publish", "title": {"raw": "A"}}
    store.accept("post", post, T2, "s1")
    other = {**post, "title": {"raw": "B"}}
    assert store.accept("post", other, T2, "s2").verdict == "conflict"
    record = store.get("post", 7)
    assert record.title == "A" and record.source_conflict


def test_reordered_keys_are_the_same_content(store):
    store.accept("tag", {"id": 1, "name": "A", "slug": "a"}, T1, "s1")
    reordered = {"slug": "a", "name": "A", "id": 1}
    assert store.accept("tag", reordered, T1, "s1").verdict == "unchanged"


def test_undated_terms_keep_the_newest_observation(store):
    store.accept("tag", tag("MAAS"), T1, "s1")
    assert store.accept("tag", tag("MAAS"), T3, "s3").verdict == "observed"
    # An older snapshot with a different name must not roll it back.
    assert store.accept("tag", tag("Metal"), T2, "s2").verdict == "older"
    assert store.get("tag", 1304).title == "MAAS"


def test_only_one_writer_at_a_time(store):
    params = connection.get_connection_params()
    with psycopg.connect(**params, autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s)", [LOCK_KEY])
        with pytest.raises(StoreError, match="Another load"):
            with single_writer(connection):
                pass
        other.execute("SELECT pg_advisory_unlock(%s)", [LOCK_KEY])
        with single_writer(connection):
            taken = other.execute(
                "SELECT pg_try_advisory_lock(%s)", [LOCK_KEY]
            ).fetchone()[0]
            assert taken is False


def test_drop_schema_removes_only_job_schema_and_keeps_cms_tables(store):
    cms_tag = Tag.objects.create(name="MAAS", slug="maas")
    store.accept("tag", tag("MAAS"), T1, "s1")
    assert schema_version(connection) == SCHEMA_VERSION
    assert drop_schema(connection) is True
    assert schema_version(connection) is None
    assert drop_schema(connection) is False
    assert Tag.objects.filter(pk=cms_tag.pk).exists()
