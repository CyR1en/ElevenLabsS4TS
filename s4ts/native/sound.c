// The microphone and the speakers, through miniaudio.
#include "s4ts.h"

#include <math.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MA_NO_ENCODING
#define MA_NO_FLAC
#define MA_NO_GENERATION
#define MA_NO_ENGINE
#define MA_NO_NODE_GRAPH
#define MA_NO_RESOURCE_MANAGER
#define MA_NO_NULL
#define MA_NO_DSOUND
#define MA_NO_WINMM
#define MA_NO_JACK
#ifdef __APPLE__
#define MA_NO_RUNTIME_LINKING  // Apple refuses to notarize the alternative.
#endif
#define MINIAUDIO_IMPLEMENTATION
#include "vendor/miniaudio.h"

enum {
    OK = 0, NO_SERVICE, NO_DEVICE, LOST_DEVICE, BUSY, NOT_STARTED, NOTHING_HEARD, TOO_SHORT, SILENT, UNREADABLE,
    EMPTY, STALLED, NOT_RECORDING, NO_MEMORY
};

#define MAX_SECONDS 120
#define MIN_SECONDS 0.25
#define SILENCE_SPAN 200  // Peak to peak in 16-bit steps, about -50 dBFS. Ignores an offset.
#define STALL_MS 5000

static struct { ma_mutex lock; ma_context context; bool started; } sound;

static struct {
    ma_device device;
    bool open;
    ma_int16 *samples;
    size_t room;
    _Atomic size_t count;
    _Atomic float level;
} microphone;

// Guards the context, and is made before main runs, as there may be no thread to race with yet.
static ma_mutex *lock(void) {
    static ma_spinlock making;
    static bool made;
    ma_spinlock_lock(&making);
    if (!made) made = ma_mutex_init(&sound.lock) == MA_SUCCESS;
    ma_spinlock_unlock(&making);
    return &sound.lock;
}

static bool start_service(void) {
    ma_mutex_lock(lock());
    if (!sound.started) {
        ma_context_config config = ma_context_config_init();
        config.pulse.pApplicationName = "S4TS";
        config.jack.pClientName = "S4TS";
        config.threadPriority = ma_thread_priority_highest;
        ma_backend wanted[] = {ma_backend_wasapi, ma_backend_coreaudio, ma_backend_pulseaudio, ma_backend_alsa};
        sound.started = ma_context_init(wanted, 4, &config, &sound.context) == MA_SUCCESS;
    }
    ma_mutex_unlock(&sound.lock);
    return sound.started;
}

// The name of the sound service, then for each device: whether it is the default, its ID in hex
// and its name. Zeros separate them.
uint64_t s4ts_sound_devices(bool input) {
    if (!start_service()) return 0;
    ma_mutex_lock(&sound.lock);
    ma_device_info *outputs, *inputs;
    ma_uint32 output_count, input_count;
    ma_result result = ma_context_get_devices(&sound.context, &outputs, &output_count, &inputs, &input_count);
    if (result != MA_SUCCESS) {
        ma_mutex_unlock(&sound.lock);
        return 0;
    }
    ma_device_info *found = input ? inputs : outputs;
    ma_uint32 count = input ? input_count : output_count;
    const char *service = ma_get_backend_name(sound.context.backend);
    size_t room = strlen(service) + 1 + count * (4 + 2 * sizeof(ma_device_id) + sizeof found->name);
    char *text = malloc(room), *at = text;
    if (text) {
        at += sprintf(at, "%s", service) + 1;
        for (ma_uint32 i = 0; i < count; i++) {
            at += sprintf(at, "%d", found[i].isDefault != 0) + 1;
            const uint8_t *id = (const uint8_t *)&found[i].id;
            size_t used = sizeof found[i].id;
            while (used && !id[used - 1]) used--;
            for (size_t k = 0; k < used; k++) at += sprintf(at, "%02x", id[k]);
            at++;
            at += snprintf(at, sizeof found->name, "%s", found[i].name) + 1;
        }
    }
    ma_mutex_unlock(&sound.lock);
    return s4ts_bytes_keep(text, at - text);
}

static bool read_id(const uint8_t *hex, size_t size, ma_device_id *id) {
    memset(id, 0, sizeof *id);
    if (size > 2 * sizeof *id) size = 2 * sizeof *id;
    for (size_t i = 0; i + 1 < size; i += 2) {
        char pair[3] = {hex[i], hex[i + 1], 0};
        ((uint8_t *)id)[i / 2] = (uint8_t)strtoul(pair, NULL, 16);
    }
    return size > 0;
}

