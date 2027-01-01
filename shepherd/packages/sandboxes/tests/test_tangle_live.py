"""Optional live Tangle sandbox check. Skips unless TANGLE_API_KEY is set."""

from __future__ import annotations

import os

import pytest
from shepherd_sandboxes.tangle import TangleSandbox

pytestmark = pytest.mark.integration


@pytest.mark.skipif(not os.environ.get("TANGLE_API_KEY"), reason="TANGLE_API_KEY is not set")
def test_live_create_exec_checkpoint_revert() -> None:
    pytest.importorskip("tangle_sandbox")

    with TangleSandbox(max_spend_usd=0.1, max_lifetime_seconds=300) as sandbox:
        result = sandbox.exec("echo tangle-ok")
        assert result.exit_code == 0
        assert "tangle-ok" in result.stdout

        sandbox.write("checkpoint.txt", "saved\n")
        sandbox.checkpoint("saved")
        sandbox.write("checkpoint.txt", "changed\n")
        sandbox.revert("saved")
        assert sandbox.read("checkpoint.txt") == "saved\n"
