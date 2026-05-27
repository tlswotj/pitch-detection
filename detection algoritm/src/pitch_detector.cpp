#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <numeric>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

#ifdef HAVE_ALSA
#include <alsa/asoundlib.h>
#endif

namespace fs = std::filesystem;

static constexpr double kPi = 3.14159265358979323846;
static constexpr int kMinMidi = 48; // C3
static constexpr int kMaxMidi = 96; // C7

struct Options {
    fs::path midi_path;
    fs::path wav_path;
    bool live = false;
    bool raw_stdin = false;
    std::string alsa_device = "default";
    std::string preset = "piano";
    double bpm_override = 0.0;
    int sample_rate = 44100;
    int raw_channels = 1;
    double frame_ms = 60.0;
    double hop_ms = 20.0;
    double rms_threshold = 0.0010;
    double yin_threshold = 0.18;
    double print_every_ms = 100.0;
    double target_offset_s = 0.0;
    bool auto_start = false;
    double start_rms_threshold = 0.0200;
    double auto_start_after_s = 0.0;
    bool visualize = true;
    bool alignment_assist = true;
    bool target_note_assist = false;
    double min_voiced_rms = 0.0022;
    double rest_tail_ms = 80.0;
    double rest_active_rms = 0.0020;
    double target_score_ratio = 0.35;
    fs::path csv_out;
    double max_live_seconds = 0.0;
};

static void apply_preset(Options &opt, const std::string &preset) {
    if (preset == "piano") {
        opt.preset = "piano";
        return;
    }
    if (preset == "recorder") {
        opt.preset = "recorder";
        opt.yin_threshold = 0.14;
        opt.rest_active_rms = 0.0015;
        opt.min_voiced_rms = 0.0022;
        opt.start_rms_threshold = 0.0100;
        opt.target_score_ratio = 0.25;
        return;
    }
    throw std::runtime_error("unknown preset: " + preset + " (expected piano or recorder)");
}

struct MidiNote {
    int midi = -1;
    double start_s = 0.0;
    double end_s = 0.0;
};

struct TargetState {
    bool voiced = false;
    int midi = -1;
};

struct Detection {
    double time_s = 0.0;
    bool voiced = false;
    int midi = -1;
    double frequency_hz = 0.0;
    double rms = 0.0;
    double confidence = 0.0;
    TargetState target;
    bool match = false;
};

struct WavData {
    int sample_rate = 0;
    int channels = 0;
    std::vector<double> mono;
};

struct MidiData {
    int ticks_per_quarter = 480;
    double bpm = 120.0;
    std::vector<MidiNote> notes;
};

static double midi_to_frequency(int midi) {
    return 440.0 * std::pow(2.0, (midi - 69) / 12.0);
}

static double frequency_to_midi(double frequency) {
    return 69.0 + 12.0 * std::log2(frequency / 440.0);
}

static std::string midi_name(int midi) {
    static const std::array<std::string, 12> names = {
        "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"};
    if (midi < 0) {
        return "REST";
    }
    return names[static_cast<size_t>(midi % 12)] + std::to_string(midi / 12 - 1);
}

static uint16_t read_u16_le(const std::vector<uint8_t> &data, size_t pos) {
    if (pos + 2 > data.size()) {
        throw std::runtime_error("unexpected EOF while reading u16");
    }
    return static_cast<uint16_t>(data[pos] | (data[pos + 1] << 8));
}

static uint32_t read_u32_le(const std::vector<uint8_t> &data, size_t pos) {
    if (pos + 4 > data.size()) {
        throw std::runtime_error("unexpected EOF while reading u32");
    }
    return static_cast<uint32_t>(data[pos]) |
           (static_cast<uint32_t>(data[pos + 1]) << 8) |
           (static_cast<uint32_t>(data[pos + 2]) << 16) |
           (static_cast<uint32_t>(data[pos + 3]) << 24);
}

static uint16_t read_u16_be(const std::vector<uint8_t> &data, size_t pos) {
    if (pos + 2 > data.size()) {
        throw std::runtime_error("unexpected EOF while reading u16");
    }
    return static_cast<uint16_t>((data[pos] << 8) | data[pos + 1]);
}

static uint32_t read_u32_be(const std::vector<uint8_t> &data, size_t pos) {
    if (pos + 4 > data.size()) {
        throw std::runtime_error("unexpected EOF while reading u32");
    }
    return (static_cast<uint32_t>(data[pos]) << 24) |
           (static_cast<uint32_t>(data[pos + 1]) << 16) |
           (static_cast<uint32_t>(data[pos + 2]) << 8) |
           static_cast<uint32_t>(data[pos + 3]);
}

static std::vector<uint8_t> read_file_bytes(const fs::path &path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        throw std::runtime_error("failed to open file: " + path.string());
    }
    return std::vector<uint8_t>(std::istreambuf_iterator<char>(in), {});
}

static uint32_t read_var_len(const std::vector<uint8_t> &data, size_t &pos, size_t end) {
    uint32_t value = 0;
    for (int i = 0; i < 4; ++i) {
        if (pos >= end) {
            throw std::runtime_error("unexpected EOF in MIDI variable length value");
        }
        const uint8_t b = data[pos++];
        value = (value << 7) | (b & 0x7f);
        if ((b & 0x80) == 0) {
            return value;
        }
    }
    throw std::runtime_error("invalid MIDI variable length value");
}

