// What S4TS needs of Windows beyond the UI library: one copy for each settings folder, the window's
// place, the shortcut that works in every app, the clipboard, pasting into the app in front, and the
// notification area. A thread with a hidden window hears from the system, so that nothing waits for
// S4TS to draw. Key events are only compared with the shortcut: they are never kept or passed on.
#include "s4ts.h"

#include <windows.h>
#include <windowsx.h>
#include <dwmapi.h>
#include <shellapi.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

extern void *blood_win_hwnd_for_host(uint64_t host);
extern uint32_t blood_win_system_appearance(uint32_t *words, uint32_t room);
extern uint64_t blood_ui_set_theme(uint64_t host, uint64_t light);

static wchar_t *wide(const uint8_t *text, size_t size) {
    int count = size ? MultiByteToWideChar(CP_UTF8, 0, (const char *)text, (int)size, NULL, 0) : 0;
    wchar_t *out = calloc((size_t)count + 1, sizeof *out);
    if (out && count) MultiByteToWideChar(CP_UTF8, 0, (const char *)text, (int)size, out, count);
    return out;
}

static uint64_t narrow(const wchar_t *text) {
    int size = WideCharToMultiByte(CP_UTF8, 0, text, -1, NULL, 0, NULL, NULL);
    char *out = size > 0 ? malloc((size_t)size) : NULL;
    if (!out) return 0;
    WideCharToMultiByte(CP_UTF8, 0, text, -1, out, size, NULL, NULL);
    return s4ts_bytes_keep(out, (size_t)size - 1);
}

// One window for each settings folder. A file that only one program can open decides which copy of
// S4TS runs, and a pipe lets a later copy ask it to show its window. Connecting is the whole request.

enum { SHOWN = 0, OURS, NO_FOLDER, SILENT, NO_SOCKET };
enum { WAIT_MS = 10000 };  // For the other copy to finish starting or quitting.
static wchar_t pipe_name[64];
static HANDLE locked = INVALID_HANDLE_VALUE, first_pipe;

static HANDLE make_pipe(DWORD first) {
    return CreateNamedPipeW(pipe_name, PIPE_ACCESS_OUTBOUND | first, PIPE_TYPE_BYTE | PIPE_REJECT_REMOTE_CLIENTS, PIPE_UNLIMITED_INSTANCES, 64, 64, 0, NULL);
}

static DWORD WINAPI answer(void *unused) {
    (void)unused;
    for (HANDLE pipe = first_pipe; pipe != INVALID_HANDLE_VALUE;) {
        if (ConnectNamedPipe(pipe, NULL) || GetLastError() == ERROR_PIPE_CONNECTED) {
            DWORD sent;
            s4ts_happened(S4TS_SHOW, 0);
            WriteFile(pipe, "shown", 5, &sent, NULL);
            FlushFileBuffers(pipe);
        }
        // The next one is there before this one goes, so nobody finds none.
        HANDLE next = make_pipe(0);
        DisconnectNamedPipe(pipe);
        CloseHandle(pipe);
        pipe = next;
    }
    return 0;
}

static bool ask_other(void) {
    // Windows ignores a program in the background that raises its window, unless the one in front lets it.
    AllowSetForegroundWindow(ASFW_ANY);
    HANDLE pipe = CreateFileW(pipe_name, GENERIC_READ, 0, NULL, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, NULL);
    if (pipe == INVALID_HANDLE_VALUE) return false;
    char reply[8];
    DWORD got = 0;
    OVERLAPPED until = {.hEvent = CreateEventW(NULL, TRUE, FALSE, NULL)};
    bool read = ReadFile(pipe, reply, sizeof reply, NULL, &until);
    if (!read && GetLastError() == ERROR_IO_PENDING) {
        if (WaitForSingleObject(until.hEvent, 2000) != WAIT_OBJECT_0) CancelIo(pipe);
        read = true;
    }
    bool shown = read && GetOverlappedResult(pipe, &until, &got, TRUE) && got > 0;
    CloseHandle(until.hEvent);
    CloseHandle(pipe);
    return shown;
}

