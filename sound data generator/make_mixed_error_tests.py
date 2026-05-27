#!/usr/bin/env python3
"""Generate mixed pitch/rhythm/silence error tests for piano and recorder."""

from __future__ import annotations

import argparse
import array
import csv
import random
import sys
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path

import generate_dataset as gen
from make_rhythm_error_tests import SourceSpec, default_sources, observable_boundaries, read_manifest


@dataclass(frozen=True)
class RenderedNote:
    params: wave._wave_params
    samples: array.array


class CachedIsolatedRenderer:
    def __init__(self, soundfont: Path, sample_rate: int, gain: float, release_fade_ms: float) -> None:
        self.soundfont = soundfont
        self.sample_rate = sample_rate
        self.gain = gain
        self.release_fade_ms = release_fade_ms
        self.cache: dict[tuple[int, int, int, int, int], RenderedNote] = {}
        self.temp = tempfile.TemporaryDirectory(prefix="mixed_notes_")
        self.temp_dir = Path(self.temp.name)

    def close(self) -> None:
        self.temp.cleanup()

    def render_note(self, midi: int, duration_beats: float, bpm: float, velocity: int, program: int) -> RenderedNote:
        key = (program, midi, round(duration_beats * 10000), round(bpm * 1000), velocity)
        cached = self.cache.get(key)
        if cached is not None:
            return cached

        single_midi = self.temp_dir / f"note_{len(self.cache):05d}.mid"
        single_wav = self.temp_dir / f"note_{len(self.cache):05d}.wav"
        event = gen.MelodyEvent(0, "note", 0.0, duration_beats, midi, velocity)
        gen.write_midi(single_midi, [event], bpm, program=program)
        gen.render_with_fluidsynth(single_midi, single_wav, self.soundfont, self.sample_rate, self.gain)
        params, samples = gen.read_int16_wav(single_wav)
        rendered = RenderedNote(params, samples)
        self.cache[key] = rendered
        return rendered

    def render(self, melody: list[gen.MelodyEvent], wav_path: Path, bpm: float, program: int) -> None:
        sec_per_beat = 60.0 / bpm
        total_seconds = max((event.start_beat + event.duration_beats) * sec_per_beat for event in melody)
        first_params: wave._wave_params | None = None
        final: array.array | None = None

        for event in melody:
            if event.kind == "rest":
                continue
            assert event.midi is not None
            rendered = self.render_note(event.midi, event.duration_beats, bpm, event.velocity, program)
            params = rendered.params
            note_samples = rendered.samples
            if first_params is None:
                first_params = params
                total_frames = int(round((total_seconds + 0.05) * params.framerate))
                final = array.array("h", [0]) * (total_frames * params.nchannels)
            assert first_params is not None and final is not None
            if params.nchannels != first_params.nchannels or params.framerate != first_params.framerate:
                raise ValueError("FluidSynth rendered inconsistent WAV parameters")

            start_frame = int(round(event.start_beat * sec_per_beat * params.framerate))
            copy_frames = int(round(event.duration_beats * sec_per_beat * params.framerate))
            available_frames = len(note_samples) // params.nchannels
            copy_frames = min(copy_frames, available_frames, (len(final) // params.nchannels) - start_frame)
            fade_frames = min(copy_frames, int(round(self.release_fade_ms / 1000.0 * params.framerate)))
            for frame in range(copy_frames):
                fade = 1.0
                if fade_frames > 0 and frame >= copy_frames - fade_frames:
                    fade = (copy_frames - frame) / fade_frames
                for ch in range(params.nchannels):
                    src = note_samples[frame * params.nchannels + ch]
                    dst = (start_frame + frame) * params.nchannels + ch
                    mixed = final[dst] + int(round(src * fade))
                    final[dst] = max(-32768, min(32767, mixed))

        if first_params is None or final is None:
            raise ValueError("melody contains no notes")
        gen.write_int16_wav(wav_path, first_params, final)


def recompute(events: list[gen.MelodyEvent]) -> list[gen.MelodyEvent]:
    beat = 0.0
    out: list[gen.MelodyEvent] = []
    for i, event in enumerate(events):
        out.append(gen.MelodyEvent(i, event.kind, beat, event.duration_beats, event.midi, event.velocity))
        beat += event.duration_beats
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


def target_with_inserted_rests(melody: list[gen.MelodyEvent], rest_after_positions: list[int], rest_beats: float) -> list[gen.MelodyEvent]:
    positions = set(rest_after_positions)
    out: list[gen.MelodyEvent] = []
    for pos, event in enumerate(melody):
        out.append(event)
        if pos in positions:
            out.append(gen.MelodyEvent(-1, "rest", 0.0, rest_beats, None, 0))
    return recompute(out)


def note_positions(melody: list[gen.MelodyEvent], min_beats: float = 0.45) -> list[int]:
    return [i for i, event in enumerate(melody) if event.kind == "note" and event.midi is not None and event.duration_beats >= min_beats]


def boundaries_by_position(melody: list[gen.MelodyEvent], bpm: float) -> list[int]:
    return [b.prev_pos for b in observable_boundaries(melody, bpm, min_duration_beats=0.45)]


def avoid_near(candidates: list[int], blocked: set[int], rng: random.Random) -> int:
    usable = [c for c in candidates if c not in blocked and c - 1 not in blocked and c + 1 not in blocked]
    if not usable:
        usable = [c for c in candidates if c not in blocked] or candidates
    choice = rng.choice(usable)
    blocked.add(choice)
    return choice


def find_rest_positions(melody: list[gen.MelodyEvent]) -> list[int]:
    return [i for i, event in enumerate(melody) if event.kind == "rest"]


def find_rests_with_duration(melody: list[gen.MelodyEvent], duration_beats: float) -> list[int]:
    return [
        i
        for i, event in enumerate(melody)
        if event.kind == "rest" and abs(event.duration_beats - duration_beats) < 1e-4
    ]


def fill_rest_note(melody: list[gen.MelodyEvent], rest_pos: int) -> int:
    prev_midi = None
    next_midi = None
    for event in reversed(melody[:rest_pos]):
        if event.kind == "note" and event.midi is not None:
            prev_midi = event.midi
            break
    for event in melody[rest_pos + 1 :]:
        if event.kind == "note" and event.midi is not None:
            next_midi = event.midi
            break
    midi = next_midi if next_midi is not None and next_midi != prev_midi else prev_midi
    return midi if midi is not None else gen.parse_note("C4")


def apply_variant(
    target: list[gen.MelodyEvent],
    bpm: float,
    source: SourceSpec,
    variant: int,
    rng: random.Random,
    rest_positions: list[int],
) -> tuple[list[gen.MelodyEvent], list[dict[str, str]]]:
    mutable = [gen.MelodyEvent(e.index, e.kind, e.start_beat, e.duration_beats, e.midi, e.velocity) for e in target]
    blocked: set[int] = set()
    labels: list[dict[str, str]] = []
    sec_per_beat = 60.0 / bpm

    boundary_candidates = boundaries_by_position(target, bpm)
    rhythm_pos = avoid_near(boundary_candidates, blocked, rng)
    rhythm_kind = "late" if variant % 2 else "early"
    amount_beats = [0.25, 0.33, 0.40, 0.50][variant % 4]
    prev = mutable[rhythm_pos]
    nxt = mutable[rhythm_pos + 1]
    available = (nxt.duration_beats if rhythm_kind == "late" else prev.duration_beats) - 0.14
    amount_beats = max(0.16, min(amount_beats, available))
    target_boundary_beat = prev.start_beat + prev.duration_beats
    if rhythm_kind == "late":
        mutable[rhythm_pos] = gen.MelodyEvent(prev.index, prev.kind, prev.start_beat, prev.duration_beats + amount_beats, prev.midi, prev.velocity)
        mutable[rhythm_pos + 1] = gen.MelodyEvent(nxt.index, nxt.kind, nxt.start_beat, nxt.duration_beats - amount_beats, nxt.midi, nxt.velocity)
        perf_boundary_beat = target_boundary_beat + amount_beats
    else:
        mutable[rhythm_pos] = gen.MelodyEvent(prev.index, prev.kind, prev.start_beat, prev.duration_beats - amount_beats, prev.midi, prev.velocity)
        mutable[rhythm_pos + 1] = gen.MelodyEvent(nxt.index, nxt.kind, nxt.start_beat, nxt.duration_beats + amount_beats, nxt.midi, nxt.velocity)
        perf_boundary_beat = target_boundary_beat - amount_beats
    labels.append(
        {
            "test_id": "",
            "source_slug": source.slug,
            "title": source.title,
            "kind": "rhythm",
            "subtype": rhythm_kind,
            "target_pos": str(rhythm_pos),
            "target_note": gen.midi_name(prev.midi or -1),
            "performance_note": gen.midi_name(nxt.midi or -1),
            "start_s": f"{target_boundary_beat * sec_per_beat:.6f}",
            "end_s": f"{target_boundary_beat * sec_per_beat:.6f}",
            "amount_s": f"{amount_beats * sec_per_beat:.6f}",
            "target_boundary_s": f"{target_boundary_beat * sec_per_beat:.6f}",
            "performance_boundary_s": f"{perf_boundary_beat * sec_per_beat:.6f}",
            "actual_silence": "0",
            "description": f"{rhythm_kind} boundary by {amount_beats * sec_per_beat * 1000.0:.0f} ms",
        }
    )

    notes = note_positions(target)
    pitch_pos = avoid_near(notes, blocked, rng)
    event = mutable[pitch_pos]
    assert event.midi is not None
    delta = rng.choice([-2, -1, 1, 2])
    perf_midi = max(48, min(96, event.midi + delta))
    mutable[pitch_pos] = gen.MelodyEvent(event.index, event.kind, event.start_beat, event.duration_beats, perf_midi, event.velocity)
    labels.append(
        {
            "test_id": "",
            "source_slug": source.slug,
            "title": source.title,
            "kind": "pitch",
            "subtype": "wrong_note",
            "target_pos": str(pitch_pos),
            "target_note": gen.midi_name(event.midi),
            "performance_note": gen.midi_name(perf_midi),
            "start_s": f"{event.start_beat * sec_per_beat:.6f}",
            "end_s": f"{(event.start_beat + event.duration_beats) * sec_per_beat:.6f}",
            "amount_s": "0.000000",
            "target_boundary_s": "",
            "performance_boundary_s": "",
            "actual_silence": "0",
            "description": "wrong note",
        }
    )

    missing_pos = avoid_near(notes, blocked, rng)
    missing = mutable[missing_pos]
    assert missing.midi is not None
    mutable[missing_pos] = gen.MelodyEvent(missing.index, "rest", missing.start_beat, missing.duration_beats, None, 0)
    labels.append(
        {
            "test_id": "",
            "source_slug": source.slug,
            "title": source.title,
            "kind": "silence",
            "subtype": "missing_note",
            "target_pos": str(missing_pos),
            "target_note": gen.midi_name(missing.midi),
            "performance_note": "REST",
            "start_s": f"{missing.start_beat * sec_per_beat:.6f}",
            "end_s": f"{(missing.start_beat + missing.duration_beats) * sec_per_beat:.6f}",
            "amount_s": "0.000000",
            "target_boundary_s": "",
            "performance_boundary_s": "",
            "actual_silence": "1",
            "description": "target note is omitted",
        }
    )

    rest_pos = rng.choice(rest_positions)
    rest = mutable[rest_pos]
    fill_midi = fill_rest_note(target, rest_pos)
    mutable[rest_pos] = gen.MelodyEvent(rest.index, "note", rest.start_beat, rest.duration_beats, fill_midi, 92)
    labels.append(
        {
            "test_id": "",
            "source_slug": source.slug,
            "title": source.title,
            "kind": "silence",
            "subtype": "played_in_rest",
            "target_pos": str(rest_pos),
            "target_note": "REST",
            "performance_note": gen.midi_name(fill_midi),
            "start_s": f"{rest.start_beat * sec_per_beat:.6f}",
            "end_s": f"{(rest.start_beat + rest.duration_beats) * sec_per_beat:.6f}",
            "amount_s": "0.000000",
            "target_boundary_s": "",
            "performance_boundary_s": "",
            "actual_silence": "0",
            "description": "target rest is played",
        }
    )
    performance = recompute(mutable)
    for label in labels:
        if label["kind"] == "rhythm":
            continue
        pos = int(label["target_pos"])
        event = performance[pos]
        label["start_s"] = f"{event.start_beat * sec_per_beat:.6f}"
        label["end_s"] = f"{(event.start_beat + event.duration_beats) * sec_per_beat:.6f}"
    return performance, labels


def write_labels(path: Path, rows: list[dict[str, str]]) -> None:
    fields = [
        "test_id",
        "source_slug",
        "title",
        "kind",
        "subtype",
        "target_pos",
        "target_note",
        "performance_note",
        "start_s",
        "end_s",
        "amount_s",
        "target_boundary_s",
        "performance_boundary_s",
        "actual_silence",
        "description",
    ]
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_tests(path: Path, rows: list[dict[str, str]]) -> None:
    fields = [
        "test_id",
        "instrument",
        "preset",
        "program",
        "source_slug",
        "title",
        "target_midi",
        "target_wav",
        "target_manifest",
        "performance_midi",
        "performance_wav",
        "performance_manifest",
        "labels_csv",
    ]
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate mixed pitch/rhythm/silence error tests.")
    parser.add_argument("--out-dir", type=Path, default=Path("."))
    parser.add_argument("--variants-per-song", type=int, default=20)
    parser.add_argument("--instruments", default="piano,recorder")
    parser.add_argument("--insert-rests", type=int, default=4)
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
    instruments = [part.strip() for part in args.instruments.split(",") if part.strip()]
    for instrument in instruments:
        if instrument not in gen.GM_PROGRAMS:
            raise ValueError(f"unknown instrument: {instrument}")

    soundfont = None if args.midi_only else gen.find_soundfont(args.soundfont)
    renderer = None if args.midi_only else CachedIsolatedRenderer(soundfont, args.sample_rate, args.gain, args.release_fade_ms)
    tests: list[dict[str, str]] = []
    all_labels: list[dict[str, str]] = []
    try:
        for source in default_sources(root):
            base_melody, bpm = read_manifest(source.target_manifest)
            rest_positions = choose_even(boundaries_by_position(base_melody, bpm), args.insert_rests)
            target = target_with_inserted_rests(base_melody, rest_positions, args.insert_rest_beats)
            target_rest_positions = find_rests_with_duration(target, args.insert_rest_beats)
            if not target_rest_positions:
                raise ValueError(f"{source.slug}: target has no inserted rests")

            for instrument in instruments:
                program = gen.GM_PROGRAMS[instrument]
                target_id = f"mixed_{instrument}_{source.slug}_target"
                target_midi = root / "midi" / f"{target_id}.mid"
                target_wav = root / "audio" / f"{target_id}.wav"
                target_manifest = root / "manifests" / f"{target_id}.csv"
                gen.write_midi(target_midi, target, bpm, program=program)
                gen.write_manifest(target_manifest, target, bpm)
                if renderer is not None:
                    renderer.render(target, target_wav, bpm, program)

                for variant in range(1, args.variants_per_song + 1):
                    rng = random.Random(f"{source.slug}:{instrument}:{variant}")
                    test_id = f"mixed_{instrument}_{source.slug}_{variant:02d}"
                    performance, labels = apply_variant(target, bpm, source, variant, rng, target_rest_positions)
                    for label in labels:
                        label["test_id"] = test_id
                    all_labels.extend(labels)

                    perf_midi = root / "midi" / f"{test_id}.mid"
                    perf_wav = root / "audio" / f"{test_id}.wav"
                    perf_manifest = root / "manifests" / f"{test_id}.csv"
                    labels_csv = root / "manifests" / f"{test_id}_labels.csv"
                    gen.write_midi(perf_midi, performance, bpm, program=program)
                    gen.write_manifest(perf_manifest, performance, bpm)
                    write_labels(labels_csv, labels)
                    if renderer is not None:
                        renderer.render(performance, perf_wav, bpm, program)
                    tests.append(
                        {
                            "test_id": test_id,
                            "instrument": instrument,
                            "preset": "recorder" if instrument == "recorder" else "piano",
                            "program": str(program),
                            "source_slug": source.slug,
                            "title": source.title,
                            "target_midi": str(target_midi.relative_to(root)),
                            "target_wav": "" if args.midi_only else str(target_wav.relative_to(root)),
                            "target_manifest": str(target_manifest.relative_to(root)),
                            "performance_midi": str(perf_midi.relative_to(root)),
                            "performance_wav": "" if args.midi_only else str(perf_wav.relative_to(root)),
                            "performance_manifest": str(perf_manifest.relative_to(root)),
                            "labels_csv": str(labels_csv.relative_to(root)),
                        }
                    )
    finally:
        if renderer is not None:
            renderer.close()

    write_tests(root / "manifests" / "mixed_error_tests.csv", tests)
    write_labels(root / "manifests" / "mixed_error_all_labels.csv", all_labels)
    print("Generated mixed error tests")
    print(f"  Instruments: {', '.join(instruments)}")
    print(f"  Tests:       {len(tests)}")
    print(f"  Labels:      {len(all_labels)}")
    print(f"  Manifest:    {root / 'manifests' / 'mixed_error_tests.csv'}")
    if soundfont:
        print(f"  SoundFont:   {soundfont}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
