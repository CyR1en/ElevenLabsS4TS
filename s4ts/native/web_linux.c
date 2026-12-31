// HTTPS with libcurl, and the keys in the desktop's own store with libsecret. Both are loaded when
// they are first used, so S4TS opens without them.
#define _GNU_SOURCE
#include "s4ts.h"

#include <curl/curl.h>
#include <dlfcn.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { OK = 0, OFFLINE, TIMED_OUT, LOST, TOO_BIG, STOPPED, NOT_WRITTEN };

static __typeof__(&curl_global_init) start;
static CURL *(*make)(void);
static CURLcode (*set)(CURL *, CURLoption, ...), (*get)(CURL *, CURLINFO, ...), (*perform)(CURL *);
static void (*finish)(CURL *);
static struct curl_slist *(*append)(struct curl_slist *, const char *);
static void (*drop)(struct curl_slist *);

static void load_once(void) {
    void *library = dlopen("libcurl.so.4", RTLD_NOW);
    if (!library) library = dlopen("libcurl-gnutls.so.4", RTLD_NOW);
    if (!library) return;
    start = (__typeof__(start))dlsym(library, "curl_global_init");
    set = (__typeof__(set))dlsym(library, "curl_easy_setopt");
    get = (__typeof__(get))dlsym(library, "curl_easy_getinfo");
    perform = (__typeof__(perform))dlsym(library, "curl_easy_perform");
    finish = (__typeof__(finish))dlsym(library, "curl_easy_cleanup");
    append = (__typeof__(append))dlsym(library, "curl_slist_append");
    drop = (__typeof__(drop))dlsym(library, "curl_slist_free_all");
    if (start && set && get && perform && finish && append && drop && !start(CURL_GLOBAL_DEFAULT)) make = (__typeof__(make))dlsym(library, "curl_easy_init");
}

struct work {
    CURL *curl;
    FILE *file;
    uint8_t *data;
    uint64_t size, most, already, flag;
    double quiet, heard;  // In seconds.
    bool started, too_big, unwritten, stopped, silent;
};

static double seconds(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (double)now.tv_sec + (double)now.tv_nsec / 1e9;
}

static size_t receive(char *part, size_t one, size_t count, void *given) {
    struct work *work = given;
    size_t size = one * count;
    work->heard = seconds();
    if (work->file && !work->started) {
        long status = 0;
        get(work->curl, CURLINFO_RESPONSE_CODE, &status);
        if (status == 200 && work->already) {  // The server starts over.
            work->already = 0;
            if (freopen(NULL, "wb", work->file) == NULL) return work->unwritten = true, 0;
        } else if (status != 200 && status != 206) return size;  // Only the status counts.
        work->started = true;
    }
    if (work->already + work->size + size > work->most) return work->too_big = true, 0;
    if (work->file) {
        if (fwrite(part, 1, size, work->file) != size) return work->unwritten = true, 0;
        s4ts_flag_report(work->flag, (float)((double)(work->already + work->size + size) / (double)work->most));
    } else {
        uint8_t *more = realloc(work->data, work->size + size);
        if (!more) return 0;
        memcpy(more + work->size, part, size);
        work->data = more;
    }
    work->size += size;
    return size;
}

static int watch(void *given, curl_off_t all, curl_off_t down, curl_off_t out_all, curl_off_t up) {
    struct work *work = given;
    (void)all, (void)down, (void)out_all;
    static _Thread_local curl_off_t before;
    if (up != before) work->heard = seconds(), before = up;  // A long recording is still on its way.
    work->stopped = s4ts_flag_is_set(work->flag);
    work->silent = seconds() - work->heard > work->quiet;
    return work->stopped || work->silent;
}