int32_t s4ts_instance_start(const uint8_t *text, size_t size) {
    wchar_t *folder = wide(text, size), path[1200];
    if (!folder) return NO_FOLDER;
    // Windows takes capital letters for small ones in a path.
    CharLowerW(folder);
    uint64_t hash = 14695981039346656037u;
    for (const wchar_t *at = folder; *at; at++) hash = (hash ^ (*at == L'/' ? L'\\' : *at)) * 1099511628211u;
    swprintf(pipe_name, sizeof pipe_name / sizeof *pipe_name, L"\\\\.\\pipe\\S4TS-%016llx", (unsigned long long)hash);
    int fits = swprintf(path, sizeof path / sizeof *path, L"%ls\\instance.lock", folder);
    free(folder);
    if (fits < 0) return NO_FOLDER;
    for (int waited = 0;; waited += 50) {
        locked = CreateFileW(path, GENERIC_WRITE, 0, NULL, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
        if (locked != INVALID_HANDLE_VALUE) break;
        if (GetLastError() != ERROR_SHARING_VIOLATION) return NO_FOLDER;
        if (ask_other()) return SHOWN;
        if (waited >= WAIT_MS) return SILENT;
        Sleep(50);
    }
    first_pipe = make_pipe(FILE_FLAG_FIRST_PIPE_INSTANCE);
    HANDLE thread = first_pipe != INVALID_HANDLE_VALUE ? CreateThread(NULL, 0, answer, NULL, 0, NULL) : NULL;
    if (!thread) return NO_SOCKET;
    CloseHandle(thread);
    return OURS;
}

void s4ts_instance_end(void) {
    if (locked != INVALID_HANDLE_VALUE) CloseHandle(locked);
    locked = INVALID_HANDLE_VALUE;
}

// Where this program is.
uint64_t s4ts_program(void) {
    wchar_t path[4096];
    DWORD size = GetModuleFileNameW(NULL, path, sizeof path / sizeof *path);
    return size && size < sizeof path / sizeof *path ? narrow(path) : 0;
}

// Some work can't be stopped, such as a driver that hangs. S4TS doesn't wait for it.
void s4ts_leave(int32_t code) {
    fflush(NULL);
    TerminateProcess(GetCurrentProcess(), (UINT)code);
}

// The thread that hears from the system

enum { WATCH = WM_APP + 1, UNWATCH, TRAY };
static HWND listener;
static UINT taskbar_created;
static NOTIFYICONDATAW tray;
static SRWLOCK tray_lock = SRWLOCK_INIT;
static bool tray_shown;
static wchar_t *tray_entries;
static LRESULT CALLBACK watch(int code, WPARAM kind, LPARAM data);
static HHOOK hook;

static void open_menu(HWND window) {
    HMENU menu = CreatePopupMenu();
    AcquireSRWLockShared(&tray_lock);
    for (const wchar_t *at = tray_entries; at && *at;) {
        size_t size = wcscspn(at, L"\n");
        wchar_t line[200];
        wcsncpy_s(line, sizeof line / sizeof *line, at, size < 199 ? size : 199);
        at += size + (at[size] != 0);
        wchar_t *enabled = wcschr(line, L'\t'), *title = enabled ? wcschr(enabled + 1, L'\t') : NULL;
        if (title) AppendMenuW(menu, MF_STRING | (enabled[1] == L'1' ? MF_ENABLED : MF_GRAYED), (UINT_PTR)_wtoi(line), title + 1);
        else AppendMenuW(menu, MF_SEPARATOR, 0, NULL);
    }
    ReleaseSRWLockShared(&tray_lock);
    SetMenuDefaultItem(menu, 1, FALSE);
    POINT at;
    GetCursorPos(&at);
    // Otherwise the menu stays when someone clicks beside it.
    SetForegroundWindow(window);
    UINT flags = TPM_RETURNCMD | TPM_RIGHTBUTTON | (GetSystemMetrics(SM_MENUDROPALIGNMENT) ? TPM_RIGHTALIGN : 0);
    int chosen = TrackPopupMenuEx(menu, flags, at.x, at.y, window, NULL);
    PostMessageW(window, WM_NULL, 0, 0);
    DestroyMenu(menu);
    if (chosen > 0) s4ts_happened(S4TS_MENU, (uint32_t)chosen);
}

static LRESULT CALLBACK hear(HWND window, UINT message, WPARAM first, LPARAM second) {
    switch (message) {
        case WATCH:
            if (!hook) hook = SetWindowsHookExW(WH_KEYBOARD_LL, watch, GetModuleHandleW(NULL), 0);
            return hook != NULL;
        case UNWATCH:
            if (hook) UnhookWindowsHookEx(hook);
            hook = NULL;
            return 0;
        case TRAY:
            if (LOWORD(second) == NIN_SELECT || LOWORD(second) == NIN_KEYSELECT || LOWORD(second) == NIN_BALLOONUSERCLICK) {
                AllowSetForegroundWindow(GetCurrentProcessId());
                s4ts_happened(S4TS_SHOW, 0);
            } else if (LOWORD(second) == WM_CONTEXTMENU) open_menu(window);
            return 0;
        case WM_SETTINGCHANGE:
        case WM_THEMECHANGED:
            s4ts_happened(S4TS_LOOK, 0);
            return 0;
    }
    if (message == taskbar_created && message) {  // The taskbar has started again, and forgot its icons.
        AcquireSRWLockExclusive(&tray_lock);
        if (tray_shown) Shell_NotifyIconW(NIM_ADD, &tray), Shell_NotifyIconW(NIM_SETVERSION, &tray);
        ReleaseSRWLockExclusive(&tray_lock);
    }
    return DefWindowProcW(window, message, first, second);
}

static DWORD WINAPI listen(void *made) {
    WNDCLASSW kind = {.lpfnWndProc = hear, .hInstance = GetModuleHandleW(NULL), .lpszClassName = L"S4TS listener"};
    RegisterClassW(&kind);
    taskbar_created = RegisterWindowMessageW(L"TaskbarCreated");
    // Windows tells only windows of the desktop about the taskbar and its own looks. This one is never shown.
    listener = CreateWindowExW(WS_EX_TOOLWINDOW, kind.lpszClassName, L"S4TS", WS_POPUP, 0, 0, 0, 0, NULL, NULL, kind.hInstance, NULL);
    SetEvent(made);
    for (MSG message; listener && GetMessageW(&message, NULL, 0, 0) > 0;) {
        TranslateMessage(&message);
        DispatchMessageW(&message);
    }
    return 0;
}

static bool listening(void) {
    static bool tried;
    if (tried) return listener != NULL;
    tried = true;
    HANDLE made = CreateEventW(NULL, TRUE, FALSE, NULL), thread = made ? CreateThread(NULL, 0, listen, made, 0, NULL) : NULL;
    if (thread) WaitForSingleObject(made, INFINITE), CloseHandle(thread);
    if (made) CloseHandle(made);
    return listener != NULL;
}

// The shortcut

enum { WIN = 1, CONTROL = 2, ALT = 4, SHIFT = 8, ALT_GR = 16 };
enum { OK = 0, NOT_ALLOWED, NO_SUCH_KEY, TAKEN, UNAVAILABLE };
enum { FROM_US = 0x53345453 };  // Marks the keys that S4TS presses itself.

static const struct { const char *name; WORD code; } NAMED[] = {
    {"Space", VK_SPACE}, {"Return", VK_RETURN}, {"Backspace", VK_BACK}, {"Del", VK_DELETE}, {"Home", VK_HOME}, {"End", VK_END},
    {"PgUp", VK_PRIOR}, {"PgDown", VK_NEXT}, {"Left", VK_LEFT}, {"Right", VK_RIGHT}, {"Up", VK_UP}, {"Down", VK_DOWN},
};
static struct { DWORD key; int modifiers; bool active, down, escape, swallowing; } shortcut;

// The state of a key as of the event that says it changes. Windows only updates it afterwards.
static bool is_down(int key, int changed, bool down) { return key == changed ? down : GetAsyncKeyState(key) < 0; }

// Key-ups are lost while the computer is locked, so this always asks. The right Alt key types
// characters on many keyboards, so it isn't Alt here.
static int held(int changed, bool down) {
#define EITHER(left, right) (is_down(left, changed, down) || is_down(right, changed, down))
    return (EITHER(VK_LWIN, VK_RWIN) ? WIN : 0) | (EITHER(VK_LCONTROL, VK_RCONTROL) ? CONTROL : 0) | (is_down(VK_LMENU, changed, down) ? ALT : 0) |
           (EITHER(VK_LSHIFT, VK_RSHIFT) ? SHIFT : 0) | (is_down(VK_RMENU, changed, down) ? ALT_GR : 0);
}

static void tap(WORD key, int count) {
    INPUT keys[4] = {0};
    for (int i = 0; i < count; i++) {
        bool outer = count == 4 && (i == 0 || i == 3);
        keys[i].type = INPUT_KEYBOARD;
        keys[i].ki.wVk = outer ? VK_CONTROL : key;
        keys[i].ki.wScan = (WORD)MapVirtualKeyW(keys[i].ki.wVk, MAPVK_VK_TO_VSC);
        keys[i].ki.dwFlags = i >= count / 2 ? KEYEVENTF_KEYUP : 0;
        keys[i].ki.dwExtraInfo = FROM_US;
    }
    SendInput((UINT)count, keys, sizeof *keys);
}

static LRESULT CALLBACK watch(int code, WPARAM kind, LPARAM data) {
    const KBDLLHOOKSTRUCT *event = (const KBDLLHOOKSTRUCT *)data;
    if (code != HC_ACTION || event->dwExtraInfo == FROM_US) return CallNextHookEx(NULL, code, kind, data);
    bool down = kind == WM_KEYDOWN || kind == WM_SYSKEYDOWN, swallow = false;
    int modifiers = held((int)event->vkCode, down);
    if (event->vkCode == VK_ESCAPE) {
        if (down && !shortcut.escape) s4ts_happened(S4TS_CANCELLED, 0);
        shortcut.escape = down;
    } else if (event->vkCode == shortcut.key) {
        bool again = shortcut.down;
        shortcut.down = down;
        if (down && !again && modifiers == shortcut.modifiers) {
            shortcut.active = shortcut.swallowing = true;
            s4ts_happened(S4TS_PRESSED, 0);
            // With nothing in between, letting go of Alt or the Windows key would open a menu.
            if (!(modifiers & CONTROL)) tap(0xE8, 2);  // No key has this number.
        }
        // The app in front would type a character for it, and for its repeats.
        swallow = shortcut.swallowing;
        if (!down) shortcut.swallowing = false;
    }
    if (shortcut.active && (!shortcut.down || (modifiers & shortcut.modifiers) != shortcut.modifiers)) {
        shortcut.active = false;
        s4ts_happened(S4TS_RELEASED, 0);
    }
    return swallow ? 1 : CallNextHookEx(NULL, code, kind, data);
}

void s4ts_shortcut_stop(void) {
    if (listener) SendMessageW(listener, UNWATCH, 0, 0);
    if (shortcut.active) s4ts_happened(S4TS_RELEASED, 0);
    shortcut.active = false;
}

// `name` is the key as Blood writes it: "Space", "F5", "A" or "7".
int32_t s4ts_shortcut_start(const uint8_t *name, size_t size, uint32_t modifiers) {
    s4ts_shortcut_stop();
    if (!listening()) return UNAVAILABLE;
    DWORD key = size == 1 ? name[0] : 0;
    for (size_t i = 0; i < sizeof NAMED / sizeof *NAMED; i++) {
        if (strlen(NAMED[i].name) == size && !memcmp(NAMED[i].name, name, size)) key = NAMED[i].code;
    }
    if (size > 1 && size < 4 && name[0] == 'F') key = VK_F1 - 1 + (DWORD)(name[1] - '0') * (size == 3 ? 10 : 1) + (size == 3 ? (DWORD)(name[2] - '0') : 0);
    if (!key || (size == 1 && !MapVirtualKeyW(key, MAPVK_VK_TO_VSC))) return NO_SUCH_KEY;
    // The thread reads these only while it watches.
    shortcut.key = key, shortcut.modifiers = (int)modifiers;
    shortcut.active = shortcut.down = shortcut.escape = shortcut.swallowing = false;
    return SendMessageW(listener, WATCH, 0, 0) ? OK : UNAVAILABLE;
}

bool s4ts_keys_watch(bool on) { return !on; }  // The window's own key events do.
bool s4ts_allow_shortcut(void) { return true; }
bool s4ts_allow_paste(void) { return true; }
bool s4ts_modifiers_down(void) { return held(0, false) != 0; }

// The clipboard

static struct saved { UINT format; HGLOBAL data; HENHMETAFILE drawing; } *loaned;
static size_t loaned_count;
static bool on_loan;
static HWND holder;  // Owns the clipboard while S4TS borrows it, so copying in the window ends the loan.

static bool open_clipboard(void) {
    if (!holder) holder = CreateWindowExW(0, L"STATIC", L"S4TS clipboard", 0, 0, 0, 0, 0, HWND_MESSAGE, NULL, GetModuleHandleW(NULL), NULL);
    // Another program can have it open for a moment.
    for (int tries = 0; tries < 20; tries++) {
        if (OpenClipboard(holder)) return true;
        Sleep(10);
    }
    return false;
}

static bool still_ours(void) { return on_loan && holder && GetClipboardOwner() == holder; }

static HGLOBAL copy_of(HGLOBAL data) {
    size_t size = data ? GlobalSize(data) : 0;
    void *from = size ? GlobalLock(data) : NULL;
    HGLOBAL copy = from ? GlobalAlloc(GMEM_MOVEABLE, size) : NULL;
    void *to = copy ? GlobalLock(copy) : NULL;
    if (to) memcpy(to, from, size), GlobalUnlock(copy);
    if (from) GlobalUnlock(data);
    return copy;
}

static void forget_loan(void) {
    for (size_t i = 0; i < loaned_count; i++) {
        if (loaned[i].data) GlobalFree(loaned[i].data);
        if (loaned[i].drawing) DeleteEnhMetaFile(loaned[i].drawing);
    }
    free(loaned);
    loaned = NULL, loaned_count = 0, on_loan = false;
}

// Everything on the clipboard, which has to be open. Bitmaps come as plain data too.
static void save_clipboard(void) {
    for (UINT format = 0; (format = EnumClipboardFormats(format));) {
        if (format == CF_BITMAP || format == CF_PALETTE || format == CF_METAFILEPICT || format == CF_OWNERDISPLAY ||
            (format >= CF_DSPTEXT && format <= CF_DSPENHMETAFILE) || (format >= CF_PRIVATEFIRST && format <= CF_GDIOBJLAST)) continue;
        struct saved one = {.format = format}, *more;
        if (format == CF_ENHMETAFILE) one.drawing = CopyEnhMetaFileW((HENHMETAFILE)GetClipboardData(format), NULL);
        else one.data = copy_of(GetClipboardData(format));
        if (!one.data && !one.drawing) continue;
        if (!(more = realloc(loaned, (loaned_count + 1) * sizeof *loaned))) return;
        loaned = more;
        loaned[loaned_count++] = one;
    }
}

static bool put_text(const uint8_t *text, size_t size) {
    // Windows ends its lines with two characters.
    size_t count = 0, to = 0;
    uint8_t *lines = malloc(size * 2 + 1);
    for (size_t i = 0; lines && i < size; i++) {
        if (text[i] == '\n' && (!i || text[i - 1] != '\r')) lines[count++] = '\r';
        lines[count++] = text[i];
    }
    wchar_t *words = lines ? wide(lines, count) : NULL;
    free(lines);
    if (!words) return false;
    to = (wcslen(words) + 1) * sizeof *words;
    HGLOBAL data = GlobalAlloc(GMEM_MOVEABLE, to);
    void *at = data ? GlobalLock(data) : NULL;
    if (at) memcpy(at, words, to), GlobalUnlock(data);
    free(words);
    bool put = at && SetClipboardData(CF_UNICODETEXT, data);
    if (!put && data) GlobalFree(data);
    return put;
}

void s4ts_clipboard_restore(void) {
    if (still_ours() && open_clipboard()) {
        EmptyClipboard();
        for (size_t i = 0; i < loaned_count; i++) {
            if (loaned[i].drawing ? SetClipboardData(CF_ENHMETAFILE, loaned[i].drawing) != NULL : SetClipboardData(loaned[i].format, loaned[i].data) != NULL)
                loaned[i].data = NULL, loaned[i].drawing = NULL;  // Windows has it now.
        }
        CloseClipboard();
    }
    forget_loan();
}

bool s4ts_clipboard_write(const uint8_t *text, size_t size) {
    if (!open_clipboard()) return false;
    forget_loan();
    bool put = EmptyClipboard() && put_text(text, size);
    CloseClipboard();
    return put;
}

// Pasting

enum { PASTED = 0, NO_TARGET, MOVED, PASTE_NOT_ALLOWED, KEYS_HELD, CLIPBOARD_BUSY, NOT_PASTED };
static struct target { HWND window; DWORD process; } target;

static struct target front(void) {
    struct target now = {.window = GetForegroundWindow()};
    if (now.window) GetWindowThreadProcessId(now.window, &now.process);
    return now;
}

// Remember where to paste. False if that is S4TS itself, or nobody can tell.
bool s4ts_target_remember(void) {
    target = front();
    if (target.process == GetCurrentProcessId()) target.process = 0;
    return target.process != 0;
}

static bool target_in_front(void) {
    struct target now = front();
    return target.process && now.window == target.window && now.process == target.process;
}

// Nothing is sent unless the same window is still in front. Call s4ts_clipboard_restore a second
// later, when the app has read the text.
int32_t s4ts_paste(const uint8_t *text, size_t size) {
    if (!target.process) return NO_TARGET;
    if (!target_in_front()) return MOVED;
    if (s4ts_modifiers_down()) return KEYS_HELD;
    bool again = still_ours();  // Then the loan is from the last line, and what it holds is older.
    if (!open_clipboard()) return CLIPBOARD_BUSY;
    if (!again) forget_loan(), save_clipboard();
    bool written = EmptyClipboard() && put_text(text, size);
    // Nor should the clipboard's history keep it.
    HGLOBAL mark = GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, 1);
    if (mark && !SetClipboardData(RegisterClipboardFormatW(L"ExcludeClipboardContentFromMonitorProcessing"), mark)) GlobalFree(mark);
    CloseClipboard();
    on_loan = true;
    if (!written || !target_in_front()) {
        s4ts_clipboard_restore();
        return written ? MOVED : CLIPBOARD_BUSY;
    }
    tap('V', 4);  // This number is right on keyboards that can't type a Latin v, too.
    return PASTED;
}

