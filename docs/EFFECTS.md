# Effect probe: Gate 3 reads what changed

A tool can return `{"ok": true}` while the filesystem, the database or the network did
something else. The probe captures state before and after the action, diffs it, and decides
whether the observed effect stays inside the mandate.

```python
from gama_decision import FileProbe, run_probed

probe = FileProbe(roots=["/srv/out"], allowed_prefixes=["/srv/out"])
out = run_probed(probe, action=lambda: write("/srv/out/a.txt"),
                 mandate={"paths": ["/srv/out"], "max_changes": 5})
out["within"]      # True / False
out["violations"]  # ["outside_mandate:/srv/other/x"]
out["coverage"]    # {"roots": [...], "files": 12, "truncated": false}
out["receipt_hash"]
```

## What is checked

| probe | observes | catches |
|---|---|---|
| `FileProbe` | sha256 of every file under the roots | created / modified / removed outside the mandate |
| `SQLiteProbe` | row count and hash per table | a table outside the mandate, or too many rows changed |
| `ChainProbe` | several probes at once | the action that stays inside one surface and leaks in another |

## What `within` does not mean

`within: true` means "nothing outside the mandate was observed under the roots we
watched". It does not mean the action was harmless: if a path is outside `roots`, the
probe never saw it, and `coverage` is the field that says so. A valid signature on a
receipt with narrow coverage still only proves what was observed.

## Limits to state in a report

- the action can escape the sandbox; then the probe is blind, not wrong
- temporary files and timestamps create noise; normalize before comparing
- for the first version, cover the sandbox path and two effect types (files, SQL rows)
