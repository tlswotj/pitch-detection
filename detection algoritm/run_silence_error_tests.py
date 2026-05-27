#!/usr/bin/env python3
"""Evaluate silence/rest detection on real-melody silence tests."""

from __future__ import annotations

import argparse
import csv
import subprocess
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


def build_parser() -> argparse.ArgumentParser:
    script_dir = Path(__file__).resolve().parent
    root = script_dir.parent
    parser = argparse.ArgumentParser(description="Run silence/rest detection tests.")
    parser.add_argument("--data-dir", type=Path, default=root / "sound data generator")
    parser.add_argument("--detector", type=Path, default=script_dir / "pitch_detector")
    parser.add_argument("--out-dir", type=Path, default=script_dir / "silence_test_results")
    parser.add_argument("--manifest", default="silence_error_tests.csv")
    parser.add_argument("--edge-guard-s", type=float, default=0.080)
    parser.add_argument("--required-accuracy", type=float, default=0.960)
    parser.add_argument("--required-silence-recall", type=float, default=0.960)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    data_dir = args.data_dir.expanduser()
    out_dir = args.out_dir.expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    tests = read_csv(data_dir / "manifests" / args.manifest)
    detail_rows: list[dict[str, str]] = []
    frame_total = frame_correct = 0
    silence_total = silence_correct = 0
    sound_total = sound_correct = 0

    for test in tests:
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
        windows = read_csv(resolve_path(data_dir, test["windows_csv"]))
        for window in windows:
            start = float(window["start_s"]) + args.edge_guard_s
            end = float(window["end_s"]) - args.edge_guard_s
            if end <= start:
                start = float(window["start_s"])
                end = float(window["end_s"])
            truth_silence = window["actual_silence"] == "1"
            frames = [row for row in detections if start <= float(row["time_s"]) <= end]
            correct = 0
            for frame in frames:
                predicted_silence = frame["detected"] == "REST"
                ok = predicted_silence == truth_silence
                frame_total += 1
                frame_correct += 1 if ok else 0
                correct += 1 if ok else 0
                if truth_silence:
                    silence_total += 1
                    silence_correct += 1 if ok else 0
                else:
                    sound_total += 1
                    sound_correct += 1 if ok else 0
            detail_rows.append(
                {
                    "test_id": test["test_id"],
                    "source_slug": test["source_slug"],
                    "title": test["title"],
                    "kind": window["kind"],
                    "actual_silence": window["actual_silence"],
                    "target_state": window["target_state"],
                    "window_s": f"{start:.3f}-{end:.3f}",
                    "frames": str(len(frames)),
                    "correct": str(correct),
                    "accuracy": f"{(correct / len(frames)) if frames else 0.0:.6f}",
                    "description": window["description"],
                }
            )

    accuracy = frame_correct / frame_total if frame_total else 0.0
    silence_recall = silence_correct / silence_total if silence_total else 0.0
    sound_recall = sound_correct / sound_total if sound_total else 0.0

    detail_path = out_dir / "silence_window_detail.csv"
    with detail_path.open("w", newline="") as f:
        fieldnames = [
            "test_id",
            "source_slug",
            "title",
            "kind",
            "actual_silence",
            "target_state",
            "window_s",
            "frames",
            "correct",
            "accuracy",
            "description",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(detail_rows)

    summary_path = out_dir / "silence_summary.csv"
    with summary_path.open("w", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "tests",
                "windows",
                "frames",
                "correct",
                "accuracy",
                "silence_frames",
                "silence_correct",
                "silence_recall",
                "sound_frames",
                "sound_correct",
                "sound_recall",
            ],
        )
        writer.writeheader()
        writer.writerow(
            {
                "tests": len(tests),
                "windows": len(detail_rows),
                "frames": frame_total,
                "correct": frame_correct,
                "accuracy": f"{accuracy:.6f}",
                "silence_frames": silence_total,
                "silence_correct": silence_correct,
                "silence_recall": f"{silence_recall:.6f}",
                "sound_frames": sound_total,
                "sound_correct": sound_correct,
                "sound_recall": f"{sound_recall:.6f}",
            }
        )

    print("Silence/rest detection")
    print(f"  Tests:          {len(tests)}")
    print(f"  Windows:        {len(detail_rows)}")
    print(f"  Accuracy:       {accuracy:.4f} ({frame_correct}/{frame_total})")
    print(f"  Silence recall: {silence_recall:.4f} ({silence_correct}/{silence_total})")
    print(f"  Sound recall:   {sound_recall:.4f} ({sound_correct}/{sound_total})")
    print(f"  Detail:         {detail_path}")
    print(f"  Summary:        {summary_path}")
    if accuracy < args.required_accuracy or silence_recall < args.required_silence_recall:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
