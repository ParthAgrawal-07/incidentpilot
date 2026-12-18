"""The sandbox on a real Docker daemon (IP-16): isolation is what Docker enforces, not what we ask.

These use the plain ``python:3.12-slim`` image and only the standard library, so they need no
sandbox image build. Building ``incidentpilot-sandbox`` (``make sandbox-image``) and running the
demo tests in it is the end-to-end check left for a machine where that build is wanted.
"""

from __future__ import annotations

import os

import pytest

from incidentpilot.adapters.sandbox import DockerSandbox, SandboxUnavailableError, missing_limits
from incidentpilot.domain.fix import SandboxJob, SandboxLimits, SandboxResult
from tests.integration.conftest import docker_available

IMAGE = "python:3.12-slim"
SOCKET = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")


@pytest.fixture(scope="module")
def box() -> DockerSandbox:
    if not docker_available():
        pytest.skip("integration tests need Docker")
    from testcontainers.core.docker_client import DockerClient

    client = DockerClient().client
    missing = missing_limits(client.info())
    if missing and os.environ.get("REQUIRE_SANDBOX_LIMITS") == "1":
        pytest.fail("Missing Docker resource controls: " + ", ".join(missing))
    if missing:
        pytest.skip("requires a Docker host with " + ", ".join(missing))
    try:
        client.images.get(IMAGE)
    except Exception:  # any lookup failure means pull it
        client.images.pull(IMAGE)
    return DockerSandbox(image=IMAGE, socket_path=SOCKET)


async def run(box: DockerSandbox, code: str, **limits: float) -> SandboxResult:
    job = SandboxJob(
        files={"pkg/__init__.py": "", "pkg/data.py": "VALUE = 41\n"},
        command=("python", "-c", code),
        limits=SandboxLimits(**{"timeout_s": 20, **limits}),  # type: ignore[arg-type]
    )
    return await box.run(job)


async def test_the_files_are_there_and_the_command_passes(box: DockerSandbox) -> None:
    result = await run(box, "from pkg.data import VALUE; print(VALUE + 1)")
    assert result.passed, result.output
    assert result.output.strip() == "42"


async def test_a_failing_command_fails(box: DockerSandbox) -> None:
    result = await run(box, "raise SystemExit(3)")
    assert not result.passed
    assert result.exit_code == 3


async def test_it_runs_as_nobody(box: DockerSandbox) -> None:
    result = await run(box, "import os; print(os.getuid(), os.getgid())")
    assert result.output.strip() == "65534 65534"


async def test_there_is_no_network(box: DockerSandbox) -> None:
    code = (
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 53), timeout=3)\n"
        "except OSError as e:\n"
        "    print('blocked', type(e).__name__)\n"
        "else:\n"
        "    raise SystemExit('network reachable')\n"
        "print(sorted(n for _, n in socket.if_nameindex()))\n"
    )
    result = await run(box, code)
    assert result.passed, result.output
    assert "blocked" in result.output
    assert "['lo']" in result.output


async def test_the_root_file_system_is_read_only(box: DockerSandbox) -> None:
    code = (
        "try:\n"
        "    open('/usr/local/planted.py', 'w')\n"
        "except OSError as e:\n"
        "    print('refused', e.errno)\n"
        "else:\n"
        "    raise SystemExit('root is writable')\n"
    )
    result = await run(box, code)
    assert result.passed, result.output
    assert "refused" in result.output


async def test_an_infinite_loop_is_killed_at_the_timeout(box: DockerSandbox) -> None:
    result = await run(box, "while True: pass", timeout_s=3)
    assert result.timed_out
    assert not result.passed
    assert result.duration_s < 15


async def test_the_memory_limit_is_enforced(box: DockerSandbox) -> None:
    code = "chunks = []\nwhile True:\n    chunks.append(bytearray(16 * 1024 * 1024))\n"
    result = await run(box, code, memory_mb=64)
    assert not result.passed
    assert result.out_of_memory or result.exit_code == 137, result


async def test_a_fork_bomb_hits_the_process_limit(box: DockerSandbox) -> None:
    code = (
        "import os, time\n"
        "made = 0\n"
        "try:\n"
        "    for _ in range(500):\n"
        "        if os.fork() == 0:\n"
        "            time.sleep(30)\n"
        "            os._exit(0)\n"
        "        made += 1\n"
        "except OSError:\n"
        "    print('stopped at', made, flush=True)\n"
        "    os._exit(0)\n"
        "os._exit(1)\n"
    )
    result = await run(box, code, pids=32, timeout_s=20)
    assert result.passed, result.output
    assert "stopped at" in result.output


async def test_no_container_is_left_behind(box: DockerSandbox) -> None:
    from testcontainers.core.docker_client import DockerClient

    await run(box, "print('hi')")
    left = DockerClient().client.containers.list(
        all=True, filters={"label": "incidentpilot.sandbox"}
    )
    assert left == []


async def test_daemon_without_resource_controllers_is_refused() -> None:
    if not docker_available():
        pytest.skip("integration tests need Docker")
    from testcontainers.core.docker_client import DockerClient

    if not missing_limits(DockerClient().client.info()):
        pytest.skip("this daemon supports all controllers")
    with pytest.raises(SandboxUnavailableError, match="cannot enforce"):
        await run(DockerSandbox(image=IMAGE, socket_path=SOCKET), "print('ok')")
