// What the native parts of S4TS share. Blood calls only the s4ts_* functions. Each system has one
// file for what only it can do; sound.c, whisper.c and common.c are the same everywhere.
#ifndef S4TS_H
#define S4TS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// Bytes that Blood fetches after a call: ask for the size, copy, then free. 0 is nothing.
uint64_t s4ts_bytes_keep(void *data, size_t size);  // Takes over memory from malloc.
uint64_t s4ts_bytes_copy(const void *data, size_t size);
uint64_t s4ts_text(const char *text);
uint64_t s4ts_bytes_size(uint64_t bytes);
void s4ts_bytes_take(uint64_t bytes, uint8_t *out, size_t room);

// A flag that stops work on another thread, and what that work reports meanwhile.
uint64_t s4ts_flag_new(void);
void s4ts_flag_set(uint64_t flag);
bool s4ts_flag_is_set(uint64_t flag);
void s4ts_flag_report(uint64_t flag, float value);
float s4ts_flag_reported(uint64_t flag);

// What happened outside of Blood. The window is woken for each, from any thread.
enum { S4TS_PRESSED = 1, S4TS_RELEASED, S4TS_CANCELLED, S4TS_KEYS_LOST, S4TS_SHOW, S4TS_MENU, S4TS_LOOK, S4TS_KEYS, S4TS_DOWN, S4TS_CHOSEN };
void s4ts_wake_window(uint64_t host);
uint64_t s4ts_window(void);  // The one from the call above.
void s4ts_wake(void);
void s4ts_happened(uint32_t kind, uint32_t which);
uint64_t s4ts_next_event(void);  // The kind, and `which` in the upper half. 0 if there is none.

// A copy of text from Blood that ends in a zero, for the system's functions. Free it.
char *s4ts_string(const uint8_t *text, size_t size);

#ifdef __linux__
void s4ts_clipboard_hand_over(void);
#endif

#endif
