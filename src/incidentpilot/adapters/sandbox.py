"""DockerSandbox: runs a fix's tests in a throwaway, locked-down container (IP-16, ADR-0017).

It speaks the Docker Engine HTTP API over the daemon's Unix socket with httpx, so it needs no
Docker SDK. Every run gets a fresh container that:

- has no network (``NetworkMode: none``) and a read-only root file system;
- runs as nobody (65534), with every Linux capability dropped and no-new-privileges;
- is limited to ``cpus`` CPUs, ``memory_mb`` of memory (no swap) and ``pids`` processes;
- writes only to two small tmpfs mounts, ``/work`` (the files under test) and ``/tmp``;
- has its own IPC and cgroup namespaces, an init process that reaps children, and the highest
  out-of-memory score, so the kernel kills it before anything else on the host (ADR-0046);
- keeps at most ``MAX_LOG_BYTES`` of output, and only that much is ever read back, so a test
  that prints without end cannot fill the worker's memory or the host's disk (ADR-0046);
- is killed at ``timeout_s`` and always removed afterwards.

Before it starts, the container Docker actually created is inspected and compared with the
spec: a daemon that dropped or changed an isolation setting gets the run refused (ADR-0046).

The files go in as one gzip'd tar in an environment variable, unpacked into ``/work`` by a
few lines of Python inside the container, which then ``exec``s the test command. That needs no
writable layer, no volume and no copy into a running container.
"""

from __future__ import annotations

import base64
import io
import logging
import tarfile
import time
from collections.abc import Callable, Mapping
from typing import Any
from uuid import uuid4

import httpx

from incidentpilot.domain.fix import SandboxJob, SandboxResult, truncate_output

logger = logging.getLogger(__name__)

DEFAULT_SOCKET = "/var/run/docker.sock"
DEFAULT_IMAGE = "incidentpilot-sandbox:latest"
NOBODY = "65534:65534"
FILES_ENV = "INCIDENTPILOT_SANDBOX_FILES"
MAX_PAYLOAD_CHARS = 120_000
"""Linux caps one environment string at 128 KiB; stay well under it."""
LABEL = "incidentpilot.sandbox"
MAX_LOG_BYTES = 1024 * 1024
"""Output kept and read back per run; ``truncate_output`` then keeps its end."""

BOOT = (
    "import base64,io,os,sys,tarfile\n"
    f"data=base64.b64decode(os.environ.pop({FILES_ENV!r}))\n"
    "with tarfile.open(fileobj=io.BytesIO(data),mode='r:gz') as t:\n"
    "    t.extractall('/work',filter='data')\n"
    "os.chdir('/work')\n"
    "os.execvp(sys.argv[1],sys.argv[1:])\n"
)
"""Runs first inside the container: unpack the files into /work, then become the command."""


class SandboxUnavailableError(RuntimeError):
    """Docker cannot be used: the daemon is down, the image is missing, or the job is too big."""


