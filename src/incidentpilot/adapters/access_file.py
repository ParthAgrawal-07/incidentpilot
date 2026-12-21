"""The access list as a JSON file the operator keeps (ADR-0048), and a way to make keys.

The file holds names, teams, roles and key hashes, never keys::

    {"members": [
        {"name": "parth", "role": "admin", "team": "platform", "key_sha256": "..."}
    ]}

Make a key and its line with::

    uv run python -m incidentpilot.adapters.access_file parth approver --team platform

The key is printed once; only its hash goes in the file.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from pathlib import Path

from incidentpilot.domain.access import AccessList, Member, Role, key_hash

KEY_PREFIX = "ipk_"


class AccessFileError(ValueError):
    """The access file is missing, unreadable or wrong."""


def load_access(path: Path) -> AccessList:
    """Read and check the access list. A wrong file stops the API rather than opening it."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        msg = f"cannot read the access file {path}: {type(exc).__name__}"
        raise AccessFileError(msg) from exc
    try:
        access = AccessList.model_validate_json(text)
    except ValueError as exc:
        msg = f"the access file {path} is not a valid access list: {exc}"
        raise AccessFileError(msg) from exc
    if not access.members:
        msg = f"the access file {path} lists nobody; no one could do anything"
        raise AccessFileError(msg)
    return access


def new_key() -> str:
    """A random key, prefixed so a leaked one is easy to recognize and search for."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    return key


def new_member(name: str, role: Role, team: str = "default") -> tuple[str, Member]:
    key = new_key()
    return key, Member(name=name, role=role, team=team, key_sha256=key_hash(key))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Make an IncidentPilot access key.")
    parser.add_argument("name")
    parser.add_argument("role", choices=[r.value for r in Role])
    parser.add_argument("--team", default="default")
    args = parser.parse_args(argv)
    key, member = new_member(args.name, Role(args.role), args.team)
    sys.stdout.write(f"Key for {member.name} (shown once, give it to them privately):\n{key}\n\n")
    sys.stdout.write("Add this to the members list of the access file:\n")
    sys.stdout.write(json.dumps(member.model_dump(mode="json")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