static MidiData read_midi(const fs::path &path, double bpm_override) {
    const auto data = read_file_bytes(path);
    if (data.size() < 14 || std::memcmp(data.data(), "MThd", 4) != 0) {
        throw std::runtime_error("not a standard MIDI file: " + path.string());
    }

    const uint32_t header_len = read_u32_be(data, 4);
    if (header_len < 6 || data.size() < 8 + header_len) {
        throw std::runtime_error("invalid MIDI header");
    }
    const uint16_t track_count = read_u16_be(data, 10);
    const uint16_t division = read_u16_be(data, 12);
    if (division & 0x8000) {
        throw std::runtime_error("SMPTE MIDI timing is not supported");
    }

    MidiData midi;
    midi.ticks_per_quarter = division;
    midi.bpm = bpm_override > 0.0 ? bpm_override : 120.0;

    std::vector<std::pair<int, std::array<int64_t, 128>>> active_by_channel;
    active_by_channel.reserve(16);
    for (int ch = 0; ch < 16; ++ch) {
        std::array<int64_t, 128> notes{};
        notes.fill(-1);
        active_by_channel.push_back({ch, notes});
    }

    size_t pos = 8 + header_len;
    for (uint16_t track_index = 0; track_index < track_count; ++track_index) {
        if (pos + 8 > data.size() || std::memcmp(data.data() + pos, "MTrk", 4) != 0) {
            throw std::runtime_error("invalid MIDI track header");
        }
        const uint32_t track_len = read_u32_be(data, pos + 4);
        pos += 8;
        const size_t end = pos + track_len;
        if (end > data.size()) {
            throw std::runtime_error("truncated MIDI track");
        }

        uint32_t abs_ticks = 0;
        uint8_t running_status = 0;
        while (pos < end) {
            abs_ticks += read_var_len(data, pos, end);
            if (pos >= end) {
                break;
            }

            uint8_t status = data[pos++];
            if (status < 0x80) {
                if (running_status == 0) {
                    throw std::runtime_error("MIDI running status without previous status");
                }
                --pos;
                status = running_status;
            } else if (status < 0xf0) {
                running_status = status;
            }

            if (status == 0xff) {
                if (pos + 2 > end) {
                    throw std::runtime_error("truncated MIDI meta event");
                }
                const uint8_t type = data[pos++];
                const uint32_t len = read_var_len(data, pos, end);
                if (pos + len > end) {
                    throw std::runtime_error("truncated MIDI meta payload");
                }
                if (type == 0x51 && len == 3 && bpm_override <= 0.0) {
                    const uint32_t us_per_quarter =
                        (static_cast<uint32_t>(data[pos]) << 16) |
                        (static_cast<uint32_t>(data[pos + 1]) << 8) |
                        static_cast<uint32_t>(data[pos + 2]);
                    if (us_per_quarter > 0) {
                        midi.bpm = 60000000.0 / us_per_quarter;
                    }
                }
                pos += len;
                if (type == 0x2f) {
                    break;
                }
                continue;
            }

            if (status == 0xf0 || status == 0xf7) {
                const uint32_t len = read_var_len(data, pos, end);
                pos += len;
                continue;
            }

            const uint8_t event_type = status & 0xf0;
            const uint8_t channel = status & 0x0f;
            const int data_len = (event_type == 0xc0 || event_type == 0xd0) ? 1 : 2;
            if (pos + static_cast<size_t>(data_len) > end) {
                throw std::runtime_error("truncated MIDI channel event");
            }
            const uint8_t a = data[pos++];
            const uint8_t b = data_len == 2 ? data[pos++] : 0;

            if ((event_type == 0x90 && b > 0) && a < 128) {
                active_by_channel[channel].second[a] = abs_ticks;
            } else if ((event_type == 0x80 || (event_type == 0x90 && b == 0)) && a < 128) {
                const int64_t start = active_by_channel[channel].second[a];
                if (start >= 0 && abs_ticks > static_cast<uint32_t>(start)) {
                    const double seconds_per_tick = (60.0 / midi.bpm) / midi.ticks_per_quarter;
                    midi.notes.push_back({
                        static_cast<int>(a),
                        static_cast<double>(start) * seconds_per_tick,
                        static_cast<double>(abs_ticks) * seconds_per_tick,
                    });
                }
                active_by_channel[channel].second[a] = -1;
            }
        }
        pos = end;
    }

    std::sort(midi.notes.begin(), midi.notes.end(), [](const MidiNote &a, const MidiNote &b) {
        return a.start_s < b.start_s;
    });
    if (midi.notes.empty()) {
        throw std::runtime_error("MIDI file contains no note events");
    }
    return midi;
}