def pack(files: Mapping[str, str]) -> str:
    """The files as a base64 gzip'd tar, ready for the container's environment."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path in sorted(files):
            data = files[path].encode()
            info = tarfile.TarInfo(path)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    payload = base64.b64encode(buffer.getvalue()).decode()
    if len(payload) > MAX_PAYLOAD_CHARS:
        msg = f"the files are too big for the sandbox ({len(payload)} > {MAX_PAYLOAD_CHARS})"
        raise SandboxUnavailableError(msg)
    return payload


def container_spec(job: SandboxJob, image: str) -> dict[str, Any]:
    """The Docker ``/containers/create`` body for ``job``: every isolation setting is here."""
    limits = job.limits
    memory = limits.memory_mb * 1024 * 1024
    return {
        "Image": image,
        "Cmd": ["python", "-I", "-c", BOOT, *job.command],
        "Env": [
            f"{FILES_ENV}={pack(job.files)}",
            "PYTHONDONTWRITEBYTECODE=1",
            "PYTHONPATH=/work",
            "HOME=/tmp",
        ],
        "User": NOBODY,
        "WorkingDir": "/tmp",  # noqa: S108 - the container's own tmpfs, not the host's
        "NetworkDisabled": True,
        "Labels": {LABEL: "1"},
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "Tmpfs": {
                "/work": f"rw,exec,nosuid,nodev,size={limits.workdir_mb}m,mode=1777",
                "/tmp": "rw,noexec,nosuid,nodev,size=16m,mode=1777",  # noqa: S108 - in the box
            },
            "NanoCpus": int(limits.cpus * 1_000_000_000),
            "Memory": memory,
            "MemorySwap": memory,
            "PidsLimit": limits.pids,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges"],
            "Ulimits": [{"Name": "nofile", "Soft": 256, "Hard": 256}],
            "AutoRemove": False,
            "Privileged": False,
            "IpcMode": "none",
            "CgroupnsMode": "private",
            "Init": True,
            "OomScoreAdj": 1000,
            "LogConfig": {
                "Type": "json-file",
                "Config": {"max-size": str(MAX_LOG_BYTES), "max-file": "1"},
            },
        },
    }


def isolation_problems(created: Mapping[str, Any], spec: Mapping[str, Any]) -> list[str]:
    """Where the container Docker created is less isolated than ``spec`` asked for.

    An Engine API can accept a body and quietly ignore or change fields (an older daemon, a
    plugin, a policy). The settings that keep a patch from reaching the host or the network
    are checked again on the real container before it starts.
    """
    host = created.get("HostConfig") or {}
    config = created.get("Config") or {}
    wanted = spec["HostConfig"]
    problems: list[str] = []

    def differs(name: str, actual: object, expected: object) -> None:
        if actual != expected:
            problems.append(f"{name} is {actual!r}, not {expected!r}")

    differs("NetworkMode", host.get("NetworkMode"), "none")
    differs("ReadonlyRootfs", host.get("ReadonlyRootfs"), True)
    differs("Privileged", bool(host.get("Privileged")), False)
    differs("Memory", host.get("Memory"), wanted["Memory"])
    differs("MemorySwap", host.get("MemorySwap"), wanted["MemorySwap"])
    differs("PidsLimit", host.get("PidsLimit"), wanted["PidsLimit"])
    differs("User", config.get("User"), spec["User"])
    if "ALL" not in [str(c).upper() for c in host.get("CapDrop") or ()]:
        problems.append("not every capability is dropped")
    if host.get("CapAdd"):
        problems.append(f"capabilities were added: {host['CapAdd']}")
    options = [str(o) for o in host.get("SecurityOpt") or ()]
    if "no-new-privileges" not in options and "no-new-privileges:true" not in options:
        problems.append("no-new-privileges is off")
    if any("unconfined" in o for o in options):
        problems.append(f"a security profile is unconfined: {options}")
    mounts = created.get("Mounts") or ()
    if host.get("Binds") or any(m.get("Type") != "tmpfs" for m in mounts):
        problems.append("a host path or volume is mounted")
    if host.get("Devices"):
        problems.append("a host device is passed in")
    for shared in ("PidMode", "UTSMode", "UsernsMode"):
        if str(host.get(shared) or "") == "host":
            problems.append(f"{shared} shares the host's namespace")
    return problems


def demux(raw: bytes) -> str:
    """Docker's multiplexed log stream (8-byte frame headers) as plain text."""
    out = bytearray()
    at = 0
    while at + 8 <= len(raw):
        size = int.from_bytes(raw[at + 4 : at + 8], "big")
        out += raw[at + 8 : at + 8 + size]
        at += 8 + size
    if at < len(raw) and not out:  # not multiplexed (a TTY); keep it as is
        out = bytearray(raw)
    return out.decode(errors="replace")


REQUIRED_LIMITS = ("MemoryLimit", "SwapLimit", "PidsLimit", "CpuCfsQuota", "CpuCfsPeriod")


def missing_limits(info: Mapping[str, object]) -> list[str]:
    """An Engine can accept a spec while ignoring unsupported cgroup limits."""
    return [key for key in REQUIRED_LIMITS if info.get(key) is not True]


async def _check_limits(docker: httpx.AsyncClient) -> None:
    try:
        result = await docker.get("/info")
        result.raise_for_status()
        info = result.json()
    except (httpx.HTTPError, ValueError) as exc:
        msg = f"cannot reach the Docker daemon or read resource limits: {type(exc).__name__}"
        raise SandboxUnavailableError(msg) from exc
    missing = missing_limits(info if isinstance(info, dict) else {})
    if missing:
        msg = "Docker cannot enforce required sandbox limits: " + ", ".join(missing)
        raise SandboxUnavailableError(msg)