// The window

static WNDPROC library_hears;
static HWND dressed;
static LONG press_time;
static POINT press_at;
static bool press_twice;

static float scale_of(HWND window) {
    UINT dpi = GetDpiForWindow(window);
    return dpi ? (float)dpi / 96 : 1;
}

// Say when the window is pressed, as S4TS knows which parts of the glass are empty.
static LRESULT CALLBACK window_hears(HWND window, UINT message, WPARAM first, LPARAM second) {
    if (message == WM_LBUTTONDOWN) {
        POINT at = {GET_X_LPARAM(second), GET_Y_LPARAM(second)};
        LONG now = GetMessageTime();
        press_twice = now - press_time < (LONG)GetDoubleClickTime() && abs(at.x - press_at.x) <= GetSystemMetrics(SM_CXDOUBLECLK) / 2 &&
                      abs(at.y - press_at.y) <= GetSystemMetrics(SM_CYDOUBLECLK) / 2;
        press_time = press_twice ? now - (LONG)GetDoubleClickTime() : now, press_at = at;
        float scale = scale_of(window);
        s4ts_happened(S4TS_DOWN, (uint32_t)((float)at.x / scale) | (uint32_t)((float)at.y / scale) << 16);
    }
    return CallWindowProcW(library_hears, window, message, first, second);
}

