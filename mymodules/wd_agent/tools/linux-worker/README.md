# Linux Python Worker Image

This image packages the existing one-shot `local_python_worker.py`. It does not
include Odoo, database access, application configuration, or task data. The
Odoo process sends task data through the existing stdin/stdout JSON Lines
protocol.

## Build on the target Linux host

Use the target host's approved, already available Python 3.11 base image. The
default tag below is only a build argument default; select and record the
actual local image and digest during L2 environment preparation. No base-image
pull or worker-image pull is performed during an Agent request.

From `wd_agent/tools`:

```sh
podman build --pull=never \
  --build-arg PYTHON_BASE_IMAGE=python:3.11-slim \
  -f linux-worker/Containerfile \
  -t localhost/wd-agent-worker:18.0.1.0.15 .
```

If the approved base image uses a different local name, pass that name through
`PYTHON_BASE_IMAGE`. The source image must already be present in the rootless
Podman user's local image store. Record the resulting worker image ID/digest
with the L2 evidence. The actual Ubuntu release, Podman version, image source,
and digest remain deployment facts; they are not inferred from this repository.

## Odoo system parameters

Set these administrator-maintained `ir.config_parameter` values for the Odoo
service user:

| Key | Required | Default / meaning |
|---|---|---|
| `wd_agent.worker_image` | Yes on Linux | Preloaded local image reference, for example `localhost/wd-agent-worker:18.0.1.0.15` |
| `wd_agent.worker_podman_binary` | No | Absolute Podman executable path; if empty, the service process resolves `podman` from its `PATH` |
| `wd_agent.worker_container_timeout_seconds` | No | `60`; positive Podman native maximum container lifetime, independent of the Odoo parent timeout |
| `wd_agent.worker_memory_limit` | No | Optional Podman memory limit, only set when rootless cgroup support has been verified |
| `wd_agent.worker_pids_limit` | No | Optional positive PID limit, only set when supported and selected for the target host |
| `wd_agent.worker_cpus_limit` | No | Optional positive CPU quota, only set when supported and selected for the target host |

Optional resource limits are passed to Podman directly. If a configured limit
is unsupported, the container launch fails; the executor does not retry with a
weaker configuration. Do not set values based on an unverified host profile.

## Runtime properties

- Podman is invoked directly by a non-root Odoo service user; no `sudo`, remote
  Podman socket, shell command string, or runtime image pull is used.
- Each invocation is one-shot, `--rm`, `--pull=never`, network-disabled, and
  read-only at the image root. Podman's default private temporary filesystems
  remain available inside the container; no host path is mounted.
- The image runs the Worker as UID/GID `65532:65532`. Existing Worker CPU,
  file-size, core-dump, and open-file limits remain in force.
- L2 must verify the actual rootless service identity, user namespaces,
  subuid/subgid, Podman version, cgroup controllers, image identity, timeout,
  and any selected resource limits. A macOS sandbox run does not substitute
  for that Linux integration evidence.
