#!/usr/bin/env python3
"""Generate expanded rhythm-error datasets from existing monophonic real melodies."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from pathlib import Path

import generate_dataset as gen


@dataclass(frozen=True)
class SourceSpec:
    slug: str
    title: str
    target_midi: Path
    target_wav: Path
    target_manifest: Path


@dataclass(frozen=True)
class Boundary:
    prev_pos: int
    next_pos: int
    prev_index: int
    next_index: int
    prev_note: str
    next_note: str
    prev_duration_beats: float
    next_duration_beats: float
    target_boundary_beat: float
    target_boundary_s: float


def read_manifest(path: Path) -> tuple[list[gen.MelodyEvent], float]:
    rows: list[dict[str, str]]
    with path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise ValueError(f"empty manifest: {path}")

    melody: list[gen.MelodyEvent] = []
    bpm_values: list[float] = []
    for row in rows:
        start_beat = float(row["start_beat"])
        duration_beats = float(row["duration_beats"])
        start_s = float(row["start_s"])
        duration_s = float(row["duration_s"])
        if start_beat > 0:
            bpm_values.append(60.0 * start_beat / start_s)
        if duration_beat_s := duration_s:
            bpm_values.append(60.0 * duration_beats / duration_beat_s)
        midi = int(row["midi"])
        melody.append(
            gen.MelodyEvent(
                index=int(row["index"]),
                kind=row["type"],
                start_beat=start_beat,
                duration_beats=duration_beats,
                midi=None if midi < 0 else midi,
                velocity=int(row["velocity"]),
            )
        )
    bpm = sorted(bpm_values)[len(bpm_values) // 2] if bpm_values else 120.0
    return melody, bpm


def write_mistakes(path: Path, rows: list[dict[str, str]]) -> None:
    fieldnames = [
        "test_id",
        "source_slug",
        "title",
        "boundary_id",
        "kind",
        "prev_index",
        "next_index",
        "prev_note",
        "next_note",
        "amount_beats",
        "amount_s",
        "target_boundary_s",
        "performance_boundary_s",
        "description",
    ]
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_tests(path: Path, rows: list[dict[str, str]]) -> None:
    fieldnames = [
        "test_id",
        "source_slug",
        "title",
        "kind",
        "target_midi",
        "target_wav",
        "target_manifest",
        "performance_midi",
        "performance_wav",
        "performance_manifest",
        "mistakes_csv",
    ]
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def default_sources(root: Path) -> list[SourceSpec]:
    midi = root / "midi"
    audio = root / "audio"
    manifests = root / "manifests"
    return [
        SourceSpec("twinkle_little_star", "작은별", midi / "twinkle_little_star_target.mid", audio / "twinkle_little_star_target.wav", manifests / "twinkle_little_star_target.csv"),
        SourceSpec("airplane", "비행기", midi / "airplane_target.mid", audio / "airplane_target.wav", manifests / "airplane_target.csv"),
        SourceSpec("nabiya", "나비야", midi / "nabiya_target.mid", audio / "nabiya_target.wav", manifests / "nabiya_target.csv"),
        SourceSpec("santoki", "산토끼", midi / "santoki_target.mid", audio / "santoki_target.wav", manifests / "santoki_target.csv"),
        SourceSpec("rock_a_bye_baby", "Rock-a-bye Baby", midi / "rock_a_bye_baby_melody.mid", audio / "rock_a_bye_baby_melody.wav", manifests / "rock_a_bye_baby_melody.csv"),
    ]


def observable_boundaries(melody: list[gen.MelodyEvent], bpm: float, min_duration_beats: float) -> list[Boundary]:
    out: list[Boundary] = []
    for pos, (prev, nxt) in enumerate(zip(melody, melody[1:])):
        if prev.kind != "note" or nxt.kind != "note":
            continue
        if prev.midi is None or nxt.midi is None or prev.midi == nxt.midi:
            continue
        if prev.duration_beats < min_duration_beats or nxt.duration_beats < min_duration_beats:
            continue
        boundary_beat = prev.start_beat + prev.duration_beats
        if abs(boundary_beat - nxt.start_beat) > 1e-4:
            continue
        out.append(
            Boundary(
                prev_pos=pos,
                next_pos=pos + 1,
                prev_index=prev.index,
                next_index=nxt.index,
                prev_note=gen.midi_name(prev.midi),
                next_note=gen.midi_name(nxt.midi),
                prev_duration_beats=prev.duration_beats,
                next_duration_beats=nxt.duration_beats,
                target_boundary_beat=boundary_beat,
                target_boundary_s=boundary_beat * 60.0 / bpm,
            )
        )
    return out


def choose_boundaries(boundaries: list[Boundary], count: int) -> list[Boundary]:
    if len(boundaries) <= count:
        return boundaries
    chosen: list[Boundary] = []
    used: set[int] = set()
    for i in range(count):
        idx = round(i * (len(boundaries) - 1) / max(1, count - 1))
        while idx in used and idx + 1 < len(boundaries):
            idx += 1
        while idx in used and idx > 0:
            idx -= 1
        used.add(idx)
        chosen.append(boundaries[idx])
    return chosen


def recompute_starts(events: list[gen.MelodyEvent]) -> list[gen.MelodyEvent]:
    beat = 0.0
    out: list[gen.MelodyEvent] = []
    for event in events:
        out.append(
            gen.MelodyEvent(
                index=event.index,
                kind=event.kind,
                start_beat=beat,
                duration_beats=event.duration_beats,
                midi=event.midi,
                velocity=event.velocity,
            )
        )
        beat += event.duration_beats
    return out


def shifted_performance(melody: list[gen.MelodyEvent], boundary: Boundary, kind: str, amount_beats: float) -> list[gen.MelodyEvent]:
    mutable = [
        gen.MelodyEvent(event.index, event.kind, event.start_beat, event.duration_beats, event.midi, event.velocity)
        for event in melody
    ]
    prev = mutable[boundary.prev_pos]
    nxt = mutable[boundary.next_pos]
    if kind == "late":
        mutable[boundary.prev_pos] = gen.MelodyEvent(prev.index, prev.kind, prev.start_beat, prev.duration_beats + amount_beats, prev.midi, prev.velocity)
        mutable[boundary.next_pos] = gen.MelodyEvent(nxt.index, nxt.kind, nxt.start_beat, nxt.duration_beats - amount_beats, nxt.midi, nxt.velocity)
    elif kind == "early":
        mutable[boundary.prev_pos] = gen.MelodyEvent(prev.index, prev.kind, prev.start_beat, prev.duration_beats - amount_beats, prev.midi, prev.velocity)
        mutable[boundary.next_pos] = gen.MelodyEvent(nxt.index, nxt.kind, nxt.start_beat, nxt.duration_beats + amount_beats, nxt.midi, nxt.velocity)
    else:
        raise ValueError(f"bad rhythm kind: {kind}")
    return recompute_starts(mutable)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate many timing-error performances from existing real melodies.")
    parser.add_argument("--out-dir", type=Path, default=Path("."))
    parser.add_argument("--variants-per-song", type=int, default=8)
    parser.add_argument("--min-duration-beats", type=float, default=0.45)
    parser.add_argument("--min-remaining-beats", type=float, default=0.12)
    parser.add_argument("--sample-rate", type=int, default=44100)
    parser.add_argument("--soundfont")
    parser.add_argument("--gain", type=float, default=0.80)
    parser.add_argument("--release-fade-ms", type=float, default=20.0)
    parser.add_argument("--midi-only", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    root = args.out_dir.expanduser()
    midi_dir = root / "midi"
    audio_dir = root / "audio"
    manifest_dir = root / "manifests"
    midi_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)
    manifest_dir.mkdir(parents=True, exist_ok=True)

    soundfont = None if args.midi_only else gen.find_soundfont(args.soundfont)
    test_rows: list[dict[str, str]] = []
    all_mistakes: list[dict[str, str]] = []

    for source in default_sources(root):
        melody, bpm = read_manifest(source.target_manifest)
        boundaries = choose_boundaries(observable_boundaries(melody, bpm, args.min_duration_beats), args.variants_per_song)
        if len(boundaries) < args.variants_per_song:
            print(f"warning: {source.slug} only has {len(boundaries)} usable rhythm boundaries")
        for variant_index, boundary in enumerate(boundaries, start=1):
            kind = "late" if variant_index % 2 else "early"
            requested = [0.25, 0.33, 0.50, 0.40][(variant_index - 1) % 4]
            available = (boundary.next_duration_beats if kind == "late" else boundary.prev_duration_beats) - args.min_remaining_beats
            amount_beats = min(requested, available)
            if amount_beats <= 0:
                continue
            amount_s = amount_beats * 60.0 / bpm
            if amount_s < 0.120:
                continue

            test_id = f"rhythm_{source.slug}_{variant_index:02d}_{kind}"
            performance = shifted_performance(melody, boundary, kind, amount_beats)
            perf_midi = midi_dir / f"{test_id}.mid"
            perf_wav = audio_dir / f"{test_id}.wav"
            perf_manifest = manifest_dir / f"{test_id}.csv"
            mistakes_csv = manifest_dir / f"{test_id}_mistakes.csv"

            gen.write_midi(perf_midi, performance, bpm)
            gen.write_manifest(perf_manifest, performance, bpm)
            if not args.midi_only:
                assert soundfont is not None
                gen.render_isolated_piano_audio(
                    performance,
                    perf_wav,
                    bpm,
                    soundfont,
                    args.sample_rate,
                    args.gain,
                    args.release_fade_ms,
                )

            performance_boundary_s = boundary.target_boundary_s + (amount_s if kind == "late" else -amount_s)
            mistake_row = {
                "test_id": test_id,
                "source_slug": source.slug,
                "title": source.title,
                "boundary_id": str(boundary.prev_index),
                "kind": kind,
                "prev_index": str(boundary.prev_index),
                "next_index": str(boundary.next_index),
                "prev_note": boundary.prev_note,
                "next_note": boundary.next_note,
                "amount_beats": f"{amount_beats:.6f}",
                "amount_s": f"{amount_s:.6f}",
                "target_boundary_s": f"{boundary.target_boundary_s:.6f}",
                "performance_boundary_s": f"{performance_boundary_s:.6f}",
                "description": f"{boundary.prev_note}->{boundary.next_note} is {kind} by {amount_s * 1000.0:.0f} ms",
            }
            write_mistakes(mistakes_csv, [mistake_row])
            all_mistakes.append(mistake_row)

            test_rows.append(
                {
                    "test_id": test_id,
                    "source_slug": source.slug,
                    "title": source.title,
                    "kind": kind,
                    "target_midi": str(source.target_midi),
                    "target_wav": str(source.target_wav),
                    "target_manifest": str(source.target_manifest),
                    "performance_midi": str(perf_midi),
                    "performance_wav": "" if args.midi_only else str(perf_wav),
                    "performance_manifest": str(perf_manifest),
                    "mistakes_csv": str(mistakes_csv),
                }
            )

    write_tests(manifest_dir / "rhythm_error_tests.csv", test_rows)
    write_mistakes(manifest_dir / "rhythm_error_all_mistakes.csv", all_mistakes)
    print("Generated rhythm-error tests")
    print(f"  Tests:    {len(test_rows)}")
    print(f"  Manifest: {manifest_dir / 'rhythm_error_tests.csv'}")
    print(f"  Mistakes: {manifest_dir / 'rhythm_error_all_mistakes.csv'}")
    if soundfont:
        print(f"  SoundFont: {soundfont}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