bool s4ts_window_dress(uint64_t host, bool clear, bool dark) {
    (void)clear;
    HWND window = blood_win_hwnd_for_host(host);
    if (!window) return false;
    if (dressed != window) library_hears = (WNDPROC)SetWindowLongPtrW(window, GWLP_WNDPROC, (LONG_PTR)window_hears);
    dressed = window;
    blood_ui_set_theme(host, !dark);
    return true;
}

// An empty part of the glass was pressed: move the window along with the pointer, as its title bar would.
void s4ts_window_drag(uint64_t host) {
    HWND window = blood_win_hwnd_for_host(host);
    if (!window || GetAsyncKeyState(GetSystemMetrics(SM_SWAPBUTTON) ? VK_RBUTTON : VK_LBUTTON) >= 0) return;
    ReleaseCapture();
    POINT at;
    GetCursorPos(&at);
    if (press_twice) PostMessageW(window, WM_SYSCOMMAND, IsZoomed(window) ? SC_RESTORE : SC_MAXIMIZE, 0);
    else PostMessageW(window, WM_NCLBUTTONDOWN, HTCAPTION, MAKELPARAM(at.x, at.y));
}

void s4ts_window_show(uint64_t host) {
    HWND window = blood_win_hwnd_for_host(host);
    if (!window) return;
    if (IsIconic(window)) ShowWindow(window, SW_RESTORE);
    SetForegroundWindow(window);
}

