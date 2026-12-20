# ADR-0046: The sandbox checks the container Docker created, and caps its output

- **Status:** accepted
- **Date:** 2026-12-20
- **Story:** review follow-up (sandbox and execution isolation, P1)

## Context

The fix sandbox (ADR-0017) asks Docker for a container with no network, a read-only root,
user nobody, every capability dropped, no-new-privileges and CPU, memory and process limits.
Two gaps remained:

1. It trusted that Docker applied the request. `make sandbox` already refuses a daemon that
   cannot enforce cgroup limits, but a daemon can also accept a create body and change or drop
   fields (an older Engine, an authorization plugin, a policy), and nothing checked the
   container that was actually created.
2. It read the container's whole output into the worker's memory. A patch whose tests print
   without end for 120 seconds could fill the worker's 768 MB and the host's disk with Docker's
   log file before the timeout.

## Decision

- Before starting the container, inspect it and compare the settings that keep a patch away
  from the host and the network with the spec: network mode, read-only root, privileged,
  memory and swap, process limit, user, dropped and added capabilities, no-new-privileges, an
  unconfined security profile, bind mounts or volumes, devices, and host PID, UTS or user
  namespaces. Any difference refuses the run with the reasons, and the container is removed
  without starting.
- Cap the output: Docker keeps at most 1 MiB (`LogConfig` `max-size`, one file), and the
  sandbox streams at most 1 MiB back. The report keeps the end of it, as before.
- Also ask for a private IPC namespace (`IpcMode: none`), a private cgroup namespace, an init
  process that reaps orphaned children, and the highest out-of-memory score, so under memory
  pressure the kernel kills the sandbox before the worker or the database.

## Alternatives considered

| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| A Docker socket proxy in front of the worker | Limits which API calls the worker can make | Cannot check a create body, so a privileged container still passes; another image to trust | The check on the created container covers what matters for a patch; a proxy is still worth adding for a compromised worker |
| gVisor or Kata as the runtime | Much stronger isolation | Needs the VM's runtime set up by hand | Out of reach in code alone; noted for the VM |
| Read logs with `tail` | Simple | Docker still writes everything to disk first | The log driver cap stops it at the source |

## Consequences

- A daemon that ignores an isolation setting now makes fix proposals fail clearly instead of
  running less isolated. The run still ends waiting for a person or without a fix.
- Test output over 1 MiB is cut; pytest's summary is at the end, which is the part kept.
- The worker still holds the Docker socket when fixes are on (`compose.fixes.yaml`). Whoever
  controls the worker controls the VM, as that file says. A socket proxy and a sandboxed runtime
  (gVisor) are the next steps, and both need changes on the VM.
