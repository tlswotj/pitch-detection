#!/usr/bin/env python3
"""Extract a monophonic melody track from an external MIDI and render it."""

from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass
from pathlib import Path

import generate_dataset as gen


@dataclass(frozen=True)
class RawMidiNote:
    start_tick: int
    end_tick: int
    midi: int
    velocity: int


@dataclass(frozen=True)
class SourceStats:
    source_note_count: int
    merged_short_rests: int


def read_u16(data: bytes, pos: int) -> int:
    return int.from_bytes(data[pos : pos + 2], "big")


def read_u32(data: bytes, pos: int) -> int:
    return int.from_bytes(data[pos : pos + 4], "big")


def read_var_len(data: bytes, pos: int, end: int) -> tuple[int, int]:
    value = 0
    for _ in range(4):
        if pos >= end:
            raise ValueError("unexpected EOF in variable length value")
        b = data[pos]
        pos += 1
        value = (value << 7) | (b & 0x7F)
        if not (b & 0x80):
            return value, pos
    raise ValueError("invalid variable length value")


def parse_track(data: bytes, pos: int, track_index: int) -> tuple[int, list[RawMidiNote], float | None, str]:
    if data[pos : pos + 4] != b"MTrk":
        raise ValueError(f"track {track_index}: missing MTrk header")
    length = read_u32(data, pos + 4)
    pos += 8
    end = pos + length

    tick = 0
    running = 0
    active: dict[tuple[int, int], tuple[int, int]] = {}
    notes: list[RawMidiNote] = []
    tempo_bpm: float | None = None
    name = ""

    while pos < end:
        delta, pos = read_var_len(data, pos, end)
        tick += delta
        status = data[pos]
        pos += 1
        if status < 0x80:
            if not running:
                raise ValueError("running status without prior status")
            pos -= 1
            status = running
        elif status < 0xF0:
            running = status

        if status == 0xFF:
            meta_type = data[pos]
            pos += 1
            size, pos = read_var_len(data, pos, end)
            payload = data[pos : pos + size]
            pos += size
            if meta_type == 0x03:
                name = payload.decode("latin1", "replace")
            elif meta_type == 0x51 and size == 3:
                us_per_quarter = int.from_bytes(payload, "big")
                if us_per_quarter:
                    tempo_bpm = 60_000_000 / us_per_quarter
            elif meta_type == 0x2F:
                break
            continue

        if status in (0xF0, 0xF7):
            size, pos = read_var_len(data, pos, end)
            pos += size
            continue

        event_type = status & 0xF0
        channel = status & 0x0F
        data_len = 1 if event_type in (0xC0, 0xD0) else 2
        a = data[pos]
        b = data[pos + 1] if data_len == 2 else 0
        pos += data_len

        if event_type == 0x90 and b > 0:
            active[(channel, a)] = (tick, b)
        elif event_type == 0x80 or (event_type == 0x90 and b == 0):
            start = active.pop((channel, a), None)
            if start and tick > start[0]:
                notes.append(RawMidiNote(start[0], tick, a, start[1]))

    return end, notes, tempo_bpm, name


def read_midi_track(path: Path, track_index: int) -> tuple[int, list[RawMidiNote], float, str]:
    data = path.read_bytes()
    if data[:4] != b"MThd":
        raise ValueError(f"not a MIDI file: {path}")
    header_len = read_u32(data, 4)
    if header_len < 6:
        raise ValueError("bad MIDI header")
    track_count = read_u16(data, 10)
    division = read_u16(data, 12)
    if division & 0x8000:
        raise ValueError("SMPTE MIDI timing is not supported")
    if track_index < 0 or track_index >= track_count:
        raise ValueError(f"track index {track_index} outside 0..{track_count - 1}")

    pos = 8 + header_len
    selected_notes: list[RawMidiNote] = []
    selected_name = ""
    first_tempo: float | None = None
    for index in range(track_count):
        pos, notes, tempo, name = parse_track(data, pos, index)
        if first_tempo is None and tempo is not None:
            first_tempo = tempo
        if index == track_index:
            selected_notes = notes
            selected_name = name

    return division, selected_notes, first_tempo or 120.0, selected_name


def assert_monophonic(notes: list[RawMidiNote]) -> None:
    events: list[tuple[int, int]] = []
    for note in notes:
        events.append((note.start_tick, 1))
        events.append((note.end_tick, -1))
    events.sort(key=lambda item: (item[0], item[1]))
    active = 0
    max_active = 0
    for _, delta in events:
        active += delta
        max_active = max(max_active, active)
    if max_active > 1:
        raise ValueError(f"selected track is not monophonic: max overlap {max_active}")


def merge_short_rests(notes: list[RawMidiNote], min_rest_ticks: int) -> tuple[list[RawMidiNote], SourceStats]:
    notes = sorted(notes, key=lambda n: (n.start_tick, n.end_tick))
    if min_rest_ticks <= 0 or len(notes) < 2:
        return notes, SourceStats(len(notes), 0)

    merged: list[RawMidiNote] = [notes[0]]
    merged_short_rests = 0
    for note in notes[1:]:
        prev = merged[-1]
        gap = note.start_tick - prev.end_tick
        if 0 < gap < min_rest_ticks:
            merged[-1] = RawMidiNote(prev.start_tick, note.start_tick, prev.midi, prev.velocity)
            merged_short_rests += 1
        merged.append(note)
    return merged, SourceStats(len(notes), merged_short_rests)