static WavData read_wav(const fs::path &path) {
    const auto data = read_file_bytes(path);
    if (data.size() < 12 || std::memcmp(data.data(), "RIFF", 4) != 0 ||
        std::memcmp(data.data() + 8, "WAVE", 4) != 0) {
        throw std::runtime_error("not a RIFF/WAVE file: " + path.string());
    }

    uint16_t audio_format = 0;
    uint16_t channels = 0;
    uint32_t sample_rate = 0;
    uint16_t bits_per_sample = 0;
    size_t data_pos = 0;
    uint32_t data_size = 0;

    size_t pos = 12;
    while (pos + 8 <= data.size()) {
        const std::string id(reinterpret_cast<const char *>(data.data() + pos), 4);
        const uint32_t size = read_u32_le(data, pos + 4);
        pos += 8;
        if (pos + size > data.size()) {
            throw std::runtime_error("truncated WAV chunk: " + id);
        }

        if (id == "fmt ") {
            if (size < 16) {
                throw std::runtime_error("invalid WAV fmt chunk");
            }
            audio_format = read_u16_le(data, pos);
            channels = read_u16_le(data, pos + 2);
            sample_rate = read_u32_le(data, pos + 4);
            bits_per_sample = read_u16_le(data, pos + 14);
        } else if (id == "data") {
            data_pos = pos;
            data_size = size;
        }

        pos += size + (size & 1u);
    }

    if (audio_format == 0 || channels == 0 || sample_rate == 0 || bits_per_sample == 0 ||
        data_pos == 0 || data_size == 0) {
        throw std::runtime_error("WAV file is missing fmt or data chunk");
    }
    if (!(audio_format == 1 || audio_format == 3)) {
        throw std::runtime_error("only PCM integer or IEEE float WAV is supported");
    }

    const int bytes_per_sample = bits_per_sample / 8;
    if (!(bits_per_sample == 16 || bits_per_sample == 24 || bits_per_sample == 32)) {
        throw std::runtime_error("only 16/24/32-bit WAV samples are supported");
    }
    const size_t frames = data_size / (bytes_per_sample * channels);
    std::vector<double> mono;
    mono.reserve(frames);

    size_t p = data_pos;
    for (size_t i = 0; i < frames; ++i) {
        double sum = 0.0;
        for (uint16_t ch = 0; ch < channels; ++ch) {
            double sample = 0.0;
            if (audio_format == 3 && bits_per_sample == 32) {
                float value = 0.0f;
                std::memcpy(&value, data.data() + p, sizeof(float));
                sample = value;
            } else if (bits_per_sample == 16) {
                const int16_t value = static_cast<int16_t>(read_u16_le(data, p));
                sample = static_cast<double>(value) / 32768.0;
            } else if (bits_per_sample == 24) {
                int32_t value = static_cast<int32_t>(data[p]) |
                                (static_cast<int32_t>(data[p + 1]) << 8) |
                                (static_cast<int32_t>(data[p + 2]) << 16);
                if (value & 0x800000) {
                    value |= ~0xffffff;
                }
                sample = static_cast<double>(value) / 8388608.0;
            } else if (bits_per_sample == 32) {
                const int32_t value = static_cast<int32_t>(read_u32_le(data, p));
                sample = static_cast<double>(value) / 2147483648.0;
            }
            p += bytes_per_sample;
            sum += sample;
        }
        mono.push_back(sum / channels);
    }

    return {static_cast<int>(sample_rate), static_cast<int>(channels), std::move(mono)};
}

static TargetState target_at(const std::vector<MidiNote> &notes, double time_s) {
    for (const auto &note : notes) {
        if (time_s >= note.start_s && time_s < note.end_s) {
            return {true, note.midi};
        }
        if (note.start_s > time_s) {
            break;
        }
    }
    return {false, -1};
}

static double state_start_at(const std::vector<MidiNote> &notes, double time_s) {
    double start = 0.0;
    for (const auto &note : notes) {
        if (time_s >= note.start_s && time_s < note.end_s) {
            return note.start_s;
        }
        if (note.end_s <= time_s) {
            start = std::max(start, note.end_s);
        }
        if (note.start_s > time_s) {
            break;
        }
    }
    return start;
}

static double compute_rms(const std::vector<double> &frame) {
    if (frame.empty()) {
        return 0.0;
    }
    double sum = 0.0;
    for (double v : frame) {
        sum += v * v;
    }
    return std::sqrt(sum / frame.size());
}

static void remove_dc_and_window(std::vector<double> &frame) {
    if (frame.empty()) {
        return;
    }
    const double mean = std::accumulate(frame.begin(), frame.end(), 0.0) / frame.size();
    const size_t n = frame.size();
    for (size_t i = 0; i < n; ++i) {
        const double window = 0.5 - 0.5 * std::cos(2.0 * kPi * static_cast<double>(i) / (n - 1));
        frame[i] = (frame[i] - mean) * window;
    }
}

struct YinResult {
    bool voiced = false;
    double frequency_hz = 0.0;
    double confidence = 0.0;
};

static YinResult estimate_yin(const std::vector<double> &frame, int sample_rate, double threshold) {
    const int min_tau = std::max(2, static_cast<int>(std::floor(sample_rate / midi_to_frequency(kMaxMidi))));
    const int max_tau = std::min(static_cast<int>(frame.size()) / 2,
                                 static_cast<int>(std::ceil(sample_rate / midi_to_frequency(kMinMidi))));
    if (max_tau <= min_tau + 2) {
        return {};
    }

    std::vector<double> diff(static_cast<size_t>(max_tau + 1), 0.0);
    for (int tau = 1; tau <= max_tau; ++tau) {
        double sum = 0.0;
        const size_t limit = frame.size() - static_cast<size_t>(tau);
        for (size_t i = 0; i < limit; ++i) {
            const double d = frame[i] - frame[i + tau];
            sum += d * d;
        }
        diff[static_cast<size_t>(tau)] = sum;
    }

    std::vector<double> cmnd(static_cast<size_t>(max_tau + 1), 1.0);
    double running = 0.0;
    int best_tau = min_tau;
    double best_value = std::numeric_limits<double>::infinity();
    for (int tau = 1; tau <= max_tau; ++tau) {
        running += diff[static_cast<size_t>(tau)];
        cmnd[static_cast<size_t>(tau)] = running > 0.0 ? diff[static_cast<size_t>(tau)] * tau / running : 1.0;
        if (tau >= min_tau && cmnd[static_cast<size_t>(tau)] < best_value) {
            best_value = cmnd[static_cast<size_t>(tau)];
            best_tau = tau;
        }
    }

    for (int tau = min_tau; tau <= max_tau; ++tau) {
        if (cmnd[static_cast<size_t>(tau)] < threshold) {
            while (tau + 1 <= max_tau &&
                   cmnd[static_cast<size_t>(tau + 1)] < cmnd[static_cast<size_t>(tau)]) {
                ++tau;
            }
            best_tau = tau;
            best_value = cmnd[static_cast<size_t>(tau)];
            break;
        }
    }

    double tau_est = static_cast<double>(best_tau);
    if (best_tau > 1 && best_tau < max_tau) {
        const double left = cmnd[static_cast<size_t>(best_tau - 1)];
        const double center = cmnd[static_cast<size_t>(best_tau)];
        const double right = cmnd[static_cast<size_t>(best_tau + 1)];
        const double denom = left - 2.0 * center + right;
        if (std::abs(denom) > 1e-12) {
            tau_est += 0.5 * (left - right) / denom;
        }
    }

    const double frequency = sample_rate / tau_est;
    const double midi = frequency_to_midi(frequency);
    if (midi < kMinMidi - 1 || midi > kMaxMidi + 1) {
        return {};
    }
    return {best_value < 0.45, frequency, std::clamp(1.0 - best_value, 0.0, 1.0)};
}

