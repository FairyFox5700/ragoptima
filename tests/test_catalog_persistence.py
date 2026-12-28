"""Persistence boundaries for the catalog domains: immutability guards, schema/Alembic readiness."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, inspect

from ragoptima.persistence.catalog_models import (
    AuditEventRow,
    DatasetVersionLinkRow,
    SearchSpaceVersionRow,
)
from ragoptima.persistence.catalog_repo import (
    CatalogRepository,
    DuplicateNameError,
    InvalidSortError,
)
from ragoptima.persistence.db import Database
from ragoptima.persistence.metadata import import_all_models, target_metadata
from ragoptima.persistence.repository import ImmutableRecordError, Repository

EXPECTED_TABLES = {
    "applications", "custom_parameters", "custom_constraints", "configuration_meta",
    "search_spaces", "search_space_versions", "datasets", "dataset_version_links", "audit_events",
    "evaluation_meta",
}


@pytest.fixture
def repo() -> CatalogRepository:
    db = Database("sqlite://")
    db.create_all()
    return CatalogRepository(db)


def test_catalog_tables_register_on_the_shared_metadata():
    md = import_all_models()
    assert md is target_metadata
    assert EXPECTED_TABLES <= set(md.tables)
    assert {"config_snapshots", "studies", "trials", "evaluations"} <= set(md.tables)  # still one Base


def test_create_all_creates_every_table_and_explicit_constraint_names():
    db = Database("sqlite://")
    db.create_all()
    insp = inspect(db.engine)
    assert EXPECTED_TABLES <= set(insp.get_table_names())
    uniques = {u["name"] for t in ("applications", "datasets", "search_spaces", "dataset_version_links")
               for u in insp.get_unique_constraints(t)}
    assert {"uq_applications_tenant_name", "uq_datasets_tenant_name", "uq_search_spaces_tenant_name",
            "uq_dataset_version_links"} <= uniques


def test_models_are_portable_types_only():
    from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text

    allowed = (JSON, Boolean, DateTime, Float, Integer, String, Text)
    for name in EXPECTED_TABLES:
        for col in target_metadata.tables[name].columns:
            assert isinstance(col.type, allowed), (name, col.name, col.type)


def test_alembic_autogenerate_sees_no_drift_between_models_and_created_schema():
    alembic_migration = pytest.importorskip("alembic.migration")
    autogenerate = pytest.importorskip("alembic.autogenerate")
    db = Database("sqlite://")
    db.create_all()
    with db.engine.connect() as conn:
        ctx = alembic_migration.MigrationContext.configure(conn)
        diff = autogenerate.compare_metadata(ctx, target_metadata)
    assert diff == [], diff


def test_version_links_search_space_versions_and_audit_rows_are_immutable(repo):
    sp = repo.create_search_space(name="s", description="", application_id=None,
                                  definition={"parameters": {"top_k": None}}, content_hash="a" * 64)
    audit_id = repo.record_audit("k", "dataset", "d1", reason="why")
    with repo.db.session() as ses:
        row = ses.query(SearchSpaceVersionRow).filter_by(search_space_id=sp["id"]).one()
        row.note = "tampered"
        with pytest.raises(ImmutableRecordError):
            ses.flush()
        ses.rollback()
    with repo.db.session() as ses:
        a = ses.get(AuditEventRow, audit_id)
        a.reason = "changed"
        with pytest.raises(ImmutableRecordError):
            ses.flush()
        ses.rollback()
    with repo.db.session() as ses:
        a = ses.get(AuditEventRow, audit_id)
        ses.delete(a)
        with pytest.raises(ImmutableRecordError):
            ses.flush()
        ses.rollback()
    assert DatasetVersionLinkRow.__tablename__ == "dataset_version_links"


def test_dataset_version_links_cannot_be_updated(repo):
    from ragoptima.datasets.model import DatasetVersion, TestCase

    main = Repository(repo.db)
    dv = DatasetVersion.create("n", [TestCase(id="a", question="q q q")], {"train": ["a"]})
    main.save_dataset_version(dv)
    d = repo.create_dataset(name="n", description="", tags=[], content_hash=dv.content_hash, source="t")
    with repo.db.session() as ses:
        link = ses.query(DatasetVersionLinkRow).filter_by(dataset_id=d["id"]).one()
        link.note = "x"
        with pytest.raises(ImmutableRecordError):
            ses.flush()
        ses.rollback()


def test_unique_names_and_sort_whitelists(repo):
    repo.create_search_space(name="dup", description="", application_id=None, definition={}, content_hash="a")
    with pytest.raises(DuplicateNameError):
        repo.create_search_space(name="dup", description="", application_id=None, definition={}, content_hash="a")
    with pytest.raises(InvalidSortError) as ei:
        repo.list_search_spaces(sort="definition_json")
    assert "name" in ei.value.allowed
    with pytest.raises(InvalidSortError):
        repo.list_applications(sort="spec_json")
    with pytest.raises(InvalidSortError):
        repo.list_datasets(sort="; DROP TABLE datasets")


def test_search_space_versions_cascade_with_parent_delete(repo):
    sp = repo.create_search_space(name="c", description="", application_id=None, definition={"p": 1}, content_hash="a")
    repo.add_search_space_version(sp["id"], definition={"p": 2}, content_hash="b", note="n")
    assert [v["version"] for v in repo.list_search_space_versions(sp["id"])] == [1, 2]
    repo.delete_search_space(sp["id"])
    with pytest.raises(KeyError):
        repo.get_search_space(sp["id"])
    with repo.db.session() as ses:
        assert ses.query(SearchSpaceVersionRow).count() == 0


def test_like_wildcards_in_filters_are_escaped(repo):
    repo.create_application(name="plain", type="x", description="", spec={}, spec_hash="h")
    repo.create_application(name="100%_real", type="x", description="", spec={}, spec_hash="h2")
    items, total = repo.list_applications(q="%")
    assert total == 1 and items[0]["name"] == "100%_real"
    assert repo.list_applications(q="_")[1] == 1
    assert repo.list_applications(q="pla")[1] == 1


def test_engine_url_independent_boundary(tmp_path):
    # file-backed SQLite behaves like the in-memory one (portable session handling)
    url = f"sqlite:///{(tmp_path / 'x.db').as_posix()}"
    db = Database(url)
    db.create_all()
    repo = CatalogRepository(db)
    repo.record_audit("k", "s", "1")
    assert repo.list_audit()[1] == 1
    assert create_engine(url).dialect.name == "sqlite"
