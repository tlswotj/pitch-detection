#!/usr/bin/env python3
"""Generate rest/silence detection datasets from existing monophonic real melodies."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from pathlib import Path

import generate_dataset as gen
from make_rhythm_error_tests import SourceSpec, default_sources, observable_boundaries, read_manifest


@dataclass(frozen=True)
class Window:
    test_id: str
    source_slug: str
    title: str
    kind: str
    start_s: float
    end_s: float
    actual_silence: bool
    target_state: str
    description: str


def recompute(events: list[gen.MelodyEvent]) -> list[gen.MelodyEvent]:
    out: list[gen.MelodyEvent] = []
    beat = 0.0
    for event in events:
        out.append(gen.MelodyEvent(event.index, event.kind, beat, event.duration_beats, event.midi, event.velocity))
        beat += event.duration_beats
    return out


def insert_rests(melody: list[gen.MelodyEvent], boundary_positions: list[int], rest_beats: float) -> list[gen.MelodyEvent]:
    positions = set(boundary_positions)
    out: list[gen.MelodyEvent] = []
    next_index = 0
    for pos, event in enumerate(melody):
        out.append(gen.MelodyEvent(next_index, event.kind, 0.0, event.duration_beats, event.midi, event.velocity))
        next_index += 1
        if pos in positions:
            out.append(gen.MelodyEvent(next_index, "rest", 0.0, rest_beats, None, 0))
            next_index += 1
    return recompute(out)


def fill_rests_with_notes(target_with_rests: list[gen.MelodyEvent]) -> list[gen.MelodyEvent]:
    out: list[gen.MelodyEvent] = []
    last_midi = gen.parse_note("C4")
    for i, event in enumerate(target_with_rests):
        if event.kind == "note" and event.midi is not None:
            last_midi = event.midi
            out.append(event)
            continue
        next_midi = None
        for future in target_with_rests[i + 1 :]:
            if future.kind == "note" and future.midi is not None:
                next_midi = future.midi
                break
        fill_midi = next_midi if next_midi is not None and next_midi != last_midi else last_midi
        out.append(gen.MelodyEvent(event.index, "note", event.start_beat, event.duration_beats, fill_midi, 92))
    return out


def remove_notes(melody: list[gen.MelodyEvent], note_positions: list[int]) -> list[gen.MelodyEvent]:
    positions = set(note_positions)
    out: list[gen.MelodyEvent] = []
    for pos, event in enumerate(melody):
        if pos in positions and event.kind == "note":
            out.append(gen.MelodyEvent(event.index, "rest", event.start_beat, event.duration_beats, None, 0))
        else:
            out.append(event)
    return out


def choose_even(items: list[int], count: int) -> list[int]:
    if len(items) <= count:
        return items
    out: list[int] = []
    used: set[int] = set()
    for i in range(count):
        idx = round(i * (len(items) - 1) / max(1, count - 1))
        while idx in used and idx + 1 < len(items):
            idx += 1
        while idx in used and idx > 0:
            idx -= 1
        used.add(idx)
        out.append(items[idx])
    return out


def write_windows(path: Path, rows: list[Window]) -> None:
    fieldnames = [
        "test_id",
        "source_slug",
        "title",
        "kind",
        "start_s",
        "end_s",
        "actual_silence",
        "target_state",
        "description",
    ]
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "test_id": row.test_id,
                    "source_slug": row.source_slug,
                    "title": row.title,
                    "kind": row.kind,
                    "start_s": f"{row.start_s:.6f}",
                    "end_s": f"{row.end_s:.6f}",
                    "actual_silence": "1" if row.actual_silence else "0",
                    "target_state": row.target_state,
                    "description": row.description,
                }
            )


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
        "windows_csv",
    ]
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def render_test(
    root: Path,
    source: SourceSpec,
    test_id: str,
    kind: str,
    target: list[gen.MelodyEvent],
    performance: list[gen.MelodyEvent],
    bpm: float,
    windows: list[Window],
    soundfont: Path | None,
    sample_rate: int,
    gain: float,
    release_fade_ms: float,
    midi_only: bool,
) -> dict[str, str]:
    midi_dir = root / "midi"
    audio_dir = root / "audio"
    manifest_dir = root / "manifests"
    target_midi = midi_dir / f"{test_id}_target.mid"
    target_wav = audio_dir / f"{test_id}_target.wav"
    target_manifest = manifest_dir / f"{test_id}_target.csv"
    perf_midi = midi_dir / f"{test_id}.mid"
    perf_wav = audio_dir / f"{test_id}.wav"
    perf_manifest = manifest_dir / f"{test_id}.csv"
    windows_csv = manifest_dir / f"{test_id}_windows.csv"

    gen.write_midi(target_midi, target, bpm)
    gen.write_manifest(target_manifest, target, bpm)
    gen.write_midi(perf_midi, performance, bpm)
    gen.write_manifest(perf_manifest, performance, bpm)
    write_windows(windows_csv, windows)
    if not midi_only:
        assert soundfont is not None
        gen.render_isolated_piano_audio(target, target_wav, bpm, soundfont, sample_rate, gain, release_fade_ms)
        gen.render_isolated_piano_audio(performance, perf_wav, bpm, soundfont, sample_rate, gain, release_fade_ms)

    return {
        "test_id": test_id,
        "source_slug": source.slug,
        "title": source.title,
        "kind": kind,
        "target_midi": str(target_midi),
        "target_wav": "" if midi_only else str(target_wav),
        "target_manifest": str(target_manifest),
        "performance_midi": str(perf_midi),
        "performance_wav": "" if midi_only else str(perf_wav),
        "performance_manifest": str(perf_manifest),
        "windows_csv": str(windows_csv),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate silence/rest detection tests from real melodies.")
    parser.add_argument("--out-dir", type=Path, default=Path("."))
    parser.add_argument("--windows-per-song", type=int, default=4)
    parser.add_argument("--insert-rest-beats", type=float, default=0.60)
    parser.add_argument("--sample-rate", type=int, default=44100)
    parser.add_argument("--soundfont")
    parser.add_argument("--gain", type=float, default=0.80)
    parser.add_argument("--release-fade-ms", type=float, default=20.0)
    parser.add_argument("--midi-only", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    root = args.out_dir.expanduser()
    for sub in ("midi", "audio", "manifests"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    soundfont = None if args.midi_only else gen.find_soundfont(args.soundfont)

    tests: list[dict[str, str]] = []
    all_windows: list[Window] = []
    for source in default_sources(root):
        melody, bpm = read_manifest(source.target_manifest)
        boundaries = observable_boundaries(melody, bpm, min_duration_beats=0.45)
        boundary_positions = choose_even([b.prev_pos for b in boundaries], args.windows_per_song)
        note_positions = choose_even([i for i, e in enumerate(melody) if e.kind == "note" and e.duration_beats >= 0.45], args.windows_per_song)

        target_with_rests = insert_rests(melody, boundary_positions, args.insert_rest_beats)
        correct_windows: list[Window] = []
        for event in target_with_rests:
            if event.kind == "rest" and abs(event.duration_beats - args.insert_rest_beats) < 1e-4:
                correct_windows.append(
                    Window(
                        test_id=f"silence_{source.slug}_correct_rest",
                        source_slug=source.slug,
                        title=source.title,
                        kind="correct_rest",
                        start_s=event.start_beat * 60.0 / bpm,
                        end_s=(event.start_beat + event.duration_beats) * 60.0 / bpm,
                        actual_silence=True,
                        target_state="REST",
                        description="target rest and performance is silent",
                    )
                )
        tests.append(
            render_test(
                root,
                source,
                f"silence_{source.slug}_correct_rest",
                "correct_rest",
                target_with_rests,
                target_with_rests,
                bpm,
                correct_windows,
                soundfont,
                args.sample_rate,
                args.gain,
                args.release_fade_ms,
                args.midi_only,
            )
        )
        all_windows.extend(correct_windows)

        filled = fill_rests_with_notes(target_with_rests)
        filled_windows = [
            Window(
                test_id=f"silence_{source.slug}_played_in_rest",
                source_slug=w.source_slug,
                title=w.title,
                kind="played_in_rest",
                start_s=w.start_s,
                end_s=w.end_s,
                actual_silence=False,
                target_state="REST",
                description="target rest but performance plays a note",
            )
            for w in correct_windows
        ]
        tests.append(
            render_test(
                root,
                source,
                f"silence_{source.slug}_played_in_rest",
                "played_in_rest",
                target_with_rests,
                filled,
                bpm,
                filled_windows,
                soundfont,
                args.sample_rate,
                args.gain,
                args.release_fade_ms,
                args.midi_only,
            )
        )
        all_windows.extend(filled_windows)

        missing = remove_notes(melody, note_positions)
        missing_windows: list[Window] = []
        for pos in note_positions:
            event = melody[pos]
            if event.kind != "note" or event.midi is None:
                continue
            missing_windows.append(
                Window(
                    test_id=f"silence_{source.slug}_missing_note",
                    source_slug=source.slug,
                    title=source.title,
                    kind="missing_note",
                    start_s=event.start_beat * 60.0 / bpm,
                    end_s=(event.start_beat + event.duration_beats) * 60.0 / bpm,
                    actual_silence=True,
                    target_state=gen.midi_name(event.midi),
                    description="target note but performance is silent",
                )
            )
        tests.append(
            render_test(
                root,
                source,
                f"silence_{source.slug}_missing_note",
                "missing_note",
                melody,
                missing,
                bpm,
                missing_windows,
                soundfont,
                args.sample_rate,
                args.gain,
                args.release_fade_ms,
                args.midi_only,
            )
        )
        all_windows.extend(missing_windows)

    write_tests(root / "manifests" / "silence_error_tests.csv", tests)
    write_windows(root / "manifests" / "silence_error_all_windows.csv", all_windows)
    print("Generated silence/rest tests")
    print(f"  Tests:   {len(tests)}")
    print(f"  Windows: {len(all_windows)}")
    print(f"  Manifest: {root / 'manifests' / 'silence_error_tests.csv'}")
    if soundfont:
        print(f"  SoundFont: {soundfont}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