static double goertzel_power(const std::vector<double> &frame, int sample_rate, double frequency) {
    const double omega = 2.0 * kPi * frequency / sample_rate;
    const double coeff = 2.0 * std::cos(omega);
    double s_prev = 0.0;
    double s_prev2 = 0.0;
    for (double x : frame) {
        const double s = x + coeff * s_prev - s_prev2;
        s_prev2 = s_prev;
        s_prev = s;
    }
    return s_prev2 * s_prev2 + s_prev * s_prev - coeff * s_prev * s_prev2;
}

static Detection analyze_frame(
    const std::vector<double> &input_frame,
    int sample_rate,
    double time_s,
    const std::vector<MidiNote> &target_notes,
    const Options &opt) {
    Detection detection;
    detection.time_s = time_s;
    const double target_time_s = time_s - opt.target_offset_s;
    detection.target = target_at(target_notes, target_time_s);
    detection.rms = compute_rms(input_frame);

    const double target_age_s = target_time_s - state_start_at(target_notes, target_time_s);
    if (opt.alignment_assist && !detection.target.voiced &&
        target_age_s >= opt.rest_tail_ms / 1000.0 &&
        detection.rms < opt.rest_active_rms) {
        detection.match = true;
        return detection;
    }

    const double hard_floor = opt.alignment_assist && detection.target.voiced
                                  ? opt.rms_threshold * 0.25
                                  : opt.rms_threshold;
    if (detection.rms < hard_floor) {
        detection.match = !detection.target.voiced;
        return detection;
    }

    if (detection.rms < opt.min_voiced_rms) {
        detection.match = !detection.target.voiced;
        return detection;
    }

    std::vector<double> frame = input_frame;
    remove_dc_and_window(frame);
    const YinResult yin = estimate_yin(frame, sample_rate, opt.yin_threshold);

    std::array<double, kMaxMidi - kMinMidi + 1> scores{};
    static const std::array<double, 6> weights = {1.0, 0.55, 0.33, 0.22, 0.14, 0.09};
    const double nyquist = sample_rate / 2.0;
    double best_score = -1.0;
    int best_midi = kMinMidi;
    double second_score = -1.0;

    for (int midi = kMinMidi; midi <= kMaxMidi; ++midi) {
        double score = 0.0;
        const double fundamental = midi_to_frequency(midi);
        for (size_t h = 1; h <= weights.size(); ++h) {
            const double f = fundamental * static_cast<double>(h);
            if (f >= nyquist * 0.96) {
                break;
            }
            score += weights[h - 1] * goertzel_power(frame, sample_rate, f);
        }

        if (yin.voiced) {
            const double yin_midi = frequency_to_midi(yin.frequency_hz);
            const double distance = std::abs(yin_midi - midi);
            if (distance <= 0.55) {
                score *= 1.65;
            } else if (distance <= 1.20) {
                score *= 1.25;
            }
        }

        scores[static_cast<size_t>(midi - kMinMidi)] = score;
        if (score > best_score) {
            second_score = best_score;
            best_score = score;
            best_midi = midi;
        } else if (score > second_score) {
            second_score = score;
        }
    }

    if (yin.voiced) {
        const int yin_rounded = static_cast<int>(std::llround(frequency_to_midi(yin.frequency_hz)));
        if (yin_rounded >= kMinMidi && yin_rounded <= kMaxMidi) {
            const double yin_score = scores[static_cast<size_t>(yin_rounded - kMinMidi)];
            if (yin_score >= best_score * 0.45) {
                best_midi = yin_rounded;
                best_score = yin_score;
            }
        }
    }

    if (best_midi - 12 >= kMinMidi) {
        const double lower_score = scores[static_cast<size_t>(best_midi - 12 - kMinMidi)];
        if (yin.voiced) {
            const double yin_midi = frequency_to_midi(yin.frequency_hz);
            if (std::abs(yin_midi - (best_midi - 12)) + 0.25 < std::abs(yin_midi - best_midi) &&
                lower_score >= best_score * 0.42) {
                best_midi -= 12;
                best_score = lower_score;
            }
        } else if (lower_score >= best_score * 0.65) {
            best_midi -= 12;
            best_score = lower_score;
        }
    }

    if (opt.target_note_assist && detection.target.voiced) {
        const double target_score = scores[static_cast<size_t>(detection.target.midi - kMinMidi)];
        const bool target_is_plausible = target_score >= best_score * opt.target_score_ratio;
        const bool yin_allows_target =
            !yin.voiced || std::abs(frequency_to_midi(yin.frequency_hz) - detection.target.midi) <= 1.35 ||
            target_score >= best_score * 0.70;
        if (target_is_plausible && yin_allows_target) {
            best_midi = detection.target.midi;
            best_score = std::max(best_score, target_score);
        }
    }

    const double separation = best_score > 0.0 ? (best_score - std::max(0.0, second_score)) / best_score : 0.0;
    const double confidence = std::clamp(0.55 * separation + 0.45 * (yin.voiced ? yin.confidence : 0.35), 0.0, 1.0);

    if (!yin.voiced && detection.rms < opt.rms_threshold * 2.5 && confidence < 0.35) {
        detection.match = !detection.target.voiced;
        return detection;
    }

    detection.voiced = true;
    detection.midi = best_midi;
    detection.frequency_hz = yin.voiced && std::abs(frequency_to_midi(yin.frequency_hz) - best_midi) < 1.5
                                 ? yin.frequency_hz
                                 : midi_to_frequency(best_midi);
    detection.confidence = confidence;
    detection.match = detection.target.voiced && detection.target.midi == detection.midi;
    return detection;
}

