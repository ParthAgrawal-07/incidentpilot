"""scripts/backup.sh against a real Postgres: a backup must bring the data back (ADR-0055)."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration.conftest import POSTGRES_IMAGE, docker_available

ROOT = Path(__file__).parents[2]
PASSWORD = "backup-test-only"  # noqa: S105 - a throwaway container


def docker(*args: str, ok: bool = True) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        text=True,
        capture_output=True,
        check=False,
        timeout=90,
    )
    assert not ok or done.returncode == 0, done.stdout + done.stderr
    return done


class Server:
    """Postgres with the script inside, as in the `backup` container, without its network hop."""

    def __init__(self, name: str) -> None:
        self.name = name

    def sql(self, statement: str, database: str = "incidentpilot") -> str:
        return docker(
            "exec", self.name, "psql", "-U", "incidentpilot", "-d", database, "-Atc", statement
        ).stdout.strip()

    def backup(self, *args: str, ok: bool = True, **env: str) -> subprocess.CompletedProcess[str]:
        settings = {"PGUSER": "incidentpilot", "PGDATABASE": "incidentpilot", **env}
        flags = [flag for key, value in settings.items() for flag in ("-e", f"{key}={value}")]
        return docker("exec", *flags, self.name, "/backup.sh", *args, ok=ok)

    def files(self) -> list[str]:
        return self.backup("list").stdout.split()

    def databases(self) -> set[str]:
        return set(self.sql("select datname from pg_database").split())


@pytest.fixture(scope="module")
def container() -> Iterator[str]:
    if not docker_available():
        pytest.skip("integration tests need Docker")
    name = f"incidentpilot-backup-test-{os.getpid()}"
    env = [f"POSTGRES_{k}" for k in ("USER=incidentpilot", "DB=incidentpilot")]
    flags = [flag for value in (*env, f"POSTGRES_PASSWORD={PASSWORD}") for flag in ("-e", value)]
    docker("run", "--detach", "--rm", "--name", name, *flags, POSTGRES_IMAGE)
    try:
        # The image starts a first server without TCP to create the database, then the real one.
        ready = ("exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "incidentpilot")
        deadline = time.monotonic() + 60
        while docker(*ready, ok=False).returncode != 0:
            assert time.monotonic() < deadline, "Postgres did not start"
            time.sleep(0.3)
        docker("cp", str(ROOT / "scripts/backup.sh"), f"{name}:/backup.sh")
        yield name
    finally:
        docker("rm", "--force", name, ok=False)


@pytest.fixture
def server(container: str) -> Server:
    """An empty backup folder and a small database with the tables the script looks at."""
    server = Server(container)
    docker("exec", container, "sh", "-c", "rm -rf /backups && mkdir /backups")
    for database in server.databases() - {"incidentpilot", "postgres", "template0", "template1"}:
        server.sql(f'drop database "{database}" with (force)', "postgres")
    server.sql(
        "drop schema public cascade; create schema public; create extension if not exists vector;"
        "create table alembic_version (version_num text); insert into alembic_version values ('6');"
        "create table runs (id uuid primary key, note vector(2));"
        "create table sessions (token_hash text); insert into sessions values ('secret-hash');"
    )
    return server


def add_run(server: Server) -> None:
    server.sql("insert into runs values (gen_random_uuid(), '[1,2]')")


def test_a_backup_brings_back_what_was_lost(server: Server) -> None:
    for _ in range(3):
        add_run(server)
    said = server.backup("once").stdout
    assert "3 runs), restore tested" in said
    (name,) = server.files()
    assert server.backup("healthy").returncode == 0

    server.sql("delete from runs")
    add_run(server)
    server.backup("restore", name)

    assert server.sql("select count(*) from runs") == "3"
    assert server.sql("select count(*) from sessions") == "0"  # everyone signs in again
    (kept,) = [name for name in server.databases() if name.startswith("incidentpilot_before_")]
    assert server.sql("select count(*) from runs", kept) == "1"  # what the restore replaced


def test_a_backup_with_row_level_security_restores_on_a_new_server(server: Server) -> None:
    """Roles are not in a backup, so on another machine the one in the policies is missing."""
    add_run(server)
    server.backup("once")  # makes the role
    docker("exec", server.name, "sh", "-c", "rm -f /backups/*.dump")
    server.sql(
        "grant usage on schema public to incidentpilot_person;"
        "grant select on runs to incidentpilot_person;"
        "alter table runs enable row level security;"
        "create policy own_rows on runs to incidentpilot_person using (false);"
    )
    server.backup("once")
    (name,) = server.files()
    server.sql("drop owned by incidentpilot_person; drop role incidentpilot_person;")

    server.backup("restore", name)

    assert server.sql("select policyname from pg_policies") == "own_rows"
    assert server.sql("select count(*) from runs") == "1"


def test_only_the_newest_are_kept_and_nothing_else_is_deleted(server: Server) -> None:
    docker("exec", server.name, "touch", "/backups/mine.txt")
    for day in range(1, 5):
        docker("exec", server.name, "touch", f"/backups/incidentpilot-2026120{day}T000000Z.dump")
    server.backup("once", BACKUP_KEEP="3")

    names = server.files()
    assert len(names) == 3
    assert names[1:] == [f"incidentpilot-2026120{day}T000000Z.dump" for day in (4, 3)]
    assert docker("exec", server.name, "ls", "/backups").stdout.count("mine.txt") == 1
    assert "incidentpilot_backup_check" not in server.databases()


def test_a_copy_that_does_not_restore_is_not_a_backup(server: Server) -> None:
    add_run(server)
    # A pg_dump that writes a broken file and says all is well.
    fake = 'for a; do last=$p; p=$a; [ "$last" = --file ] && echo broken > "$a"; done; exit 0'
    setup = f"mkdir -p /fake && printf '#!/bin/sh\\n%s\\n' '{fake}' > /fake/pg_dump"
    docker("exec", server.name, "sh", "-c", f"{setup} && chmod +x /fake/pg_dump")
    path = docker("exec", server.name, "sh", "-c", "echo $PATH").stdout.strip()

    failed = server.backup("once", ok=False, PATH=f"/fake:{path}")

    assert failed.returncode != 0
    assert server.files() == []
    assert docker("exec", server.name, "find", "/backups", "-name", "*.part").stdout == ""
    assert "incidentpilot_backup_check" not in server.databases()
    assert server.backup("healthy", ok=False).returncode != 0


def test_an_old_backup_is_reported_as_unhealthy(server: Server) -> None:
    server.backup("once")
    (name,) = server.files()
    docker("exec", server.name, "touch", "-d", "27 hours ago", f"/backups/{name}")
    assert server.backup("healthy", ok=False).returncode != 0


def test_a_new_server_has_nothing_to_back_up(server: Server) -> None:
    server.sql("drop table alembic_version")
    assert "nothing to back up" in server.backup("once").stdout
    assert server.files() == []


def test_restoring_an_unknown_file_changes_nothing(server: Server) -> None:
    add_run(server)
    failed = server.backup("restore", "../etc/passwd", ok=False)
    assert "no backup named passwd" in failed.stderr
    assert server.sql("select count(*) from runs") == "1"
