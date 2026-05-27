#!/usr/bin/env python3
"""Create noisy-WAV variants of the existing audio test manifests."""

from __future__ import annotations

import argparse
import csv
import hashlib
import math
import sys
import wave
from pathlib import Path

import numpy as np

WAV_FIELDS_BY_MANIFEST = {
    "mixed_error_tests.csv": ("target_wav", "performance_wav"),
    "rhythm_error_tests.csv": ("target_wav", "performance_wav"),
    "silence_error_tests.csv": ("target_wav", "performance_wav"),
    "childrens_song_error_tests.csv": ("wrong_wav",),
}


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(newline="") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames or []), list(reader)


def write_csv(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def read_wav(path: Path) -> tuple[wave._wave_params, np.ndarray]:
    with wave.open(str(path), "rb") as wav:
        params = wav.getparams()
        if params.sampwidth != 2:
            raise ValueError(f"expected 16-bit WAV: {path}")
        frames = wav.readframes(params.nframes)
    samples = np.frombuffer(frames, dtype="<i2").astype(np.int16, copy=True)
    return params, samples


def write_wav(path: Path, params: wave._wave_params, samples: np.ndarray) -> None:
    out = samples.astype("<i2", copy=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(params.nchannels)
        wav.setsampwidth(params.sampwidth)
        wav.setframerate(params.framerate)
        wav.writeframes(out.tobytes())


def rms(values: list[float]) -> float:
    if not values:
        return 0.0
    return math.sqrt(sum(v * v for v in values) / len(values))


def active_rms(samples: np.ndarray, channels: int, block_frames: int = 2048) -> float:
    mono = samples.astype(np.float64).reshape(-1, channels).mean(axis=1) / 32768.0
    usable_frames = (len(mono) // block_frames) * block_frames
    if usable_frames:
        blocks = mono[:usable_frames].reshape(-1, block_frames)
        block_rms = np.sqrt(np.mean(blocks * blocks, axis=1))
        active = blocks[block_rms > 0.003].reshape(-1)
        if active.size:
            return float(np.sqrt(np.mean(active * active)))
    return float(np.sqrt(np.mean(mono * mono))) if mono.size else 0.0


def voice_like_noise(frame_count: int, sample_rate: int, seed: str) -> np.ndarray:
    seed_int = int.from_bytes(hashlib.sha256(seed.encode()).digest()[:8], "little") & 0x7FFFFFFF
    rng = np.random.default_rng(seed_int)
    t = np.arange(frame_count, dtype=np.float64) / sample_rate
    f0 = rng.uniform(125.0, 210.0)
    phases = rng.uniform(0.0, 2.0 * np.pi, size=10)
    vibrato = 1.0 + 0.018 * np.sin(2.0 * np.pi * 5.1 * t + phases[1])
    noise = np.zeros(frame_count, dtype=np.float64)
    for h in range(1, 7):
        phase = 2.0 * np.pi * (f0 * h) * np.cumsum(vibrato) / sample_rate + phases[h]
        noise += (0.42 / h) * np.sin(phase)
    for j, formant in enumerate(rng.uniform([520.0, 1180.0, 2250.0], [760.0, 1700.0, 3100.0])):
        noise += 0.12 * np.sin(2.0 * np.pi * formant * t + phases[6 + j])
    breath = rng.normal(0.0, 1.0, size=frame_count)
    kernel = np.ones(96, dtype=np.float64) / 96.0
    breath = np.convolve(breath, kernel, mode="same")
    syllable = 0.55 + 0.45 * np.sin(2.0 * np.pi * 2.3 * t + phases[0])
    noise = (noise + 0.80 * breath) * syllable
    current = float(np.sqrt(np.mean(noise * noise))) if noise.size else 0.0
    if current > 0.0:
        noise /= current
    return noise


def add_noise(in_path: Path, out_path: Path, snr_db: float, max_noise_rms: float, seed: str) -> dict[str, str]:
    params, samples = read_wav(in_path)
    signal_rms = active_rms(samples, params.nchannels)
    desired_noise_rms = signal_rms / (10.0 ** (snr_db / 20.0))
    noise_rms = min(desired_noise_rms, max_noise_rms)
    frame_count = len(samples) // params.nchannels
    noise = voice_like_noise(frame_count, params.framerate, seed)
    shaped = np.rint(noise * noise_rms * 32768.0).astype(np.int32)
    out_2d = samples.astype(np.int32).reshape(-1, params.nchannels)
    mixed = np.clip(out_2d + shaped[:, None], -32768, 32767).astype(np.int16)
    out = mixed.reshape(-1)
    write_wav(out_path, params, out)
    return {
        "input_wav": str(in_path),
        "output_wav": str(out_path),
        "signal_rms": f"{signal_rms:.8f}",
        "noise_rms": f"{noise_rms:.8f}",
        "snr_db": f"{snr_db:.2f}",
    }


def describe_existing_noise(in_path: Path, out_path: Path, snr_db: float, max_noise_rms: float) -> dict[str, str]:
    params, samples = read_wav(in_path)
    signal_rms = active_rms(samples, params.nchannels)
    desired_noise_rms = signal_rms / (10.0 ** (snr_db / 20.0))
    noise_rms = min(desired_noise_rms, max_noise_rms)
    return {
        "input_wav": str(in_path),
        "output_wav": str(out_path),
        "signal_rms": f"{signal_rms:.8f}",
        "noise_rms": f"{noise_rms:.8f}",
        "snr_db": f"{snr_db:.2f}",
    }


def resolve(root: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else root / path


def noisy_relative_path(path: Path, root: Path, noisy_dir: Path, suffix: str) -> Path:
    rel = path.relative_to(root)
    return noisy_dir / rel.parent.name / f"{rel.stem}_{suffix}{rel.suffix}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Add weak deterministic voice-like noise to test WAVs.")
    parser.add_argument("--out-dir", type=Path, default=Path("."))
    parser.add_argument("--snr-db", type=float, default=32.0)
    parser.add_argument("--max-noise-rms", type=float, default=0.0012)
    parser.add_argument("--suffix", default="noisy_snr32")
    parser.add_argument("--manifest-suffix", default="noisy_snr32")
    parser.add_argument("--skip-unreferenced-audio", action="store_true")
    parser.add_argument("--force", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    root = args.out_dir.expanduser().resolve()
    manifests_dir = root / "manifests"
    noisy_root = root / "audio_noisy" / args.manifest_suffix
    created: dict[Path, tuple[Path, dict[str, str]]] = {}
    noise_rows: list[dict[str, str]] = []
    rewritten = 0

    for manifest_name, wav_fields in WAV_FIELDS_BY_MANIFEST.items():
        manifest_path = manifests_dir / manifest_name
        if not manifest_path.exists():
            continue
        fields, rows = read_csv(manifest_path)
        for row in rows:
            for field in wav_fields:
                value = row.get(field, "")
                if not value:
                    continue
                src = resolve(root, value).resolve()
                if src not in created:
                    dst = noisy_relative_path(src, root, noisy_root, args.suffix)
                    if dst.exists() and not args.force:
                        info = describe_existing_noise(src, dst, args.snr_db, args.max_noise_rms)
                    else:
                        info = add_noise(src, dst, args.snr_db, args.max_noise_rms, seed=str(src))
                    created[src] = (dst, info)
                    noise_rows.append(info)
                row[field] = str(created[src][0].relative_to(root))
        out_manifest = manifests_dir / f"{Path(manifest_name).stem}_{args.manifest_suffix}.csv"
        write_csv(out_manifest, fields, rows)
        rewritten += 1

    if not args.skip_unreferenced_audio:
        for src in sorted((root / "audio").glob("*.wav")):
            src = src.resolve()
            if src in created:
                continue
            dst = noisy_relative_path(src, root, noisy_root, args.suffix)
            if dst.exists() and not args.force:
                info = describe_existing_noise(src, dst, args.snr_db, args.max_noise_rms)
            else:
                info = add_noise(src, dst, args.snr_db, args.max_noise_rms, seed=str(src))
            created[src] = (dst, info)
            noise_rows.append(info)

    if not rewritten:
        raise RuntimeError(f"no known test manifests found in {manifests_dir}")

    noise_manifest = manifests_dir / f"noisy_audio_files_{args.manifest_suffix}.csv"
    write_csv(noise_manifest, ["input_wav", "output_wav", "signal_rms", "noise_rms", "snr_db"], noise_rows)
    print("Generated noisy audio tests")
    print(f"  Manifest sets: {rewritten}")
    print(f"  WAV files:      {len(noise_rows)}")
    print(f"  SNR:            {args.snr_db:.1f} dB")
    print(f"  Max noise RMS:  {args.max_noise_rms:.4f}")
    print(f"  Noise manifest: {noise_manifest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