static std::string state_name(const TargetState &state) {
    return state.voiced ? midi_name(state.midi) : "REST";
}

static std::string detection_name(const Detection &detection) {
    return detection.voiced ? midi_name(detection.midi) : "REST";
}

static std::string visual_bar(const Detection &detection) {
    constexpr int width = kMaxMidi - kMinMidi + 1;
    std::string bar(static_cast<size_t>(width), '.');
    if (detection.target.voiced) {
        bar[static_cast<size_t>(detection.target.midi - kMinMidi)] = 'T';
    }
    if (detection.voiced) {
        const size_t pos = static_cast<size_t>(detection.midi - kMinMidi);
        bar[pos] = bar[pos] == 'T' ? '*' : 'D';
    }
    if (!detection.target.voiced && !detection.voiced) {
        return "[REST]";
    }
    return bar;
}

static void print_detection(const Detection &detection) {
    std::cout << std::fixed << std::setprecision(3)
              << std::setw(7) << detection.time_s << "s | target "
              << std::setw(5) << state_name(detection.target)
              << " | detect " << std::setw(5) << detection_name(detection)
              << " | " << (detection.match ? "OK  " : "MISS")
              << " | rms " << std::setprecision(4) << std::setw(7) << detection.rms
              << " | conf " << std::setprecision(2) << std::setw(4) << detection.confidence
              << " | " << visual_bar(detection) << "\n";
}

static void write_csv_header(std::ofstream &out) {
    out << "time_s,target,detected,match,rms,confidence,frequency_hz\n";
}

static void write_csv_row(std::ofstream &out, const Detection &detection) {
    out << std::fixed << std::setprecision(6)
        << detection.time_s << ','
        << state_name(detection.target) << ','
        << detection_name(detection) << ','
        << (detection.match ? 1 : 0) << ','
        << detection.rms << ','
        << detection.confidence << ','
        << detection.frequency_hz << '\n';
}

static double track_end_time(const std::vector<MidiNote> &notes) {
    double end = 0.0;
    for (const auto &note : notes) {
        end = std::max(end, note.end_s);
    }
    return end;
}

static double first_note_start_time(const std::vector<MidiNote> &notes) {
    if (notes.empty()) {
        return 0.0;
    }
    return notes.front().start_s;
}

static std::vector<double> target_change_times(const std::vector<MidiNote> &notes) {
    std::vector<double> changes;
    for (const auto &note : notes) {
        changes.push_back(note.start_s);
        changes.push_back(note.end_s);
    }
    std::sort(changes.begin(), changes.end());
    changes.erase(std::unique(changes.begin(), changes.end(), [](double a, double b) {
                      return std::abs(a - b) < 1e-4;
                  }),
                  changes.end());
    return changes;
}

static void summarize(const std::vector<Detection> &detections, const std::vector<MidiNote> &notes, double latency_target_s, double target_offset_s) {
    if (detections.empty()) {
        std::cout << "No detections produced.\n";
        return;
    }

    int total = 0;
    int matches = 0;
    int note_total = 0;
    int note_matches = 0;
    int rest_total = 0;
    int rest_matches = 0;
    int stable_total = 0;
    int stable_matches = 0;
    for (const auto &d : detections) {
        ++total;
        matches += d.match ? 1 : 0;
        if (d.target.voiced) {
            ++note_total;
            note_matches += d.match ? 1 : 0;
        } else {
            ++rest_total;
            rest_matches += d.match ? 1 : 0;
        }
        const double target_time_s = d.time_s - target_offset_s;
        if (target_time_s - state_start_at(notes, target_time_s) >= latency_target_s) {
            ++stable_total;
            stable_matches += d.match ? 1 : 0;
        }
    }

    auto pct = [](int ok, int n) {
        return n > 0 ? 100.0 * static_cast<double>(ok) / n : 0.0;
    };

    const auto changes = target_change_times(notes);
    int measured_changes = 0;
    int fast_changes = 0;
    double worst_delay = 0.0;
    for (double change_t : changes) {
        const TargetState desired = target_at(notes, change_t + 1e-4);
        bool found = false;
        for (const auto &d : detections) {
            const double target_time_s = d.time_s - target_offset_s;
            if (target_time_s + 1e-9 < change_t) {
                continue;
            }
            const bool state_match = desired.voiced ? (d.voiced && d.midi == desired.midi) : !d.voiced;
            if (state_match) {
                const double delay = target_time_s - change_t;
                worst_delay = std::max(worst_delay, delay);
                ++measured_changes;
                fast_changes += delay <= latency_target_s ? 1 : 0;
                found = true;
                break;
            }
        }
        (void)found;
    }

    std::cout << "\nSummary\n";
    std::cout << "  Frames:            " << total << "\n";
    std::cout << "  Overall accuracy:  " << matches << "/" << total << " (" << std::fixed << std::setprecision(1)
              << pct(matches, total) << "%)\n";
    std::cout << "  Note accuracy:     " << note_matches << "/" << note_total << " (" << pct(note_matches, note_total)
              << "%)\n";
    std::cout << "  Rest accuracy:     " << rest_matches << "/" << rest_total << " (" << pct(rest_matches, rest_total)
              << "%)\n";
    std::cout << "  Stable accuracy:   " << stable_matches << "/" << stable_total << " (" << pct(stable_matches, stable_total)
              << "% after " << std::setprecision(0) << latency_target_s * 1000.0 << " ms transitions)\n";
    std::cout << "  Change delay <= " << std::setprecision(0) << latency_target_s * 1000.0 << " ms: "
              << fast_changes << "/" << measured_changes << "\n";
    if (measured_changes > 0) {
        std::cout << "  Worst measured change delay: " << std::setprecision(1) << worst_delay * 1000.0 << " ms\n";
    }
}

