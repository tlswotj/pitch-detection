# Sound Data Generator

Monophonic piano dataset generator for pitch-detection tests.

It creates:

- `midi/<name>.mid`
- `audio/<name>.wav`
- `manifests/<name>.csv`

The generated MIDI contains one note at a time, no chords, random rests, and notes in the configured range.
The WAV file is rendered with FluidSynth and a GM piano SoundFont, so it uses sampled piano sound instead of a hand-written harmonic synth.
By default, each note is rendered separately and only its MIDI note interval is placed into the final WAV. This keeps the audio monophonic and prevents release tails from overlapping the next note.

## Check

```bash
make
```

## Example

```bash
python3 generate_dataset.py --name example --events 40 --bpm 100 --seed 7 --out-dir .
```

## Useful Options

```bash
python3 generate_dataset.py \
  --name test_c3_c7 \
  --events 64 \
  --bpm 120 \
  --min-note C3 \
  --max-note C7 \
  --rest-prob 0.25 \
  --seed 42 \
  --out-dir .
```

Use `--render-mode full` if you want FluidSynth to render the MIDI directly, including natural release tails.
