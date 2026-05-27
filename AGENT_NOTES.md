# Pitch Detection Workspace Notes

이 파일은 앞으로 pitch detection 작업을 이어갈 때 먼저 읽는 누적 기록 파일이다.
새 작업, 결정, 실행 결과, 검증 내용은 아래 형식에 맞춰 계속 추가한다.

## Workspace

- Root: `/home/shin/Desktop/pitch Detection`
- Task 1: `sound data generator`
- Task 2: `detection algoritm`

## Working Rules

- 작업을 시작할 때 이 파일을 먼저 읽고 현재 맥락을 확인한다.
- 새로 결정한 구조, 명령어, 검증 결과는 아래 `Work Log`에 추가한다.
- 실제 파일 상태와 실행 결과가 중요하므로, 오래된 기록은 현재 상태 확인 후 사용한다.
- 두 task는 가능한 한 분리해서 관리하되, 데이터 포맷이나 입출력 규칙처럼 공유되는 결정은 명확히 기록한다.
- `sudo`가 필요하면 먼저 비-root 방식이나 `sudo -n true`로 가능 여부를 확인한다.
- 비밀번호가 필요한 경우 워크스페이스 루트의 `passwd` 파일을 사용할 수 있다. 필요할 때만 읽고, 비밀번호 내용은 기록하지 않는다.

## Work Log

### 2026-05-22

