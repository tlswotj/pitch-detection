#!/usr/bin/env python3
"""Visible GUI wrapper for system-output realtime pitch detection tests."""

from __future__ import annotations

import argparse
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from tkinter import BOTH, END, LEFT, RIGHT, X, Canvas, Label, StringVar, Tk
from tkinter.scrolledtext import ScrolledText


LINE_RE = re.compile(
    r"^\s*([0-9.]+)s\s+\|\s+target\s+(\S+)\s+\|\s+detect\s+(\S+)\s+\|\s+"
    r"(OK|MISS)\s+\|\s+rms\s+([0-9.]+)\s+\|\s+conf\s+([0-9.]+)\s+\|\s+(.*)$"
)
NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
MIN_MIDI = 48
MAX_MIDI = 96


def note_to_midi(note: str) -> int | None:
    if note == "REST":
        return None
    match = re.match(r"^([A-G])(#?)(-?\d+)$", note)
    if not match:
        return None
    base = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[match.group(1)]
    if match.group(2) == "#":
        base += 1
    octave = int(match.group(3))
    return (octave + 1) * 12 + base


def midi_to_note(midi: int) -> str:
    return f"{NOTE_NAMES[midi % 12]}{midi // 12 - 1}"


def default_sink_info() -> tuple[str, str]:
    proc = subprocess.run(
        ["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    node_id = ""
    node_name = ""
    serial = ""
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("* "):
            stripped = stripped[2:].strip()
        if stripped.startswith("object.serial = "):
            serial = stripped.split("=", 1)[1].strip().strip('"')
        if stripped.startswith("node.name = "):
            node_name = stripped.split("=", 1)[1].strip().strip('"')
        if stripped.startswith("id "):
            node_id = stripped.split()[1].rstrip(",")
    target = serial or node_id
    if target and node_name:
        return target, node_name
    raise RuntimeError("could not determine default PipeWire sink target")


def default_sink_target() -> str:
    return default_sink_info()[0]


def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as wav:
        return wav.getnframes() / wav.getframerate()


def build_parser() -> argparse.ArgumentParser:
    script_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Open a visible GUI for system-output pitch detection.")
    parser.add_argument("--midi", type=Path, required=True)
    parser.add_argument("--wav", type=Path, required=True)
    parser.add_argument("--target", help="PipeWire sink target serial/name. Defaults to @DEFAULT_AUDIO_SINK@ object.serial.")
    parser.add_argument("--duration", type=float, help="Capture duration. Defaults to WAV duration + 1.5s.")
    parser.add_argument("--play-delay", type=float, default=0.7)
    parser.add_argument("--sample-rate", type=int, default=44100)
    parser.add_argument("--channels", type=int, default=2, help="PipeWire raw capture channels")
    parser.add_argument("--monitor-node", help="PipeWire sink node.name whose monitor_FL/FR ports will be captured.")
    parser.add_argument("--preset", choices=("piano", "recorder"), default="piano")
    parser.add_argument("--no-auto-start", action="store_true", help="Use fixed play-delay MIDI offset instead of onset lock.")
    parser.add_argument("--start-rms", type=float, default=0.0200, help="RMS threshold for detector auto-start.")
    parser.add_argument("--csv-out", type=Path, default=Path("system_output_gui_results.csv"))
    parser.add_argument("--log-out", type=Path, default=Path("system_output_gui_visualization.log"))
    parser.add_argument("--detector", type=Path, default=script_dir / "pitch_detector")
    parser.add_argument("--title", default="Pitch Detection Realtime Test")
    parser.add_argument("--auto-close-delay", type=float, default=0.0, help="Close GUI this many seconds after detector finishes; 0 keeps it open.")
    return parser


class RealtimeGui:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        default_target, default_monitor_node = default_sink_info()
        self.target = args.target or default_target
        self.monitor_node = args.monitor_node or default_monitor_node
        self.duration = args.duration or (wav_duration(args.wav) + 1.5)
        self.events: queue.Queue[str | None] = queue.Queue()
        self.processes: list[subprocess.Popen] = []
        self.start_time = time.time()
        self.finished = False

        self.root = Tk()
        self.root.title(self.args.title)
        self.root.geometry("1180x760")
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        self.status_var = StringVar(value="starting")
        self.time_var = StringVar(value="0.000s")
        self.target_var = StringVar(value="REST")
        self.detected_var = StringVar(value="REST")
        self.metrics_var = StringVar(value="")
        sync_mode = "fixed offset" if self.args.no_auto_start else f"auto-start rms>={self.args.start_rms:.4f}"
        self.source_var = StringVar(
            value=(
                f"PipeWire speaker monitor {self.monitor_node}:monitor_FL/FR | "
                f"play target {self.target} | preset {self.args.preset} | {sync_mode} | delay {self.args.play_delay:.1f}s"
            )
        )

        Label(self.root, textvariable=self.source_var, anchor="w", font=("Sans", 11)).pack(fill=X, padx=12, pady=(10, 4))

        top = Canvas(self.root, height=130, bg="#181818", highlightthickness=0)
        top.pack(fill=X, padx=12, pady=4)
        self.top_canvas = top
        self.status_text = top.create_text(40, 32, anchor="w", text="starting", fill="#e6e6e6", font=("Sans", 30, "bold"))
        self.time_text = top.create_text(40, 82, anchor="w", text="0.000s", fill="#a0a0a0", font=("Sans", 16))
        self.target_text = top.create_text(460, 38, anchor="w", text="Target: REST", fill="#71a7ff", font=("Sans", 26, "bold"))
        self.detected_text = top.create_text(460, 86, anchor="w", text="Detected: REST", fill="#f5f5f5", font=("Sans", 26, "bold"))
        self.metrics_text = top.create_text(860, 86, anchor="w", text="", fill="#d0d0d0", font=("Sans", 14))

        self.note_canvas = Canvas(self.root, height=170, bg="#ffffff", highlightthickness=1, highlightbackground="#cccccc")
        self.note_canvas.pack(fill=X, padx=12, pady=8)

        self.log = ScrolledText(self.root, height=22, font=("Monospace", 10))
        self.log.pack(fill=BOTH, expand=True, padx=12, pady=(0, 12))

        self.draw_note_bar(None, None, None)

    def draw_note_bar(self, target: int | None, detected: int | None, ok: bool | None) -> None:
        canvas = self.note_canvas
        canvas.delete("all")
        width = max(canvas.winfo_width(), 1000)
        height = 170
        count = MAX_MIDI - MIN_MIDI + 1
        margin = 24
        usable = width - 2 * margin
        step = usable / count
        for midi in range(MIN_MIDI, MAX_MIDI + 1):
            x0 = margin + (midi - MIN_MIDI) * step
            x1 = margin + (midi - MIN_MIDI + 1) * step - 1
            fill = "#f7f7f7" if midi % 12 not in (1, 3, 6, 8, 10) else "#e5e5e5"
            if target == midi:
                fill = "#8db7ff"
            if detected == midi:
                fill = "#4caf50" if ok else "#ff6b6b"
            canvas.create_rectangle(x0, 36, x1, 118, fill=fill, outline="#cccccc")
            if midi % 12 == 0:
                canvas.create_text((x0 + x1) / 2, 132, text=midi_to_note(midi), font=("Sans", 9), fill="#333333")
        canvas.create_text(margin, 18, anchor="w", text="C3-C7 pitch bar: blue=target, green=match, red=detected mismatch", fill="#333333", font=("Sans", 11))

    def append_log(self, line: str) -> None:
        self.log.insert(END, line + "\n")
        self.log.see(END)
        with self.args.log_out.open("a") as f:
            f.write(line + "\n")

    def update_from_line(self, line: str) -> None:
        self.append_log(line)
        match = LINE_RE.match(line)
        if not match:
            return
        t, target, detected, status, rms, conf, _bar = match.groups()
        ok = status == "OK"
        color = "#3fb950" if ok else "#ff5d5d"
        self.status_var.set(status)
        self.time_var.set(f"{t}s")
        self.target_var.set(target)
        self.detected_var.set(detected)
        self.metrics_var.set(f"RMS {rms} | confidence {conf}")
        self.top_canvas.itemconfigure(self.status_text, text=status, fill=color)
        self.top_canvas.itemconfigure(self.time_text, text=f"{t}s")
        self.top_canvas.itemconfigure(self.target_text, text=f"Target: {target}")
        self.top_canvas.itemconfigure(self.detected_text, text=f"Detected: {detected}", fill=color)
        self.top_canvas.itemconfigure(self.metrics_text, text=f"RMS {rms} | confidence {conf}")
        self.draw_note_bar(note_to_midi(target), note_to_midi(detected), ok)

    def wait_for_pipewire_port(self, port: str, list_arg: str, timeout_s: float = 3.0) -> None:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            proc = subprocess.run(["pw-link", list_arg], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
            if any(line.strip() == port for line in proc.stdout.splitlines()):
                return
            time.sleep(0.05)
        raise RuntimeError(f"PipeWire port did not appear: {port}")

    def link_speaker_monitor(self) -> None:
        links = [
            (f"{self.monitor_node}:monitor_FL", "pw-record:input_FL"),
            (f"{self.monitor_node}:monitor_FR", "pw-record:input_FR"),
        ]
        for output_port, input_port in links:
            self.wait_for_pipewire_port(output_port, "-o")
            self.wait_for_pipewire_port(input_port, "-i")
            proc = subprocess.run(["pw-link", output_port, input_port], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
            if proc.returncode != 0 and "File exists" not in proc.stderr:
                raise RuntimeError(f"failed to link {output_port} -> {input_port}: {proc.stderr.strip()}")
            self.append_log(f"[gui] linked speaker monitor {output_port} -> {input_port}")

    def start(self) -> None:
        self.args.log_out.write_text("")
        detector_cmd = [
            str(self.args.detector),
            "--preset",
            self.args.preset,
            "--midi",
            str(self.args.midi),
            "--raw-stdin",
            "--sample-rate",
            str(self.args.sample_rate),
            "--channels",
            str(self.args.channels),
            "--duration",
            f"{self.duration:.3f}",
            "--csv-out",
            str(self.args.csv_out),
            "--print-every-ms",
            "100",
        ]
        if self.args.no_auto_start:
            detector_cmd.extend(["--target-offset", f"{self.args.play_delay:.3f}"])
        else:
            detector_cmd.extend(
                [
                    "--auto-start",
                    "--start-rms",
                    f"{self.args.start_rms:.4f}",
                    "--start-after",
                    f"{max(0.0, self.args.play_delay - 0.050):.3f}",
                ]
            )
        record_cmd = [
            "pw-record",
            "--target",
            "0",
            "--latency",
            "20ms",
            "--rate",
            str(self.args.sample_rate),
            "--channels",
            str(self.args.channels),
            "--format",
            "s16",
            "-",
        ]

        recorder = subprocess.Popen(record_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert recorder.stdout is not None
        detector = subprocess.Popen(
            detector_cmd,
            stdin=recorder.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        recorder.stdout.close()
        self.processes.extend([recorder, detector])
        self.link_speaker_monitor()

        def launch_player() -> None:
            player = subprocess.Popen(["pw-play", "--target", self.target, str(self.args.wav)])
            self.processes.append(player)
            self.append_log(f"[gui] started pw-play pid={player.pid}")

        self.root.after(int(self.args.play_delay * 1000), launch_player)

        def reader() -> None:
            assert detector.stdout is not None
            for line in detector.stdout:
                self.events.put(line.rstrip("\n"))
            self.events.put(None)

        threading.Thread(target=reader, daemon=True).start()
        self.root.after(50, self.poll_events)
        self.root.after(250, lambda: self.note_canvas.bind("<Configure>", lambda _e: self.draw_note_bar(note_to_midi(self.target_var.get()), note_to_midi(self.detected_var.get()), None)))

    def poll_events(self) -> None:
        while True:
            try:
                item = self.events.get_nowait()
            except queue.Empty:
                break
            if item is None:
                self.finished = True
                self.append_log("[gui] detector finished")
                self.top_canvas.itemconfigure(self.status_text, text="finished", fill="#71a7ff")
                if self.args.auto_close_delay > 0:
                    self.root.after(int(self.args.auto_close_delay * 1000), self.close)
                continue
            self.update_from_line(item)
        if not self.finished:
            self.root.after(50, self.poll_events)

    def close(self) -> None:
        for proc in self.processes:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
        self.root.after(250, self.root.destroy)

    def run(self) -> None:
        self.start()
        self.root.mainloop()


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    app = RealtimeGui(args)
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
