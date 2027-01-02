"""TangleSandbox: Tangle cloud sandbox with snapshot checkpoint/revert.

Wraps the ``tangle-sandbox`` Python SDK. Commands, files, stop/resume,
snapshots, and branches use the documented SDK surface:

- ``Sandbox.create`` / ``Sandbox.get``: ``POST /v1/sandboxes``, ``GET /v1/sandboxes/{id}``
- ``box.exec``: ``POST /v1/sandboxes/{id}/runtime/process/spawn``
- ``box.read`` / ``box.write``: runtime file routes
- ``box.snapshot`` / ``box.revert_to_snapshot``: snapshot and restore routes
- ``box.stop`` / ``box.resume``: ``POST /v1/sandboxes/{id}/stop`` and ``/resume``
- ``box.branch``: ``POST /v1/sandboxes/{id}/branch``
- ``box.delete``: ``DELETE /v1/sandboxes/{id}``

This wrapper targets ``tangle-sandbox==0.2.1``. In that SDK, ``box.exec`` waits
at most 600 seconds, file calls are limited to ``/home/agent``, and
``CreateSandboxOptions`` has no ``privilege`` field.

Install the SDK with ``pip install tangle-sandbox==0.2.1`` and set
``TANGLE_API_KEY``. The default API host is ``https://sandbox.tangle.tools``.
"""

from __future__ import annotations

import logging
import os
import shlex
import time
from pathlib import Path
from typing import Any

from typing_extensions import Self

logger = logging.getLogger(__name__)

# Documented default working directory for a Tangle sandbox with no git clone.
_DEFAULT_WORKDIR = "/home/agent"
_DEFAULT_BASE_URL = "https://sandbox.tangle.tools"
_SDK_VERSION = "0.2.1"
_FS_ROOT = "/home/agent"
# Python box.exec waits at most 600 seconds. Longer or untimed commands use spawn.
_EXEC_MAX_TIMEOUT_S = 600


class ExecResult:
    """Result from executing a command."""

    __slots__ = ("duration_ms", "exit_code", "stderr", "stdout")

    def __init__(self, stdout: str, stderr: str, exit_code: int, duration_ms: float):
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.duration_ms = duration_ms


class Checkpoint:
    """A saved checkpoint."""

    __slots__ = ("name", "snapshot_id", "step", "timestamp")

    def __init__(self, name: str, step: int, timestamp: float, snapshot_id: str):
        self.name = name
        self.step = step
        self.timestamp = timestamp
        self.snapshot_id = snapshot_id


