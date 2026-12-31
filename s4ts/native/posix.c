// What macOS and Linux do alike. There is one window for each settings folder. A lock decides which copy of S4TS runs,
// and a socket lets a later copy ask it to show its window. Connecting is the whole request.
#define _GNU_SOURCE
#include "s4ts.h"

#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

enum { SHOWN = 0, OURS, NO_FOLDER, SILENT, NO_SOCKET };
enum { WAIT_MS = 10000 };  // For the other copy to finish starting or quitting.

static int locked = -1, listening = -1;
static struct sockaddr_un address;

// The folder is private and never cleaned up, but its path can be too long for a socket.
static bool name_socket(const char *folder) {
    address.sun_family = AF_UNIX;
    int size = snprintf(address.sun_path, sizeof address.sun_path, "%s/instance.sock", folder);
    if (size < (int)sizeof address.sun_path) return true;
    uint64_t hash = 14695981039346656037u;
    for (const char *at = folder; *at; at++) hash = (hash ^ (uint8_t)*at) * 1099511628211u;
    const char *temporary = getenv("TMPDIR");
    size = snprintf(address.sun_path, sizeof address.sun_path, "%s/s4ts-%016llx", temporary ? temporary : "/tmp", (unsigned long long)hash);
    return size < (int)sizeof address.sun_path;
}

static void *answer(void *unused) {
    (void)unused;
    for (;;) {
        int other = accept(listening, NULL, NULL);
        if (other < 0) {
            if (errno == EINTR || errno == ECONNABORTED) continue;
            return NULL;
        }
        s4ts_happened(S4TS_SHOW, 0);
        ssize_t sent = write(other, "shown", 5);
        (void)sent;
        close(other);
    }
}

static bool ask_other(int wait_ms) {
    int other = socket(AF_UNIX, SOCK_STREAM, 0);
    if (other < 0) return false;
    char reply;
    struct pollfd until = {.fd = other, .events = POLLIN};
    // The system accepts for a copy that is busy or quitting, so wait until it says something.
    bool shown = !connect(other, (struct sockaddr *)&address, sizeof address) && poll(&until, 1, wait_ms) == 1 && read(other, &reply, 1) == 1;
    close(other);
    return shown;
}

int32_t s4ts_instance_start(const uint8_t *text, size_t size) {
    char *folder = s4ts_string(text, size), path[1200];
    if (!folder || !name_socket(folder)) {
        free(folder);
        return NO_FOLDER;
    }
    snprintf(path, sizeof path, "%s/instance.lock", folder);
    free(folder);
    locked = open(path, O_RDWR | O_CREAT | O_CLOEXEC, 0600);
    if (locked < 0) return NO_FOLDER;
    for (int waited = 0; flock(locked, LOCK_EX | LOCK_NB); waited += 50) {
        if (ask_other(WAIT_MS - waited > 0 ? WAIT_MS - waited : 0)) return SHOWN;
        if (waited >= WAIT_MS) return SILENT;
        nanosleep(&(struct timespec){0, 50000000}, NULL);
    }
    unlink(address.sun_path);  // Left by a crash, as the lock is ours.
    listening = socket(AF_UNIX, SOCK_STREAM, 0);
    pthread_t thread;
    if (listening < 0 || fcntl(listening, F_SETFD, FD_CLOEXEC) || bind(listening, (struct sockaddr *)&address, sizeof address) ||
        listen(listening, 8) || pthread_create(&thread, NULL, answer, NULL)) return NO_SOCKET;
    pthread_detach(thread);
    return OURS;
}

void s4ts_instance_end(void) {
    if (listening >= 0) unlink(address.sun_path);
    if (locked >= 0) close(locked);
}

// Where this program is.
uint64_t s4ts_program(void) {
    char path[4096];
#ifdef __APPLE__
    uint32_t size = sizeof path;
    if (_NSGetExecutablePath(path, &size)) return 0;
#else
    ssize_t size = readlink("/proc/self/exe", path, sizeof path - 1);
    if (size < 0) return 0;
    path[size] = 0;
#endif
    char *real = realpath(path, NULL);
    return real ? s4ts_bytes_keep(real, strlen(real)) : 0;
}

// Some work can't be stopped, such as a driver that hangs. S4TS doesn't wait for it.
void s4ts_leave(int32_t code) {
#ifdef __linux__
    s4ts_clipboard_hand_over();
#endif
    fflush(NULL);
    _exit(code);
}