def to_melody_events(notes: list[RawMidiNote], source_tpq: int) -> list[gen.MelodyEvent]:
    notes = sorted(notes, key=lambda n: (n.start_tick, n.end_tick))
    melody: list[gen.MelodyEvent] = []
    current_tick = 0
    out_index = 0
    for note in notes:
        if note.start_tick > current_tick:
            melody.append(
                gen.MelodyEvent(
                    index=out_index,
                    kind="rest",
                    start_beat=current_tick / source_tpq,
                    duration_beats=(note.start_tick - current_tick) / source_tpq,
                    midi=None,
                    velocity=0,
                )
            )
            out_index += 1
        melody.append(
            gen.MelodyEvent(
                index=out_index,
                kind="note",
                start_beat=note.start_tick / source_tpq,
                duration_beats=(note.end_tick - note.start_tick) / source_tpq,
                midi=note.midi,
                velocity=note.velocity,
            )
        )
        out_index += 1
        current_tick = max(current_tick, note.end_tick)
    return melody


def write_source_report(path: Path, source: Path, track: int, track_name: str, notes: list[RawMidiNote], bpm: float, stats: SourceStats, min_rest_ms: float) -> None:
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["source", source])
        writer.writerow(["track", track])
        writer.writerow(["track_name", track_name])
        writer.writerow(["bpm", f"{bpm:.6f}"])
        writer.writerow(["note_count", len(notes)])
        writer.writerow(["min_midi", min(n.midi for n in notes)])
        writer.writerow(["max_midi", max(n.midi for n in notes)])
        writer.writerow(["min_rest_ms", f"{min_rest_ms:.3f}"])
        writer.writerow(["source_note_count", stats.source_note_count])
        writer.writerow(["merged_short_rests", stats.merged_short_rests])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prepare sampled-piano audio from a real monophonic MIDI melody track.")
    parser.add_argument("--input-midi", type=Path, required=True)
    parser.add_argument("--track", type=int, required=True, help="zero-based track index to extract")
    parser.add_argument("--name", required=True)
    parser.add_argument("--out-dir", type=Path, default=Path("."))
    parser.add_argument("--bpm", type=float, help="override MIDI tempo")
    parser.add_argument("--soundfont")
    parser.add_argument("--sample-rate", type=int, default=44100)
    parser.add_argument("--gain", type=float, default=0.80)
    parser.add_argument("--release-fade-ms", type=float, default=20.0)
    parser.add_argument(
        "--min-rest-ms",
        type=float,
        default=100.0,
        help="merge shorter gaps into the preceding note; use 0 to preserve all gaps",
    )
    return parser


def main(argv: list[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        tpq, notes, bpm, track_name = read_midi_track(args.input_midi.expanduser(), args.track)
        if args.bpm:
            bpm = args.bpm
        if not notes:
            raise ValueError("selected track has no notes")
        assert_monophonic(notes)
        if min(n.midi for n in notes) < 48 or max(n.midi for n in notes) > 96:
            raise ValueError("selected melody is outside detector range C3-C7")
        min_rest_ticks = int(round(args.min_rest_ms / 1000.0 * (bpm / 60.0) * tpq))
        notes, stats = merge_short_rests(notes, min_rest_ticks)

        melody = to_melody_events(notes, tpq)
        out_dir = args.out_dir.expanduser()
        midi_dir = out_dir / "midi"
        audio_dir = out_dir / "audio"
        manifest_dir = out_dir / "manifests"
        midi_dir.mkdir(parents=True, exist_ok=True)
        audio_dir.mkdir(parents=True, exist_ok=True)
        manifest_dir.mkdir(parents=True, exist_ok=True)

        midi_path = midi_dir / f"{args.name}.mid"
        wav_path = audio_dir / f"{args.name}.wav"
        manifest_path = manifest_dir / f"{args.name}.csv"
        report_path = manifest_dir / f"{args.name}_source.csv"

        gen.write_midi(midi_path, melody, bpm)
        gen.write_manifest(manifest_path, melody, bpm)
        soundfont = gen.find_soundfont(args.soundfont)
        gen.render_isolated_piano_audio(
            melody,
            wav_path,
            bpm,
            soundfont,
            args.sample_rate,
            args.gain,
            args.release_fade_ms,
        )
        write_source_report(report_path, args.input_midi, args.track, track_name, notes, bpm, stats, args.min_rest_ms)

        print("Prepared external melody")
        print(f"  Source:    {args.input_midi}")
        print(f"  Track:     {args.track} ({track_name or 'unnamed'})")
        print(f"  MIDI:      {midi_path}")
        print(f"  WAV:       {wav_path}")
        print(f"  Manifest:  {manifest_path}")
        print(f"  Report:    {report_path}")
        print(f"  BPM:       {bpm:g}")
        print(f"  Notes:     {len(notes)}")
        print(f"  Range:     {gen.midi_name(min(n.midi for n in notes))}-{gen.midi_name(max(n.midi for n in notes))}")
        print(f"  Min rest:  {args.min_rest_ms:g} ms, merged {stats.merged_short_rests} short gap(s)")
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
