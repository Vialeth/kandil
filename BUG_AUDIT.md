# Kandil bug audit

Branch: `fix/kandil-audit-bugs`

The installed copy at `~/.local/share/kandil/kandil.py` matched the audited
source. All four findings below are fixed on `fix/kandil-audit-bugs`; focused
regression tests live in `tests/test_regressions.py`.

## Confirmed findings

1. **Malformed but valid JSON config can prevent startup** (`src/kandil.py`,
   `load_config`). The loader catches JSON parsing and I/O errors but assumes
   the top level is an object and nested `modes`, `searchEngines`, and
   `aiProviders` have the expected collection types. Reproduced with config
   contents `[]`, `null`, and `"oops"`; startup raised `AttributeError` or
   `TypeError` instead of recovering to defaults. The loader now validates the
   top-level object and falls back to defaults for invalid nested collection
   types.

2. **Malformed history data can also prevent startup** (`src/kandil.py`,
   `History.__init__` / `History.listing`). A history array containing a
   scalar raised `TypeError` during initialization. An entry missing `last`
   loaded successfully but raised `KeyError` when history was listed.
   Reproduced with `["bad"]` and `[{"id":"x"}]`. The loader now skips invalid
   entries and keeps valid records.

3. **Shortcut transfer can strand KRunner's shortcut** (`src/kandil.py`,
   `set_shortcut`; also used by `install.sh`). With `take_from_krunner=True`,
   the requested key is removed from KRunner before Kandil's registration is
   attempted. If Kandil registration then failed, KRunner was not restored.
   The setter now restores the previous bindings when either change fails.

4. **Failed favicon downloads are never retried during the session**
   (`src/kandil.py`, `Controller.favicon`). The host is added to
   `favicon_pending`, but the completion handler never removed it. A temporary
   network error therefore left the fallback icon in place until Kandil was
   restarted. The handler now clears pending state and retries later with a
   30-second backoff.

## Remaining follow-up verification

- Exercise startup, settings, search, preview, browse, command, web, emoji,
  clipboard, AI, keyboard navigation, and focus-loss behavior in a live Plasma
  6 Wayland session, including a second monitor and RTL language.
- Test install/update/uninstall and shortcut conflicts in a disposable user
  session. Confirm behavior when systemd, kglobalaccel, and package tooling
  return errors.
- Add broader automated coverage for prefix conflicts, search cancellation,
  folder paths, and AI SSE termination.

## Fix order

1. Config/history recovery, shortcut rollback, and favicon retry are fixed and
   covered by regression tests.
2. Run the interactive Plasma scenarios above in a live session.
3. Re-run installer dependency checks and the full launcher/settings smoke
   suite, then review the resulting diff before merging.

## Checks run for this audit

- `python3 -m py_compile src/kandil.py` — passed.
- `bash -n install.sh uninstall.sh` — passed.
- `python3 src/kandil.py --version` — passed (`1.0`).
- The systemd user bus was inaccessible from this sandbox, so the running
  service and interactive UI could not be exercised here.
