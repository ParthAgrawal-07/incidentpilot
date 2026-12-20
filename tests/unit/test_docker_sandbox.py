"""DockerSandbox against a fake Docker Engine API (IP-16). Real Docker is in tests/integration."""

from __future__ import annotations

import base64
import io
import json
import os
import tarfile
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from incidentpilot.adapters.sandbox import (
    BOOT,
    FILES_ENV,
    MAX_LOG_BYTES,
    MAX_PAYLOAD_CHARS,
    NOBODY,
    DockerSandbox,
    SandboxUnavailableError,
    container_spec,
    demux,
    isolation_problems,
    pack,
)
from incidentpilot.domain.fix import MAX_OUTPUT_CHARS, SandboxJob, SandboxLimits

JOB = SandboxJob(
    files={"demo/app.py": "X = 1\n", "tests/test_app.py": "def test(): pass\n"},
    command=("python", "-m", "pytest", "-q"),
    limits=SandboxLimits(timeout_s=5, cpus=0.5, memory_mb=256, pids=64, workdir_mb=32),
)


def frame(stream: int, text: str) -> bytes:
    data = text.encode()
    return bytes([stream, 0, 0, 0]) + len(data).to_bytes(4, "big") + data


@dataclass
class FakeDocker:
    """Answers the handful of Engine API calls the sandbox makes, and records them."""

    limits: bool = True
    exit_code: int = 0
    oom: bool = False
    hang: bool = False
    create_status: int = 201
    start_status: int = 204
    logs: bytes = field(default_factory=lambda: frame(1, "1 passed\n"))
    calls: list[str] = field(default_factory=list)
    spec: dict[str, Any] = field(default_factory=dict)
    host_changes: dict[str, Any] = field(default_factory=dict)
    """What the daemon changed on the container it created (ADR-0046)."""
    mounts: list[dict[str, Any]] = field(
        default_factory=lambda: [{"Type": "tmpfs", "Destination": "/work"}]
    )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(f"{request.method} {path}")
        if path == "/info":
            return httpx.Response(
                200,
                json={
                    "MemoryLimit": True,
                    "SwapLimit": True,
                    "CpuCfsPeriod": True,
                    "CpuCfsQuota": True,
                    "PidsLimit": self.limits,
                },
            )
        if path == "/containers/create":
            self.spec = json.loads(request.content)
            return httpx.Response(self.create_status, json={"Id": "c0ffee" * 6})
        if path.endswith("/start"):
            return httpx.Response(self.start_status)
        if path.endswith("/wait"):
            if self.hang and not any(c.endswith("/kill") for c in self.calls):
                raise httpx.ReadTimeout("timed out", request=request)
            return httpx.Response(200, json={"StatusCode": 137 if self.hang else self.exit_code})
        if path.endswith("/kill"):
            return httpx.Response(204)
        if path.endswith("/json"):
            created = {
                "HostConfig": {**self.spec.get("HostConfig", {}), **self.host_changes},
                "Config": {"User": self.spec.get("User")},
                "Mounts": self.mounts,
            }
            return httpx.Response(200, json={"State": {"OOMKilled": self.oom}, **created})
        if path.endswith("/logs"):
            return httpx.Response(200, content=self.logs)
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(500)

    @property
    def removed(self) -> bool:
        return any(c.startswith("DELETE /containers/") for c in self.calls)


def sandbox(docker: FakeDocker) -> DockerSandbox:
    ticks = iter([10.0, 12.5])
    return DockerSandbox(transport=httpx.MockTransport(docker), clock=lambda: next(ticks))


def unpack(payload: str) -> dict[str, str]:
    data = base64.b64decode(payload)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        return {
            m.name: tar.extractfile(m).read().decode()  # type: ignore[union-attr]
            for m in tar.getmembers()
        }


# ---- the container it asks for -------------------------------------------------------------------


