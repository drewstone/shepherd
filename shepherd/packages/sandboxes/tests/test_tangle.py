"""Mocked unit tests for the Tangle sandbox wrapper."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from shepherd_sandboxes.tangle import TangleSandbox


@dataclass
class FakeExecResult:
    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0


@dataclass
class FakeSnapshotResult:
    snapshot_id: str


@dataclass
class FakeLogEntry:
    type: str
    data: str


@dataclass
class FakeProcess:
    command: str
    cwd: str | None
    timeout_ms: int | None
    stdout: str
    stderr: str = ""
    exit_code: int = 0

    def logs(self) -> list[FakeLogEntry]:
        entries = [FakeLogEntry(type="stdout", data=self.stdout)]
        if self.stderr:
            entries.append(FakeLogEntry(type="stderr", data=self.stderr))
        return entries

    def wait(self) -> int:
        return self.exit_code


class FakeProcessManager:
    def __init__(self, box: FakeBox) -> None:
        self._box = box

    def spawn(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_ms: int | None = None,
        session_id: str | None = None,
    ) -> FakeProcess:
        del env, session_id
        self._box.spawns.append((command, cwd, timeout_ms))
        if command.startswith("echo "):
            stdout = command.removeprefix("echo ") + "\n"
        else:
            stdout = command
        return FakeProcess(command=command, cwd=cwd, timeout_ms=timeout_ms, stdout=stdout)


@dataclass
class FakeBox:
    id: str
    files: dict[str, str] = field(default_factory=dict)
    commands: list[tuple[str, str | None, int | None]] = field(default_factory=list)
    spawns: list[tuple[str, str | None, int | None]] = field(default_factory=list)
    snapshots: dict[str, dict[str, str]] = field(default_factory=dict)
    deleted: bool = False
    stopped: bool = False
    next_snapshot: int = 1
    children: list[FakeBox] = field(default_factory=list)

    @property
    def process(self) -> FakeProcessManager:
        return FakeProcessManager(self)

    def exec(
        self,
        command: str,
        options: Any = None,
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_ms: int | None = None,
        session_id: str | None = None,
    ) -> FakeExecResult:
        del options, env, session_id
        self.commands.append((command, cwd, timeout_ms))
        if command.startswith("mkdir -p "):
            return FakeExecResult(stdout="")
        if command.startswith("echo "):
            return FakeExecResult(stdout=command.removeprefix("echo ") + "\n")
        if command == "false":
            return FakeExecResult(stdout="", exit_code=1)
        return FakeExecResult(stdout=command)

    def read(self, path: str) -> str:
        return self.files[path]

    def write(self, path: str, content: str) -> None:
        self.files[path] = content

    def snapshot(self, options: Any = None) -> FakeSnapshotResult:
        del options
        snapshot_id = f"snap_{self.next_snapshot}"
        self.next_snapshot += 1
        self.snapshots[snapshot_id] = dict(self.files)
        return FakeSnapshotResult(snapshot_id=snapshot_id)

    def revert_to_snapshot(self, snapshot_id: str) -> FakeSnapshotResult:
        self.files = dict(self.snapshots[snapshot_id])
        return FakeSnapshotResult(snapshot_id=snapshot_id)

    def stop(self) -> None:
        self.stopped = True

    def resume(self) -> None:
        self.stopped = False

    def wait_for(self, status: Any, options: Any = None) -> None:
        del status, options
        if self.stopped:
            raise RuntimeError("sandbox is stopped")

    def delete(self) -> None:
        self.deleted = True

    def branch(self, count: int, options: Any = None) -> list[FakeBox]:
        del options
        created: list[FakeBox] = []
        for index in range(count):
            child = FakeBox(id=f"{self.id}_child_{index}", files=dict(self.files))
            created.append(child)
            self.children.append(child)
        return created

    def prompt(self, message: str, options: Any = None, **kwargs: Any) -> dict[str, Any]:
        del options, kwargs
        return {"success": True, "response": message}


class FakeClient:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.boxes: dict[str, FakeBox] = {}
        self.closed = False
        self._next = 1

    def create(self, **kwargs: Any) -> FakeBox:
        self.created.append(kwargs)
        box = FakeBox(id=f"sbx_{self._next}")
        self._next += 1
        self.boxes[box.id] = box
        return box

    def get(self, sandbox_id: str) -> FakeBox | None:
        return self.boxes.get(sandbox_id)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def client() -> FakeClient:
    return FakeClient()


def test_start_creates_agentless_sandbox_and_workdir(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client, max_spend_usd=0.1)
    sandbox.start()

    assert sandbox.sandbox_id == "sbx_1"
    assert client.created == [{"agent": False, "max_spend_usd": 0.1}]
    assert client.boxes["sbx_1"].commands[0][0] == "mkdir -p /home/agent"
    sandbox.stop()
    assert client.boxes["sbx_1"].deleted
    assert not client.closed


def test_exec_records_trajectory_and_uses_workdir(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client, workdir="/home/agent/work")
    sandbox.start()

    result = sandbox.exec("echo hello", timeout=12)

    assert result.stdout == "hello\n"
    assert result.exit_code == 0
    assert sandbox.step_count == 1
    assert sandbox.get_trajectory()[0]["command"] == "echo hello"
    command, cwd, timeout_ms = client.boxes["sbx_1"].commands[-1]
    assert command == "echo hello"
    assert cwd == "/home/agent/work"
    assert timeout_ms == 12000
    sandbox.stop()


def test_untimed_exec_uses_process_spawn(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client)
    sandbox.start()

    result = sandbox.exec("echo hello")

    assert result.stdout == "hello\n"
    assert client.boxes["sbx_1"].spawns[-1] == ("echo hello", "/home/agent", None)
    sandbox.stop()


def test_long_exec_uses_process_spawn(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client)
    sandbox.start()

    result = sandbox.exec("echo hello", timeout=601)

    assert result.stdout == "hello\n"
    assert client.boxes["sbx_1"].spawns[-1] == ("echo hello", "/home/agent", 601000)
    sandbox.stop()


def test_file_round_trip(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client)
    sandbox.start()
    sandbox.write("notes.md", "first draft\n")
    assert sandbox.read("notes.md") == "first draft\n"
    assert "/home/agent/notes.md" in client.boxes["sbx_1"].files
    sandbox.stop()


def test_file_path_outside_home_agent_raises(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client)
    sandbox.start()
    with pytest.raises(ValueError, match="/home/agent"):
        sandbox.write("/tmp/notes.md", "nope")
    sandbox.stop()


def test_privilege_create_option_raises(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client, privilege="root")
    with pytest.raises(ValueError, match="privilege"):
        sandbox.start()


def test_checkpoint_and_revert_restore_files(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client)
    sandbox.start()
    sandbox.write("config.txt", "original")
    sandbox.checkpoint("safe")
    sandbox.write("config.txt", "broken")

    sandbox.revert("safe")

    assert sandbox.read("config.txt") == "original"
    assert [ckpt.name for ckpt in sandbox.list_checkpoints()] == ["safe"]
    assert sandbox.list_checkpoints()[0].snapshot_id == "snap_1"
    sandbox.stop()


def test_revert_unknown_checkpoint_raises(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client)
    sandbox.start()
    with pytest.raises(KeyError, match="safe"):
        sandbox.revert("safe")
    sandbox.stop()


def test_suspend_and_resume(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client)
    sandbox.start()
    sandbox.suspend()
    assert client.boxes["sbx_1"].stopped
    sandbox.resume()
    assert not client.boxes["sbx_1"].stopped
    sandbox.stop()


def test_fork_wraps_branch_children(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client)
    sandbox.start()
    sandbox.write("notes.txt", "shared")

    children = sandbox.fork(2)

    assert [child.sandbox_id for child in children] == ["sbx_1_child_0", "sbx_1_child_1"]
    assert children[0].read("notes.txt") == "shared"
    children[0].stop()
    assert client.boxes["sbx_1"].children[0].deleted
    assert not client.closed
    sandbox.stop()


def test_from_existing_attaches_without_create(client: FakeClient) -> None:
    existing = client.create(agent=False)
    sandbox = TangleSandbox.from_existing(existing.id, client=client)
    sandbox.start()

    assert sandbox.sandbox_id == existing.id
    assert len(client.created) == 1
    sandbox.stop()


def test_from_existing_missing_id_raises(client: FakeClient) -> None:
    sandbox = TangleSandbox.from_existing("missing", client=client)
    with pytest.raises(RuntimeError, match="missing"):
        sandbox.start()


def test_methods_require_start(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client)
    with pytest.raises(RuntimeError, match="not started"):
        sandbox.exec("echo hello")


def test_prompt_passthrough(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client, agent=True)
    sandbox.start()
    result = sandbox.prompt("summarize the workspace")
    assert result["success"] is True
    assert result["response"] == "summarize the workspace"
    sandbox.stop()


def test_using_overlay_is_false(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client)
    assert sandbox.using_overlay is False


def test_stop_without_delete_keeps_box(client: FakeClient) -> None:
    sandbox = TangleSandbox(client=client)
    sandbox.start()
    sandbox.stop(delete=False)
    assert not client.boxes["sbx_1"].deleted
    assert sandbox.sandbox_id == "sbx_1"
