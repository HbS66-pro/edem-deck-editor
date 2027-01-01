# edem-deck-editor

[中文](README.zh-CN.md)

Edit Altair EDEM 2020–2022.2 simulation decks from the command line, without opening the GUI or using a pre-processing API.
Inspect decks, replace STL/STEP meshes in existing templates, recover geometries imported at non-zero frames, tweak single cases, export starter CSV matrices, and generate batches of 0-second cases with solver queue scripts.
Single-deck edits create a backup first; batch mode clones from a template into a new directory and leaves the original untouched.

## What It Solves

- **Manual parameter sweeps burn hours.** A 30-case calibration, speed sweep, or size matrix means clicking through the EDEM GUI 30 times. This tool turns one CSV or Excel sheet into all 30 decks and a queue script in one command.
- **Swapping CAD geometry shouldn't require re-building a deck.** Changing liner geometry or drum dimensions usually means re-importing in the GUI and re-checking transforms and domain bounds. This tool replaces existing STL/STEP meshes in place, syncs t=0 transforms, and guards against overwriting geometries imported on non-zero frames.
- **Copy-paste edits leave stale or mismatched parameters.** Forget one friction coefficient, miss `enabled=0`, or leave sphere mass stale, and a whole run is wasted. This tool validates inputs up front and updates coupled properties together.
- **Headless clusters have no GUI.** Linux HPC nodes cannot open the EDEM creator, and bundled `edempy` (2022.2 and earlier) is read-only post-processing. With only `h5py` and `numpy`, you can edit decks directly on the server and emit `run_batch_edem.sh`.
- **LLM tool loops drift across large batches.** Dozens of MCP tool calls risk inconsistent parameters. A thin `SKILL.md`, a declarative matrix, and a local CLI finish in under a second.

## Install and Quick Start

### Prerequisites

- Python 3.8+
- Required packages: `h5py`, `numpy`
- Optional packages: `openpyxl` (for `.xlsx` / `.xlsm` matrices; `.csv` / `.tsv` need none), `build123d` / `OCP` (for `.step` / `.stp` geometry replacement; `.stl` needs only `numpy`)
- Solver requirement: this tool never launches the GUI; running the solver still requires a licensed Altair EDEM (2020–2022.2) installation

### Install

```bash
pip install h5py numpy
# Optional: only needed for .xlsx matrices
pip install openpyxl
# Optional: only needed for .step/.stp geometry replacement
pip install build123d
```

Set `EDEM_BIN` once if you want generated queue scripts to point to your solver binary automatically:

```powershell
# Windows PowerShell
$env:EDEM_BIN = Join-Path $env:ProgramFiles "Altair\2022.1\EDEM\bin\edem.exe"
```

```bash
# Linux / HPC
export EDEM_BIN="/opt/altair/2022.1/edem/bin/edem"
```

### Try Without EDEM Installed

Run the self-contained demo to generate a synthetic template deck, derive 3 cases from a CSV matrix, and verify HDF5 and `.dfg` readback:

```bash
python examples/run_demo_without_edem.py
```

Pass `--out-dir ./demo_out` to inspect the generated decks and queue scripts on disk.

### Minimal Runnable Workflow

1. Inspect a template deck (read-only) to check file version, names, and binding warnings:

```bash
python scripts/edem_set_param.py ./cases/template.dem --list
```

2. Export a starter CSV matrix matching your deck's exact factory, particle, and contact names:

```bash
python scripts/edem_set_param.py ./cases/template.dem --export-template-csv ./cases/matrix.csv
```

Expected output: `[OK]` confirmation with the exported file path and column count.

3. Dry-run the matrix first, then generate 0-second decks and queue scripts:

```bash
python scripts/edem_batch.py \
    --template ./cases/template.dem \
    --matrix ./cases/matrix.csv \
    --out-dir ./cases/batch \
    --dry-run

python scripts/edem_batch.py \
    --template ./cases/template.dem \
    --matrix ./cases/matrix.csv \
    --out-dir ./cases/batch \
    --shell both
```

Expected output: `--dry-run` prints a `[DRY]` summary per row without writing files. The real run creates `./cases/batch/<case_id>/` with 0-second decks plus `run_batch_edem.ps1` and `run_batch_edem.sh`.

### Edit a Single Deck