def test_the_container_is_locked_down() -> None:
    spec = container_spec(JOB, "img:1")
    host = spec["HostConfig"]
    assert spec["Image"] == "img:1"
    assert spec["User"] == NOBODY
    assert spec["NetworkDisabled"] is True
    assert host["NetworkMode"] == "none"
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert host["SecurityOpt"] == ["no-new-privileges"]
    assert host["Privileged"] is False
    assert host["NanoCpus"] == 500_000_000
    assert host["Memory"] == host["MemorySwap"] == 256 * 1024 * 1024
    assert host["PidsLimit"] == 64
    assert "size=32m" in host["Tmpfs"]["/work"]
    assert "noexec" in host["Tmpfs"]["/tmp"]  # noqa: S108 - the container's own tmpfs
    assert "Binds" not in host
    assert "Mounts" not in host


def test_the_files_go_in_through_the_environment_and_the_command_runs_after_unpacking() -> None:
    spec = container_spec(JOB, "img")
    assert spec["Cmd"] == ["python", "-I", "-c", BOOT, "python", "-m", "pytest", "-q"]
    (env,) = (e for e in spec["Env"] if e.startswith(FILES_ENV + "="))
    assert unpack(env.split("=", 1)[1]) == JOB.files
    assert "filter='data'" in BOOT


def test_pack_refuses_files_too_big_for_the_environment() -> None:
    big = {"a.txt": base64.b64encode(os.urandom(120_000)).decode()}
    with pytest.raises(SandboxUnavailableError, match="too big"):
        pack(big)
    assert len(pack({"a.py": "x = 1\n"})) < MAX_PAYLOAD_CHARS


def test_demux_joins_stdout_and_stderr_frames_and_keeps_a_tty_stream() -> None:
    assert demux(frame(1, "out\n") + frame(2, "err\n")) == "out\nerr\n"
    assert demux(b"plain") == "plain"
    assert demux(b"") == ""


# ---- a run ---------------------------------------------------------------------------------------


async def test_passing_tests_pass_and_the_container_is_removed() -> None:
    docker = FakeDocker()
    result = await sandbox(docker).run(JOB)
    assert result.passed
    assert result.exit_code == 0
    assert result.output == "1 passed\n"
    assert result.duration_s == pytest.approx(2.5)
    assert not result.timed_out
    assert docker.removed
    assert docker.calls[:2] == ["GET /info", "POST /containers/create"]


async def test_failing_tests_fail() -> None:
    docker = FakeDocker(exit_code=1, logs=frame(2, "1 failed\n"))
    result = await sandbox(docker).run(JOB)
    assert not result.passed
    assert result.exit_code == 1
    assert "1 failed" in result.output


async def test_a_run_past_its_timeout_is_killed() -> None:
    docker = FakeDocker(hang=True)
    result = await sandbox(docker).run(JOB)
    assert result.timed_out
    assert result.exit_code is None
    assert not result.passed
    assert any(c.endswith("/kill") for c in docker.calls)
    assert docker.removed


async def test_a_run_killed_for_memory_fails_even_with_exit_zero() -> None:
    result = await sandbox(FakeDocker(oom=True)).run(JOB)
    assert result.out_of_memory
    assert not result.passed


async def test_long_output_keeps_its_end() -> None:
    docker = FakeDocker(logs=frame(1, "x" * (MAX_OUTPUT_CHARS * 2) + "THE END"))
    result = await sandbox(docker).run(JOB)
    assert len(result.output) <= MAX_OUTPUT_CHARS + 100
    assert result.output.endswith("THE END")


async def test_a_missing_image_says_how_to_build_it() -> None:
    with pytest.raises(SandboxUnavailableError, match="make sandbox-image"):
        await sandbox(FakeDocker(create_status=404)).run(JOB)


async def test_docker_refusing_to_create_is_unavailable() -> None:
    with pytest.raises(SandboxUnavailableError, match="HTTP 500"):
        await sandbox(FakeDocker(create_status=500)).run(JOB)


