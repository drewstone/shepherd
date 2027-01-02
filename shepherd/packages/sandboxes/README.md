# shepherd-sandboxes

Optional remote sandbox integrations for Shepherd.

This package contains vendor-specific sandbox wrappers such as:

- `shepherd_sandboxes.daytona.DaytonaSandbox`
- `shepherd_sandboxes.e2b.E2BSandbox`
- `shepherd_sandboxes.kubernetes.K8sSandbox`
- `shepherd_sandboxes.modal.ModalSandbox`
- `shepherd_sandboxes.prime.PrimeSandbox`
- `shepherd_sandboxes.tangle.TangleSandbox`

These modules import vendor SDKs lazily. Install the relevant SDK before using a
given backend.

## Tangle

`TangleSandbox` wraps the Tangle Sandbox Python SDK (`tangle-sandbox`). It
follows the same start / exec / checkpoint / revert / stop shape as the other
remote wrappers. Checkpoint and revert use Tangle snapshots. The wrapper also
exposes file read/write, suspend/resume, and branch.

This wrapper targets `tangle-sandbox==0.2.1`.

```bash
pip install tangle-sandbox==0.2.1
export TANGLE_API_KEY=sk-tan-...
```

In SDK 0.2.1, `box.exec` waits at most 600 seconds, so untimed commands and
longer timeouts run through `box.process.spawn`. File reads and writes stay
under `/home/agent`. `CreateSandboxOptions` has no `privilege` field.

```python
from shepherd_sandboxes.tangle import TangleSandbox

with TangleSandbox(max_spend_usd=0.1, max_lifetime_seconds=300) as sandbox:
    sandbox.write("notes.md", "first draft\n")
    sandbox.checkpoint("draft")
    sandbox.write("notes.md", "broken\n")
    sandbox.revert("draft")
    print(sandbox.read("notes.md"))
```

Create a key at https://id.tangle.tools/app/keys. The SDK talks to
`https://sandbox.tangle.tools` unless `TANGLE_BASE_URL` or `base_url` is set.
By default the wrapper creates a sandbox with `agent=False`, so it is a machine
for commands and files. Pass `agent=True` to keep the coding agent and use
`prompt()`.

Tangle fleets, batches, and durable multi-sandbox runs are not wrapped here.
Use the Tangle SDK directly for those APIs.
