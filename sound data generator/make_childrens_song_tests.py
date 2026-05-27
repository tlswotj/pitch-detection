#!/usr/bin/env python3
"""Create monophonic children's-song MIDI tests with intentional wrong performances."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from pathlib import Path

import generate_dataset as gen


SOLFEGE_TO_NOTE = {
    "도": "C4",
    "레": "D4",
    "미": "E4",
    "파": "F4",
    "솔": "G4",
    "라": "A4",
    "시": "B4",
    "높은도": "C5",
}


@dataclass(frozen=True)
class ScoreNote:
    note: str
    beats: float


@dataclass(frozen=True)
class Mistake:
    kind: str
    index: int
    amount: int | float
    label: str


@dataclass(frozen=True)
class SongSpec:
    slug: str
    title: str
    bpm: float
    notes: list[ScoreNote]
    mistakes: list[Mistake]
    source_note: str


def n(note: str, beats: float = 1.0) -> ScoreNote:
    return ScoreNote(note, beats)


def solfege(tokens: list[str], beats: float = 1.0) -> list[ScoreNote]:
    return [n(SOLFEGE_TO_NOTE[token], beats) for token in tokens]


def build_songs() -> list[SongSpec]:
    twinkle = [
        n("C4"), n("C4"), n("G4"), n("G4"), n("A4"), n("A4"), n("G4", 2.0),
        n("F4"), n("F4"), n("E4"), n("E4"), n("D4"), n("D4"), n("C4", 2.0),
        n("G4"), n("G4"), n("F4"), n("F4"), n("E4"), n("E4"), n("D4", 2.0),
        n("G4"), n("G4"), n("F4"), n("F4"), n("E4"), n("E4"), n("D4", 2.0),
        n("C4"), n("C4"), n("G4"), n("G4"), n("A4"), n("A4"), n("G4", 2.0),
        n("F4"), n("F4"), n("E4"), n("E4"), n("D4"), n("D4"), n("C4", 2.0),
    ]
    airplane = [
        n("E4"), n("D4"), n("C4"), n("D4"), n("E4"), n("E4"), n("E4", 2.0),
        n("D4"), n("D4"), n("D4", 2.0),
        n("E4"), n("E4"), n("E4", 2.0),
        n("E4"), n("D4"), n("C4"), n("D4"), n("E4"), n("E4"), n("E4", 2.0),
        n("D4"), n("D4"), n("E4"), n("D4"), n("C4", 2.0),
    ]
    nabiya = [
        *solfege(["솔", "미", "미"]), n("E4", 1.0),
        *solfege(["파", "레", "레"]), n("D4", 1.0),
        *solfege(["도", "레", "미", "파", "솔", "솔"]), n("G4", 2.0),
        *solfege(["솔", "미", "미"]), n("E4", 1.0),
        *solfege(["파", "레", "레"]), n("D4", 1.0),
        *solfege(["도", "미", "솔", "솔"]), n("C5", 2.0),
    ]
    santoki = solfege(
        [
            "솔", "미", "미", "솔", "미", "도", "레", "미", "레", "도", "미", "솔",
            "도", "솔", "도", "솔", "도", "솔", "미", "솔", "레", "파", "미", "레",
        ]
    ) + [n("C4", 2.0)]

    return [
        SongSpec(
            slug="twinkle_little_star",
            title="작은별",
            bpm=100.0,
            notes=twinkle,
            mistakes=[
                Mistake("pitch", 5, -1, "A4 should be played, but performance plays G#4"),
                Mistake("late", 12, 0.5, "D4 is held 0.5 beat too long before C4"),
                Mistake("pitch", 31, 2, "G4 should be played, but performance plays A4"),
            ],
            source_note="standard C-major Twinkle melody",
        ),
        SongSpec(
            slug="airplane",
            title="비행기",
            bpm=108.0,
            notes=airplane,
            mistakes=[
                Mistake("pitch", 2, 1, "C4 should be played, but performance plays C#4"),
                Mistake("early", 6, 0.5, "E4 ends 0.5 beat too early before D4"),
                Mistake("pitch", 22, -2, "E4 should be played, but performance plays D4"),
            ],
            source_note="Korean 비행기/Mary Had a Little Lamb solfege sequence",
        ),
        SongSpec(
            slug="nabiya",
            title="나비야",
            bpm=104.0,
            notes=nabiya,
            mistakes=[
                Mistake("pitch", 4, 1, "F4 should be played, but performance plays F#4"),
                Mistake("late", 11, 0.5, "F4 is held 0.5 beat too long before G4"),
                Mistake("pitch", 24, -1, "E4 should be played, but performance plays D#4"),
            ],
            source_note="Korean 나비야 beginner solfege sequence",
        ),
        SongSpec(
            slug="santoki",
            title="산토끼",
            bpm=112.0,
            notes=santoki,
            mistakes=[
                Mistake("pitch", 3, 2, "G4 should be played, but performance plays A4"),
                Mistake("early", 13, 0.5, "G4 ends 0.5 beat too early before C4"),
                Mistake("pitch", 21, -1, "F4 should be played, but performance plays E4"),
            ],
            source_note="Korean 산토끼 solfege sequence",
        ),
    ]


def score_to_events(notes: list[ScoreNote]) -> list[gen.MelodyEvent]:
    events: list[gen.MelodyEvent] = []
    beat = 0.0
    for index, note in enumerate(notes):
        events.append(
            gen.MelodyEvent(
                index=index,
                kind="note",
                start_beat=beat,
                duration_beats=note.beats,
                midi=gen.parse_note(note.note),
                velocity=96,
            )
        )
        beat += note.beats
    return events


def clone_with_recomputed_starts(events: list[gen.MelodyEvent], durations: list[float], midis: list[int]) -> list[gen.MelodyEvent]:
    out: list[gen.MelodyEvent] = []
    beat = 0.0
    for event, duration, midi in zip(events, durations, midis, strict=True):
        out.append(
            gen.MelodyEvent(
                index=event.index,
                kind=event.kind,
                start_beat=beat,
                duration_beats=duration,
                midi=midi,
                velocity=event.velocity,
            )
        )
        beat += duration
    return out


def apply_mistakes(song: SongSpec, target: list[gen.MelodyEvent]) -> tuple[list[gen.MelodyEvent], list[dict[str, str]]]:
    durations = [event.duration_beats for event in target]
    midis = [event.midi if event.midi is not None else -1 for event in target]
    mistake_rows: list[dict[str, str]] = []

    for mistake in song.mistakes:
        if mistake.kind == "pitch":
            old_midi = midis[mistake.index]
            midis[mistake.index] = max(48, min(96, old_midi + int(mistake.amount)))
        elif mistake.kind == "late":
            delta = float(mistake.amount)
            if mistake.index + 1 >= len(durations):
                raise ValueError(f"{song.slug}: late mistake index has no following note")
            if durations[mistake.index + 1] <= delta:
                raise ValueError(f"{song.slug}: following note too short for late mistake")
            durations[mistake.index] += delta
            durations[mistake.index + 1] -= delta
        elif mistake.kind == "early":
            delta = float(mistake.amount)
            if mistake.index + 1 >= len(durations):
                raise ValueError(f"{song.slug}: early mistake index has no following note")
            if durations[mistake.index] <= delta:
                raise ValueError(f"{song.slug}: note too short for early mistake")
            durations[mistake.index] -= delta
            durations[mistake.index + 1] += delta
        else:
            raise ValueError(f"unknown mistake kind: {mistake.kind}")

    performance = clone_with_recomputed_starts(target, durations, midis)
    sec_per_beat = 60.0 / song.bpm
    for number, mistake in enumerate(song.mistakes, start=1):
        target_event = target[mistake.index]
        perf_event = performance[mistake.index]
        assert target_event.midi is not None and perf_event.midi is not None
        if mistake.kind == "pitch":
            start_beat = target_event.start_beat
            end_beat = target_event.start_beat + target_event.duration_beats
        elif mistake.kind == "late":
            start_beat = target[mistake.index + 1].start_beat
            end_beat = start_beat + float(mistake.amount)
        else:
            end_beat = target_event.start_beat + target_event.duration_beats
            start_beat = end_beat - float(mistake.amount)

        mistake_rows.append(
            {
                "song_slug": song.slug,
                "title": song.title,
                "mistake_id": f"{song.slug}_{number}",
                "kind": mistake.kind,
                "target_index": str(mistake.index),
                "target_note": gen.midi_name(target_event.midi),
                "performance_note": gen.midi_name(perf_event.midi),
                "start_s": f"{start_beat * sec_per_beat:.6f}",
                "end_s": f"{end_beat * sec_per_beat:.6f}",
                "description": mistake.label,
            }
        )
    return performance, mistake_rows


def write_mistake_manifest(path: Path, rows: list[dict[str, str]]) -> None:
    fieldnames = [
        "song_slug",
        "title",
        "mistake_id",
        "kind",
        "target_index",
        "target_note",
        "performance_note",
        "start_s",
        "end_s",
        "description",
    ]
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Create fixed children's-song wrong-performance tests.")
    parser.add_argument("--out-dir", type=Path, default=Path("."))
    parser.add_argument("--sample-rate", type=int, default=44100)
    parser.add_argument("--soundfont")
    parser.add_argument("--gain", type=float, default=0.80)
    parser.add_argument("--release-fade-ms", type=float, default=20.0)
    parser.add_argument("--midi-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out_dir = args.out_dir.expanduser()
    midi_dir = out_dir / "midi"
    audio_dir = out_dir / "audio"
    manifest_dir = out_dir / "manifests"
    midi_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)
    manifest_dir.mkdir(parents=True, exist_ok=True)

    soundfont = None if args.midi_only else gen.find_soundfont(args.soundfont)
    all_mistakes: list[dict[str, str]] = []
    summary_rows: list[dict[str, str]] = []

    for song in build_songs():
        target = score_to_events(song.notes)
        performance, mistake_rows = apply_mistakes(song, target)
        all_mistakes.extend(mistake_rows)

        target_name = f"{song.slug}_target"
        wrong_name = f"{song.slug}_wrong_performance"
        target_midi = midi_dir / f"{target_name}.mid"
        wrong_midi = midi_dir / f"{wrong_name}.mid"
        target_manifest = manifest_dir / f"{target_name}.csv"
        wrong_manifest = manifest_dir / f"{wrong_name}.csv"
        mistake_manifest = manifest_dir / f"{song.slug}_mistakes.csv"
        target_wav = audio_dir / f"{target_name}.wav"
        wrong_wav = audio_dir / f"{wrong_name}.wav"

        gen.write_midi(target_midi, target, song.bpm)
        gen.write_midi(wrong_midi, performance, song.bpm)
        gen.write_manifest(target_manifest, target, song.bpm)
        gen.write_manifest(wrong_manifest, performance, song.bpm)
        write_mistake_manifest(mistake_manifest, mistake_rows)

        if not args.midi_only:
            assert soundfont is not None
            gen.render_isolated_piano_audio(
                target,
                target_wav,
                song.bpm,
                soundfont,
                args.sample_rate,
                args.gain,
                args.release_fade_ms,
            )
            gen.render_isolated_piano_audio(
                performance,
                wrong_wav,
                song.bpm,
                soundfont,
                args.sample_rate,
                args.gain,
                args.release_fade_ms,
            )

        summary_rows.append(
            {
                "song_slug": song.slug,
                "title": song.title,
                "bpm": f"{song.bpm:.3f}",
                "notes": str(len(target)),
                "target_midi": str(target_midi),
                "wrong_midi": str(wrong_midi),
                "wrong_wav": "" if args.midi_only else str(wrong_wav),
                "mistakes_csv": str(mistake_manifest),
                "source_note": song.source_note,
            }
        )

    write_mistake_manifest(manifest_dir / "childrens_song_all_mistakes.csv", all_mistakes)
    with (manifest_dir / "childrens_song_error_tests.csv").open("w", newline="") as f:
        fieldnames = [
            "song_slug",
            "title",
            "bpm",
            "notes",
            "target_midi",
            "wrong_midi",
            "wrong_wav",
            "mistakes_csv",
            "source_note",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(summary_rows)

    print("Generated children's-song error tests")
    for row in summary_rows:
        print(f"  {row['title']}: target={row['target_midi']} wrong_wav={row['wrong_wav']}")
    print(f"  Mistakes: {manifest_dir / 'childrens_song_all_mistakes.csv'}")
    if soundfont:
        print(f"  SoundFont: {soundfont}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
