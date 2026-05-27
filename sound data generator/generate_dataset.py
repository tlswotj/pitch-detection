#!/usr/bin/env python3
"""Generate monophonic piano MIDI/WAV data for pitch detection tests."""

from __future__ import annotations

import argparse
import array
import csv
import random
import shutil
import subprocess
import sys
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path


TICKS_PER_QUARTER = 480
DEFAULT_SOUNDFONTS = (
    Path("/usr/share/sounds/sf2/default-GM.sf2"),
    Path("/usr/share/sounds/sf2/FluidR3_GM.sf2"),
    Path("/usr/share/sounds/sf3/default-GM.sf3"),
)
NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
GM_PROGRAMS = {
    "piano": 0,
    "recorder": 74,
}


@dataclass(frozen=True)
class MelodyEvent:
    index: int
    kind: str
    start_beat: float
    duration_beats: float
    midi: int | None
    velocity: int


def parse_note(text: str) -> int:
    if len(text) < 2:
        raise argparse.ArgumentTypeError(f"bad note name: {text}")

    name = text[0].upper()
    semitone_by_name = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
    if name not in semitone_by_name:
        raise argparse.ArgumentTypeError(f"bad note name: {text}")

    pos = 1
    semitone = semitone_by_name[name]
    if pos < len(text) and text[pos] in {"#", "b"}:
        semitone += 1 if text[pos] == "#" else -1
        pos += 1
    try:
        octave = int(text[pos:])
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"bad note octave: {text}") from exc

    return (octave + 1) * 12 + (semitone % 12)


def midi_name(midi: int) -> str:
    return f"{NOTE_NAMES[midi % 12]}{midi // 12 - 1}"


def midi_frequency(midi: int) -> float:
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def write_u16_be(value: int) -> bytes:
    return value.to_bytes(2, "big")


def write_u32_be(value: int) -> bytes:
    return value.to_bytes(4, "big")


def var_len(value: int) -> bytes:
    if value < 0:
        raise ValueError("negative MIDI delta")
    encoded = [value & 0x7F]
    value >>= 7
    while value:
        encoded.append(0x80 | (value & 0x7F))
        value >>= 7
    return bytes(reversed(encoded))


def generate_melody(
    events: int,
    min_midi: int,
    max_midi: int,
    rest_probability: float,
    seed: int,
) -> list[MelodyEvent]:
    rng = random.Random(seed)
    durations = (0.25, 0.5, 0.75, 1.0, 1.5, 2.0)
    duration_weights = (1, 5, 2, 5, 2, 1)

    melody: list[MelodyEvent] = []
    beat = 0.0
    last_was_rest = False
    for index in range(events):
        duration = rng.choices(durations, weights=duration_weights, k=1)[0]
        is_rest = rng.random() < rest_probability
        if index == 0 or last_was_rest:
            is_rest = False

        if is_rest:
            melody.append(MelodyEvent(index, "rest", beat, duration, None, 0))
        else:
            midi = rng.randint(min_midi, max_midi)
            velocity = rng.randint(72, 112)
            melody.append(MelodyEvent(index, "note", beat, duration, midi, velocity))

        beat += duration
        last_was_rest = is_rest

    return melody


def write_midi(path: Path, melody: list[MelodyEvent], bpm: float, program: int = 0) -> None:
    if not 0 <= program <= 127:
        raise ValueError("MIDI program must be between 0 and 127")
    track = bytearray()

    microseconds_per_quarter = round(60_000_000 / bpm)
    track += var_len(0)
    track += b"\xff\x51\x03"
    track += microseconds_per_quarter.to_bytes(3, "big")

    track += var_len(0)
    track += bytes((0xC0, program))

    pending_ticks = 0
    for event in melody:
        ticks = round(event.duration_beats * TICKS_PER_QUARTER)
        if event.kind == "rest":
            pending_ticks += ticks
            continue

        assert event.midi is not None
        track += var_len(pending_ticks)
        track += bytes((0x90, event.midi, event.velocity))
        pending_ticks = 0

        track += var_len(ticks)
        track += bytes((0x80, event.midi, 0))

    track += var_len(pending_ticks)
    track += b"\xff\x2f\x00"

    data = bytearray()
    data += b"MThd"
    data += write_u32_be(6)
    data += write_u16_be(0)
    data += write_u16_be(1)
    data += write_u16_be(TICKS_PER_QUARTER)
    data += b"MTrk"
    data += write_u32_be(len(track))
    data += track
    path.write_bytes(data)