```bash
python scripts/edem_set_param.py ./cases/case.dem \
    --geometry Drum --rpm 40 --clockwise \
    --diameter-mm 18 --radius-material Ore \
    --factory-mass "Feed_Factory=5.0" --fill-duration 1.0 \
    --interaction-sf "Ore~Wall=0.45" --interaction-rf "Ore~Wall=0.05" \
    --timestep 5e-6
```

Single-deck edits modify files in place after backing up `.dem`, `0.h5`, and `.dfg` (plus the source shard when using `--promote-creator-frame`) to `<deck dir>/_edem_backup/<deck>_<timestamp>/`. Pass `--no-backup` to skip backup.

### Replace Geometry (`.stl` / `.step`)

Replace an existing geometry mesh inside a calibrated template deck without opening the EDEM GUI:

```bash
python scripts/edem_set_param.py ./cases/case.dem \
    --replace-geometry "Drum=./cad/drum_merged.step" \
    --geom-units mm --mesh-tol 0.5 --mesh-angle 0.2618 \
    --periodic z=0 --reset-zero
```

Expected output: `[OK]` summary with vertex/triangle counts, watertight status, surface area, enclosed volume, newly allocated ID ranges, and whether `Domain` expanded. If a factory bounding box exceeds or sits within `1 mm` of the new mesh, a `[WARN]` line is printed without modifying the factory.

For multi-body STEP assemblies, pass `file.step#SolidName` to pick one named solid, or omit `#SolidName` to validate each solid independently and combine them without cross-body non-manifold conflicts. To update all `Linear Rotation` bodies together, pass `--geometry ALL` (in `edem_set_param.py` or `edem_batch.py`) or use `rpm:ALL` in batch matrices.

If a geometry was imported in the GUI while at a non-zero frame `N > 0`, `--reset-zero` blocks deletion and prompts you to promote it safely:

```bash
python scripts/edem_set_param.py ./cases/case.dem \
    --promote-creator-frame 600 --rpm 40 --clockwise --periodic z=0
```

### Matrix Columns and Examples

Only `case_id` is required; include the other columns you want to sweep:

- IDs: `case_id` (required), `case_type` or `notes` (optional)
- Kinematics: `rpm` / `rpm:<geometry>` (supports `rpm:ALL`), `speed_rad` / `speed_rad:<geometry>` (supports `speed_rad:ALL`), `kin:<geometry>:<attr>`
- Particle size: `d_mm:<target>`, `r_m:<target>`, `scale:<target>` (blank or `<= 0` safely skipped)
- Factories: `count:<factory>`, `mass_kg:<factory>`, `rate:<factory>`, `fill_duration_s`
- Materials and contacts: `density:<material>`, `shear:<material>`, `poisson:<material>`, `interaction:<A~B>`, `e:<A~B>`, `sf:<A~B>`, `rf:<A~B>`
- Domain and solver: `periodic_x`, `periodic_y`, `periodic_z`, `gravity`, `timestep_s`, `timestep_us`, `cell_size_m`, `sim_time_s`, `save_interval_s`, `track_collisions`, `threads`

Ready-to-use examples:

- [`examples/contact_calibration.csv`](examples/contact_calibration.csv): friction and restitution calibration sweep
- [`examples/single_species_sweep.csv`](examples/single_species_sweep.csv): single-species speed, size, and feed-mass sweep
- [`examples/cases.example.csv`](examples/cases.example.csv): dual-media mill matrix including single-species `count=0` validation rows
- [`examples/run_demo_without_edem.py`](examples/run_demo_without_edem.py): self-contained synthetic deck demo requiring no EDEM installation

The legacy `scripts/edem_batch_from_xlsx.py` entry point and legacy two-species headers remain supported.

## Feature Overview