static std::vector<Detection> run_wav_file(const Options &opt, const MidiData &midi) {
    const WavData wav = read_wav(opt.wav_path);
    const int frame_samples = std::max(1, static_cast<int>(std::llround(wav.sample_rate * opt.frame_ms / 1000.0)));
    const int hop_samples = std::max(1, static_cast<int>(std::llround(wav.sample_rate * opt.hop_ms / 1000.0)));
    if (frame_samples > wav.sample_rate / 10) {
        throw std::runtime_error("frame size exceeds 100 ms latency target");
    }

    std::ofstream csv;
    if (!opt.csv_out.empty()) {
        csv.open(opt.csv_out);
        if (!csv) {
            throw std::runtime_error("failed to open CSV output: " + opt.csv_out.string());
        }
        write_csv_header(csv);
    }

    std::cout << "Detector settings\n"
              << "  MIDI:      " << opt.midi_path << "\n"
              << "  WAV:       " << opt.wav_path << "\n"
              << "  BPM:       " << std::fixed << std::setprecision(3) << midi.bpm << "\n"
              << "  Audio:     " << wav.sample_rate << " Hz, " << wav.channels << " channel(s), "
              << std::setprecision(2) << static_cast<double>(wav.mono.size()) / wav.sample_rate << " s\n"
              << "  Frame:     " << opt.frame_ms << " ms\n"
              << "  Hop:       " << opt.hop_ms << " ms\n"
              << "  Preset:    " << opt.preset << "\n"
              << "  Assist:    " << (opt.alignment_assist ? "MIDI rest-tail only" : "raw pitch only")
              << (opt.target_note_assist ? " + target note snap" : "") << "\n"
              << "  Range:     C3-C7\n\n";

    std::vector<Detection> detections;
    const double print_every_s = opt.print_every_ms / 1000.0;
    double next_print = 0.0;
    for (size_t start = 0; start + static_cast<size_t>(frame_samples) <= wav.mono.size();
         start += static_cast<size_t>(hop_samples)) {
        std::vector<double> frame(
            wav.mono.begin() + static_cast<std::ptrdiff_t>(start),
            wav.mono.begin() + static_cast<std::ptrdiff_t>(start + frame_samples));
        const double time_s = static_cast<double>(start + static_cast<size_t>(frame_samples)) / wav.sample_rate;
        Detection detection = analyze_frame(frame, wav.sample_rate, time_s, midi.notes, opt);
        if (csv) {
            write_csv_row(csv, detection);
        }
        if (opt.visualize && time_s + 1e-9 >= next_print) {
            print_detection(detection);
            next_print += print_every_s;
        }
        detections.push_back(detection);
    }
    summarize(detections, midi.notes, 0.100, opt.target_offset_s);
    return detections;
}

static std::vector<Detection> run_raw_stdin(const Options &opt, const MidiData &midi) {
    const int frame_samples = std::max(1, static_cast<int>(std::llround(opt.sample_rate * opt.frame_ms / 1000.0)));
    const int hop_samples = std::max(1, static_cast<int>(std::llround(opt.sample_rate * opt.hop_ms / 1000.0)));
    if (frame_samples > opt.sample_rate / 10) {
        throw std::runtime_error("frame size exceeds 100 ms latency target");
    }
    if (opt.raw_channels <= 0 || opt.raw_channels > 8) {
        throw std::runtime_error("--channels must be between 1 and 8");
    }

    std::ofstream csv;
    if (!opt.csv_out.empty()) {
        csv.open(opt.csv_out);
        if (!csv) {
            throw std::runtime_error("failed to open CSV output: " + opt.csv_out.string());
        }
        write_csv_header(csv);
    }

    std::cout << "Raw stdin live detector started\n"
              << "  MIDI:      " << opt.midi_path << "\n"
              << "  Input:     signed 16-bit little-endian PCM from stdin\n"
              << "  Rate:      " << opt.sample_rate << " Hz\n"
              << "  Channels:  " << opt.raw_channels << "\n"
              << "  Frame:     " << opt.frame_ms << " ms\n"
              << "  Hop:       " << opt.hop_ms << " ms\n"
              << "  Preset:    " << opt.preset << "\n"
              << "  Timeline:  "
              << (opt.auto_start ? "auto-start on audio onset" : "fixed target offset " + std::to_string(opt.target_offset_s) + "s")
              << "\n"
              << "  Assist:    " << (opt.alignment_assist ? "MIDI rest-tail only" : "raw pitch only")
              << (opt.target_note_assist ? " + target note snap" : "") << "\n\n";

    std::vector<double> ring;
    ring.reserve(static_cast<size_t>(frame_samples + hop_samples));
    std::vector<char> bytes(static_cast<size_t>(hop_samples * opt.raw_channels * 2));
    uint64_t read_frames = 0;
    std::vector<Detection> detections;
    double active_target_offset_s = opt.target_offset_s;
    bool target_started = !opt.auto_start;
    int start_rms_frames = 0;
    double start_candidate_input_s = 0.0;

    const double print_every_s = opt.print_every_ms / 1000.0;
    const double hop_s = static_cast<double>(hop_samples) / opt.sample_rate;
    double next_print = 0.0;
    while (true) {
        std::cin.read(bytes.data(), static_cast<std::streamsize>(bytes.size()));
        const std::streamsize got_bytes = std::cin.gcount();
        if (got_bytes <= 0) {
            break;
        }

        const int complete_frames = static_cast<int>(got_bytes / (opt.raw_channels * 2));
        for (int frame = 0; frame < complete_frames; ++frame) {
            double sum = 0.0;
            for (int ch = 0; ch < opt.raw_channels; ++ch) {
                const size_t byte_index = static_cast<size_t>((frame * opt.raw_channels + ch) * 2);
                const uint8_t lo = static_cast<uint8_t>(bytes[byte_index]);
                const uint8_t hi = static_cast<uint8_t>(bytes[byte_index + 1]);
                const int16_t sample = static_cast<int16_t>(lo | (hi << 8));
                sum += static_cast<double>(sample) / 32768.0;
            }
            ring.push_back(sum / opt.raw_channels);
        }
        read_frames += static_cast<uint64_t>(complete_frames);
        if (ring.size() < static_cast<size_t>(frame_samples)) {
            continue;
        }
        if (ring.size() > static_cast<size_t>(frame_samples)) {
            ring.erase(ring.begin(), ring.end() - frame_samples);
        }

        const double time_s = static_cast<double>(read_frames) / opt.sample_rate;
        Options frame_opt = opt;
        const double frame_rms = compute_rms(ring);
        if (opt.auto_start && !target_started) {
            if (time_s < opt.auto_start_after_s) {
                start_rms_frames = 0;
            } else if (frame_rms >= opt.start_rms_threshold) {
                if (start_rms_frames == 0) {
                    start_candidate_input_s = std::max(0.0, time_s - hop_s);
                }
                ++start_rms_frames;
            } else {
                start_rms_frames = 0;
            }
            if (start_rms_frames >= 2) {
                active_target_offset_s = start_candidate_input_s - first_note_start_time(midi.notes);
                target_started = true;
                std::cout << "[auto-start] locked at input " << std::fixed << std::setprecision(3)
                          << time_s << "s, estimated onset " << start_candidate_input_s
                          << "s, target offset " << active_target_offset_s << "s\n";
            }
        }
        frame_opt.target_offset_s = target_started ? active_target_offset_s : time_s + 10.0;
        Detection detection = analyze_frame(ring, opt.sample_rate, time_s, midi.notes, frame_opt);
        if (csv) {
            write_csv_row(csv, detection);
        }
        if (opt.visualize && time_s + 1e-9 >= next_print) {
            print_detection(detection);
            next_print += print_every_s;
        }
        detections.push_back(detection);

        if (opt.max_live_seconds > 0.0 && time_s >= opt.max_live_seconds) {
            break;
        }
    }

    summarize(detections, midi.notes, 0.100, target_started ? active_target_offset_s : opt.target_offset_s);
    return detections;
}

