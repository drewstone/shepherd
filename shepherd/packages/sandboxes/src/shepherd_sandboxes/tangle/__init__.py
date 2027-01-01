"""Tangle sandbox integration with native snapshot checkpoint/revert.

Tangle provides cloud sandboxes for agent workloads. Checkpoint and revert
use Tangle snapshots rather than OverlayFS.

Usage:
    from shepherd_sandboxes.tangle import TangleSandbox

    sandbox = TangleSandbox()
    sandbox.start()
    sandbox.exec("echo hello")
    sandbox.checkpoint("step1")
    sandbox.exec("rm -rf /home/agent/work")
    sandbox.revert("step1")
    sandbox.stop()
"""

from shepherd_sandboxes.tangle.sandbox import TangleSandbox

__all__ = ["TangleSandbox"]
