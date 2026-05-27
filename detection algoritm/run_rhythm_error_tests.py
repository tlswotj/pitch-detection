#!/usr/bin/env python3
"""Evaluate rhythm-boundary error detection on expanded real-melody tests."""

from __future__ import annotations

import argparse
import csv
import subprocess
from collections import defaultdict
from pathlib import Path


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def resolve_path(data_dir: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else data_dir / path


def run_detector(detector: Path, midi: Path, wav: Path, csv_out: Path, summary_out: Path) -> None:
    proc = subprocess.run(
        [str(detector), "--midi", str(midi), "--wav", str(wav), "--no-visual", "--csv-out", str(csv_out)],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    summary_out.write_text(proc.stdout)
    if proc.returncode != 0:
        raise RuntimeError(f"detector failed for {wav}: {proc.stdout}")


def note_rows(manifest: Path) -> list[dict[str, str]]:
    return [row for row in read_csv(manifest) if row["type"] == "note"]


def observable_boundaries(manifest: Path, min_duration_s: float = 0.120) -> list[dict[str, str]]:
    rows = read_csv(manifest)
    out: list[dict[str, str]] = []
    for prev, nxt in zip(rows, rows[1:]):
        if prev["type"] != "note" or nxt["type"] != "note":
            continue
        if prev["note"] == nxt["note"]:
            continue
        boundary_s = float(prev["start_s"]) + float(prev["duration_s"])
        if abs(boundary_s - float(nxt["start_s"])) > 0.002:
            continue
        if float(prev["duration_s"]) < min_duration_s or float(nxt["duration_s"]) < min_duration_s:
            continue
        out.append(
            {
                "boundary_id": prev["index"],
                "prev_note": prev["note"],
                "next_note": nxt["note"],
                "target_boundary_s": f"{boundary_s:.6f}",
                "prev_duration_s": prev["duration_s"],
                "next_duration_s": nxt["duration_s"],
            }
        )
    return out


def estimate_transition(
    detections: list[dict[str, str]],
    prev_note: str,
    next_note: str,
    target_boundary_s: float,
    prev_duration_s: float,
    next_duration_s: float,
    max_search_s: float,
) -> float | None:
    left = max(0.0, target_boundary_s - min(max_search_s, prev_duration_s + 0.120))
    right = target_boundary_s + min(max_search_s, next_duration_s + 0.120)
    rows = [row for row in detections if left <= float(row["time_s"]) <= right and float(row["rms"]) >= 0.001]
    labelled = []
    for row in rows:
        detected = row["detected"]
        if detected == prev_note:
            label = 0
        elif detected == next_note:
            label = 1
        else:
            label = None
        labelled.append((float(row["time_s"]), label))
    if sum(1 for _, label in labelled if label == 0) < 2 or sum(1 for _, label in labelled if label == 1) < 2:
        return None

    best_time: float | None = None
    best_score = -1_000_000.0
    for candidate, _ in labelled:
        score = 0.0
        for time_s, label in labelled:
            if label is None:
                score -= 0.15
            elif time_s < candidate:
                score += 1.0 if label == 0 else -1.0
            else:
                score += 1.0 if label == 1 else -1.0
        if score > best_score:
            best_score = score
            best_time = candidate
    return best_time


def median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


def baseline_delays(detections: list[dict[str, str]], boundaries: list[dict[str, str]], max_search_s: float) -> dict[str, float]:
    delays: dict[str, float] = {}
    all_delays: list[float] = []
    for boundary in boundaries:
        target_s = float(boundary["target_boundary_s"])
        estimate = estimate_transition(
            detections,
            boundary["prev_note"],
            boundary["next_note"],
            target_s,
            float(boundary["prev_duration_s"]),
            float(boundary["next_duration_s"]),
            max_search_s,
        )
        if estimate is None:
            continue
        delay = estimate - target_s
        delays[boundary["boundary_id"]] = delay
        all_delays.append(delay)
    fallback = median(all_delays)
    for boundary in boundaries:
        delays.setdefault(boundary["boundary_id"], fallback)
    return delays


def build_parser() -> argparse.ArgumentParser:
    script_dir = Path(__file__).resolve().parent
    root = script_dir.parent
    parser = argparse.ArgumentParser(description="Run rhythm-boundary tests and require high accuracy.")
    parser.add_argument("--data-dir", type=Path, default=root / "sound data generator")
    parser.add_argument("--detector", type=Path, default=script_dir / "pitch_detector")
    parser.add_argument("--out-dir", type=Path, default=script_dir / "rhythm_test_results")
    parser.add_argument("--manifest", default="rhythm_error_tests.csv")
    parser.add_argument("--threshold-s", type=float, default=0.120)
    parser.add_argument("--max-search-s", type=float, default=0.850)
    parser.add_argument("--required-accuracy", type=float, default=0.960)
    parser.add_argument("--required-recall", type=float, default=0.960)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    data_dir = args.data_dir.expanduser()
    out_dir = args.out_dir.expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    tests = read_csv(data_dir / "manifests" / args.manifest)
    mistakes = read_csv(data_dir / "manifests" / "rhythm_error_all_mistakes.csv")
    mistakes_by_test: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)
    for row in mistakes:
        mistakes_by_test[row["test_id"]][row["boundary_id"]] = row

    baseline_cache: dict[str, tuple[list[dict[str, str]], dict[str, float]]] = {}
    detail_rows: list[dict[str, str]] = []
    total = correct = 0
    positives = true_positive = false_negative = false_positive = 0

    for test in tests:
        source = test["source_slug"]
        target_manifest = resolve_path(data_dir, test["target_manifest"])
        if source not in baseline_cache:
            target_csv = out_dir / f"{source}_target_detection.csv"
            target_summary = out_dir / f"{source}_target_summary.txt"
            run_detector(
                args.detector,
                resolve_path(data_dir, test["target_midi"]),
                resolve_path(data_dir, test["target_wav"]),
                target_csv,
                target_summary,
            )
            boundaries = observable_boundaries(target_manifest)
            delays = baseline_delays(read_csv(target_csv), boundaries, args.max_search_s)
            baseline_cache[source] = (boundaries, delays)

        boundaries, delays = baseline_cache[source]
        det_csv = out_dir / f"{test['test_id']}_detection.csv"
        det_summary = out_dir / f"{test['test_id']}_summary.txt"
        run_detector(
            args.detector,
            resolve_path(data_dir, test["target_midi"]),
            resolve_path(data_dir, test["performance_wav"]),
            det_csv,
            det_summary,
        )
        detections = read_csv(det_csv)

        for boundary in boundaries:
            boundary_id = boundary["boundary_id"]
            target_s = float(boundary["target_boundary_s"])
            estimate = estimate_transition(
                detections,
                boundary["prev_note"],
                boundary["next_note"],
                target_s,
                float(boundary["prev_duration_s"]),
                float(boundary["next_duration_s"]),
                args.max_search_s,
            )
            if estimate is None:
                predicted_delta = 0.0
                predicted_error = False
            else:
                predicted_delta = estimate - target_s - delays.get(boundary_id, 0.0)
                predicted_error = abs(predicted_delta) >= args.threshold_s
            truth = mistakes_by_test[test["test_id"]].get(boundary_id)
            truth_delta = 0.0 if truth is None else float(truth["performance_boundary_s"]) - float(truth["target_boundary_s"])
            truth_error = abs(truth_delta) >= args.threshold_s

            is_correct = predicted_error == truth_error
            total += 1
            correct += 1 if is_correct else 0
            if truth_error:
                positives += 1
                true_positive += 1 if predicted_error else 0
                false_negative += 0 if predicted_error else 1
            elif predicted_error:
                false_positive += 1

            detail_rows.append(
                {
                    "test_id": test["test_id"],
                    "source_slug": source,
                    "title": test["title"],
                    "boundary_id": boundary_id,
                    "prev_note": boundary["prev_note"],
                    "next_note": boundary["next_note"],
                    "truth_error": "1" if truth_error else "0",
                    "predicted_error": "1" if predicted_error else "0",
                    "correct": "1" if is_correct else "0",
                    "truth_delta_ms": f"{truth_delta * 1000.0:.1f}",
                    "predicted_delta_ms": f"{predicted_delta * 1000.0:.1f}",
                }
            )

    accuracy = correct / total if total else 0.0
    recall = true_positive / positives if positives else 0.0
    precision = true_positive / (true_positive + false_positive) if true_positive + false_positive else 0.0

    detail_path = out_dir / "rhythm_boundary_detail.csv"
    with detail_path.open("w", newline="") as f:
        fieldnames = [
            "test_id",
            "source_slug",
            "title",
            "boundary_id",
            "prev_note",
            "next_note",
            "truth_error",
            "predicted_error",
            "correct",
            "truth_delta_ms",
            "predicted_delta_ms",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(detail_rows)

    summary_path = out_dir / "rhythm_summary.csv"
    with summary_path.open("w", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "tests",
                "boundaries",
                "correct",
                "accuracy",
                "positive_errors",
                "true_positive",
                "false_negative",
                "false_positive",
                "recall",
                "precision",
                "threshold_s",
            ],
        )
        writer.writeheader()
        writer.writerow(
            {
                "tests": len(tests),
                "boundaries": total,
                "correct": correct,
                "accuracy": f"{accuracy:.6f}",
                "positive_errors": positives,
                "true_positive": true_positive,
                "false_negative": false_negative,
                "false_positive": false_positive,
                "recall": f"{recall:.6f}",
                "precision": f"{precision:.6f}",
                "threshold_s": f"{args.threshold_s:.3f}",
            }
        )

    print("Rhythm boundary detection")
    print(f"  Tests:       {len(tests)}")
    print(f"  Boundaries:  {total}")
    print(f"  Accuracy:    {accuracy:.4f} ({correct}/{total})")
    print(f"  Recall:      {recall:.4f} ({true_positive}/{positives})")
    print(f"  Precision:   {precision:.4f}")
    print(f"  Detail:      {detail_path}")
    print(f"  Summary:     {summary_path}")
    if accuracy < args.required_accuracy or recall < args.required_recall:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