async def test_a_container_that_will_not_start_is_still_removed() -> None:
    docker = FakeDocker(start_status=500)
    with pytest.raises(SandboxUnavailableError, match="could not start"):
        await sandbox(docker).run(JOB)
    assert docker.removed


async def test_no_daemon_is_unavailable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no socket", request=request)

    box = DockerSandbox(transport=httpx.MockTransport(refuse))
    with pytest.raises(SandboxUnavailableError, match="cannot reach the Docker daemon"):
        await box.run(JOB)


async def test_missing_pid_controller_refuses_before_creation() -> None:
    docker = FakeDocker(limits=False)
    with pytest.raises(SandboxUnavailableError, match="PidsLimit"):
        await sandbox(docker).run(JOB)
    assert docker.calls == ["GET /info"]


# ---- hardening (ADR-0046) ------------------------------------------------------------------------


def test_the_container_has_its_own_namespaces_and_dies_first() -> None:
    host = container_spec(JOB, "img:1")["HostConfig"]
    assert host["IpcMode"] == "none"
    assert host["CgroupnsMode"] == "private"
    assert host["Init"] is True
    assert host["OomScoreAdj"] == 1000
    assert host["LogConfig"]["Config"] == {"max-size": str(MAX_LOG_BYTES), "max-file": "1"}


@pytest.mark.parametrize(
    ("changes", "mounts", "problem"),
    [
        ({"NetworkMode": "bridge"}, None, "NetworkMode"),
        ({"ReadonlyRootfs": False}, None, "ReadonlyRootfs"),
        ({"Privileged": True}, None, "Privileged"),
        ({"Memory": 0}, None, "Memory"),
        ({"PidsLimit": 0}, None, "PidsLimit"),
        ({"CapDrop": []}, None, "capability"),
        ({"CapAdd": ["SYS_ADMIN"]}, None, "capabilities were added"),
        ({"SecurityOpt": []}, None, "no-new-privileges"),
        ({"SecurityOpt": ["no-new-privileges", "seccomp=unconfined"]}, None, "unconfined"),
        ({"Binds": ["/:/host"]}, None, "mounted"),
        ({}, [{"Type": "bind", "Source": "/var/run/docker.sock"}], "mounted"),
        ({"Devices": [{"PathOnHost": "/dev/kvm"}]}, None, "device"),
        ({"PidMode": "host"}, None, "PidMode"),
    ],
)
async def test_a_less_isolated_container_is_never_started(
    changes: dict[str, Any], mounts: list[dict[str, Any]] | None, problem: str
) -> None:
    docker = FakeDocker(host_changes=changes)
    if mounts is not None:
        docker.mounts = mounts
    with pytest.raises(SandboxUnavailableError, match=problem):
        await sandbox(docker).run(JOB)
    assert not any(c.endswith("/start") for c in docker.calls)
    assert docker.removed


def test_the_user_is_checked_on_the_created_container() -> None:
    spec = container_spec(JOB, "img:1")
    created = {"HostConfig": spec["HostConfig"], "Config": {"User": "0:0"}}
    assert any("User" in p for p in isolation_problems(created, spec))
    assert (
        isolation_problems({"HostConfig": spec["HostConfig"], "Config": {"User": NOBODY}}, spec)
        == []
    )


async def test_a_container_that_cannot_be_inspected_is_not_started() -> None:
    docker = FakeDocker()

    def broken(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/json"):
            return httpx.Response(500)
        return docker(request)

    box = DockerSandbox(transport=httpx.MockTransport(broken), clock=lambda: 0.0)
    with pytest.raises(SandboxUnavailableError, match="cannot inspect"):
        await box.run(JOB)
    assert not any(c.endswith("/start") for c in docker.calls)


async def test_endless_output_is_cut_at_the_cap() -> None:
    docker = FakeDocker(logs=frame(1, "x" * (3 * MAX_LOG_BYTES)))
    result = await sandbox(docker).run(JOB)
    assert len(result.output) <= MAX_OUTPUT_CHARS + 100
