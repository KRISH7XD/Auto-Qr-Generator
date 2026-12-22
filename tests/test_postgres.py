"""Opt-in execution of the real migration in a disposable local PostgreSQL database."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest


DSN = os.getenv("TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="Set TEST_POSTGRES_DSN for a disposable local PostgreSQL cluster")
MIGRATION = Path(__file__).resolve().parents[1] / "supabase/migrations/20261222000100_file_sharing.sql"
BOOTSTRAP = """
create schema auth;
create schema storage;
create table auth.users (id uuid primary key);
create table storage.buckets (id text primary key, name text, public boolean, file_size_limit bigint);
create table storage.objects (bucket_id text, name text);
alter table storage.objects enable row level security;
create policy existing_open_policy on storage.objects for all using (true) with check (true);
grant usage on schema storage to anon, authenticated;
grant select, insert on storage.objects to anon, authenticated;
"""


@pytest.fixture
def database():
    name = "qr_test_" + uuid4().hex[:12]
    with psycopg.connect(DSN, autocommit=True) as admin:
        for role in ("anon", "authenticated", "service_role"):
            if not admin.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone():
                attributes = sql.SQL("bypassrls") if role == "service_role" else sql.SQL("")
                admin.execute(sql.SQL("create role {} {}").format(sql.Identifier(role), attributes))
        admin.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
        try:
            with psycopg.connect(DSN, dbname=name, autocommit=True) as db:
                db.execute(BOOTSTRAP)
                db.execute(MIGRATION.read_text(encoding="utf-8"))
            yield name
        finally:
            admin.execute(sql.SQL("drop database {}").format(sql.Identifier(name)))


def test_migration_blocks_client_access_and_counts_concurrent_grants(database):
    file_id, owner_id = uuid4(), uuid4()
    grant_ids = [uuid4() for _ in range(8)]
    proof = hashlib.sha256(b"local random proof test fixture").hexdigest()
    with psycopg.connect(DSN, dbname=database, autocommit=True) as db:
        assert db.execute("select public from storage.buckets where id = 'qr-private-files'").fetchone() == (False,)
        db.execute("insert into storage.objects values ('qr-private-files','secret'), ('other-bucket','other')")
        db.execute("insert into auth.users values (%s)", (owner_id,))
        db.execute("set role service_role")
        db.execute("""insert into public.qr_shared_files(id, owner_id, share_token, original_name, display_name,
                   mime_type, size_bytes, max_downloads, state)
                   values (%s, %s, %s, 'file.txt', 'File', 'text/plain; charset=utf-8', 123, 1, 'ready')""",
                   (file_id, owner_id, "x" * 43))
        for grant_id in grant_ids:
            db.execute("insert into public.qr_access_grants (id, file_id, proof_hash) values (%s, %s, %s)",
                       (grant_id, file_id, proof))
        assert db.execute("select public.qr_rate_limit('test', 1, 3600)").fetchone() == (0,)
        assert db.execute("select public.qr_rate_limit('test', 1, 3600)").fetchone()[0] > 0

        def consume(grant_id):
            with psycopg.connect(DSN, dbname=database) as session:
                session.execute("set role service_role")
                return session.execute("select public.qr_authorize_access(%s,%s,true)", (grant_id, proof)).fetchone()[0]

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(consume, grant_ids))
        assert results.count(file_id) == 1
        assert db.execute("select download_count from public.qr_shared_files").fetchone() == (1,)
        winner = grant_ids[results.index(file_id)]
        assert consume(winner) == file_id
        db.execute("update public.qr_shared_files set revoked_at = now()")
        assert consume(winner) is None

        for role in ("anon", "authenticated"):
            db.execute(sql.SQL("set role {}").format(sql.Identifier(role)))
            assert db.execute("select name from storage.objects").fetchall() == [("other",)]
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute("select * from public.qr_shared_files")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute("select public.qr_rate_limit('test', 1, 3600)")
