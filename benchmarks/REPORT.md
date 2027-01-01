# edem-deck-editor Benchmark Report

Generated directly by `benchmarks/run_bench.py` from `benchmarks/results.json`.

## Scope and Honesty Boundary

This benchmark measures pure-Python HDF5 deck editing, CSV/XLSX batch generation, and STL mesh preprocessing on synthetic EDEM 2022.1 decks.
It does NOT invoke the commercial Altair EDEM solver, does NOT launch the EDEM GUI, and does NOT measure DEM simulation speed.
Optional `.step`/`.stp` tessellation via `build123d`/`OCP` is also excluded from this benchmark.

## Environment

| Key | Value |
|---|---|
| OS | `Windows` |
| Arch | `AMD64` |
| CPU count | `20` |
| Python | `3.13.9` |
| Repeats | `3` |

## Summary

| Metric | Result |
|---|---|
| Positive checks passed | `7/7` |
| Positive checks skipped | `0` |
| Negative boundary guards passed | `11/11` |
| Template SHA-256 unchanged (watched negative cases) | `10/10` |
| 100-case CSV batch throughput | `57.49 cases/s` (`1.7395 s` median) |

## Positive Suite

Single-deck, CSV batch, and STL benchmarks run in-process to avoid Python startup noise.
The legacy Chinese-header `.xlsx` benchmark runs `scripts/edem_batch_from_xlsx.py` as a subprocess to verify wrapper CLI behavior.

| Case | Script | Mode | Median | P95 | Throughput / Verification | Pass |
|---|---|---|---|---|---|---|
| `single_deck_density_contact_periodic` | `scripts/edem_set_param.py` | in_process | 18.049 ms | 18.892 ms | HDF5 readback verified | PASS |
| `single_deck_multi_sphere_scaling` | `scripts/edem_set_param.py` | in_process | 11.44 ms | 12.39 ms | HDF5 readback verified | PASS |
| `batch_csv_20_cases` | `scripts/edem_batch.py` | in_process | 0.378 s | 0.4156 s | 52.91 cases/s; readback 20/20 | PASS |
| `batch_xlsx_20_cases_legacy_zh` | `scripts/edem_batch_from_xlsx.py` | subprocess | 0.9032 s | 0.9181 s | 22.14 cases/s; readback 20/20 | PASS |
| `batch_csv_100_cases_sweep` | `scripts/edem_batch.py` | in_process | 1.7395 s | 1.8255 s | 57.49 cases/s; readback 100/100 | PASS |
| `geometry_stl_weld_and_normal_flip` | `scripts/edem_geometry.py` | in_process | 1.524 ms | 3.617 ms | STL weld, degenerate drop, normal flip verified | PASS |
| `geometry_deck_replace_and_frame_preserve` | `scripts/edem_set_param.py` | in_process | 22.317 ms | 22.995 ms | promote frame 22.084 ms | PASS |

## Negative Boundary Suite

Each negative case runs as a real CLI subprocess and must exit non-zero without a `Traceback`.
For every case that targets an existing file or template deck, SHA-256 hashes are compared before and after execution.

| Case | Script | Exit code | No Traceback | SHA-256 unchanged | Elapsed (ms) | Pass |
|---|---|---|---|---|---|---|
| `missing_dem` | `scripts/edem_set_param.py` | 1 | yes | n/a | 294.29 | PASS |
| `missing_h5` | `scripts/edem_set_param.py` | 1 | yes | yes | 311.55 | PASS |
| `corrupt_hdf5` | `scripts/edem_set_param.py` | 1 | yes | yes | 311.95 | PASS |
| `empty_csv` | `scripts/edem_batch.py` | 1 | yes | yes | 299.87 | PASS |
| `duplicate_case_ids` | `scripts/edem_batch.py` | 1 | yes | yes | 290.51 | PASS |
| `invalid_numeric_set_param` | `scripts/edem_set_param.py` | 1 | yes | yes | 315.01 | PASS |
| `invalid_numeric_batch_rpm` | `scripts/edem_batch.py` | 1 | yes | yes | 272.6 | PASS |
| `orientation_mismatch_stl` | `scripts/edem_set_param.py` | 1 | yes | yes | 297.85 | PASS |
| `bad_geom_name_with_reset_zero` | `scripts/edem_set_param.py` | 1 | yes | yes | 360.61 | PASS |
| `empty_xlsx` | `scripts/edem_batch.py` | 1 | yes | yes | 508.75 | PASS |
| `unknown_xlsx_sheet` | `scripts/edem_batch_from_xlsx.py` | 1 | yes | yes | 593.44 | PASS |

## Reproduction

```bash
python benchmarks/run_bench.py --out-dir benchmarks --repeats 3
```

All temporary decks, matrices, and STL files are generated inside `tempfile.TemporaryDirectory()` and removed on exit.