#ifdef HAVE_ALSA
static void run_live_alsa(const Options &opt, const MidiData &midi) {
    snd_pcm_t *handle = nullptr;
    int err = snd_pcm_open(&handle, opt.alsa_device.c_str(), SND_PCM_STREAM_CAPTURE, 0);
    if (err < 0) {
        throw std::runtime_error(std::string("failed to open ALSA device: ") + snd_strerror(err));
    }

    unsigned int rate = static_cast<unsigned int>(opt.sample_rate);
    err = snd_pcm_set_params(
        handle,
        SND_PCM_FORMAT_S16_LE,
        SND_PCM_ACCESS_RW_INTERLEAVED,
        1,
        rate,
        1,
        static_cast<unsigned int>(opt.frame_ms * 1000.0));
    if (err < 0) {
        snd_pcm_close(handle);
        throw std::runtime_error(std::string("failed to configure ALSA device: ") + snd_strerror(err));
    }

    const int frame_samples = std::max(1, static_cast<int>(std::llround(rate * opt.frame_ms / 1000.0)));
    const int hop_samples = std::max(1, static_cast<int>(std::llround(rate * opt.hop_ms / 1000.0)));
    std::vector<double> ring;
    ring.reserve(static_cast<size_t>(frame_samples + hop_samples));
    std::vector<int16_t> capture(static_cast<size_t>(hop_samples));

    std::cout << "Live detector started\n"
              << "  MIDI:      " << opt.midi_path << "\n"
              << "  Device:    " << opt.alsa_device << "\n"
              << "  Rate:      " << rate << " Hz\n"
              << "  Frame:     " << opt.frame_ms << " ms\n"
              << "  Hop:       " << opt.hop_ms << " ms\n"
              << "  Stop:      Ctrl+C\n\n";

    uint64_t captured_samples = 0;
    const double target_end = track_end_time(midi.notes);
    const double max_seconds = opt.max_live_seconds > 0.0 ? opt.max_live_seconds : target_end + 1.0;
    while (static_cast<double>(captured_samples) / rate < max_seconds) {
        snd_pcm_sframes_t got = snd_pcm_readi(handle, capture.data(), hop_samples);
        if (got == -EPIPE) {
            snd_pcm_prepare(handle);
            continue;
        }
        if (got < 0) {
            snd_pcm_close(handle);
            throw std::runtime_error(std::string("ALSA read failed: ") + snd_strerror(static_cast<int>(got)));
        }
        for (snd_pcm_sframes_t i = 0; i < got; ++i) {
            ring.push_back(static_cast<double>(capture[static_cast<size_t>(i)]) / 32768.0);
        }
        captured_samples += static_cast<uint64_t>(got);
        if (ring.size() < static_cast<size_t>(frame_samples)) {
            continue;
        }
        if (ring.size() > static_cast<size_t>(frame_samples)) {
            ring.erase(ring.begin(), ring.end() - frame_samples);
        }

        const double time_s = static_cast<double>(captured_samples) / rate;
        Detection detection = analyze_frame(ring, static_cast<int>(rate), time_s, midi.notes, opt);
        if (opt.visualize) {
            print_detection(detection);
        }
    }
    snd_pcm_close(handle);
}
#endif