def write_manifest(path: Path, melody: list[MelodyEvent], bpm: float) -> None:
    sec_per_beat = 60.0 / bpm
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "index",
                "type",
                "start_beat",
                "duration_beats",
                "start_s",
                "duration_s",
                "midi",
                "note",
                "frequency_hz",
                "velocity",
            ]
        )
        for event in melody:
            start_s = event.start_beat * sec_per_beat
            duration_s = event.duration_beats * sec_per_beat
            if event.kind == "rest":
                writer.writerow(
                    [
                        event.index,
                        "rest",
                        f"{event.start_beat:.6f}",
                        f"{event.duration_beats:.6f}",
                        f"{start_s:.6f}",
                        f"{duration_s:.6f}",
                        -1,
                        "REST",
                        "0.000000",
                        0,
                    ]
                )
            else:
                assert event.midi is not None
                writer.writerow(
                    [
                        event.index,
                        "note",
                        f"{event.start_beat:.6f}",
                        f"{event.duration_beats:.6f}",
                        f"{start_s:.6f}",
                        f"{duration_s:.6f}",
                        event.midi,
                        midi_name(event.midi),
                        f"{midi_frequency(event.midi):.6f}",
                        event.velocity,
                    ]
                )


def find_soundfont(given: str | None) -> Path:
    if given:
        path = Path(given).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"soundfont not found: {path}")
        return path

    for path in DEFAULT_SOUNDFONTS:
        if path.exists():
            return path
    raise FileNotFoundError(
        "No default GM soundfont found. Install fluid-soundfont-gm or pass --soundfont."
    )


def render_with_fluidsynth(
    midi_path: Path,
    wav_path: Path,
    soundfont: Path,
    sample_rate: int,
    gain: float,
) -> None:
    fluidsynth = shutil.which("fluidsynth")
    if not fluidsynth:
        raise FileNotFoundError("fluidsynth command not found")

    cmd = [
        fluidsynth,
        "-ni",
        "-q",
        "-o",
        "synth.reverb.active=no",
        "-o",
        "synth.chorus.active=no",
        "-o",
        "synth.audio-channels=1",
        "-o",
        "audio.file.format=s16",
        "-o",
        "audio.file.type=wav",
        "-g",
        f"{gain:.3f}",
        "-F",
        str(wav_path),
        "-r",
        str(sample_rate),
        str(soundfont),
        str(midi_path),
    ]
    subprocess.run(cmd, check=True)


def read_int16_wav(path: Path) -> tuple[wave._wave_params, array.array]:
    with wave.open(str(path), "rb") as wav:
        params = wav.getparams()
        if params.sampwidth != 2:
            raise ValueError(f"expected 16-bit WAV from FluidSynth, got {params.sampwidth * 8} bits")
        frames = wav.readframes(params.nframes)
    samples = array.array("h")
    samples.frombytes(frames)
    if sys.byteorder != "little":
        samples.byteswap()
    return params, samples


def write_int16_wav(path: Path, params: wave._wave_params, samples: array.array) -> None:
    out = array.array("h", samples)
    if sys.byteorder != "little":
        out.byteswap()
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(params.nchannels)
        wav.setsampwidth(params.sampwidth)
        wav.setframerate(params.framerate)
        wav.writeframes(out.tobytes())


