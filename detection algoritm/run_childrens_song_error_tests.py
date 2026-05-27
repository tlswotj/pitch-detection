#!/usr/bin/env python3
"""Run detector against children's-song wrong-performance WAVs and summarize misses."""

from __future__ import annotations

import argparse
import csv
import subprocess
from collections import defaultdict
from pathlib import Path


def resolve_from_data_dir(data_dir: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return data_dir / path


def read_csv_dicts(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def run_detector(detector: Path, midi: Path, wav: Path, csv_out: Path, summary_out: Path) -> None:
    cmd = [
        str(detector),
        "--midi",
        str(midi),
        "--wav",
        str(wav),
        "--no-visual",
        "--csv-out",
        str(csv_out),
    ]
    proc = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
    summary_out.write_text(proc.stdout)
    if proc.returncode != 0:
        raise RuntimeError(f"detector failed for {wav}: {proc.stdout}")


def summarize_windows(det_csv: Path, mistakes: list[dict[str, str]]) -> list[dict[str, str]]:
    detections = read_csv_dicts(det_csv)
    rows: list[dict[str, str]] = []
    for mistake in mistakes:
        start_s = float(mistake["start_s"])
        end_s = float(mistake["end_s"])
        in_window = [
            row
            for row in detections
            if start_s <= float(row["time_s"]) <= end_s and float(row["rms"]) >= 0.001
        ]
        miss = [row for row in in_window if row["match"] == "0"]
        detected_notes = sorted({row["detected"] for row in miss})
        target_notes = sorted({row["target"] for row in in_window})
        total = len(in_window)
        misses = len(miss)
        rows.append(
            {
                "song_slug": mistake["song_slug"],
                "title": mistake["title"],
                "mistake_id": mistake["mistake_id"],
                "kind": mistake["kind"],
                "target_index": mistake["target_index"],
                "window_s": f"{start_s:.3f}-{end_s:.3f}",
                "window_frames": str(total),
                "miss_frames": str(misses),
                "miss_rate": f"{(misses / total * 100.0) if total else 0.0:.1f}",
                "detected": "yes" if misses > 0 else "no",
                "target_notes_in_window": " ".join(target_notes),
                "miss_detected_notes": " ".join(detected_notes),
                "description": mistake["description"],
            }
        )
    return rows


def outside_window_stats(det_csv: Path, mistakes: list[dict[str, str]], guard_s: float) -> tuple[int, int]:
    windows = [(float(row["start_s"]) - guard_s, float(row["end_s"]) + guard_s) for row in mistakes]
    total = 0
    misses = 0
    for row in read_csv_dicts(det_csv):
        time_s = float(row["time_s"])
        if any(start <= time_s <= end for start, end in windows):
            continue
        if float(row["rms"]) < 0.001:
            continue
        total += 1
        if row["match"] == "0":
            misses += 1
    return total, misses


def write_csv(path: Path, rows: list[dict[str, str]], fieldnames: list[str]) -> None:
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def build_parser() -> argparse.ArgumentParser:
    script_dir = Path(__file__).resolve().parent
    root = script_dir.parent
    parser = argparse.ArgumentParser(description="Run children's-song wrong-performance detector tests.")
    parser.add_argument("--data-dir", type=Path, default=root / "sound data generator")
    parser.add_argument("--detector", type=Path, default=script_dir / "pitch_detector")
    parser.add_argument("--out-dir", type=Path, default=script_dir / "childrens_song_test_results")
    parser.add_argument("--manifest", default="childrens_song_error_tests.csv")
    parser.add_argument("--guard-s", type=float, default=0.10, help="Exclude this margin around mistake windows for outside stats.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    data_dir = args.data_dir.expanduser()
    out_dir = args.out_dir.expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    summary_rows = read_csv_dicts(data_dir / "manifests" / args.manifest)
    mistake_rows = read_csv_dicts(data_dir / "manifests" / "childrens_song_all_mistakes.csv")
    mistakes_by_song: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in mistake_rows:
        mistakes_by_song[row["song_slug"]].append(row)

    all_window_rows: list[dict[str, str]] = []
    song_rows: list[dict[str, str]] = []
    for song in summary_rows:
        slug = song["song_slug"]
        det_csv = out_dir / f"{slug}_wrong_detection.csv"
        det_summary = out_dir / f"{slug}_wrong_summary.txt"
        run_detector(
            args.detector,
            resolve_from_data_dir(data_dir, song["target_midi"]),
            resolve_from_data_dir(data_dir, song["wrong_wav"]),
            det_csv,
            det_summary,
        )
        windows = summarize_windows(det_csv, mistakes_by_song[slug])
        all_window_rows.extend(windows)
        outside_total, outside_misses = outside_window_stats(det_csv, mistakes_by_song[slug], args.guard_s)
        song_rows.append(
            {
                "song_slug": slug,
                "title": song["title"],
                "detected_mistakes": str(sum(1 for row in windows if row["detected"] == "yes")),
                "total_mistakes": str(len(windows)),
                "outside_note_frames": str(outside_total),
                "outside_miss_frames": str(outside_misses),
                "outside_miss_rate": f"{(outside_misses / outside_total * 100.0) if outside_total else 0.0:.1f}",
                "detector_csv": str(det_csv),
                "detector_summary": str(det_summary),
            }
        )

    window_fields = [
        "song_slug",
        "title",
        "mistake_id",
        "kind",
        "target_index",
        "window_s",
        "window_frames",
        "miss_frames",
        "miss_rate",
        "detected",
        "target_notes_in_window",
        "miss_detected_notes",
        "description",
    ]
    song_fields = [
        "song_slug",
        "title",
        "detected_mistakes",
        "total_mistakes",
        "outside_note_frames",
        "outside_miss_frames",
        "outside_miss_rate",
        "detector_csv",
        "detector_summary",
    ]
    write_csv(out_dir / "mistake_window_summary.csv", all_window_rows, window_fields)
    write_csv(out_dir / "song_summary.csv", song_rows, song_fields)

    print("Children's-song wrong-performance detector test")
    for row in song_rows:
        print(
            f"  {row['title']}: detected {row['detected_mistakes']}/{row['total_mistakes']} "
            f"intentional mistakes, outside miss rate {row['outside_miss_rate']}%"
        )
    print(f"  Window summary: {out_dir / 'mistake_window_summary.csv'}")
    print(f"  Song summary:   {out_dir / 'song_summary.csv'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
