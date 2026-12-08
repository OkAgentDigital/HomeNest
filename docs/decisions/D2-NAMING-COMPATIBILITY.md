# D2 — Naming and compatibility

- **Status:** proposed, 8 December 2026. Round 1 (active wording and package
  metadata) is landed; questions D2-Q1 to D2-Q5 await the Wizard before any
  runtime contract moves.
- **Decision owner:** Wizard/owner
- **Supersedes:** nothing. Records the rename already completed by `05e0210`
  (the 0.1.0 rename commit) and `3b3ca3b`.

This record names the retired product spelling descriptively rather than
literally, so the audit check in "Inventory after Round 1" stays a clean
mechanical grep. The old spellings remain discoverable through those commit
subjects and the archived documents.

## Decision

The product name is HomeNook everywhere it is visible: UI labels, active
documentation, workspace files, artifact names, CI and installer references and
discovery metadata. The internal `uhome` namespace — distribution name, import
module, environment variables, state filenames and the bundle manifest — keeps
its current spelling until each contract has a named alias, a migration and a
rollback step.

Round 1 closed the wording. It renamed no runtime contract.

## What Round 1 changed

| Surface | Change |
| --- | --- |
| `apps/console/src/styles/now-playing-scale.css` | The override comment used the retired product spelling; it now reads `HomeNook`. |
| `pyproject.toml` | The description and keywords name `homenook`; `uhome` is no longer a keyword. |
| `.github/workflows/release.yml` | The wheel gate asserts `homenook --version`, then keeps asserting the deprecated `uhome` alias. |

Entry points, distribution name and package data are untouched, and both
`twine check --strict` and the console build pass — no metadata key or asset key
moved.

## Inventory after Round 1

| Surface | Former camel case | Former lower case | Former upper case |
| --- | --- | --- | --- |
| Tracked file paths (`git ls-files`) | 0 | 0 | 0 |
| Tracked file contents (`git grep`) | 0 | 0 | 0 |
| Ignored caches (`.mypy_cache/`, `.gitignore`) | stale only | — | — |
| Git history (rename commits) | `05e0210`, `3b3ca3b` | `05e0210` | — |

The audit check is a case-insensitive `git grep` for the former product name in
camel, lower and upper case, run from the repository root: it must return no
hits in tracked files. Historical records keep the names used at the time, as
the revival plan requires.

## Boundary: `home-nest` is not a rename target

`home-nest` (kebab case) is a live export path of the external package
`@udos/usx-tokens`, consumed through the alias in `apps/console/vite.config.ts`
and documented in `docs/USX-NPM-STRUCTURE.md`. The console imports
`@udos/usx-tokens/home-nest/{console-grid,controller-focus,media-player,display-profiles}.css`
from `apps/console/src/main.ts`.

USX tokens have one home in uCore, and this repository must not vendor or fork
them (`docs/architecture.md`). Renaming `home-nest` here would break the console
build and create a fork. Only the prose word was wrong; the paths were already
correct.

## The real compatibility surface: `uhome` ⇄ `homenook`

| Locator | State |
| --- | --- |
| `pyproject.toml` `name = "uhome-server"` | still `uhome` |
| `pyproject.toml` `[project.scripts]` | canonical `homenook*` plus deprecated `uhome*` aliases in the same table |
| `src/uhome_server/` | module path; 336 tracked files reference it (98 reference `homenook`) |
| `src/uhome_server/config.py` | existing migration precedent: `uhome.json` → `legacy-uhome.json` → `wizard.json` via `_config_candidates()` |
| `UDOS_HOME` | runtime state root, set per systemd unit and in the release smoke test |
| `uhome-bundle.json` | installer manifest (BUNDLE_MANIFEST_FILENAME) |
| `scripts/install.sh` | `HOMENOOK_HOME`, install root `/opt/homenook` |
| `/opt/homenook`, `homenook-server.service`, `sites-available/homenook` | already renamed |
| `scripts/run-uhome-server-checks.sh` | still `uhome`; called by `validate.yml` and several docs |
| `scripts/validate-install.sh` | still calls `uhome --version`, which is why the alias survives |

The product rename is done. What remains is this alias and migration contract.

## Round 2 carry-forward

