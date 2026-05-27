#!/usr/bin/env python3
"""Evaluate mixed pitch, rhythm, and silence errors for piano/recorder datasets."""

from __future__ import annotations

import argparse
import csv
import subprocess
from collections import defaultdict
from pathlib import Path

from run_rhythm_error_tests import baseline_delays, estimate_transition, observable_boundaries


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def resolve_path(data_dir: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else data_dir / path


def run_detector(detector: Path, preset: str, midi: Path, wav: Path, csv_out: Path, summary_out: Path) -> None:
    proc = subprocess.run(
        [
            str(detector),
            "--preset",
            preset,
            "--midi",
            str(midi),
            "--wav",
            str(wav),
            "--no-visual",
            "--csv-out",
            str(csv_out),
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    summary_out.write_text(proc.stdout)
    if proc.returncode != 0:
        raise RuntimeError(f"detector failed for {wav}: {proc.stdout}")


def state_at(manifest_rows: list[dict[str, str]], time_s: float) -> str:
    for row in manifest_rows:
        start = float(row["start_s"])
        end = start + float(row["duration_s"])
        if start <= time_s < end:
            return row["note"]
        if start > time_s:
            break
    return "REST"


def near_event_edge(manifest_rows: list[dict[str, str]], time_s: float, guard_s: float) -> bool:
    for row in manifest_rows:
        start = float(row["start_s"])
        end = start + float(row["duration_s"])
        if abs(time_s - start) < guard_s or abs(time_s - end) < guard_s:
            return True
        if start - time_s > guard_s:
            break
    return False


def frames_in_window(detections: list[dict[str, str]], start_s: float, end_s: float, edge_guard_s: float) -> list[dict[str, str]]:
    start = start_s + edge_guard_s
    end = end_s - edge_guard_s
    if end <= start:
        start, end = start_s, end_s
    return [row for row in detections if start <= float(row["time_s"]) <= end]


def safe_div(a: int, b: int) -> float:
    return a / b if b else 0.0


def build_parser() -> argparse.ArgumentParser:
    script_dir = Path(__file__).resolve().parent
    root = script_dir.parent
    parser = argparse.ArgumentParser(description="Run mixed pitch/rhythm/silence evaluation.")
    parser.add_argument("--data-dir", type=Path, default=root / "sound data generator")
    parser.add_argument("--detector", type=Path, default=script_dir / "pitch_detector")
    parser.add_argument("--out-dir", type=Path, default=script_dir / "mixed_test_results")
    parser.add_argument("--manifest", default="mixed_error_tests.csv")
    parser.add_argument("--instrument", choices=("all", "piano", "recorder"), default="all")
    parser.add_argument("--edge-guard-s", type=float, default=0.080)
    parser.add_argument("--rhythm-threshold-s", type=float, default=0.120)
    parser.add_argument("--max-search-s", type=float, default=0.850)
    parser.add_argument("--required-pitch", type=float, default=0.960)
    parser.add_argument("--required-rhythm", type=float, default=0.960)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    data_dir = args.data_dir.expanduser()
    out_dir = args.out_dir.expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    tests = read_csv(data_dir / "manifests" / args.manifest)
    if args.instrument != "all":
        tests = [row for row in tests if row["instrument"] == args.instrument]
    if not tests:
        raise RuntimeError("no mixed tests selected")

    baseline_cache: dict[tuple[str, str], tuple[list[dict[str, str]], dict[str, float]]] = {}
    detail_rows: list[dict[str, str]] = []
    summary_by_instrument: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for test in tests:
        instrument = test["instrument"]
        preset = test["preset"]
        source = test["source_slug"]
        key = (instrument, source)
        target_manifest_path = resolve_path(data_dir, test["target_manifest"])
        if key not in baseline_cache:
            target_csv = out_dir / f"{instrument}_{source}_target_detection.csv"
            target_summary = out_dir / f"{instrument}_{source}_target_summary.txt"
            run_detector(
                args.detector,
                preset,
                resolve_path(data_dir, test["target_midi"]),
                resolve_path(data_dir, test["target_wav"]),
                target_csv,
                target_summary,
            )
            boundaries = observable_boundaries(target_manifest_path)
            delays = baseline_delays(read_csv(target_csv), boundaries, args.max_search_s)
            baseline_cache[key] = (boundaries, delays)

        det_csv = out_dir / f"{test['test_id']}_detection.csv"
        det_summary = out_dir / f"{test['test_id']}_summary.txt"
        run_detector(
            args.detector,
            preset,
            resolve_path(data_dir, test["target_midi"]),
            resolve_path(data_dir, test["performance_wav"]),
            det_csv,
            det_summary,
        )
        detections = read_csv(det_csv)
        perf_manifest = read_csv(resolve_path(data_dir, test["performance_manifest"]))
        labels = read_csv(resolve_path(data_dir, test["labels_csv"]))
        rhythm_labels = {row["target_pos"]: row for row in labels if row["kind"] == "rhythm"}

        stats = summary_by_instrument[instrument]
        for frame in detections:
            time_s = float(frame["time_s"])
            if near_event_edge(perf_manifest, time_s, args.edge_guard_s):
                continue
            actual = state_at(perf_manifest, time_s)
            predicted = frame["detected"]
            stats["state_total"] += 1
            stats["state_correct"] += 1 if predicted == actual else 0
            if actual != "REST":
                stats["pitch_total"] += 1
                stats["pitch_correct"] += 1 if predicted == actual else 0
            else:
                stats["silence_total"] += 1
                stats["silence_correct"] += 1 if predicted == "REST" else 0

        for label in labels:
            if label["kind"] not in {"pitch", "silence"}:
                continue
            frames = frames_in_window(detections, float(label["start_s"]), float(label["end_s"]), args.edge_guard_s)
            if label["kind"] == "pitch":
                ok = any(frame["detected"] == label["performance_note"] for frame in frames)
                stats["pitch_error_total"] += 1
                stats["pitch_error_detected"] += 1 if ok else 0
            elif label["subtype"] == "missing_note":
                ok = all(frame["detected"] == "REST" for frame in frames)
                stats["missing_total"] += 1
                stats["missing_detected"] += 1 if ok else 0
            elif label["subtype"] == "played_in_rest":
                ok = any(frame["detected"] != "REST" for frame in frames)
                stats["played_rest_total"] += 1
                stats["played_rest_detected"] += 1 if ok else 0

        boundaries, delays = baseline_cache[key]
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
                predicted_error = abs(predicted_delta) >= args.rhythm_threshold_s
            truth = rhythm_labels.get(boundary_id)
            truth_delta = 0.0 if truth is None else float(truth["performance_boundary_s"]) - float(truth["target_boundary_s"])
            truth_error = abs(truth_delta) >= args.rhythm_threshold_s
            correct = predicted_error == truth_error
            stats["rhythm_total"] += 1
            stats["rhythm_correct"] += 1 if correct else 0
            if truth_error:
                stats["rhythm_positive"] += 1
                stats["rhythm_tp"] += 1 if predicted_error else 0
            elif predicted_error:
                stats["rhythm_fp"] += 1
            detail_rows.append(
                {
                    "test_id": test["test_id"],
                    "instrument": instrument,
                    "source_slug": source,
                    "boundary_id": boundary_id,
                    "truth_error": "1" if truth_error else "0",
                    "predicted_error": "1" if predicted_error else "0",
                    "correct": "1" if correct else "0",
                    "truth_delta_ms": f"{truth_delta * 1000.0:.1f}",
                    "predicted_delta_ms": f"{predicted_delta * 1000.0:.1f}",
                }
            )

    summary_rows: list[dict[str, str]] = []
    passed = True
    for instrument, stats in sorted(summary_by_instrument.items()):
        pitch_accuracy = safe_div(stats["pitch_correct"], stats["pitch_total"])
        rhythm_accuracy = safe_div(stats["rhythm_correct"], stats["rhythm_total"])
        row = {
            "instrument": instrument,
            "tests": str(sum(1 for t in tests if t["instrument"] == instrument)),
            "state_accuracy": f"{safe_div(stats['state_correct'], stats['state_total']):.6f}",
            "pitch_accuracy": f"{pitch_accuracy:.6f}",
            "silence_accuracy": f"{safe_div(stats['silence_correct'], stats['silence_total']):.6f}",
            "pitch_error_recall": f"{safe_div(stats['pitch_error_detected'], stats['pitch_error_total']):.6f}",
            "missing_note_recall": f"{safe_div(stats['missing_detected'], stats['missing_total']):.6f}",
            "played_in_rest_recall": f"{safe_div(stats['played_rest_detected'], stats['played_rest_total']):.6f}",
            "rhythm_accuracy": f"{rhythm_accuracy:.6f}",
            "rhythm_recall": f"{safe_div(stats['rhythm_tp'], stats['rhythm_positive']):.6f}",
            "rhythm_precision": f"{safe_div(stats['rhythm_tp'], stats['rhythm_tp'] + stats['rhythm_fp']):.6f}",
            "pitch_frames": str(stats["pitch_total"]),
            "rhythm_boundaries": str(stats["rhythm_total"]),
        }
        summary_rows.append(row)
        if pitch_accuracy < args.required_pitch or rhythm_accuracy < args.required_rhythm:
            passed = False

    summary_path = out_dir / "mixed_summary.csv"
    with summary_path.open("w", newline="") as f:
        fieldnames = [
            "instrument",
            "tests",
            "state_accuracy",
            "pitch_accuracy",
            "silence_accuracy",
            "pitch_error_recall",
            "missing_note_recall",
            "played_in_rest_recall",
            "rhythm_accuracy",
            "rhythm_recall",
            "rhythm_precision",
            "pitch_frames",
            "rhythm_boundaries",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(summary_rows)

    detail_path = out_dir / "mixed_rhythm_boundary_detail.csv"
    with detail_path.open("w", newline="") as f:
        fieldnames = [
            "test_id",
            "instrument",
            "source_slug",
            "boundary_id",
            "truth_error",
            "predicted_error",
            "correct",
            "truth_delta_ms",
            "predicted_delta_ms",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(detail_rows)

    print("Mixed error detection")
    for row in summary_rows:
        print(
            f"  {row['instrument']}: tests {row['tests']}, "
            f"pitch {row['pitch_accuracy']}, rhythm {row['rhythm_accuracy']}, "
            f"silence {row['silence_accuracy']}"
        )
    print(f"  Summary: {summary_path}")
    print(f"  Rhythm detail: {detail_path}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