- 워크스페이스 루트가 `/home/shin/Desktop/pitch Detection`임을 확인했다.
- 하위 작업 폴더는 `sound data generator`와 `detection algoritm` 두 개로 나뉘어 있다.
- 앞으로 이 파일에 작업 내용을 추가 기록하기로 했다.
- 필요 시 `sudo` 비밀번호는 워크스페이스 루트의 `passwd` 파일을 사용하기로 했다.
- `sound data generator`는 Python 생성기로 진행한다.
- 배음 합성 방식은 사용하지 않고, MIDI를 생성한 뒤 FluidSynth와 무료 GM SoundFont 피아노 샘플로 WAV를 렌더링하는 방향으로 바꿨다.
- 시스템에 기존 MIDI 렌더러와 사운드폰트가 없어 `fluidsynth`와 `fluid-soundfont-gm`을 설치했다. 기본 사운드폰트는 `/usr/share/sounds/sf2/default-GM.sf2`다.
- 생성기 파일은 `sound data generator/generate_dataset.py`이고, 출력은 `midi/`, `audio/`, `manifests/`로 분리된다.
- 검증 명령: `cd "/home/shin/Desktop/pitch Detection/sound data generator" && make && python3 generate_dataset.py --name piano_smoke --events 12 --bpm 100 --seed 3 --out-dir .`
- 검증 결과: `midi/piano_smoke.mid`, `audio/piano_smoke.wav`, `manifests/piano_smoke.csv`가 생성되었고 WAV는 FluidSynth가 렌더링한 44.1 kHz 16-bit stereo PCM이다.
- 이후 생성기 기본 렌더링을 `isolated`로 바꿨다. 각 note를 FluidSynth 피아노 샘플로 개별 렌더링하고 MIDI note 구간만 최종 WAV에 배치해서, piano release tail이 다음 note와 겹쳐 화음처럼 분석되는 문제를 줄인다. `--render-mode full`을 주면 FluidSynth가 MIDI 전체를 직접 렌더링한다.
- `detection algoritm`에는 C++17 기반 `pitch_detector`를 추가했다. 입력은 `--midi FILE.mid --wav FILE.wav` 평가 모드 또는 `--midi FILE.mid --live --device default` ALSA live 모드다.
- detector는 60 ms frame, 20 ms hop 기본값으로 C3-C7 범위를 분석한다. MIDI 기준 timeline과 비교하여 terminal visualization, OK/MISS, CSV 결과를 출력한다.
- 기본 MIDI 보조는 쉼표 구간의 piano release tail 처리에만 제한한다. 사용자가 지적한 대로 반음/한두 음 실수를 숨기면 안 되므로, 기대 MIDI note로 pitch를 스냅하는 `--target-note-assist`는 기본 off다.
- detector 빌드 검증: `cd "/home/shin/Desktop/pitch Detection/detection algoritm" && make`
- 생성 데이터 검증: `./pitch_detector --midi "../sound data generator/midi/rest_eval_iso.mid" --wav "../sound data generator/audio/rest_eval_iso.wav" --no-visual --csv-out rest_eval_iso_results.csv`
- 생성 데이터 검증 결과: 60 ms frame / 20 ms hop에서 overall 94.0%, note 95.0%, rest 91.3%, stable 98.1%, change delay <=100 ms 33/33, worst measured delay 69.1 ms.
- 반음 오류 검증: 기준 MIDI는 그대로 두고 event 8 audio만 C#5에서 D5로 바꾼 `audio/rest_eval_iso_wrong_note8_plus1.wav`를 만들었다. detector는 해당 구간에서 target C#5, detected D5, match 0으로 보고하여 반음 오류가 숨겨지지 않음을 확인했다.
- live 입력 경로 검증: `arecord -l`에서 캡처 장치가 보였고, `./pitch_detector --midi "../sound data generator/midi/rest_eval_iso.mid" --live --device default --sample-rate 44100 --duration 0.2 --no-visual`가 ALSA default capture 경로를 열고 종료했다. `hw:1,0` 직접 접근은 44.1 kHz 불일치 및 16 kHz I/O error가 있어 현재는 `default` 장치를 권장한다.
- 실제 음악 MIDI 테스트용으로 Wikimedia Commons의 `Rock-a-bye Baby.mid`를 받아 track 1만 추출했다. 원본 전체는 polyphonic이지만 track 1은 monophonic이며 74 notes, B3-C6 범위다. 생성 결과는 `sound data generator/midi/rock_a_bye_baby_melody.mid`, `audio/rock_a_bye_baby_melody.wav`, `manifests/rock_a_bye_baby_melody.csv`다.
- file 기반 검증 명령: `cd "/home/shin/Desktop/pitch Detection/detection algoritm" && ./pitch_detector --midi "../sound data generator/midi/rock_a_bye_baby_melody.mid" --wav "../sound data generator/audio/rock_a_bye_baby_melody.wav" --no-visual --csv-out rock_a_bye_file_results.csv`
- file 기반 검증 결과: overall 97.3%, note 95.2%, rest 99.4%, stable 99.8%, change delay <=100 ms 80/80, worst measured delay 67.3 ms.
- 실시간 테스트는 사용자가 직접 볼 수 있도록 `detection algoritm/realtime_gui.py` GUI를 기본으로 사용한다. 실행 래퍼는 `run_system_output_capture_test.sh MIDI_FILE WAV_FILE [PIPEWIRE_SINK_TARGET] [DURATION_SECONDS]`다.
- 실시간 입력은 마이크가 아니라 스피커 출력 monitor를 캡처해야 한다. PipeWire 기본 sink는 `alsa_output.pci-0000_c6_00.6.analog-stereo`, object.serial `51`이었다.
- `pw-record --target 51`은 sink monitor로 연결되는 것을 확인했지만 UI상 녹음 입력처럼 보일 수 있어, GUI는 더 명확하게 `pw-record --target 0`으로 자동 연결을 끈 뒤 `pw-link`로 `alsa_output.pci-0000_c6_00.6.analog-stereo:monitor_FL/FR -> pw-record:input_FL/FR`를 직접 연결하도록 변경했다.
- 현재 GUI 검증 로그는 `detection algoritm/system_output_gui_visualization.log`, CSV는 `detection algoritm/system_output_gui_results.csv`에 저장된다. 로그 시작부에 `[gui] linked speaker monitor ... -> pw-record:input_...`가 찍히면 스피커 monitor 캡처 경로다.
- 실시간 MIDI 동기화는 고정 `--target-offset`만 쓰면 재생 시작 지연에 약하므로 `pitch_detector`에 `--auto-start`와 `--start-rms`를 추가했다. GUI는 기본으로 auto-start를 사용하고, 필요할 때만 `--no-auto-start`로 고정 offset 모드를 쓴다.
- 작은별, 비행기, 나비야, 산토끼 테스트용 단음 MIDI/오디오 생성 스크립트를 `sound data generator/make_childrens_song_tests.py`에 추가했다. 각 곡은 왼손 코드/화음 없이 단음 멜로디만 사용한다.
- 생성 명령: `cd "/home/shin/Desktop/pitch Detection/sound data generator" && python3 make_childrens_song_tests.py --out-dir .`
- 생성물은 `midi/*_target.mid`, `midi/*_wrong_performance.mid`, `audio/*_target.wav`, `audio/*_wrong_performance.wav`, `manifests/*_mistakes.csv`, `manifests/childrens_song_all_mistakes.csv`다.
- 각 곡의 wrong performance에는 의도적으로 pitch error 2개와 timing error 1개를 넣었다. timing error는 인접 음이 같은 구간이면 피치 검출로 구분하기 어려워, 서로 다른 음으로 넘어가는 구간에 넣었다.
- detector 배치 검증 스크립트는 `detection algoritm/run_childrens_song_error_tests.py`다. 실행 명령: `cd "/home/shin/Desktop/pitch Detection/detection algoritm" && python3 run_childrens_song_error_tests.py`
- wrong performance 파일 기반 검증 결과: 작은별 3/3, 비행기 3/3, 나비야 3/3, 산토끼 3/3 intentional mistake windows detected. 결과 CSV는 `detection algoritm/childrens_song_test_results/mistake_window_summary.csv`와 `song_summary.csv`다.
- 정상 target audio baseline 검증 결과: 작은별 overall 96.0% / stable 100.0%, 비행기 overall 96.4% / stable 100.0%, 나비야 overall 96.0% / stable 100.0%, 산토끼 overall 93.8% / stable 100.0%.
- GUI 테스트 중 다른 시스템 출력이 있으면 speaker monitor에 같이 잡혀 auto-start가 너무 일찍 잠길 수 있었다. 이를 막기 위해 `pitch_detector`에 `--start-after`를 추가했고, `realtime_gui.py`는 기본적으로 `play_delay - 0.05s` 이전의 auto-start onset을 무시한다.
- GUI speaker-monitor 재검증: 작은별 rerun은 `childrens_song_test_results/gui_twinkle_little_star_rerun.log`에서 `pw-play` 시작 뒤 `[auto-start] locked`가 찍혔고 overall 92.7%였다. 산토끼 GUI는 마지막에 화면에 남겨두었고, 로그는 `childrens_song_test_results/gui_santoki.log`다.
- 박자 오류 전용 확장 데이터셋 생성기를 `sound data generator/make_rhythm_error_tests.py`에 추가했다. 기존 실제 음악 기반 단음 melody 5개(작은별, 비행기, 나비야, 산토끼, Rock-a-bye Baby)에서 boundary early/late 변형을 만든다.
- 박자 데이터셋 생성 명령: `cd "/home/shin/Desktop/pitch Detection/sound data generator" && python3 make_rhythm_error_tests.py --out-dir . --variants-per-song 8`
- 박자 데이터셋 생성 결과: 40개 wrong rhythm performance WAV/MIDI, manifest `manifests/rhythm_error_tests.csv`, 정답 오류 목록 `manifests/rhythm_error_all_mistakes.csv`.
- 박자 평가기는 `detection algoritm/run_rhythm_error_tests.py`다. 정상 target audio의 boundary detection delay를 source별 baseline으로 측정한 뒤, wrong performance에서 boundary delta를 보정해 rhythm_error를 분류한다. 기본 threshold는 120 ms다.
- 박자 평가 명령: `cd "/home/shin/Desktop/pitch Detection/detection algoritm" && python3 run_rhythm_error_tests.py`
- 박자 평가 결과: 40 tests, 1128 observable boundaries, accuracy 0.999113, recall 1.000000, precision 0.975610. 결과 파일은 `rhythm_test_results/rhythm_summary.csv`와 `rhythm_test_results/rhythm_boundary_detail.csv`다.
- 묵음/쉼표 전용 데이터셋 생성기를 `sound data generator/make_silence_error_tests.py`에 추가했다. 유형은 `correct_rest`(target도 실제도 silence), `played_in_rest`(target REST인데 실제 연주 있음), `missing_note`(target note인데 실제 silence)다.
- 묵음 데이터셋 생성 명령: `cd "/home/shin/Desktop/pitch Detection/sound data generator" && python3 make_silence_error_tests.py --out-dir . --windows-per-song 4`
- 묵음 데이터셋 생성 결과: 15 tests, 60 labelled windows, manifest `manifests/silence_error_tests.csv`, 전체 window truth `manifests/silence_error_all_windows.csv`.
- 묵음 평가기는 `detection algoritm/run_silence_error_tests.py`다. 실제 오디오가 silence인지 여부를 window 단위 truth로 두고, detector의 `detected == REST` 여부를 비교한다.
- 묵음 평가 명령: `cd "/home/shin/Desktop/pitch Detection/detection algoritm" && python3 run_silence_error_tests.py`
- 묵음 평가 첫 결과는 accuracy 0.9208, silence recall 1.0000, sound recall 0.6290으로, target REST 구간에 실제 음이 있을 때 기존 rest-tail 보조가 이를 REST로 덮는 문제가 드러났다.
- `pitch_detector`의 `rest_active_rms` 기본값을 0.0200에서 0.0020으로 낮췄다. 아주 작은 release tail은 REST로 처리하되, 실제로 친 음의 sustain을 target REST라는 이유로 묵음 처리하지 않게 하기 위한 변경이다.
- 변경 후 묵음 평가 결과: 15 tests, 60 windows, 1035 frames, accuracy 1.000000, silence recall 1.000000, sound recall 1.000000. 결과 파일은 `silence_test_results/silence_summary.csv`와 `silence_test_results/silence_window_detail.csv`다.
- 회귀 확인: `run_childrens_song_error_tests.py`는 작은별/비행기/나비야/산토끼 intentional mistakes 모두 3/3 검출, Rock-a-bye Baby file 검증은 overall 97.3%, note 95.2%, rest 99.4%, stable 99.8%, change delay <=100 ms 80/80으로 유지됐다.
- GUI 확인용으로 `silence_nabiya_played_in_rest`를 스피커 출력 monitor 캡처로 실행했다. 로그는 `detection algoritm/silence_test_results/gui_silence_nabiya.log`이며, `alsa_output...:monitor_FL/FR -> pw-record:input_FL/FR` 링크가 확인됐다. 이 GUI의 낮은 target REST accuracy는 target REST 구간에 일부러 음을 넣은 테스트라 정상적인 MISS다.
- 혼합 오류 데이터셋 생성기를 `sound data generator/make_mixed_error_tests.py`에 추가했다. 각 performance에는 pitch wrong note, rhythm early/late, missing note, played-in-rest가 함께 섞인다.
- 혼합 데이터셋은 기존 실제 음악 기반 5곡(작은별, 비행기, 나비야, 산토끼, Rock-a-bye Baby)에 대해 곡별 20개씩 생성한다. `piano`와 `recorder`를 모두 만들면 총 200 tests, 800 labels다.
- 혼합 데이터셋 생성 명령: `cd "/home/shin/Desktop/pitch Detection/sound data generator" && python3 make_mixed_error_tests.py --out-dir . --variants-per-song 20 --instruments piano,recorder`
- 혼합 생성물 manifest는 `sound data generator/manifests/mixed_error_tests.csv`와 `mixed_error_all_labels.csv`다. 각 test별 target/performance MIDI/WAV/manifest와 label CSV가 함께 생성된다.
- `generate_dataset.py`에 GM program support를 추가했다. 기본 `piano`는 program 0, `recorder`는 GM zero-based program 74다. 기존 API는 program 기본값 0이라 기존 피아노 생성 경로는 유지된다.
- `pitch_detector.cpp` 단일 파일에 `--preset piano|recorder`를 추가했다. `recorder` preset은 같은 검출 알고리즘을 쓰되 `yin_threshold=0.14`, `rest_active_rms=0.0015`, `start_rms=0.0100`, `target_score_ratio=0.25`를 사용한다.
- `realtime_gui.py`에 `--preset piano|recorder` 전달을 추가했다. GUI도 recorder preset으로 실시간 테스트 가능하다.
- 혼합 평가기는 `detection algoritm/run_mixed_error_tests.py`다. detector CSV를 기반으로 실제 performance manifest 대비 pitch/state/silence 정확도와 target-performance boundary 대비 rhythm 정확도를 함께 평가한다.
- 혼합 피아노 평가 명령: `cd "/home/shin/Desktop/pitch Detection/detection algoritm" && python3 run_mixed_error_tests.py --instrument piano --out-dir mixed_test_results_piano`
- 혼합 피아노 결과: 100 tests, pitch_accuracy 0.998753, rhythm_accuracy 0.977686, silence_accuracy 1.000000, pitch_error_recall 1.000000, missing_note_recall 1.000000, played_in_rest_recall 1.000000. Summary: `mixed_test_results_piano/mixed_summary.csv`.
- 혼합 리코더 평가 명령: `cd "/home/shin/Desktop/pitch Detection/detection algoritm" && python3 run_mixed_error_tests.py --instrument recorder --out-dir mixed_test_results_recorder`
- 혼합 리코더 결과: 100 tests, pitch_accuracy 0.990218, rhythm_accuracy 0.978512, silence_accuracy 1.000000, pitch_error_recall 1.000000, missing_note_recall 1.000000, played_in_rest_recall 1.000000. Summary: `mixed_test_results_recorder/mixed_summary.csv`.
- 첫 mixed piano 평가에서 Rock-a-bye Baby의 원본 32초 쉼표를 played-in-rest 후보로 잘못 사용해, 실제 피아노 감쇠와 manifest가 어긋나 pitch_accuracy가 0.947092로 떨어졌다. 이후 played-in-rest 후보를 생성기가 삽입한 짧은 rest로 제한했고 피아노 mixed pitch_accuracy가 0.998753으로 회복됐다.
- GUI 실시간 확인: `mixed_recorder_nabiya_01`을 recorder preset으로 실행했다. 명령은 `realtime_gui.py --preset recorder --midi .../midi/mixed_recorder_nabiya_target.mid --wav .../audio/mixed_recorder_nabiya_01.wav` 형태였고, 로그는 `detection algoritm/mixed_test_results_recorder/gui_mixed_recorder_nabiya_01.log`다. `pw-record --target 0`과 수동 `alsa_output...:monitor_FL/FR -> pw-record:input_FL/FR` 링크로 스피커 출력 monitor 캡처가 확인됐다.
- 묵음 디텍션 보강 확인: `mixed_error_all_labels.csv`는 총 800 labels이며, 그중 silence label은 400개다. 세부 subtype은 `missing_note` 200개, `played_in_rest` 200개이고, mixed piano/recorder 평가 모두 `silence_accuracy`, `missing_note_recall`, `played_in_rest_recall`이 1.000000이다.
- 노이즈 오디오 데이터셋 생성기를 `sound data generator/make_noisy_audio_tests.py`에 추가했다. 기본은 SNR 32 dB, max noise RMS 0.0012의 약한 voice-like background noise를 원본 WAV에 더하고, 원본은 유지한 채 `audio_noisy/noisy_snr32/`에 저장한다.
- noisy manifest는 `mixed_error_tests_noisy_snr32.csv`, `rhythm_error_tests_noisy_snr32.csv`, `silence_error_tests_noisy_snr32.csv`, `childrens_song_error_tests_noisy_snr32.csv`로 생성된다. `noisy_audio_files_noisy_snr32.csv`에는 `audio/` 폴더 전체 294개 WAV의 noisy copy와 signal/noise RMS가 기록된다.
- noisy mixed 첫 평가에서 background voice-like noise가 `missing_note` 구간을 C3-G3 부근 음으로 오검출해 `missing_note_recall`이 0.000000으로 떨어졌다. `pitch_detector.cpp`에 `min_voiced_rms` noise gate를 추가하고 기본/recorder preset에 0.0022를 적용했다. CLI override는 `--min-voiced-rms`다.
- noisy mixed 최종 결과: piano 100 tests, pitch_accuracy 0.995328, rhythm_accuracy 0.976860, silence_accuracy 1.000000, missing_note_recall 1.000000, played_in_rest_recall 1.000000. Summary: `detection algoritm/mixed_test_results_piano_noisy_snr32_gate/mixed_summary.csv`.
- noisy mixed 최종 결과: recorder 100 tests, pitch_accuracy 0.990347, rhythm_accuracy 0.979752, silence_accuracy 1.000000, missing_note_recall 1.000000, played_in_rest_recall 1.000000. Summary: `detection algoritm/mixed_test_results_recorder_noisy_snr32_gate/mixed_summary.csv`.
- noisy rhythm 결과: 40 tests, 1128 boundaries, accuracy 0.992021, recall 0.975000. Summary: `detection algoritm/rhythm_test_results_noisy_snr32_gate/rhythm_summary.csv`.
- noisy silence 결과: 15 tests, 60 windows, accuracy 1.000000, silence_recall 1.000000, sound_recall 1.000000. Summary: `detection algoritm/silence_test_results_noisy_snr32_gate/silence_summary.csv`.
- noisy children's-song 결과: 작은별/비행기/나비야/산토끼 모두 intentional mistakes 3/3 검출. Summary: `detection algoritm/childrens_song_test_results_noisy_snr32_gate/song_summary.csv`.
- clean mixed 회귀 확인: piano pitch_accuracy 0.997082, rhythm_accuracy 0.978512, silence_accuracy 1.000000; recorder pitch_accuracy 0.990218, rhythm_accuracy 0.978512, silence_accuracy 1.000000. Noise gate 변경 후에도 clean mixed 기준 0.96 이상을 유지한다.