static int32_t run(struct work *work, const uint8_t *url, size_t url_size, struct curl_slist *headers, const uint8_t *body, size_t body_size, bool follow, uint32_t total, uint32_t *status) {
    static pthread_once_t once = PTHREAD_ONCE_INIT;
    pthread_once(&once, load_once);
    CURL *curl = make ? make() : NULL;
    char *address = s4ts_string(url, url_size);
    if (!curl || !address) {
        free(address);
        if (curl) finish(curl);
        return OFFLINE;
    }
    work->curl = curl, work->heard = seconds();
    set(curl, CURLOPT_URL, address);
    set(curl, CURLOPT_PROTOCOLS_STR, "https");
    set(curl, CURLOPT_REDIR_PROTOCOLS_STR, "https");
    // Following a redirect could hand the key to another host.
    set(curl, CURLOPT_FOLLOWLOCATION, (long)follow);
    set(curl, CURLOPT_MAXREDIRS, 5L);
    set(curl, CURLOPT_NOSIGNAL, 1L);
    set(curl, CURLOPT_CONNECTTIMEOUT, (long)work->quiet);
    set(curl, CURLOPT_TIMEOUT, (long)total);
    set(curl, CURLOPT_HTTPHEADER, headers);
    set(curl, CURLOPT_WRITEFUNCTION, receive);
    set(curl, CURLOPT_WRITEDATA, work);
    set(curl, CURLOPT_NOPROGRESS, 0L);
    set(curl, CURLOPT_XFERINFOFUNCTION, watch);
    set(curl, CURLOPT_XFERINFODATA, work);
    if (body_size) {
        set(curl, CURLOPT_POST, 1L);
        set(curl, CURLOPT_POSTFIELDSIZE_LARGE, (curl_off_t)body_size);
        set(curl, CURLOPT_POSTFIELDS, body);
    }
    CURLcode code = perform(curl);
    long answer = 0;
    get(curl, CURLINFO_RESPONSE_CODE, &answer);
    finish(curl);
    free(address);
    *status = (uint32_t)answer;
    if (work->stopped) return STOPPED;
    if (work->too_big) return TOO_BIG;
    if (work->unwritten) return NOT_WRITTEN;
    if (code == CURLE_OK) return OK;
    if (code == CURLE_OPERATION_TIMEDOUT || work->silent) return TIMED_OUT;
    return answer ? LOST : code == CURLE_COULDNT_RESOLVE_HOST || code == CURLE_COULDNT_CONNECT || code == CURLE_SSL_CONNECT_ERROR || code == CURLE_PEER_FAILED_VERIFICATION || code == CURLE_COULDNT_RESOLVE_PROXY || code == CURLE_UNSUPPORTED_PROTOCOL ? OFFLINE : LOST;
}

int32_t s4ts_web(const uint8_t *url, size_t url_size, const uint8_t *headers, size_t headers_size, const uint8_t *body, size_t body_size,
                 bool follow, uint32_t quiet, uint32_t total, uint64_t most, uint64_t flag, uint32_t *status, uint64_t *reply) {
    *status = 0, *reply = 0;
    static pthread_once_t once = PTHREAD_ONCE_INIT;
    (void)once;
    struct work work = {.most = most, .flag = flag, .quiet = quiet};
    struct curl_slist *list = NULL;
    char *lines = s4ts_string(headers, headers_size), *rest = lines;
    // libcurl has to be there before it can take a list, so this asks for nothing.
    struct work none = {.quiet = 1};
    if (!make) run(&none, NULL, 0, NULL, NULL, 0, false, 1, status);
    if (make) for (char *line; (line = strsep(&rest, "\n"));) if (*line) list = append(list, line);
    if (make && body_size) list = append(list, "Expect:");
    int32_t problem = run(&work, url, url_size, list, body, body_size, follow, total, status);
    if (list) drop(list);
    free(lines);
    if (problem) {
        free(work.data);
        return problem;
    }
    *reply = work.data ? s4ts_bytes_keep(work.data, work.size) : s4ts_bytes_copy("", 0);
    return OK;
}