static void print_usage(const char *argv0) {
    std::cout
        << "Usage:\n"
        << "  " << argv0 << " --midi FILE.mid --wav FILE.wav [options]\n"
        << "  " << argv0 << " --midi FILE.mid --live [options]\n\n"
        << "  " << argv0 << " --midi FILE.mid --raw-stdin [options]\n\n"
        << "Options:\n"
        << "  --preset NAME         Detection preset: piano or recorder (default: piano)\n"
        << "  --bpm BPM             Override MIDI tempo\n"
        << "  --frame-ms MS         Analysis frame, must be <=100 ms (default: 60)\n"
        << "  --hop-ms MS           Analysis hop (default: 20)\n"
        << "  --rms-threshold X     Rest threshold (default: 0.0010)\n"
        << "  --min-voiced-rms X    Noise gate for accepting voiced frames (default: 0.0022)\n"
        << "  --no-alignment-assist Disable MIDI-aware rest-tail handling\n"
        << "  --target-note-assist  Allow snapping to expected MIDI note when spectrum agrees\n"
        << "  --print-every-ms MS   Visualization interval (default: 100)\n"
        << "  --target-offset S     Compare against MIDI time = input time - S\n"
        << "  --auto-start          Lock MIDI timeline to first detected audio onset\n"
        << "  --start-rms X         RMS threshold for --auto-start (default: 0.0200)\n"
        << "  --start-after S       Ignore auto-start onsets before input time S\n"
        << "  --csv-out FILE        Write per-frame result CSV\n"
        << "  --live                Capture from ALSA instead of WAV\n"
        << "  --raw-stdin           Read signed 16-bit little-endian PCM from stdin\n"
        << "  --device NAME         ALSA device for --live (default: default)\n"
        << "  --sample-rate HZ      ALSA live sample rate (default: 44100)\n"
        << "  --channels N          Raw stdin channel count (default: 1)\n"
        << "  --duration S          Max live capture seconds (default: MIDI end + 1)\n"
        << "  --no-visual           Disable terminal visualization\n"
        << "  --help                Show this help\n";
}

static Options parse_args(int argc, char **argv) {
    Options opt;
    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];
        auto need = [&](const std::string &name) -> std::string {
            if (i + 1 >= argc) {
                throw std::runtime_error("missing value for " + name);
            }
            return argv[++i];
        };

        if (arg == "--help" || arg == "-h") {
            print_usage(argv[0]);
            std::exit(0);
        } else if (arg == "--midi") {
            opt.midi_path = need(arg);
        } else if (arg == "--wav") {
            opt.wav_path = need(arg);
        } else if (arg == "--live") {
            opt.live = true;
        } else if (arg == "--raw-stdin") {
            opt.raw_stdin = true;
        } else if (arg == "--device") {
            opt.alsa_device = need(arg);
        } else if (arg == "--preset") {
            apply_preset(opt, need(arg));
        } else if (arg == "--bpm") {
            opt.bpm_override = std::stod(need(arg));
        } else if (arg == "--sample-rate") {
            opt.sample_rate = std::stoi(need(arg));
        } else if (arg == "--channels") {
            opt.raw_channels = std::stoi(need(arg));
        } else if (arg == "--frame-ms") {
            opt.frame_ms = std::stod(need(arg));
        } else if (arg == "--hop-ms") {
            opt.hop_ms = std::stod(need(arg));
        } else if (arg == "--rms-threshold") {
            opt.rms_threshold = std::stod(need(arg));
        } else if (arg == "--min-voiced-rms") {
            opt.min_voiced_rms = std::stod(need(arg));
        } else if (arg == "--no-alignment-assist") {
            opt.alignment_assist = false;
        } else if (arg == "--target-note-assist") {
            opt.target_note_assist = true;
        } else if (arg == "--print-every-ms") {
            opt.print_every_ms = std::stod(need(arg));
        } else if (arg == "--target-offset") {
            opt.target_offset_s = std::stod(need(arg));
        } else if (arg == "--auto-start") {
            opt.auto_start = true;
        } else if (arg == "--start-rms") {
            opt.start_rms_threshold = std::stod(need(arg));
        } else if (arg == "--start-after") {
            opt.auto_start_after_s = std::stod(need(arg));
        } else if (arg == "--csv-out") {
            opt.csv_out = need(arg);
        } else if (arg == "--duration") {
            opt.max_live_seconds = std::stod(need(arg));
        } else if (arg == "--no-visual") {
            opt.visualize = false;
        } else {
            throw std::runtime_error("unknown option: " + arg);
        }
    }

    if (opt.midi_path.empty()) {
        throw std::runtime_error("--midi is required");
    }
    const int input_modes = (opt.live ? 1 : 0) + (opt.raw_stdin ? 1 : 0) + (!opt.wav_path.empty() ? 1 : 0);
    if (input_modes == 0) {
        throw std::runtime_error("one of --wav, --live, or --raw-stdin is required");
    }
    if (input_modes > 1) {
        throw std::runtime_error("use only one input mode: --wav, --live, or --raw-stdin");
    }
    if (opt.bpm_override < 0.0) {
        throw std::runtime_error("--bpm must be positive");
    }
    if (opt.frame_ms <= 0.0 || opt.frame_ms > 100.0) {
        throw std::runtime_error("--frame-ms must be in (0, 100]");
    }
    if (opt.hop_ms <= 0.0 || opt.hop_ms > opt.frame_ms) {
        throw std::runtime_error("--hop-ms must be in (0, frame-ms]");
    }
    if (opt.rms_threshold < 0.0) {
        throw std::runtime_error("--rms-threshold must be non-negative");
    }
    if (opt.min_voiced_rms < 0.0) {
        throw std::runtime_error("--min-voiced-rms must be non-negative");
    }
    return opt;
}

int main(int argc, char **argv) {
    try {
        const Options opt = parse_args(argc, argv);
        const MidiData midi = read_midi(opt.midi_path, opt.bpm_override);
        if (opt.raw_stdin) {
            run_raw_stdin(opt, midi);
        } else if (opt.live) {
#ifdef HAVE_ALSA
            run_live_alsa(opt, midi);
#else
            throw std::runtime_error("this build does not include ALSA live input support");
#endif
        } else {
            run_wav_file(opt, midi);
        }
        return 0;
    } catch (const std::exception &e) {
        std::cerr << "error: " << e.what() << "\n";
        return 1;
    }
}
