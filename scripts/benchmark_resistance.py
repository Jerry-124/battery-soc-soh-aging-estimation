"""Paired, semi-empirical CX2-3 resistance mismatch experiment."""

import argparse
import csv
from pathlib import Path
from statistics import fmean

import numpy as np
from run_robustness_matrix import _load_checkpoint_parameters

from battery_estimation.data.synthetic import simulate_dataset
from battery_estimation.estimators import ExtendedKalmanFilter
from battery_estimation.estimators.adaptive import run_adaptive_ekf
from battery_estimation.evaluation import calculate_metrics
from battery_estimation.health import perturb_parameters
from battery_estimation.models import SecondOrderThevenin


def run(seed, truth):
    data = simulate_dataset(truth, 1.0, 1800.0, 0.85, 0.005, 0.015, 0.0, seed)
    for multiplier in (0.8, 0.9, 1.0, 1.1, 1.2):
        params = perturb_parameters(truth, 1.0, multiplier)
        for method in ("fixed", "r0_only", "shared"):
            observer = ExtendedKalmanFilter(
                SecondOrderThevenin(params, 1.0),
                np.array([0.75, 0.0, 0.0]),
                np.diag([0.04, 0.002, 0.002]),
                np.diag([2e-7, 2e-6, 2e-6]),
                0.005**2,
            )
            if method == "fixed":
                states = observer.run(data.current_a, data.voltage_v)
                scale = 1.0
            else:
                states, scales = run_adaptive_ekf(
                    observer,
                    data.current_a,
                    data.voltage_v,
                    shared_scale=method == "shared",
                )
                scale = scales[-1]
            yield {
                "seed": seed,
                "initial_r_factor": multiplier,
                "method": method,
                "final_r0_factor": multiplier * scale,
                "rmse_pct": calculate_metrics(data.true_soc, states[:, 0], 1.0)[
                    "rmse_pct"
                ],
                "post_300s_rmse_pct": calculate_metrics(
                    data.true_soc[300:], states[300:, 0], 1.0
                )["rmse_pct"],
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=Path, default=Path("results/metrics/online_resistance.csv")
    )
    args = parser.parse_args()
    truth, _ = _load_checkpoint_parameters()
    rows = [row for seed in range(512, 522) for row in run(seed, truth)]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    for factor in sorted({row["initial_r_factor"] for row in rows}):
        print(
            factor,
            {
                m: round(
                    fmean(
                        row["post_300s_rmse_pct"]
                        for row in rows
                        if row["initial_r_factor"] == factor and row["method"] == m
                    ),
                    4,
                )
                for m in ("fixed", "r0_only", "shared")
            },
        )


if __name__ == "__main__":
    main()