class DockerSandbox:
    """SandboxPort on a Docker daemon. Pass ``transport`` to talk to something else (tests)."""

    def __init__(
        self,
        *,
        image: str = DEFAULT_IMAGE,
        socket_path: str = DEFAULT_SOCKET,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.image = image
        self._transport = transport or httpx.AsyncHTTPTransport(uds=socket_path)
        self._clock = clock

    async def run(self, job: SandboxJob) -> SandboxResult:
        spec = container_spec(job, self.image)
        name = f"incidentpilot-sandbox-{uuid4().hex[:12]}"
        async with httpx.AsyncClient(
            transport=self._transport, base_url="http://docker", timeout=30.0
        ) as docker:
            await _check_limits(docker)
            container = await self._create(docker, name, spec)
            try:
                await _check_created(docker, container, spec)
                return await self._run(docker, container, job)
            finally:
                await _remove(docker, container)

    async def _create(self, docker: httpx.AsyncClient, name: str, spec: dict[str, Any]) -> str:
        try:
            response = await docker.post("/containers/create", params={"name": name}, json=spec)
        except httpx.TransportError as exc:
            msg = f"cannot reach the Docker daemon: {type(exc).__name__}"
            raise SandboxUnavailableError(msg) from exc
        if response.status_code == httpx.codes.NOT_FOUND:
            msg = f"the sandbox image {self.image!r} is missing; build it with `make sandbox-image`"
            raise SandboxUnavailableError(msg)
        if response.status_code != httpx.codes.CREATED:
            msg = f"Docker refused to create the sandbox: HTTP {response.status_code}"
            raise SandboxUnavailableError(msg)
        container_id: str = response.json()["Id"]
        return container_id

    async def _run(
        self, docker: httpx.AsyncClient, container: str, job: SandboxJob
    ) -> SandboxResult:
        started = self._clock()
        response = await docker.post(f"/containers/{container}/start")
        if response.status_code not in (httpx.codes.NO_CONTENT, httpx.codes.NOT_MODIFIED):
            msg = f"Docker could not start the sandbox: HTTP {response.status_code}"
            raise SandboxUnavailableError(msg)
        timed_out = False
        exit_code: int | None = None
        try:
            waited = await docker.post(
                f"/containers/{container}/wait", timeout=job.limits.timeout_s
            )
            exit_code = int(waited.json()["StatusCode"])
        except httpx.TimeoutException:
            timed_out = True
            await docker.post(f"/containers/{container}/kill", params={"signal": "KILL"})
            await _wait_quietly(docker, container)
        duration = max(self._clock() - started, 0.0)
        state = (await docker.get(f"/containers/{container}/json")).json().get("State", {})
        out_of_memory = bool(state.get("OOMKilled"))
        output = truncate_output(demux(await _read_logs(docker, container)))
        if timed_out:
            exit_code = None
        passed = exit_code == 0 and not out_of_memory
        logger.info(
            "sandbox %s: exit %s, timed out %s, out of memory %s, %.1fs",
            container[:12],
            exit_code,
            timed_out,
            out_of_memory,
            duration,
        )
        return SandboxResult(
            passed=passed,
            exit_code=exit_code,
            output=output,
            timed_out=timed_out,
            out_of_memory=out_of_memory,
            duration_s=duration,
        )


async def _check_created(docker: httpx.AsyncClient, container: str, spec: dict[str, Any]) -> None:
    """Refuse to start a container that is less isolated than the spec asked for."""
    try:
        response = await docker.get(f"/containers/{container}/json")
        response.raise_for_status()
        created = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        msg = f"cannot inspect the sandbox before starting it: {type(exc).__name__}"
        raise SandboxUnavailableError(msg) from exc
    problems = isolation_problems(created if isinstance(created, dict) else {}, spec)
    if problems:
        msg = "Docker created a less isolated sandbox than asked: " + "; ".join(problems)
        raise SandboxUnavailableError(msg)


async def _read_logs(docker: httpx.AsyncClient, container: str) -> bytes:
    """At most ``MAX_LOG_BYTES`` of the container's output, read as a stream."""
    kept = bytearray()
    async with docker.stream(
        "GET", f"/containers/{container}/logs", params={"stdout": "1", "stderr": "1"}
    ) as response:
        async for chunk in response.aiter_bytes():
            kept += chunk[: MAX_LOG_BYTES - len(kept)]
            if len(kept) >= MAX_LOG_BYTES:
                break
    return bytes(kept)


async def _wait_quietly(docker: httpx.AsyncClient, container: str) -> None:
    try:
        await docker.post(f"/containers/{container}/wait", timeout=10.0)
    except httpx.HTTPError:
        logger.warning("sandbox %s did not stop after kill", container[:12])


async def _remove(docker: httpx.AsyncClient, container: str) -> None:
    try:
        await docker.delete(f"/containers/{container}", params={"force": "1", "v": "1"})
    except httpx.HTTPError:
        logger.exception("could not remove sandbox container %s", container[:12])