// 0 at -60 dBFS or quieter, 1 at full scale.
static float loudness(double squares, size_t count) {
    double rms = count ? sqrt(squares / count) : 0;
    double level = 1 + log10(rms > 1e-9 ? rms : 1e-9) / 3;
    return level < 0 ? 0 : level > 1 ? 1 : (float)level;
}

static void hear(ma_device *device, void *out, const void *in, ma_uint32 frames) {
    (void)device, (void)out;
    const ma_int16 *samples = in;
    double squares = 0;
    for (ma_uint32 i = 0; i < frames; i++) squares += (samples[i] / 32768.0) * (samples[i] / 32768.0);
    atomic_store(&microphone.level, loudness(squares, frames));
    size_t count = atomic_load(&microphone.count), left = microphone.room - count;
    size_t taken = frames < left ? frames : left;
    memcpy(microphone.samples + count, samples, taken * sizeof *samples);
    atomic_store(&microphone.count, count + taken);
}

// These three run on one thread, in turn.
int32_t s4ts_microphone_open(const uint8_t *hex, size_t size) {
    if (microphone.open) return BUSY;
    if (!start_service()) return NO_SERVICE;
    ma_device_id id;
    ma_device_config config = ma_device_config_init(ma_device_type_capture);
    config.capture.pDeviceID = read_id(hex, size, &id) ? &id : NULL;
    config.capture.format = ma_format_s16;
    config.capture.channels = 1;
    config.dataCallback = hear;
    config.noFixedSizedCallback = true;
    ma_mutex_lock(&sound.lock);
    ma_result result = ma_device_init(&sound.context, &config, &microphone.device);
    ma_mutex_unlock(&sound.lock);
    if (result == MA_NO_DEVICE) return NO_DEVICE;
    if (result != MA_SUCCESS) return LOST_DEVICE;
    microphone.room = (size_t)MAX_SECONDS * microphone.device.sampleRate;
    microphone.samples = malloc(microphone.room * sizeof(ma_int16));
    microphone.count = 0;
    int32_t problem = !microphone.samples ? NO_MEMORY : OK;
    if (!problem && ma_device_start(&microphone.device) != MA_SUCCESS) problem = NOT_STARTED;
    if (problem) {
        ma_device_uninit(&microphone.device);
        free(microphone.samples);
        return problem;
    }
    microphone.open = true;
    return OK;
}

float s4ts_microphone_level(void) { return atomic_load(&microphone.level); }

static void put(uint8_t **at, uint32_t value, int size) {
    for (int i = 0; i < size; i++) *(*at)++ = (uint8_t)(value >> 8 * i);
}

static uint64_t wav(const ma_int16 *samples, size_t count, uint32_t rate) {
    uint32_t size = (uint32_t)(count * 2);
    uint8_t *data = malloc(44 + size), *at = data;
    if (!data) return 0;
    memcpy(at, "RIFF", 4), at += 4;
    put(&at, 36 + size, 4);
    memcpy(at, "WAVEfmt ", 8), at += 8;
    put(&at, 16, 4), put(&at, 1, 2), put(&at, 1, 2), put(&at, rate, 4), put(&at, rate * 2, 4), put(&at, 2, 2), put(&at, 16, 2);
    memcpy(at, "data", 4), at += 4;
    put(&at, size, 4);
    memcpy(at, samples, size);
    return s4ts_bytes_keep(data, 44 + size);
}

int32_t s4ts_microphone_close(bool keep, uint64_t *recording) {
    *recording = 0;
    if (!microphone.open) return NOT_RECORDING;
    uint32_t rate = microphone.device.sampleRate;
    ma_device_uninit(&microphone.device);
    microphone.open = false;
    atomic_store(&microphone.level, 0);
    size_t count = microphone.count;
    int32_t problem = OK;
    if (keep) {
        ma_int16 low = 32767, high = -32768;
        for (size_t i = 0; i < count; i++) {
            if (microphone.samples[i] < low) low = microphone.samples[i];
            if (microphone.samples[i] > high) high = microphone.samples[i];
        }
        if (!count) problem = NOTHING_HEARD;
        else if (count < MIN_SECONDS * rate) problem = TOO_SHORT;
        else if (high - low < SILENCE_SPAN) problem = SILENT;
        else if (!(*recording = wav(microphone.samples, count, rate))) problem = NO_MEMORY;
    }
    free(microphone.samples);
    microphone.samples = NULL;
    return problem;
}

struct voice { float *samples; size_t frames, tail; _Atomic size_t position; float volume; uint64_t flag; };

