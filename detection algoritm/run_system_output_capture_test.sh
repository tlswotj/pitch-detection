#!/usr/bin/env bash
set -u

if [[ $# -lt 2 ]]; then
  echo "Usage: $0 MIDI_FILE WAV_FILE [PIPEWIRE_SINK_TARGET] [DURATION_SECONDS]" >&2
  exit 2
fi

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
midi_file=$1
wav_file=$2
target=${3:-}
duration=${4:-}

cmd=(python3 "$script_dir/realtime_gui.py" --midi "$midi_file" --wav "$wav_file")
if [[ -n "$target" ]]; then
  cmd+=(--target "$target")
fi
if [[ -n "$duration" ]]; then
  cmd+=(--duration "$duration")
fi

exec "${cmd[@]}"