| Area | Typical Flags / Columns | Guardrails |
|---|---|---|
| Inspect & template export | `--list`, `--list-models`, `--export-template-csv` | Read-only check of `file_version`, kinematics, duplicate bindings, and `.dfg`; emits exact CSV headers |
| Geometry replacement | `--replace-geometry`, `--geom-units`, `--mesh-tol`, `--mesh-angle`, `--no-auto-domain` | Welds vertices, flips inward normals, allocates non-overlapping IDs, resets target t=0 transforms, expands `Domain` outward, warns on factory overlap |
| Non-zero frame guard & promotion | `--reset-zero`, `--promote-creator-frame N`, `--force-discard-creator-frames` | Scans `1..N.h5` for geometry/domain changes before deleting shards; promotes `CreatorData/N` back to `0.h5` |
| Kinematics | `--rpm`, `--speed`, `--geometry`, `--clockwise`, `--kinematic-attr` | Requires `--geometry` (or `--geometry ALL`) when multiple rotating bodies exist; preserves original HDF5 dtype |
| Particle scaling | `--radius`, `--diameter-mm`, `--scale`, `--radius-material` | Recomputes single-sphere volume, mass, and inertia; scales multi-sphere child radii and local `pos` |
| Factories | `--ball-count`, `--factory-mass`, `--factory-rate`, `--fill-duration` | `0` sets `enabled=0` safely; negative values fail with an error |
| Materials & contacts | `--material-*`, `--interaction`, `--interaction-e/-sf/-rf` | Density edits sync single-sphere mass and inertia; matches `A~B` and `B~A` |
| Domain & physics models | `--periodic`, `--gravity`, `--model-enable`, `--model-disable` | Untouched unless explicitly passed via CLI or present in the matrix |
| Solver & batch queues | `--timestep`, `--cell-size`, `--sim-time`, `--shell`, `--gpu` | Resets `num timesteps` to `1`; defaults to `--grid-factor 2.5` and omits `-g` when `cell_size_m` is set |

## Common Errors

- **Missing `_data/0.h5`**: Only `.dem` was copied, or its prefix no longer matches `_data`. Keep `<name>.dem` and `<name>_data/0.h5` in the same folder with matching names.
- **Cannot read HDF5 / missing `CreatorData/0`**: File is corrupt or truncated, or EDEM holds a lock. Close EDEM and retry, or restore from `_edem_backup/`.
- **`.xlsx` requires `openpyxl`**: Only `h5py` and `numpy` are installed. Run `pip install openpyxl`, or save the sheet as UTF-8 `.csv`.
- **Sheet name not found in `.xlsx`**: Typo in `--sheet`. Pick one of the available sheet names printed in the error, or omit `--sheet`.
- **Multiple `Linear Rotation` geometries**: Deck has more than one rotating body without a target. Run `--list`, then pass `--geometry <name>`, `--geometry ALL`, or use `rpm:<name>` / `rpm:ALL`.
- **Missing `build123d` / `OCP` for `.step` / `.stp`**: Only `h5py` and `numpy` are installed. Run `pip install build123d`, or export the mesh as `.stl` first.
- **`--reset-zero` blocked by modified `CreatorData/N`**: A non-zero shard contains a newer geometry or domain than `0.h5`. Run `--promote-creator-frame N` to keep it, or add `--force-discard-creator-frames` if you intend to discard it.
- **`--replace-geometry` refused on a multi-frame deck**: The deck has `num timesteps > 1` or extra `1..N.h5` shards. Pass `--reset-zero` together with `--replace-geometry`, or promote the newer frame first.
- **Missing `case_id` or parameter columns**: Header is not on row 1, or column names contain typos. Pass `--header-row` and `--data-start-row`, and check the `[WARN]` list.

## Benchmark

The pure-Python benchmark suite runs on synthetic EDEM 2022.1 decks (`Windows`, `AMD64`, 20 CPUs, Python `3.13.9`, 3 repeats).
It measures HDF5 deck editing, CSV/XLSX batch generation, and STL preprocessing only.
It does NOT invoke the commercial Altair EDEM solver, launch the GUI, or benchmark optional `.step`/`.stp` tessellation.

| Check | Result |
|---|---|
| Positive suite passed | `7/7` (`0` skipped) |
| Negative boundary guards passed | `11/11` (watched SHA-256 unchanged: `10/10`) |
| Single-deck edit (density, contact, periodic) | `18.049 ms` median (`in_process`) |
| 20-case CSV batch | `0.378 s` median (`52.91 cases/s`, readback `20/20`) |
| 20-case XLSX batch (legacy Chinese headers) | `0.9032 s` median (`22.14 cases/s`, `subprocess`, readback `20/20`) |
| 100-case CSV sweep | `1.7395 s` median (`57.49 cases/s`, readback `100/100`) |
| STL weld and normal flip / deck replace | `1.524 ms` / `22.317 ms` median |

Full tables and negative boundary checks: [benchmarks/REPORT.md](benchmarks/REPORT.md).

Reproduce locally:

```bash
python benchmarks/run_bench.py
```

## Behavior and Limits

### Before You Run (FAQ)

