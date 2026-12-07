"""Warning-free CLI entrypoint (`python3 -m tests.benchmark ...`)."""
from __future__ import annotations

import argparse
import json

from tests.benchmark.datasets import SIZE_PRESETS, build_benchmark_config
from tests.benchmark.runner import format_human_summary, run_end_to_end_benchmark
from tests.benchmark.scale import run_scale_matrix


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ReconcileIQ Phase 6D synthetic benchmark.")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--preset",
        choices=("clean", "realistic_noisy", "adversarial_traps", "skewed_scale"),
        default="realistic_noisy",
    )
    parser.add_argument("--size", choices=("small", "medium", "large"), default="small")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable deterministic JSON")
    parser.add_argument(
        "--include-timing",
        action="store_true",
        help="Include non-deterministic execution timing fields in JSON output",
    )
    parser.add_argument(
        "--scale",
        action="store_true",
        help="Run Phase 6D.3 scale, memory, and common-amount stress benchmark for selected preset/size",
    )
    args = parser.parse_args()

    if args.scale:
        rep = run_scale_matrix(
            sizes=(SIZE_PRESETS[args.size],),
            presets=(args.preset,),
            seed=args.seed,
            warmup_runs=1,
            measured_runs=2,
            large_measured_runs=2,
        )
        print(json.dumps(rep, indent=2, sort_keys=True))
        return

    cfg = build_benchmark_config(seed=args.seed, preset=args.preset, size=args.size)
    rep = run_end_to_end_benchmark(cfg)
    if args.json:
        print(json.dumps(rep.to_dict(include_timing=args.include_timing), indent=2, sort_keys=True))
    else:
        print(format_human_summary(rep))


if __name__ == "__main__":
    main()