static void speak(ma_device *device, void *out, const void *in, ma_uint32 frames) {
    (void)in;
    struct voice *voice = device->pUserData;
    float *to = out;
    size_t at = atomic_load(&voice->position);
    size_t left = at < voice->frames ? voice->frames - at : 0;
    size_t count = frames < left ? frames : left;
    double squares = 0;
    for (size_t i = 0; i < count * 2; i++) {
        to[i] = voice->samples[at * 2 + i] * voice->volume;
        squares += to[i] * to[i];
    }
    s4ts_flag_report(voice->flag, loudness(squares, count * 2));
    atomic_store(&voice->position, at + frames);
}

// Returns once the sound has ended, or soon after `flag` is set.
int32_t s4ts_sound_play(const uint8_t *data, size_t size, const uint8_t *hex, size_t hex_size, float volume, uint64_t flag) {
    ma_decoder_config format = ma_decoder_config_init(ma_format_f32, 2, 0);
    ma_decoder decoder;
    if (ma_decoder_init_memory(data, size, &format, &decoder) != MA_SUCCESS) return UNREADABLE;
    uint32_t rate = decoder.outputSampleRate;
    ma_decoder_uninit(&decoder);
    format.sampleRate = rate;
    ma_uint64 frames = 0;
    void *samples = NULL;
    if (ma_decode_memory(data, size, &format, &frames, &samples) != MA_SUCCESS) return UNREADABLE;
    if (!frames) {
        ma_free(samples, NULL);
        return EMPTY;
    }
    struct voice voice = {.samples = samples, .frames = (size_t)frames, .volume = volume, .flag = flag};
    if (!start_service()) {
        ma_free(samples, NULL);
        return NO_SERVICE;
    }
    ma_device_id id;
    ma_device_config config = ma_device_config_init(ma_device_type_playback);
    config.playback.pDeviceID = read_id(hex, hex_size, &id) ? &id : NULL;
    config.playback.format = ma_format_f32;
    config.playback.channels = 2;
    config.sampleRate = rate;  // Systems convert it well themselves.
    config.performanceProfile = ma_performance_profile_conservative;
    config.dataCallback = speak;
    config.pUserData = &voice;
    config.resampling.linear.lpfOrder = MA_MAX_FILTER_ORDER;
    config.pulse.pStreamNamePlayback = "Voice";
    ma_device device;
    ma_mutex_lock(&sound.lock);
    ma_result result = ma_device_init(&sound.context, &config, &device);
    ma_mutex_unlock(&sound.lock);
    int32_t problem = result == MA_SUCCESS ? OK : result == MA_NO_DEVICE ? NO_DEVICE : LOST_DEVICE;
    if (!problem) {
        // What is still queued when the device stops is lost, so end on that much silence.
        ma_uint32 queued = device.playback.internalPeriodSizeInFrames * device.playback.internalPeriods;
        voice.tail = (size_t)((double)queued * rate / device.playback.internalSampleRate) + rate / 20;
        if (s4ts_flag_is_set(flag)) problem = OK;
        else if (ma_device_start(&device) != MA_SUCCESS) problem = NOT_STARTED;
        else {
            size_t last = 0;
            int still = 0;
            while (!s4ts_flag_is_set(flag)) {
                size_t position = atomic_load(&voice.position);
                if (position >= voice.frames + voice.tail) break;
                still = position == last ? still + 20 : 0;
                last = position;
                if (still >= STALL_MS) break;  // An unplugged device may simply stop asking.
                ma_sleep(20);
            }
            if (!s4ts_flag_is_set(flag) && atomic_load(&voice.position) < voice.frames) problem = STALLED;
        }
        ma_device_uninit(&device);
    }
    s4ts_flag_report(flag, 0);
    ma_free(samples, NULL);
    return problem;
}

// The recording as Whisper wants it: 16 kHz, one channel. Used by whisper.c.
float *s4ts_sound_for_whisper(const uint8_t *data, size_t size, size_t *count) {
    ma_decoder_config format = ma_decoder_config_init(ma_format_f32, 1, 16000);
    format.resampling.linear.lpfOrder = MA_MAX_FILTER_ORDER;
    ma_uint64 frames = 0;
    void *samples = NULL;
    if (ma_decode_memory(data, size, &format, &frames, &samples) != MA_SUCCESS) return NULL;
    float *copy = malloc((frames ? frames : 1) * sizeof *copy);
    if (copy) memcpy(copy, samples, frames * sizeof *copy);
    ma_free(samples, NULL);
    *count = (size_t)frames;
    return copy;
}
