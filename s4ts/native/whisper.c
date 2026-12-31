// Speech recognition on this computer, with the whisper.cpp library that comes beside the app.
// It is loaded when it is first needed, so the app starts without it.
#include "s4ts.h"

#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "vendor/whisper.h"
#include "vendor/ggml-backend.h"

#ifdef _WIN32
#include <windows.h>
#define LIBRARY "whisper.dll"
#define BACKENDS "ggml.dll"
static void *load(const char *path) {
    wchar_t wide[1024];
    if (!MultiByteToWideChar(CP_UTF8, 0, path, -1, wide, 1024)) return NULL;
    for (wchar_t *at = wide; *at; at++) if (*at == L'/') *at = L'\\';  // Windows doesn't load a library from a path with "/".
    return (void *)LoadLibraryExW(wide, NULL, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
}
static void *find(void *library, const char *name) { return (void *)GetProcAddress((HMODULE)library, name); }
#else
#include <dlfcn.h>
#include <unistd.h>
#ifdef __APPLE__
#define LIBRARY "whisper.framework/whisper"
#define BACKENDS LIBRARY
#else
#define LIBRARY "libwhisper.so.1"
#define BACKENDS "libggml.so.1"
#endif
static void *load(const char *path) { return dlopen(path, RTLD_NOW | RTLD_GLOBAL); }
static void *find(void *library, const char *name) { return dlsym(library, name); }
#endif

enum { OK = 0, NO_LIBRARY, NO_MODEL, NO_GPU, FAILED, STOPPED, UNREADABLE };

extern float *s4ts_sound_for_whisper(const uint8_t *data, size_t size, size_t *count);

#define FUNCTIONS(F) \
    F(whisper_context_default_params_by_ref) F(whisper_free_context_params) F(whisper_full_default_params_by_ref) \
    F(whisper_free_params) F(whisper_init_from_file_with_params) F(whisper_free) F(whisper_full) \
    F(whisper_full_n_segments) F(whisper_full_get_segment_text) F(whisper_lang_id) F(whisper_log_set)
#define POINTER(name) static __typeof__(&name) p_##name;
FUNCTIONS(POINTER)
static __typeof__(&ggml_backend_load_all_from_path) p_load_backends;
static __typeof__(&ggml_backend_dev_count) p_device_count;
static __typeof__(&ggml_backend_dev_get) p_device_get;
static __typeof__(&ggml_backend_dev_type) p_device_type;

// One caller at a time, which Blood sees to.
static struct whisper_context *model;
static char *model_path;
static bool model_on_gpu;
static bool library_ready;

static void quiet(enum ggml_log_level level, const char *text, void *data) { (void)level, (void)text, (void)data; }

// `folder` is where the library is, in UTF-8.
static bool open_library(const char *folder) {
    if (library_ready) return true;
    char path[1200];
    snprintf(path, sizeof path, "%s/%s", folder, LIBRARY);
    void *library = load(path);
    if (!library) return false;
    snprintf(path, sizeof path, "%s/%s", folder, BACKENDS);
    void *backends = load(path);
    if (!backends) return false;
#define FIND(name) if (!(p_##name = (__typeof__(p_##name))find(library, #name))) return false;
    FUNCTIONS(FIND)
    p_load_backends = (__typeof__(p_load_backends))find(backends, "ggml_backend_load_all_from_path");
    p_device_count = (__typeof__(p_device_count))find(backends, "ggml_backend_dev_count");
    p_device_get = (__typeof__(p_device_get))find(backends, "ggml_backend_dev_get");
    p_device_type = (__typeof__(p_device_type))find(backends, "ggml_backend_dev_type");
    if (!p_device_type) p_device_type = (__typeof__(p_device_type))find(library, "ggml_backend_dev_type");
    p_whisper_log_set(quiet, NULL);
    if (p_load_backends) p_load_backends(folder);  // One for each kind of processor.
    library_ready = true;
    return true;
}

static bool has_gpu(void) {
    if (!p_device_count || !p_device_get || !p_device_type) return true;  // Then let it try.
    for (size_t i = 0; i < p_device_count(); i++) {
        if (p_device_type(p_device_get(i)) == GGML_BACKEND_DEVICE_TYPE_GPU) return true;
    }
    return false;
}

int32_t s4ts_whisper_open(const uint8_t *folder, size_t folder_size, const uint8_t *path, size_t path_size, bool gpu) {
    char *at = s4ts_string(folder, folder_size), *file = s4ts_string(path, path_size);
    int32_t problem = OK;
    if (!at || !file) problem = FAILED;
    else if (model && model_on_gpu == gpu && !strcmp(model_path, file)) goto done;
    else if (!open_library(at)) problem = NO_LIBRARY;
    else if (gpu && !has_gpu()) problem = NO_GPU;
    else {
        if (model) p_whisper_free(model);
        free(model_path);
        model = NULL, model_path = NULL;
        struct whisper_context_params *options = p_whisper_context_default_params_by_ref();
        options->use_gpu = gpu;
        model = p_whisper_init_from_file_with_params(file, *options);
        p_whisper_free_context_params(options);
        if (model) model_path = file, file = NULL, model_on_gpu = gpu;
        else problem = NO_MODEL;
    }
done:
    free(at);
    free(file);
    return problem;
}

// More than one for each real core makes it slower.
static int threads(void) {
#ifdef _WIN32
    SYSTEM_INFO about;
    GetSystemInfo(&about);
    int count = (int)about.dwNumberOfProcessors / 2;
#else
    int count = (int)sysconf(_SC_NPROCESSORS_ONLN) / 2;
#endif
    return count < 1 ? 1 : count > 8 ? 8 : count;
}

static bool stopped(void *flag) { return s4ts_flag_is_set(*(uint64_t *)flag); }

// `language` is empty to detect it. `hints` are the words to expect.
int32_t s4ts_whisper_listen(const uint8_t *audio, size_t size, const uint8_t *language, size_t language_size,
                            const uint8_t *hints, size_t hints_size, uint64_t flag, uint64_t *text) {
    *text = 0;
    if (!model) return NO_MODEL;
    size_t count = 0;
    float *samples = s4ts_sound_for_whisper(audio, size, &count);
    if (!samples) return UNREADABLE;
    char *in = s4ts_string(language, language_size), *expect = s4ts_string(hints, hints_size);
    int32_t problem = OK;
    if (in && *in && p_whisper_lang_id(in) < 0) *in = 0;
    struct whisper_full_params *options = p_whisper_full_default_params_by_ref(WHISPER_SAMPLING_BEAM_SEARCH);
    options->n_threads = threads();
    options->language = in && *in ? in : "auto";
    options->initial_prompt = expect && *expect ? expect : NULL;
    options->carry_initial_prompt = options->initial_prompt != NULL;
    options->no_context = true;  // What was said earlier would take the room of the hints.
    options->no_timestamps = false;
    options->suppress_nst = true;  // Or "(laughter)" would be read aloud.
    options->print_progress = options->print_realtime = options->print_timestamps = options->print_special = false;
    options->abort_callback = stopped;
    options->abort_callback_user_data = &flag;
    int result = p_whisper_full(model, *options, samples, (int)count);
    if (s4ts_flag_is_set(flag)) problem = STOPPED;
    else if (result) problem = FAILED;
    else {
        size_t length = 0;
        int parts = p_whisper_full_n_segments(model);
        for (int i = 0; i < parts; i++) length += strlen(p_whisper_full_get_segment_text(model, i));
        char *said = malloc(length + 1), *at = said;
        if (!said) problem = FAILED;
        else {
            for (int i = 0; i < parts; i++) {
                const char *part = p_whisper_full_get_segment_text(model, i);
                at = memcpy(at, part, strlen(part)), at += strlen(part);
            }
            *text = s4ts_bytes_keep(said, length);
        }
    }
    p_whisper_free_params(options);
    free(samples);
    free(in);
    free(expect);
    return problem;
}
