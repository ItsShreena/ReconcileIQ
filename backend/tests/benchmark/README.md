# ReconcileIQ Scale & Stress Benchmark Harness (`tests.benchmark.scale`)

This harness measures ReconcileIQ deterministic matching (`matching_engine.py`), Stage 4 mock AI evaluation, competing-suggestion resolution, and metric calculation without altering any production thresholds, scoring, candidate filtering, or safety policies.

## Timing Runs vs. `tracemalloc` Memory Profiling

`tracemalloc.start()` intercepts every CPython heap allocation (`PyMem_*` / `PyObject_*`). On large pure-Python runs using `stdlib_fallback` (for example, `10,000` `clean` rows scanning ~9.74M bucket pairs and ~1.02M `SequenceMatcher` calls), `tracemalloc` slows execution by **~5x–6x** (~5.1 minutes untimed/untraced vs. ~29.5 minutes under `tracemalloc`).

To prevent allocation-tracing overhead from distorting timing runs or blocking large sweeps, the harness strictly separates timing measurement from `tracemalloc` profiling:

| Mode | CLI Option | `tracemalloc` Invoked? | Timing Runs Executed? | Use Case |
| --- | --- | --- | --- | --- |
| Timing-only (default) | `--no-memory-profile` | **No** | Yes (`warmup_runs` + `measured_runs`) | Fast, uncontended latency/throughput runs, including `10,000`-row matrices |
| Timing + separate memory pass | `--memory-profile` | Yes (isolated pass **after** timing runs) | Yes (`warmup_runs` + `measured_runs`) | Small/medium matrices where both median latency and peak heap bytes are desired |
| Memory-only | `--memory-profile --memory-only` | Yes (single isolated pass) | No (`timings_ms: {}`) | Dedicated peak heap measurement on large datasets without repeating timing loops |

In `--no-memory-profile` mode, `tracemalloc` is never started or queried; `peak_memory` preserves schema compatibility with `"memory_profile_executed": false`, `"profiled_in_separate_tracemalloc_pass": false`, and `null` byte/KiB/MiB fields.

In `--memory-profile` mode, ordinary warm-up and measured timing runs complete first with `tracemalloc` inactive, and `_profile_peak_memory_detailed()` runs in a dedicated pass afterward so `tracemalloc` overhead never contaminates timing medians.

## CLI Examples

Run from `backend/` (or from workspace root with `PYTHONPATH=backend`):

```bash
# 1. Fast timing-only scale run (never invokes tracemalloc)
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=backend python3 -m tests.benchmark.scale \
  --mode scale --sizes 100,1000 --presets clean,realistic_noisy,adversarial_traps,skewed_scale \
  --warmup-runs 1 --measured-runs 3 --seed 42 --no-memory-profile

# 2. 10,000-row timing-only run (safe from 5-6x tracemalloc overhead)
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=backend python3 -m tests.benchmark.scale \
  --mode scale --sizes 10000 --presets clean \
  --warmup-runs 1 --measured-runs 3 --seed 42 --no-memory-profile

# 3. Timing runs + isolated tracemalloc peak-memory pass
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=backend python3 -m tests.benchmark.scale \
  --mode scale --sizes 100 --presets clean,skewed_scale \
  --warmup-runs 1 --measured-runs 2 --seed 42 --memory-profile

# 4. Dedicated tracemalloc peak-memory pass without repeating timing loops
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=backend python3 -m tests.benchmark.scale \
  --mode scale --sizes 1000 --presets realistic_noisy \
  --seed 42 --memory-profile --memory-only

# 5. Common-amount bucket stress sweep (timing-only)
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=backend python3 -m tests.benchmark.scale \
  --mode stress --stress-buckets 10,25,50,100 --warmup-runs 1 --measured-runs 2 \
  --seed 42 --no-memory-profile
```

## Process RSS (`VmRSS`) vs. `tracemalloc` Peak Memory

The `peak_memory` block reports `tracemalloc` traced peak bytes, which is intentionally distinct from OS process RSS (`VmRSS`):

- **`tracemalloc` peak memory (`dataset_generation_peak_*`, `evaluation_peak_*`)**
  - Measures **only live CPython-traced heap allocations** (`PyMem_*` / `PyObject_*`) allocated and simultaneously alive within each isolated profiling window (`dataset_generation` vs. `measure_single_evaluation`).
  - **Excludes**: Python interpreter binaries and shared libraries, pre-existing imported modules and globals created before `tracemalloc.start()`, untracked native/C-extension buffers, `pymalloc` arena fragmentation/retained free blocks, and `tracemalloc`'s own internal trace-table overhead.
- **Process RSS (`VmRSS` in `/proc/<pid>/status`)**
  - Measures **all physical RAM pages resident in the OS process address space**: the CPython runtime, loaded `.so` libraries, imported test/app modules, C buffers, retained allocator arenas, Python heap objects, **and** `tracemalloc`'s internal trace tables whenever `tracemalloc` is active.
  - Because `VmRSS` includes interpreter/module baseline footprint, allocator retention, and tracer metadata, `VmRSS` is substantially higher than `tracemalloc` peak memory (for example, during the `10,000`-row `clean` run under `stdlib_fallback`, `tracemalloc` evaluation peak was **41.35 MiB** while process `VmRSS` was **~116–130 MiB**).
