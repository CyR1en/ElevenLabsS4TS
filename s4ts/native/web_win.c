// HTTPS through the system, and the keys in the Credential Manager.
#include "s4ts.h"

#include <windows.h>
#include <winhttp.h>
#include <wincred.h>
#include <io.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

enum { OK = 0, OFFLINE, TIMED_OUT, LOST, TOO_BIG, STOPPED, NOT_WRITTEN };

static wchar_t *wide(const uint8_t *text, size_t size) {
    int count = size ? MultiByteToWideChar(CP_UTF8, 0, (const char *)text, (int)size, NULL, 0) : 0;
    wchar_t *out = calloc((size_t)count + 1, sizeof *out);
    if (out && count) MultiByteToWideChar(CP_UTF8, 0, (const char *)text, (int)size, out, count);
    return out;
}

// Windows does each step on a thread of its own and says when it is done, so that a request can be
// stopped at any time.
struct call { HANDLE done, closed; DWORD error, count; };

static void CALLBACK step_done(HINTERNET handle, DWORD_PTR given, DWORD what, void *info, DWORD size) {
    (void)handle;
    struct call *call = (struct call *)given;
    if (!call) return;
    if (what == WINHTTP_CALLBACK_STATUS_HANDLE_CLOSING) {
        SetEvent(call->closed);
        return;
    }
    if (what == WINHTTP_CALLBACK_STATUS_REQUEST_ERROR) call->error = ((WINHTTP_ASYNC_RESULT *)info)->dwError;
    else if (what == WINHTTP_CALLBACK_STATUS_READ_COMPLETE) call->count = size;
    else if (what != WINHTTP_CALLBACK_STATUS_SENDREQUEST_COMPLETE && what != WINHTTP_CALLBACK_STATUS_WRITE_COMPLETE && what != WINHTTP_CALLBACK_STATUS_HEADERS_AVAILABLE) return;
    SetEvent(call->done);
}

// Wait for the step that was just asked for.
static int32_t finish(struct call *call, bool started, uint64_t flag, uint32_t quiet, ULONGLONG until) {
    if (!started) call->error = GetLastError();
    ULONGLONG from = GetTickCount64();
    while (started && WaitForSingleObject(call->done, 50) == WAIT_TIMEOUT) {
        ULONGLONG now = GetTickCount64();
        if (s4ts_flag_is_set(flag)) return STOPPED;
        if (now > until || now - from > quiet * 1000ull) return TIMED_OUT;
    }
    switch (call->error) {
        case 0: return OK;
        case ERROR_WINHTTP_TIMEOUT: return TIMED_OUT;
        case ERROR_WINHTTP_CONNECTION_ERROR: return LOST;
        default: return OFFLINE;
    }
}

struct reply { uint8_t *data; uint64_t size, most, already, flag; FILE *file; uint32_t status; };

