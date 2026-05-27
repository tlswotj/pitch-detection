# Pitch Detection Dataset and Detector

Monophonic pitch, rhythm, rest/silence, and wrong-note detection experiments for piano and recorder.

The detector is a C++17 DSP implementation. It combines RMS/rest gating, YIN-style pitch estimation, Goertzel harmonic scoring, octave correction, and instrument presets. The Python scripts generate MIDI/manifests, render sampled instrument audio through FluidSynth, create mixed error datasets, add weak voice-like background noise, and evaluate the detector.

## Layout

- `sound data generator/`: MIDI, manifest, and dataset generation scripts.
- `detection algoritm/`: C++ detector, realtime GUI wrapper, and evaluation scripts.
- `AGENT_NOTES.md`: chronological work log, commands, and verified results.

Generated WAV audio is intentionally ignored because the clean and noisy datasets are several GB. Regenerate it locally with the scripts under `sound data generator/`.

## Build

```bash
cd "detection algoritm"
make
```

## Generate Mixed Error Data

```bash
cd "sound data generator"
python3 make_mixed_error_tests.py --out-dir . --variants-per-song 20 --instruments piano,recorder
python3 make_noisy_audio_tests.py --out-dir . --snr-db 32 --max-noise-rms 0.0012
```

## Evaluate

```bash
cd "detection algoritm"
python3 run_mixed_error_tests.py --manifest mixed_error_tests_noisy_snr32.csv --instrument piano --out-dir mixed_test_results_piano_noisy_snr32_gate
python3 run_mixed_error_tests.py --manifest mixed_error_tests_noisy_snr32.csv --instrument recorder --out-dir mixed_test_results_recorder_noisy_snr32_gate
python3 run_rhythm_error_tests.py --manifest rhythm_error_tests_noisy_snr32.csv --out-dir rhythm_test_results_noisy_snr32_gate
python3 run_silence_error_tests.py --manifest silence_error_tests_noisy_snr32.csv --out-dir silence_test_results_noisy_snr32_gate
```

Latest verified noisy mixed results:

| Instrument | Pitch accuracy | Rhythm accuracy | Silence accuracy |
| --- | ---: | ---: | ---: |
| Piano | 0.995328 | 0.976860 | 1.000000 |
| Recorder | 0.990347 | 0.979752 | 1.000000 |
