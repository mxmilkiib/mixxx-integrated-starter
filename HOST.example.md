# mixxx-integration-starter - host runbook (<hostname>)

Last updated: YYYY-MM-DD

Template: copy this file to `HOST-<hostname>.md` and fill in the fields.
The copy is ignored by Git; this template is not. Keep the shared process
in [INTEGRATION.md](INTEGRATION.md) and the selected inputs in
[manifest.json](manifest.json). Delete sections that do not apply rather
than leaving placeholders.

## Machine

- Host: `<hostname>` (<os>)
- CPU: <cores>; build with <jobs> to leave headroom for <reason>
- RAM: <total>
- Checkouts: <filesystem and path, free space>
- Build/output root: <filesystem, path, identity check if removable>
- Other projects sharing this machine or storage: <name and contention notes>

## Outputs

- Assembly output directory: `runs/` under the project root by default, or
  `--output` to <host-specific path>
- Persistent log directory: <path outside /tmp>
- Temporary space: <path>; nothing important may live solely under <path>
  across reboots

## Process management

- Resource caveat: <what else runs on this machine or shares the storage,
  and when to defer runs>
- Supervisor or service: <none / name>
- Single-writer: <lock file or rule preventing concurrent runs>
- Resume: <discard and restart, or checkpoint procedure>
- Failure log retention: <what to keep for diagnosis>

## Recovery checks

- Required mount/storage check: <command and expected output>; stop rather
  than falling back to other storage
- Existing source directory handling: never reuse an output directory; each
  run gets its own `runs/<id>` or a new path
- Dangling or reused output: if `runs/<id>/revisions.json` exists but has no
  `tree` field, the run stopped mid-merge; treat the directory as diagnostic
  state, not a usable candidate
- Discard a failed run when: merge conflict logged, stale output reused, or
  the source tree is no longer the intended combination