class TangleSandbox:
    """Tangle sandbox with native snapshot checkpoint/revert.

    Uses Tangle snapshots because this wrapper does not assume OverlayFS
    mount privileges inside the guest.

    Usage:
        sandbox = TangleSandbox()
        sandbox.start()
        sandbox.exec("echo hello")
        sandbox.checkpoint("safe")
        sandbox.exec("rm -rf /home/agent/work")
        sandbox.revert("safe")
        sandbox.stop()
    """

    def __init__(
        self,
        workdir: str = _DEFAULT_WORKDIR,
        api_key: str | None = None,
        base_url: str | None = None,
        environment: str | None = None,
        runtime: str | None = None,
        agent: bool = False,
        max_spend_usd: float | None = None,
        max_lifetime_seconds: int | None = None,
        client: Any | None = None,
        **kwargs: Any,
    ):
        self._workdir = workdir
        self._api_key = api_key
        self._base_url = base_url
        self._environment = environment
        self._runtime = runtime
        self._agent = agent
        self._max_spend_usd = max_spend_usd
        self._max_lifetime_seconds = max_lifetime_seconds
        self._kwargs = kwargs

        self._client: Any = client
        self._owns_client = client is None
        self._box: Any = None
        self._existing_id: str | None = None
        self._checkpoints: dict[str, Checkpoint] = {}
        self._step = 0
        self._trajectory: list[dict[str, Any]] = []

    @classmethod
    def from_existing(
        cls,
        sandbox_id: str,
        workdir: str = _DEFAULT_WORKDIR,
        api_key: str | None = None,
        base_url: str | None = None,
        client: Any | None = None,
    ) -> TangleSandbox:
        """Wrap an existing Tangle sandbox."""
        instance = cls(workdir=workdir, api_key=api_key, base_url=base_url, client=client)
        instance._existing_id = sandbox_id
        return instance

    # ── Lifecycle ──

    def start(self) -> None:
        """Create or attach to a Tangle sandbox and ensure the workdir exists."""
        if self._client is None:
            self._client = self._make_client()
            self._owns_client = True

        if self._existing_id is not None:
            box = self._client.get(self._existing_id)
            if box is None:
                raise RuntimeError(f"Tangle sandbox '{self._existing_id}' was not found.")
            self._box = box
            logger.info(f"Attached to existing Tangle sandbox: {self._existing_id}")
        else:
            if "privilege" in self._kwargs:
                raise ValueError(
                    "tangle-sandbox 0.2.1 CreateSandboxOptions has no privilege field. "
                    "Omit privilege; account defaults come from client.get_sandbox_defaults()."
                )
            create_kwargs: dict[str, Any] = {"agent": self._agent, **self._kwargs}
            if self._environment is not None:
                create_kwargs["environment"] = self._environment
            if self._runtime is not None:
                create_kwargs["runtime"] = self._runtime
            if self._max_spend_usd is not None:
                create_kwargs["max_spend_usd"] = self._max_spend_usd
            if self._max_lifetime_seconds is not None:
                create_kwargs["max_lifetime_seconds"] = self._max_lifetime_seconds
            self._box = self._client.create(**create_kwargs)
            logger.info(f"Created Tangle sandbox: {self._box.id}")

        quoted = shlex.quote(self._workdir)
        result = self._box.exec(f"mkdir -p {quoted}")
        if result.exit_code != 0:
            raise RuntimeError(f"Failed to create workdir {self._workdir}: {result.stdout} {result.stderr}")

    def stop(self, delete: bool = True) -> None:
        """Delete the sandbox by default, or leave it in place when delete is false."""
        if self._box is not None and delete:
            try:
                self._box.delete()
                logger.info(f"Deleted Tangle sandbox: {self._box.id}")
            except (RuntimeError, OSError) as e:
                logger.warning(f"Failed to delete sandbox: {e}")
            self._box = None

        if self._owns_client and self._client is not None:
            close = getattr(self._client, "close", None)
            if callable(close):
                close()
            self._client = None

    def suspend(self) -> None:
        """Stop the sandbox and keep its disk. Tangle bills nothing while stopped."""
        box = self._require_box()
        box.stop()

    def resume(self) -> None:
        """Resume a stopped sandbox and wait until it is running."""
        box = self._require_box()
        box.resume()
        box.wait_for(self._running_status())

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # ── Exec and files ──

    def exec(self, command: str, timeout: int | None = None) -> ExecResult:
        """Execute a shell command in the sandbox workdir.

        ``tangle-sandbox`` 0.2.1 ``box.exec`` waits at most 600 seconds. Untimed
        commands and timeouts above that limit run through ``box.process.spawn``.
        """
        box = self._require_box()
        t0 = time.time()
        if timeout is None or timeout > _EXEC_MAX_TIMEOUT_S:
            result = self._exec_via_spawn(box, command, timeout)
        else:
            result = box.exec(command, cwd=self._workdir, timeout_ms=timeout * 1000)
        dur = (time.time() - t0) * 1000

        self._step += 1
        stdout = result.stdout or ""
        self._trajectory.append(
            {
                "step": self._step,
                "command": command,
                "exit_code": result.exit_code,
                "stdout_preview": stdout[:200],
                "duration_ms": dur,
            }
        )
        return ExecResult(
            stdout=stdout,
            stderr=result.stderr or "",
            exit_code=result.exit_code,
            duration_ms=dur,
        )

    def read(self, path: str) -> str:
        """Read a UTF-8 text file from the sandbox under ``/home/agent``."""
        content = self._require_box().read(self._fs_path(path))
        return str(content)

    def write(self, path: str, content: str) -> None:
        """Write a UTF-8 text file in the sandbox under ``/home/agent``."""
        self._require_box().write(self._fs_path(path), content)

    def prompt(self, message: str, timeout: int | None = None) -> Any:
        """Send a prompt to the sandbox coding agent.

        The sandbox must have been created with an agent. ``timeout`` is the
        longest wait between stream events, in seconds, matching the SDK's
        ``PromptOptions.timeout_ms``.
        """
        box = self._require_box()
        if timeout is None:
            return box.prompt(message)

        try:
            from tangle_sandbox import PromptOptions  # type: ignore[import-untyped,import-not-found,unused-ignore]
        except ImportError:
            return box.prompt(message, timeout_ms=timeout * 1000)
        return box.prompt(message, PromptOptions(timeout_ms=timeout * 1000))

    # ── Checkpoint / Revert ──

    def checkpoint(self, name: str) -> None:
        """Save the workspace with a Tangle snapshot."""
        box = self._require_box()
        options = self._snapshot_options(name)
        result = box.snapshot(options) if options is not None else box.snapshot()
        snapshot_id = getattr(result, "snapshot_id", None)
        if not snapshot_id:
            raise RuntimeError(f"Checkpoint '{name}' did not return a snapshot id.")

        self._checkpoints[name] = Checkpoint(
            name=name,
            step=self._step,
            timestamp=time.time(),
            snapshot_id=snapshot_id,
        )
        logger.debug(f"Checkpoint '{name}' at step {self._step} ({snapshot_id})")

    def revert(self, name: str) -> None:
        """Restore the workspace from a named snapshot."""
        if name not in self._checkpoints:
            available = list(self._checkpoints.keys())
            raise KeyError(f"No checkpoint '{name}'. Available: {available}")

        box = self._require_box()
        checkpoint = self._checkpoints[name]
        box.revert_to_snapshot(checkpoint.snapshot_id)
        self._step = checkpoint.step
        logger.debug(f"Reverted to '{name}' (step {checkpoint.step})")

    def list_checkpoints(self) -> list[Checkpoint]:
        """Return checkpoints ordered by step."""
        return sorted(self._checkpoints.values(), key=lambda c: c.step)

    def fork(self, count: int = 1) -> list[TangleSandbox]:
        """Branch this running sandbox into ``count`` independent copies."""
        box = self._require_box()
        children = box.branch(count)
        wrapped: list[TangleSandbox] = []
        for child in children:
            sandbox = TangleSandbox(
                workdir=self._workdir,
                api_key=self._api_key,
                base_url=self._base_url,
                client=self._client,
            )
            sandbox._owns_client = False
            sandbox._box = child
            wrapped.append(sandbox)
        return wrapped

    # ── Info ──

    @property
    def sandbox_id(self) -> str | None:
        return self._box.id if self._box else None

    @property
    def step_count(self) -> int:
        return self._step

    @property
    def using_overlay(self) -> bool:
        return False

    def get_trajectory(self) -> list[dict[str, Any]]:
        return list(self._trajectory)

    # ── Internal ──

    def _require_box(self) -> Any:
        if self._box is None:
            raise RuntimeError("Sandbox not started.")
        return self._box

    def _exec_via_spawn(self, box: Any, command: str, timeout: int | None) -> ExecResult:
        spawn_kwargs: dict[str, Any] = {"cwd": self._workdir}
        if timeout is not None:
            spawn_kwargs["timeout_ms"] = timeout * 1000
        process = box.process.spawn(command, **spawn_kwargs)
        stdout_parts: list[str] = []
        stderr_parts: list[str] = []
        for entry in process.logs():
            if entry.type == "stdout":
                stdout_parts.append(entry.data)
            elif entry.type == "stderr":
                stderr_parts.append(entry.data)
        exit_code = process.wait()
        return ExecResult(
            stdout="".join(stdout_parts),
            stderr="".join(stderr_parts),
            exit_code=exit_code,
            duration_ms=0,
        )

    def _fs_path(self, path: str) -> str:
        candidate = Path(path) if path.startswith("/") else Path(self._workdir) / path
        resolved = os.path.normpath(str(candidate))
        if resolved != _FS_ROOT and not resolved.startswith(_FS_ROOT + "/"):
            raise ValueError(f"Tangle file paths must stay under {_FS_ROOT}: {path}")
        return resolved

    def _make_client(self) -> Any:
        try:
            import tangle_sandbox  # type: ignore[import-untyped,import-not-found,unused-ignore]
            from tangle_sandbox import Sandbox  # type: ignore[import-untyped,import-not-found,unused-ignore]
        except ImportError as exc:
            raise ImportError(
                "TangleSandbox requires tangle-sandbox==0.2.1. Install it with: pip install tangle-sandbox==0.2.1"
            ) from exc

        version = getattr(tangle_sandbox, "__version__", "")
        if version != _SDK_VERSION:
            raise ImportError(f"TangleSandbox requires tangle-sandbox=={_SDK_VERSION}, found {version or 'unknown'}.")

        api_key = self._api_key or os.environ.get("TANGLE_API_KEY")
        base_url = self._base_url or os.environ.get("TANGLE_BASE_URL") or _DEFAULT_BASE_URL
        kwargs: dict[str, Any] = {"base_url": base_url}
        if api_key:
            kwargs["api_key"] = api_key
        return Sandbox(**kwargs)

    def _snapshot_options(self, name: str) -> Any:
        try:
            from tangle_sandbox import SnapshotOptions  # type: ignore[import-untyped,import-not-found,unused-ignore]
        except ImportError:
            return None
        return SnapshotOptions(tags=[name])

    def _running_status(self) -> Any:
        try:
            from tangle_sandbox import SandboxStatus  # type: ignore[import-untyped,import-not-found,unused-ignore]
        except ImportError:
            return "running"
        return SandboxStatus.RUNNING