- **Can I try the demo and tests without EDEM installed?** Yes. `examples/run_demo_without_edem.py`, `benchmarks/run_bench.py`, and `pytest` use synthetic HDF5 decks. Running generated solver queue scripts still requires a licensed Altair EDEM installation.
- **Do batch runs modify the template deck?** No. `edem_batch.py` clones into `--out-dir/<case_id>/` and leaves the template untouched. Invalid inputs also exit non-zero without changing template SHA-256 hashes.
- **Can I undo a single-deck edit?** Yes. Single-deck edits back up `.dem`, `0.h5`, and `.dfg` to `_edem_backup/` before writing unless `--no-backup` is passed.

### How It Works

- **Why not `edempy`?** On EDEM 2022.2 and earlier (`0.2.0` on 2022.1), `edempy` is read-only for post-processing. It also fails to import under `numpy >= 2.0` because `numpy.string_` was removed. On EDEM 2022.3 or newer, prefer Altair's official `Deck(..., mode='w')` API.
- **Direct native file edits.** This tool uses `h5py` and `numpy` to edit `CreatorData/0` inside `_data/0.h5`. Targets include `GeometryGroups/*/Kinematics/*`, `ParticleTypes/*/spheres`, `Factories/*`, `Materials`, `Interactions`, `Domain`, and `PhysicsModels/*/order`. It also updates sibling `.dfg` keys under `PROCESSOR:GENERAL:*` and `PROCESSOR:WRITE:*`.
- **Geometry replacement and transform sync.** Replacing a mesh updates geometry datasets inside `CreatorData/0` and resets only the target geometry's `TimestepData/0` transform (`global transform`, `simulation transform`, `force torque`, and `size`). Unchanged factory transforms and the sibling `.dfg` file are left untouched.
- **Single-sphere vs. multi-sphere properties.** Single-sphere edits recompute `raw volume`, `raw mass`, and `raw inertia`, and set `auto properties=1`. Multi-sphere scaling updates child radii and local `pos`. Exact clump mass and inertia need `--particle-properties` at solve time (enabled by default in generated queues).
- **Exit codes.** Success returns `0`. Missing files, corrupt inputs, bad headers, unknown targets, and invalid numbers print `[ERROR]` to stderr with a fix hint. Those failures exit `1` without a traceback, and `argparse` syntax errors exit `2`.

### Known Limits

- Tested baseline is **EDEM 2022.1** (HDF5 `file version = 2622234`, `.dfg` `file-version = 30.0.3`). `--list` reports `file_version` and warns on untested versions.
- `--replace-geometry` replaces meshes inside an existing calibrated deck rather than generating `.dem` and `.dfg` files from scratch. If a smaller replacement mesh clips a factory, it prints a `[WARN]` without moving the factory.
- Polyhedral vertex mesh scaling is not supported.
- Extended contact model plugins (JKR, Bonding V2, liquid bridge) store parameters outside the base `Interactions` table and are not supported.
- HDF5 layouts and `.dfg` keys are Altair internals, not a public contract. Run `--list` first on other versions and keep `_edem_backup/` backups.
- This tool only edits local files you own; solving still requires a licensed Altair EDEM installation.

## Layout, Tests, and License

```text
SKILL.md                         host-agnostic agent instructions
scripts/edem_set_param.py        single-deck inspector, editor, geometry CLI, and CSV template exporter
scripts/edem_geometry.py         STL/STEP loader, topology/normal validator, HDF5 mesh replacer, frame guard
scripts/edem_batch.py            CSV/XLSX matrix to N decks plus .ps1/.sh queues
scripts/edem_batch_from_xlsx.py  backward-compatible wrapper delegating to edem_batch.py
examples/                        starter matrices and no-EDEM demo script
benchmarks/                      reproducible pure-Python benchmark suite and report
tests/test_edem_deck_editor.py   synthetic HDF5 and .dfg core regression tests
tests/test_cli_boundaries.py     edem_batch_from_xlsx.py direct and CLI boundary tests
tests/test_geometry_replace.py   STL/STEP loading, winding fix, ID/TS0 sync, --geometry ALL, and frame guard tests
tests/test_bench_cli.py          benchmark CLI and no-EDEM demo smoke tests
```

Run tests locally (no EDEM installation required):

```bash
python -m pytest tests -v
```

Licensed under MIT. See [LICENSE](LICENSE).
