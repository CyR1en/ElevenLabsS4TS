#define _GNU_SOURCE
#include "s4ts.h"

#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#endif

// The work that S4TS does aside waits in C, for a server or for sound to end. Blood would start only
// as many threads as there are processors, so on a small computer a recording could have to wait.
__attribute__((constructor)) static void make_room(void) {
#ifdef _WIN32
    if (!GetEnvironmentVariableW(L"BLOOD_THREADS", NULL, 0)) SetEnvironmentVariableW(L"BLOOD_THREADS", L"16");
#else
    setenv("BLOOD_THREADS", "16", 0);
#endif
}

struct bytes { size_t size; uint8_t *data; };

uint64_t s4ts_bytes_keep(void *data, size_t size) {
    struct bytes *bytes = data ? malloc(sizeof *bytes) : NULL;
    if (!bytes) {
        free(data);
        return 0;
    }
    *bytes = (struct bytes){size, data};
    return (uint64_t)(uintptr_t)bytes;
}

uint64_t s4ts_bytes_copy(const void *data, size_t size) {
    void *copy = malloc(size ? size : 1);
    if (copy && size) memcpy(copy, data, size);
    return s4ts_bytes_keep(copy, size);
}

uint64_t s4ts_text(const char *text) { return text ? s4ts_bytes_copy(text, strlen(text)) : 0; }

uint64_t s4ts_bytes_size(uint64_t handle) {
    return handle ? ((struct bytes *)(uintptr_t)handle)->size : 0;
}

void s4ts_bytes_take(uint64_t handle, uint8_t *out, size_t room) {
    struct bytes *bytes = (struct bytes *)(uintptr_t)handle;
    if (!bytes) return;
    if (room >= bytes->size && bytes->size) memcpy(out, bytes->data, bytes->size);
    free(bytes->data);
    free(bytes);
}

char *s4ts_string(const uint8_t *text, size_t size) {
    char *copy = malloc(size + 1);
    if (!copy) return NULL;
    if (size) memcpy(copy, text, size);
    copy[size] = 0;
    return copy;
}

// Far more than there can be at once, so a flag in use is never handed out again.
#define FLAGS 1024
static struct { _Atomic uint64_t owner; atomic_bool set; _Atomic float value; } flags[FLAGS];
static _Atomic uint64_t last_flag;

uint64_t s4ts_flag_new(void) {
    uint64_t flag = atomic_fetch_add(&last_flag, 1) + 1;
    atomic_store(&flags[flag % FLAGS].set, false);
    atomic_store(&flags[flag % FLAGS].value, 0);
    atomic_store(&flags[flag % FLAGS].owner, flag);
    return flag;
}

void s4ts_flag_set(uint64_t flag) {
    if (atomic_load(&flags[flag % FLAGS].owner) == flag) atomic_store(&flags[flag % FLAGS].set, true);
}

bool s4ts_flag_is_set(uint64_t flag) {
    if (!flag) return false;
    return atomic_load(&flags[flag % FLAGS].owner) != flag || atomic_load(&flags[flag % FLAGS].set);
}

void s4ts_flag_report(uint64_t flag, float value) {
    if (flag && atomic_load(&flags[flag % FLAGS].owner) == flag) atomic_store(&flags[flag % FLAGS].value, value);
}

float s4ts_flag_reported(uint64_t flag) {
    return flag && atomic_load(&flags[flag % FLAGS].owner) == flag ? atomic_load(&flags[flag % FLAGS].value) : 0;
}

// Any thread writes, the window's thread reads. One slot is claimed, filled, then published.
#define EVENTS 256
static _Atomic uint64_t events[EVENTS];
static _Atomic uint32_t events_in;
static uint32_t events_out;
static _Atomic uint64_t window;

extern uint64_t blood_ui_post_event(uint64_t host, uint64_t kind, uint64_t mods, int64_t a, int64_t b);

void s4ts_wake_window(uint64_t host) { atomic_store(&window, host); }

uint64_t s4ts_window(void) { return atomic_load(&window); }

void s4ts_wake(void) {
    uint64_t host = atomic_load(&window);
    if (host) blood_ui_post_event(host, 1, 0, 0, 0);  // A tick, which means nothing else.
}

void s4ts_happened(uint32_t kind, uint32_t which) {
    uint32_t at = atomic_fetch_add(&events_in, 1);
    atomic_store(&events[at % EVENTS], (uint64_t)which << 32 | kind);
    s4ts_wake();
}

uint64_t s4ts_next_event(void) {
    if (events_out == atomic_load(&events_in)) return 0;
    uint64_t event = atomic_exchange(&events[events_out % EVENTS], 0);
    if (event) events_out++;  // Otherwise it is still being written.
    return event;
}

#ifndef __linux__
// The UI library can open these itself here.
bool s4ts_open_url(const uint8_t *url, size_t size) { return (void)url, (void)size, false; }
bool s4ts_choose_file(const uint8_t *title, size_t title_size, const uint8_t *name, size_t name_size, const uint8_t *kinds, size_t kinds_size) {
    return (void)title, (void)title_size, (void)name, (void)name_size, (void)kinds, (void)kinds_size, false;
}
uint64_t s4ts_chosen_file(void) { return 0; }
bool s4ts_quit_pressed(void) { return false; }
#endif