static int32_t run(struct reply *reply, const uint8_t *url, size_t url_size, const uint8_t *headers, size_t headers_size, const wchar_t *range,
                   const uint8_t *body, size_t body_size, bool follow, uint32_t quiet, uint32_t total) {
    ULONGLONG until = GetTickCount64() + total * 1000ull;
    wchar_t *address = wide(url, url_size), host[256];
    URL_COMPONENTSW parts = {.dwStructSize = sizeof parts, .lpszHostName = host, .dwHostNameLength = 256, .dwUrlPathLength = (DWORD)-1, .dwExtraInfoLength = (DWORD)-1};
    struct call call = {.done = CreateEventW(NULL, FALSE, FALSE, NULL), .closed = CreateEventW(NULL, TRUE, FALSE, NULL)};
    HINTERNET session = NULL, connection = NULL, request = NULL;
    int32_t problem = OFFLINE;
    if (address && call.done && call.closed && WinHttpCrackUrl(address, 0, 0, &parts) && parts.nScheme == INTERNET_SCHEME_HTTPS)
        session = WinHttpOpen(L"S4TS", WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, NULL, NULL, WINHTTP_FLAG_ASYNC);
    if (session) connection = WinHttpConnect(session, host, parts.nPort, 0);
    if (connection) request = WinHttpOpenRequest(connection, body_size ? L"POST" : L"GET", parts.lpszUrlPath, NULL, NULL, NULL, WINHTTP_FLAG_SECURE);
    if (request) {
        DWORD_PTR given = (DWORD_PTR)&call;
        // Following a redirect could hand the key to another host.
        DWORD redirects = follow ? WINHTTP_OPTION_REDIRECT_POLICY_DISALLOW_HTTPS_TO_HTTP : WINHTTP_OPTION_REDIRECT_POLICY_NEVER, no = WINHTTP_DISABLE_COOKIES | WINHTTP_DISABLE_AUTHENTICATION;
        WinHttpSetOption(request, WINHTTP_OPTION_CONTEXT_VALUE, &given, sizeof given);
        WinHttpSetOption(request, WINHTTP_OPTION_REDIRECT_POLICY, &redirects, sizeof redirects);
        WinHttpSetOption(request, WINHTTP_OPTION_DISABLE_FEATURE, &no, sizeof no);
        int milliseconds = (int)(quiet * 1000);
        WinHttpSetTimeouts(request, milliseconds, milliseconds, milliseconds, milliseconds);
        WinHttpSetStatusCallback(request, step_done, WINHTTP_CALLBACK_FLAG_ALL_COMPLETIONS | WINHTTP_CALLBACK_FLAG_HANDLES, 0);
        for (size_t at = 0; at < headers_size;) {
            size_t size = 0;
            while (at + size < headers_size && headers[at + size] != '\n') size++;
            wchar_t *line = wide(headers + at, size);
            if (line && *line) WinHttpAddRequestHeaders(request, line, (DWORD)-1, WINHTTP_ADDREQ_FLAG_ADD);
            if (line) SecureZeroMemory(line, wcslen(line) * sizeof *line);
            free(line);
            at += size + 1;
        }
        if (range) WinHttpAddRequestHeaders(request, range, (DWORD)-1, WINHTTP_ADDREQ_FLAG_ADD);
        problem = finish(&call, WinHttpSendRequest(request, WINHTTP_NO_ADDITIONAL_HEADERS, 0, WINHTTP_NO_REQUEST_DATA, 0, (DWORD)body_size, given), reply->flag, quiet, until);
        // In parts, so that a long recording on a slow line doesn't look like silence.
        for (size_t sent = 0; !problem && sent < body_size;) {
            DWORD size = body_size - sent > 65536 ? 65536 : (DWORD)(body_size - sent);
            problem = finish(&call, WinHttpWriteData(request, body + sent, size, NULL), reply->flag, quiet, until);
            sent += size;
        }
        if (!problem) problem = finish(&call, WinHttpReceiveResponse(request, NULL), reply->flag, quiet, until);
        DWORD status = 0, size = sizeof status;
        if (!problem && !WinHttpQueryHeaders(request, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER, NULL, &status, &size, NULL)) problem = LOST;
        reply->status = status;
        if (!problem && reply->file && status == 200 && reply->already) {  // The server starts over.
            reply->already = 0;
            if (fflush(reply->file) || _chsize_s(_fileno(reply->file), 0)) problem = NOT_WRITTEN;
        }
        static const size_t PART = 65536;
        uint8_t *part = malloc(PART);
        if (!part) problem = LOST;
        while (!problem) {
            problem = finish(&call, WinHttpReadData(request, part, (DWORD)PART, NULL), reply->flag, quiet, until);
            if (problem == OFFLINE) problem = LOST;  // It had begun to answer.
            if (problem || !call.count) break;
            if (reply->file && status != 200 && status != 206) continue;  // Only the status counts.
            if (reply->already + reply->size + call.count > reply->most) problem = TOO_BIG;
            else if (reply->file) {
                if (fwrite(part, 1, call.count, reply->file) != call.count) problem = NOT_WRITTEN;
                s4ts_flag_report(reply->flag, (float)((double)(reply->already + reply->size + call.count) / (double)reply->most));
            } else {
                uint8_t *more = realloc(reply->data, reply->size + call.count);
                if (more) memcpy(more + reply->size, part, call.count), reply->data = more;
                else problem = LOST;
            }
            reply->size += call.count;
        }
        // Until it says so, Windows may still write to `part` and `call`.
        WinHttpCloseHandle(request);
        WaitForSingleObject(call.closed, INFINITE);
        free(part);
    }
    if (connection) WinHttpCloseHandle(connection);
    if (session) WinHttpCloseHandle(session);
    if (call.done) CloseHandle(call.done);
    if (call.closed) CloseHandle(call.closed);
    free(address);
    return problem;
}