// Places are in points, with each display's own corner where Windows has it, as S4TS 2 did.
struct display { RECT whole, free; float scale; bool main; HMONITOR monitor; };

static struct display about(HMONITOR monitor) {
    MONITORINFO info = {.cbSize = sizeof info};
    UINT across = 96, down = 96;
    GetMonitorInfoW(monitor, &info);
    HMODULE library = GetModuleHandleW(L"shcore.dll");
    if (!library) library = LoadLibraryExW(L"shcore.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    HRESULT(WINAPI *ask)(HMONITOR, int, UINT *, UINT *) = library ? (void *)GetProcAddress(library, "GetDpiForMonitor") : NULL;
    if (!ask || FAILED(ask(monitor, 0, &across, &down))) across = 96;
    return (struct display){info.rcMonitor, info.rcWork, (float)across / 96, info.dwFlags & MONITORINFOF_PRIMARY, monitor};
}

static void in_points(struct display on, RECT rect, int32_t *out) {
    out[0] = on.whole.left + (int32_t)lroundf((float)(rect.left - on.whole.left) / on.scale);
    out[1] = on.whole.top + (int32_t)lroundf((float)(rect.top - on.whole.top) / on.scale);
    out[2] = (int32_t)lroundf((float)(rect.right - rect.left) / on.scale), out[3] = (int32_t)lroundf((float)(rect.bottom - rect.top) / on.scale);
}

struct displays { struct display all[16]; int count; };

static BOOL CALLBACK add_display(HMONITOR monitor, HDC context, RECT *rect, LPARAM into) {
    (void)context, (void)rect;
    struct displays *displays = (struct displays *)into;
    if (displays->count < 16) displays->all[displays->count++] = about(monitor);
    return TRUE;
}

// The free area of each display, the main one first. Returns how many there are.
uint64_t s4ts_displays(int32_t *out, size_t room) {
    struct displays displays = {0};
    size_t count = 0;
    EnumDisplayMonitors(NULL, NULL, add_display, (LPARAM)&displays);
    for (int turn = 1; turn >= 0; turn--) {
        for (int i = 0; i < displays.count && (count + 1) * 4 <= room; i++) {
            if (displays.all[i].main == (turn == 1)) in_points(displays.all[i], displays.all[i].free, out + 4 * count++);
        }
    }
    return count;
}

// 0 if there is no window, 1 as usual, 2 if it fills the display.
int32_t s4ts_window_place(uint64_t host, int32_t *out, size_t room) {
    HWND window = blood_win_hwnd_for_host(host);
    WINDOWPLACEMENT place = {.length = sizeof place};
    if (!window || room < 4 || !GetWindowPlacement(window, &place)) return 0;
    RECT rect = place.rcNormalPosition;
    struct display on = about(MonitorFromRect(&rect, MONITOR_DEFAULTTONEAREST));
    // Windows counts this from the corner of the free area.
    OffsetRect(&rect, on.free.left - on.whole.left, on.free.top - on.whole.top);
    in_points(on, rect, out);
    return IsZoomed(window) || (IsIconic(window) && (place.flags & WPF_RESTORETOMAXIMIZED)) ? 2 : 1;
}

void s4ts_window_move(uint64_t host, int32_t left, int32_t top, int32_t width, int32_t height, bool zoomed) {
    HWND window = blood_win_hwnd_for_host(host);
    struct displays displays = {0};
    if (!window) return;
    EnumDisplayMonitors(NULL, NULL, add_display, (LPARAM)&displays);
    struct display on = about(MonitorFromPoint((POINT){left, top}, MONITOR_DEFAULTTOPRIMARY));
    for (int i = 0; i < displays.count; i++) {
        int32_t area[4];
        in_points(displays.all[i], displays.all[i].whole, area);
        if (left >= area[0] && left < area[0] + area[2] && top >= area[1] && top < area[1] + area[3]) on = displays.all[i];
    }
    int x = on.whole.left + (int)lroundf((float)(left - on.whole.left) * on.scale), y = on.whole.top + (int)lroundf((float)(top - on.whole.top) * on.scale);
    // The first time takes it to the other display, where it gets another size.
    for (int turn = 0; turn < 2; turn++)
        SetWindowPos(window, NULL, x, y, (int)lroundf((float)width * on.scale), (int)lroundf((float)height * on.scale), SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER);
    if (zoomed) {
        // This shows the window, which has nothing in it yet. The UI library lifts the cloak.
        BOOL cloak = TRUE;
        DwmSetWindowAttribute(window, DWMWA_CLOAK, &cloak, sizeof cloak);
        ShowWindow(window, SW_MAXIMIZE);
    }
}

// Only for tests: below every other window, where it bothers nobody. Returns the window's number.
int64_t s4ts_window_quiet(uint64_t host) {
    HWND window = blood_win_hwnd_for_host(host);
    if (window) SetWindowPos(window, HWND_BOTTOM, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
    return (int64_t)(intptr_t)window;
}

// The looks of the system

enum { DARK = 1, STILL = 2, SOLID = 4 };

uint32_t s4ts_look(void) {
    uint32_t bits = 0;
    if (!blood_win_system_appearance(&bits, 1)) return DARK;
    return (bits & 1 ? 0 : DARK) | (bits & 0x10 ? STILL : 0) | (!(bits & 4) || (bits & 8) ? SOLID : 0);
}

void s4ts_look_watch(void) { listening(); }

// The notification area

bool s4ts_tray_show(const uint8_t *pixels, size_t size, uint32_t side) {
    (void)pixels, (void)size, (void)side;  // The taskbar can be light or dark, so it gets the app's own icon.
    if (!listening()) return false;
    AcquireSRWLockExclusive(&tray_lock);
    if (!tray_shown) {
        wchar_t path[4096];
        HICON large = NULL, little = NULL;
        if (GetModuleFileNameW(NULL, path, sizeof path / sizeof *path)) ExtractIconExW(path, 0, &large, &little, 1);
        if (large) DestroyIcon(large);
        tray = (NOTIFYICONDATAW){.cbSize = sizeof tray, .hWnd = listener, .uID = 1, .uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP,
            .uCallbackMessage = TRAY, .hIcon = little ? little : LoadIconW(NULL, IDI_APPLICATION), .szTip = L"S4TS", .uVersion = NOTIFYICON_VERSION_4};
        tray_shown = Shell_NotifyIconW(NIM_ADD, &tray);
        if (tray_shown) Shell_NotifyIconW(NIM_SETVERSION, &tray);
    }
    bool shown = tray_shown;
    ReleaseSRWLockExclusive(&tray_lock);
    return shown;
}

void s4ts_tray_hide(void) {
    AcquireSRWLockExclusive(&tray_lock);
    if (tray_shown) Shell_NotifyIconW(NIM_DELETE, &tray);
    tray_shown = false;
    ReleaseSRWLockExclusive(&tray_lock);
}

static void fit(wchar_t *out, size_t room, const uint8_t *text, size_t size) {
    wchar_t *words = wide(text, size);
    if (words) wcsncpy_s(out, room, words, _TRUNCATE);
    free(words);
}

void s4ts_tray_menu(const uint8_t *text, size_t size, const uint8_t *tip, size_t tip_size) {
    AcquireSRWLockExclusive(&tray_lock);
    free(tray_entries);
    tray_entries = wide(text, size);
    tray.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP;
    fit(tray.szTip, sizeof tray.szTip / sizeof *tray.szTip, tip, tip_size);
    if (tray_shown) Shell_NotifyIconW(NIM_MODIFY, &tray);
    ReleaseSRWLockExclusive(&tray_lock);
}

bool s4ts_tray_say(const uint8_t *title, size_t title_size, const uint8_t *text, size_t text_size) {
    AcquireSRWLockExclusive(&tray_lock);
    NOTIFYICONDATAW note = tray;
    note.uFlags = NIF_INFO, note.dwInfoFlags = NIIF_USER | NIIF_RESPECT_QUIET_TIME;
    fit(note.szInfoTitle, sizeof note.szInfoTitle / sizeof *note.szInfoTitle, title, title_size);
    fit(note.szInfo, sizeof note.szInfo / sizeof *note.szInfo, text, text_size);
    bool said = tray_shown && Shell_NotifyIconW(NIM_MODIFY, &note);
    ReleaseSRWLockExclusive(&tray_lock);
    return said;
}

// Something went wrong before there was a window.
void s4ts_alert(const uint8_t *title, size_t title_size, const uint8_t *text, size_t text_size) {
    wchar_t *head = wide(title, title_size), *body = wide(text, text_size);
    if (head && body) MessageBoxW(NULL, body, head, MB_ICONERROR | MB_SETFOREGROUND);
    free(head), free(body);
}

bool s4ts_microphone_allowed(void) { return true; }  // Without it, opening the microphone fails.

// Dates

static SYSTEMTIME here(int64_t seconds) {
    ULARGE_INTEGER ticks = {.QuadPart = (ULONGLONG)(seconds + 11644473600) * 10000000};
    FILETIME file = {ticks.LowPart, ticks.HighPart};
    SYSTEMTIME everywhere, local = {0};
    if (FileTimeToSystemTime(&file, &everywhere)) SystemTimeToTzSpecificLocalTime(NULL, &everywhere, &local);
    return local;
}

// A moment in the user's own way of writing it: the time of day, or the whole date.
uint64_t s4ts_moment(int64_t seconds, bool date) {
    SYSTEMTIME when = here(seconds);
    wchar_t text[200] = L"";
    if (date) GetDateFormatEx(LOCALE_NAME_USER_DEFAULT, DATE_LONGDATE, &when, NULL, text, 200, NULL);
    else GetTimeFormatEx(LOCALE_NAME_USER_DEFAULT, TIME_NOSECONDS, &when, NULL, text, 200);
    return narrow(text);
}

// The number of a day, counted from any one day.
static int64_t day(SYSTEMTIME when) {
    when.wHour = when.wMinute = when.wSecond = when.wMilliseconds = 0;
    FILETIME file = {0};
    SystemTimeToFileTime(&when, &file);
    return (int64_t)(((uint64_t)file.dwHighDateTime << 32 | file.dwLowDateTime) / 864000000000);
}

// How many days ago that was, by the calendar here. Today is 0.
int64_t s4ts_days_ago(int64_t seconds) { return day(here((int64_t)time(NULL))) - day(here(seconds)); }