int32_t s4ts_web_save(const uint8_t *url, size_t url_size, const uint8_t *path, size_t path_size, uint64_t size, uint64_t flag, uint32_t *status) {
    *status = 0;
    char *name = s4ts_string(path, path_size), range[64];
    FILE *file = name ? fopen(name, "ab") : NULL;
    free(name);
    if (!file || fseeko(file, 0, SEEK_END)) {
        if (file) fclose(file);
        return NOT_WRITTEN;
    }
    struct work work = {.most = size, .flag = flag, .quiet = 60, .file = file, .already = (uint64_t)ftello(file)};
    if (work.already >= size) {
        work.already = 0;
        if (!(work.file = freopen(NULL, "wb", file))) return NOT_WRITTEN;
    }
    uint32_t spare;
    struct work none = {.quiet = 1};
    if (!make) run(&none, NULL, 0, NULL, NULL, 0, false, 1, &spare);
    struct curl_slist *list = NULL;
    snprintf(range, sizeof range, "Range: bytes=%llu-", (unsigned long long)work.already);
    if (make && work.already) list = append(list, range);
    int32_t problem = run(&work, url, url_size, list, NULL, 0, true, 24 * 60 * 60, status);
    if (list) drop(list);
    if (fclose(work.file) && !problem) problem = NOT_WRITTEN;
    return problem;
}

// Each key is an entry of the login keyring, where S4TS 2 kept it too.

struct schema {
    const char *name;
    int flags;
    struct { const char *name; int type; } attributes[32];
    int reserved;
    void *more[7];
};
static const struct schema KEY = {"org.freedesktop.Secret.Generic", 2, {{"service", 0}, {"username", 0}, {NULL, 0}}, 0, {0}};  // 2: any schema.
static char *(*look_up)(const struct schema *, void *, void **, ...);
static int (*store)(const struct schema *, const char *, const char *, const char *, void *, void **, ...), (*clear)(const struct schema *, void *, void **, ...);
static void (*release)(char *);
static void (*forget)(void **);

static bool secrets(void) {
    static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    static bool tried;
    pthread_mutex_lock(&lock);
    void *library = tried ? NULL : dlopen("libsecret-1.so.0", RTLD_NOW);
    tried = true;
    if (library) {
        release = (__typeof__(release))dlsym(library, "secret_password_free");
        store = (__typeof__(store))dlsym(library, "secret_password_store_sync");
        clear = (__typeof__(clear))dlsym(library, "secret_password_clear_sync");
        void *glib = dlopen("libglib-2.0.so.0", RTLD_NOW);
        forget = glib ? (__typeof__(forget))dlsym(glib, "g_clear_error") : NULL;
        if (release && store && clear) look_up = (__typeof__(look_up))dlsym(library, "secret_password_lookup_sync");
    }
    bool there = look_up != NULL;
    pthread_mutex_unlock(&lock);
    return there;
}

uint64_t s4ts_key_read(const uint8_t *name, size_t size) {
    char *account = s4ts_string(name, size), *found = NULL;
    void *error = NULL;
    if (account && secrets()) found = look_up(&KEY, NULL, &error, "service", "S4TS", "username", account, NULL);
    if (error && forget) forget(&error);
    uint64_t value = s4ts_text(found);
    if (found) release(found);
    free(account);
    return value;
}

bool s4ts_key_write(const uint8_t *name, size_t size, const uint8_t *value, size_t value_size) {
    char *account = s4ts_string(name, size), *secret = s4ts_string(value, value_size), label[100];
    void *error = NULL;
    bool fine = false;
    if (account && secret && secrets()) {
        snprintf(label, sizeof label, "Password for '%s' on 'S4TS'", account);
        if (value_size) fine = store(&KEY, "default", label, secret, NULL, &error, "service", "S4TS", "username", account, NULL);
        else {  // It says whether it removed one. There may have been none.
            clear(&KEY, NULL, &error, "service", "S4TS", "username", account, NULL);
            fine = !error;
        }
    }
    if (error && forget) forget(&error);
    if (secret) explicit_bzero(secret, value_size);
    free(account), free(secret);
    return fine;
}