// Sends `body`, or only asks if there is none. `quiet` is how long the server may say nothing.
int32_t s4ts_web(const uint8_t *url, size_t url_size, const uint8_t *headers, size_t headers_size, const uint8_t *body, size_t body_size,
                 bool follow, uint32_t quiet, uint32_t total, uint64_t most, uint64_t flag, uint32_t *status, uint64_t *reply) {
    struct reply got = {.most = most, .flag = flag};
    int32_t problem = run(&got, url, url_size, headers, headers_size, NULL, body, body_size, follow, quiet, total);
    *status = got.status, *reply = 0;
    if (problem) free(got.data);
    else *reply = got.data ? s4ts_bytes_keep(got.data, got.size) : s4ts_bytes_copy("", 0);
    return problem;
}

// Downloads to a file, going on where an earlier try stopped. Reports how much there is, from 0 to 1.
int32_t s4ts_web_save(const uint8_t *url, size_t url_size, const uint8_t *path, size_t path_size, uint64_t size, uint64_t flag, uint32_t *status) {
    *status = 0;
    wchar_t *name = wide(path, path_size), range[64];
    FILE *file = name ? _wfopen(name, L"ab") : NULL;
    free(name);
    if (!file) return NOT_WRITTEN;
    int64_t already = _filelengthi64(_fileno(file));
    if (already < 0 || ((uint64_t)already >= size && (already = 0, _chsize_s(_fileno(file), 0)))) {
        fclose(file);
        return NOT_WRITTEN;
    }
    struct reply got = {.most = size, .flag = flag, .file = file, .already = (uint64_t)already};
    swprintf(range, sizeof range / sizeof *range, L"Range: bytes=%llu-", (unsigned long long)already);
    int32_t problem = run(&got, url, url_size, NULL, 0, already ? range : NULL, NULL, 0, true, 60, 24 * 60 * 60);
    *status = got.status;
    if (fclose(file) && !problem) problem = NOT_WRITTEN;
    return problem;
}

// The keys. S4TS 2 kept the last one it saved under the name of the app, and the other with its own
// name before that. Both are still found.

static CREDENTIALW *find(const wchar_t *target, const wchar_t *account) {
    CREDENTIALW *found = NULL;
    if (!CredReadW(target, CRED_TYPE_GENERIC, 0, &found)) return NULL;
    if (found->UserName && !wcscmp(found->UserName, account)) return found;
    CredFree(found);
    return NULL;
}

uint64_t s4ts_key_read(const uint8_t *name, size_t size) {
    wchar_t *account = wide(name, size), own[200];
    if (!account) return 0;
    swprintf(own, sizeof own / sizeof *own, L"%ls@S4TS", account);
    CREDENTIALW *found = find(L"S4TS", account);
    if (!found) found = find(own, account);
    free(account);
    if (!found) return 0;
    int count = (int)(found->CredentialBlobSize / sizeof(wchar_t));
    const wchar_t *key = (const wchar_t *)(const void *)found->CredentialBlob;
    int room = count ? WideCharToMultiByte(CP_UTF8, 0, key, count, NULL, 0, NULL, NULL) : 0;
    char *text = room > 0 ? malloc((size_t)room) : NULL;
    if (text) WideCharToMultiByte(CP_UTF8, 0, key, count, text, room, NULL, NULL);
    CredFree(found);
    return text ? s4ts_bytes_keep(text, (size_t)room) : 0;
}

bool s4ts_key_write(const uint8_t *name, size_t size, const uint8_t *value, size_t value_size) {
    wchar_t *account = wide(name, size), *key = wide(value, value_size), own[200];
    bool fine = false;
    if (account && key) {
        swprintf(own, sizeof own / sizeof *own, L"%ls@S4TS", account);
        CREDENTIALW *old = find(L"S4TS", account);
        if (old) CredFree(old);
        if (!value_size) {
            fine = !old || CredDeleteW(L"S4TS", CRED_TYPE_GENERIC, 0);
            fine = (CredDeleteW(own, CRED_TYPE_GENERIC, 0) || GetLastError() == ERROR_NOT_FOUND) && fine;
        } else {
            wchar_t app[] = L"S4TS", note[] = L"Stored by S4TS";
            CREDENTIALW entry = {.Type = CRED_TYPE_GENERIC, .TargetName = old ? app : own, .Comment = note, .UserName = account, .Persist = CRED_PERSIST_ENTERPRISE,
                .CredentialBlob = (BYTE *)key, .CredentialBlobSize = (DWORD)(wcslen(key) * sizeof *key)};
            fine = CredWriteW(&entry, 0);
        }
        SecureZeroMemory(key, wcslen(key) * sizeof *key);
    }
    free(account), free(key);
    return fine;
}
