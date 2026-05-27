# Detection Algorithm

C++ realtime-style monophonic piano pitch detector for C3-C7.

The main validation path reads a MIDI file plus a WAV file, processes the audio with a frame size under 100 ms, and compares each detected pitch/rest against the MIDI timeline. It also has an ALSA live-input mode for microphone capture.

## Build

```bash
make
```

## Evaluate Generated Data

```bash
./pitch_detector \
  --midi "../sound data generator/midi/piano_smoke.mid" \
  --wav "../sound data generator/audio/piano_smoke.wav" \
  --csv-out results.csv
```

Useful options:

```bash
--bpm 120              # override MIDI tempo if needed
--frame-ms 60          # default latency window, must be <=100
--hop-ms 20            # output update interval
--rms-threshold 0.0010 # rest/silence threshold
--no-alignment-assist  # disable MIDI-aware rest-tail handling
--target-note-assist   # optional, can hide near-note mistakes; off by default
--no-visual            # only print summary
```

Default MIDI alignment assist is limited to rest-tail handling. It does not snap the detected pitch to the expected MIDI note, because that could hide semitone or whole-tone mistakes.

## Live Microphone Mode

```bash
./pitch_detector \
  --midi "../sound data generator/midi/piano_smoke.mid" \
  --live \
  --device default \
  --bpm 100
```

Live mode starts the MIDI timeline when capture starts.