def render_isolated_piano_audio(
    melody: list[MelodyEvent],
    wav_path: Path,
    bpm: float,
    soundfont: Path,
    sample_rate: int,
    gain: float,
    release_fade_ms: float,
    program: int = 0,
) -> None:
    """Render each note separately, then place only its note interval into the final WAV.

    FluidSynth's piano release tails can overlap the next note even when the MIDI is
    monophonic. For this dataset we need the audio to be monophonic too, so the
    generated WAV keeps sampled piano attacks/sustains but cuts each note at its
    MIDI end with a short fade.
    """

    sec_per_beat = 60.0 / bpm
    total_seconds = 0.0
    for event in melody:
        total_seconds = max(total_seconds, (event.start_beat + event.duration_beats) * sec_per_beat)

    first_params: wave._wave_params | None = None
    final: array.array | None = None

    with tempfile.TemporaryDirectory(prefix="piano_notes_") as tmp_name:
        tmp_dir = Path(tmp_name)
        for event in melody:
            if event.kind == "rest":
                continue
            assert event.midi is not None

            single_midi = tmp_dir / f"note_{event.index:04d}.mid"
            single_wav = tmp_dir / f"note_{event.index:04d}.wav"
            single_event = [
                MelodyEvent(
                    index=0,
                    kind="note",
                    start_beat=0.0,
                    duration_beats=event.duration_beats,
                    midi=event.midi,
                    velocity=event.velocity,
                )
            ]
            write_midi(single_midi, single_event, bpm, program=program)
            render_with_fluidsynth(single_midi, single_wav, soundfont, sample_rate, gain)
            params, note_samples = read_int16_wav(single_wav)

            if first_params is None:
                first_params = params
                total_frames = int(round((total_seconds + 0.05) * params.framerate))
                final = array.array("h", [0]) * (total_frames * params.nchannels)
            assert final is not None
            assert first_params is not None
            if params.nchannels != first_params.nchannels or params.framerate != first_params.framerate:
                raise ValueError("FluidSynth rendered inconsistent WAV parameters")

            start_frame = int(round(event.start_beat * sec_per_beat * params.framerate))
            copy_frames = int(round(event.duration_beats * sec_per_beat * params.framerate))
            available_frames = len(note_samples) // params.nchannels
            copy_frames = min(copy_frames, available_frames, (len(final) // params.nchannels) - start_frame)
            fade_frames = min(copy_frames, int(round(release_fade_ms / 1000.0 * params.framerate)))

            for frame in range(copy_frames):
                fade = 1.0
                if fade_frames > 0 and frame >= copy_frames - fade_frames:
                    fade = (copy_frames - frame) / fade_frames
                for ch in range(params.nchannels):
                    src = note_samples[frame * params.nchannels + ch]
                    dst_index = (start_frame + frame) * params.nchannels + ch
                    mixed = final[dst_index] + int(round(src * fade))
                    final[dst_index] = max(-32768, min(32767, mixed))

    if first_params is None or final is None:
        raise ValueError("melody contains no notes to render")
    write_int16_wav(wav_path, first_params, final)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate monophonic MIDI plus sampled-piano WAV files."
    )
    parser.add_argument("--name", default="sample", help="output base name")
    parser.add_argument("--events", "--notes", type=int, default=32, help="note/rest events")
    parser.add_argument("--bpm", type=float, default=100.0, help="tempo")
    parser.add_argument("--seed", type=int, default=1, help="random seed")
    parser.add_argument("--min-note", type=parse_note, default=parse_note("C3"))
    parser.add_argument("--max-note", type=parse_note, default=parse_note("C7"))
    parser.add_argument("--rest-prob", type=float, default=0.20, help="rest probability")
    parser.add_argument("--sample-rate", type=int, default=44100)
    parser.add_argument("--soundfont", help="SF2/SF3 file. Defaults to system GM soundfont.")
    parser.add_argument("--instrument", choices=sorted(GM_PROGRAMS), default="piano")
    parser.add_argument("--program", type=int, help="override zero-based GM program number")
    parser.add_argument("--gain", type=float, default=0.80, help="FluidSynth output gain")
    parser.add_argument(
        "--render-mode",
        choices=("isolated", "full"),
        default="isolated",
        help="isolated removes release overlap between notes; full renders the MIDI directly",
    )
    parser.add_argument("--release-fade-ms", type=float, default=20.0)
    parser.add_argument("--out-dir", type=Path, default=Path("."))
    parser.add_argument("--midi-only", action="store_true", help="skip WAV rendering")
    return parser


def validate_args(args: argparse.Namespace) -> None:
    if args.events <= 0:
        raise ValueError("--events must be positive")
    if args.bpm <= 0:
        raise ValueError("--bpm must be positive")
    if not (0.0 <= args.rest_prob <= 1.0):
        raise ValueError("--rest-prob must be between 0.0 and 1.0")
    if args.min_note < 0 or args.max_note > 127 or args.min_note > args.max_note:
        raise ValueError("invalid MIDI note range")
    if args.sample_rate < 8000:
        raise ValueError("--sample-rate is too low")


def main(argv: list[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        validate_args(args)

        out_dir = args.out_dir.expanduser()
        midi_dir = out_dir / "midi"
        audio_dir = out_dir / "audio"
        manifest_dir = out_dir / "manifests"
        midi_dir.mkdir(parents=True, exist_ok=True)
        audio_dir.mkdir(parents=True, exist_ok=True)
        manifest_dir.mkdir(parents=True, exist_ok=True)

        melody = generate_melody(
            events=args.events,
            min_midi=args.min_note,
            max_midi=args.max_note,
            rest_probability=args.rest_prob,
            seed=args.seed,
        )

        midi_path = midi_dir / f"{args.name}.mid"
        wav_path = audio_dir / f"{args.name}.wav"
        manifest_path = manifest_dir / f"{args.name}.csv"

        program = args.program if args.program is not None else GM_PROGRAMS[args.instrument]
        write_midi(midi_path, melody, args.bpm, program=program)
        write_manifest(manifest_path, melody, args.bpm)

        soundfont = None
        if not args.midi_only:
            soundfont = find_soundfont(args.soundfont)
            if args.render_mode == "isolated":
                render_isolated_piano_audio(
                    melody,
                    wav_path,
                    args.bpm,
                    soundfont,
                    args.sample_rate,
                    args.gain,
                    args.release_fade_ms,
                    program=program,
                )
            else:
                render_with_fluidsynth(midi_path, wav_path, soundfont, args.sample_rate, args.gain)

        print("Generated dataset")
        print(f"  MIDI:      {midi_path}")
        if args.midi_only:
            print("  WAV:       skipped (--midi-only)")
        else:
            print(f"  WAV:       {wav_path}")
            print(f"  SoundFont: {soundfont}")
            print(f"  Render:    {args.render_mode}")
            print(f"  Program:   {program} ({args.instrument})")
        print(f"  Manifest:  {manifest_path}")
        print(f"  BPM:       {args.bpm:g}")
        print(f"  Range:     {midi_name(args.min_note)}-{midi_name(args.max_note)}")
        print(f"  Events:    {len(melody)}")
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