Each row needs its alias, reader and rollback before it moves. None of it lands
in this round.

| Contract | Round 2 shape | Rollback |
| --- | --- | --- |
| Import module `uhome_server` | Ship `homenook_server` re-exporting the current module, or keep the module and rename only the distribution | Keep the old module importable for one minor release |
| Distribution `uhome-server` | Rename in a minor release with a deprecation note | The old wheel stays on the previous tag |
| State file `uhome.json` | Add `homenook.json` ahead of `legacy-uhome.json` in `_config_candidates()`, then copy on first write | Rename the new file back; the legacy chain still reads it |
| `UDOS_HOME` | Read `HOMENOOK_HOME` first, fall back to `UDOS_HOME` (or freeze it per D2-Q3) | Unset the new variable; `UDOS_HOME` still resolves |
| `uhome-bundle.json` | Add `homenook-bundle.json` with a compatibility reader, or freeze the installer contract per D2-Q4 | The manifest filename is unchanged until the reader ships |
| `scripts/run-uhome-server-checks.sh` | Rename with a forwarding wrapper, then update `validate.yml` and the docs that cite it | The wrapper keeps the old path working |
| CLI aliases `uhome*` | Drop only when `scripts/validate-install.sh` and the remaining docs call `homenook` | Re-add the entry points; they map to the same `main()` |

Round 2 also owes the validation the revival plan requires: a clean install and
an upgrade from an existing installation.

## Deferred, with reasons

| Deferred | Why |
| --- | --- |
| `src/uhome_server/` → `homenook_server/` | 336 referencing files; rewrites every import; needs its own card |
| Distribution rename `uhome-server` → `homenook-server` | The first PyPI upload binds the name permanently (`docs/RELEASE-POLICY.md`) |
| `UDOS_HOME`, `uhome.json`, `uhome-bundle.json` | Cross-product and installer contracts; need aliases and readers |
| `scripts/run-uhome-server-checks.sh` | Called by `validate.yml`, `docs/RELEASE-POLICY.md` and five other docs, plus `scripts/` launchers and `tests/test_launchers.py` |
| `home-nest` in uCore | Upstream-owned, see D2-Q1 |
| `server/` stale mirror, `tests_archived_stale/`, root React `src/` | Flagged stale in `pyproject.toml`; out of scope |
| Historical docs (`docs/archive/`, `HISTORICAL-README-*`, `docs/STATUS.md`) | Kept searchable under the names used at the time |

## Open questions

1. **D2-Q1 — `home-nest` upstream.** Accept it permanently as uCore's path, or
   request a `homenook` rename upstream with a re-export shim? Blocks Round 2 CSS
   naming only.
2. **D2-Q2 — package identity.** Rename the distribution and module in 0.2.0, or
   hold `uhome-server` until 1.0.0? What deprecation window and alias-drop
   version?
3. **D2-Q3 — `UDOS_HOME`.** Rename it, or freeze it as a shared cross-product
   contract? `docs/IMPLEMENTATION-CONTRACTS.md` proposes `$UDOS_HOME/homenook`,
   which is a subdirectory, not a rename.
4. **D2-Q4 — `uhome-bundle.json`.** Add `homenook-bundle.json` with a
   compatibility reader, or freeze the installer contract?
5. **D2-Q5 — Round 2 entry.** Is a prior `uhome` installation available to test
   the upgrade path, or must Round 2 build a synthetic legacy fixture?

## Consequences

- The visible name is HomeNook and the checks that prove it are cheap to re-run.
- `uhome` stays in `pyproject.toml`, `docs/RELEASE-POLICY.md` and the installer
  scripts until D2-Q2 to D2-Q4 are answered, so the repository is internally
  consistent rather than half-renamed.
- No compatibility alias, migration reader or rollback path is claimed here that
  does not already exist (`uhome.json` → `legacy-uhome.json` → `wizard.json` is
  the only one that does).

## Alternatives rejected

| Option | Why not |
| --- | --- |
| Rename `home-nest` in this repository | Forks a package uCore owns and breaks the console build |
| Rename distribution and module in Round 1 | Binds a PyPI name and rewrites 336 files before any alias exists |
| Rename state files without a reader | Existing installations would boot with empty configuration |
