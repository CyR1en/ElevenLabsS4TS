// The desktop of Linux as X11 has it: the shortcut that works in every app, the clipboard, pasting
// into the app in front, and the place of the window. S4TS has a connection of its own for this,
// apart from the UI library's. One thread listens to it, and a lock lets the others use it too.
// Key events are only compared with the shortcut: they are never kept or passed on.
#define _GNU_SOURCE
#include "s4ts.h"

#include <X11/Xatom.h>
#include <X11/XKBlib.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XInput2.h>
#include <X11/extensions/XTest.h>
#include <X11/extensions/Xrandr.h>
#include <X11/keysym.h>
#include <ctype.h>
#include <dlfcn.h>
#include <langinfo.h>
#include <locale.h>
#include <math.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

enum { SUPER = 1, CONTROL = 2, ALT = 4, SHIFT = 8 };
enum { OK = 0, NOT_ALLOWED, NO_SUCH_KEY, TAKEN, UNAVAILABLE, WAYLAND };

// The libraries are loaded when S4TS starts, so it still opens where one is missing.
#define CORE(use) \
    use(XOpenDisplay) use(XSetErrorHandler) use(XInitThreads) use(XSync) use(XFlush) use(XPending) use(XNextEvent) use(XInternAtom) \
    use(XGrabKey) use(XUngrabKey) use(XGetModifierMapping) use(XFreeModifiermap) use(XKeysymToKeycode) use(XKeycodeToKeysym) \
    use(XStringToKeysym) use(XkbSetDetectableAutoRepeat) use(XQueryPointer) use(XQueryKeymap) use(XGetWMNormalHints) use(XSetWMNormalHints) use(XGetWindowProperty) use(XChangeProperty) \
    use(XDeleteProperty) use(XFree) use(XQueryTree) use(XGetWindowAttributes) use(XTranslateCoordinates) use(XMoveWindow) \
    use(XMoveResizeWindow) use(XLowerWindow) use(XSendEvent) use(XCreateSimpleWindow) use(XSelectInput) use(XSetSelectionOwner) \
    use(XGetSelectionOwner) use(XConvertSelection) use(XCheckTypedWindowEvent) use(XCheckTypedEvent) use(XGetEventData) \
    use(XFreeEventData) use(XQueryExtension) use(XExtendedMaxRequestSize) use(XMaxRequestSize) use(XGetDefault)
#define DECLARE(name) static __typeof__(&name) p##name;
CORE(DECLARE)
DECLARE(XISelectEvents) DECLARE(XIQueryVersion) DECLARE(XTestFakeKeyEvent) DECLARE(XRRGetMonitors) DECLARE(XRRFreeMonitors)

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static Display *display;
static Window root, own;  // `own` is never shown. It holds the clipboard.
static int input_code, waker[2], failed;
static bool wayland;
static float scale = 1;

static int on_error(Display *of, XErrorEvent *error) {
    (void)of;
    failed = error->error_code;
    return 0;
}

static Atom atom(const char *name) { return pXInternAtom(display, name, False); }

// Apps can't place their windows on Wayland, and GNOME gives them no title bar. Most desktops run
// X11 apps as well, so S4TS is one of those there. It says why there is no global shortcut.
__attribute__((constructor)) static void choose_x11(void) {
    const char *there = getenv("WAYLAND_DISPLAY"), *kind = getenv("XDG_SESSION_TYPE"), *x11 = getenv("DISPLAY");
    wayland = (there && *there) || (kind && !strcmp(kind, "wayland"));
    if (there && *there && x11 && *x11) {
        setenv("S4TS_WAYLAND_DISPLAY", there, 1);
        unsetenv("WAYLAND_DISPLAY");
    }
}

static void *listen_to(void *unused);

static bool load(void) {
    void *core = dlopen("libX11.so.6", RTLD_NOW);
    if (!core) return false;
#define FIND(name) if (!(p##name = (__typeof__(&name))dlsym(core, #name))) return false;
    CORE(FIND)
    void *more = dlopen("libXi.so.6", RTLD_NOW);
    if (more) {
        pXISelectEvents = (__typeof__(&XISelectEvents))dlsym(more, "XISelectEvents");
        pXIQueryVersion = (__typeof__(&XIQueryVersion))dlsym(more, "XIQueryVersion");
    }
    if ((more = dlopen("libXtst.so.6", RTLD_NOW))) pXTestFakeKeyEvent = (__typeof__(&XTestFakeKeyEvent))dlsym(more, "XTestFakeKeyEvent");
    if ((more = dlopen("libXrandr.so.2", RTLD_NOW))) {
        pXRRGetMonitors = (__typeof__(&XRRGetMonitors))dlsym(more, "XRRGetMonitors");
        pXRRFreeMonitors = (__typeof__(&XRRFreeMonitors))dlsym(more, "XRRFreeMonitors");
    }
    return true;
}

static void connect_once(void) {
    if (!load()) return;
    pXInitThreads();
    pXSetErrorHandler(on_error);
    display = pXOpenDisplay(NULL);
    if (!display) return;
    root = DefaultRootWindow(display);
    own = pXCreateSimpleWindow(display, root, -10, -10, 1, 1, 0, 0, 0);
    pXSelectInput(display, own, PropertyChangeMask);
    pXkbSetDetectableAutoRepeat(display, True, NULL);
    const char *dpi = pXGetDefault(display, "Xft", "dpi");
    double found = dpi ? strtod(dpi, NULL) / 96 : 1;
    scale = isfinite(found) && found >= 1 ? (float)fmin(found, 4) : 1;
    int event, error, major = 2, minor = 2;
    // Raw events come from every key and button, whichever app has them.
    if (pXISelectEvents && pXIQueryVersion && pXQueryExtension(display, "XInputExtension", &input_code, &event, &error) &&
        pXIQueryVersion(display, &major, &minor) == Success) {
        unsigned char bits[XIMaskLen(XI_LASTEVENT)] = {0};
        for (int kind = XI_RawKeyPress; kind <= XI_RawMotion; kind++) XISetMask(bits, kind);
        XIEventMask mask = {.deviceid = XIAllMasterDevices, .mask_len = sizeof bits, .mask = bits};
        pXISelectEvents(display, root, &mask, 1);
    } else input_code = 0;
    pXSync(display, False);
    pthread_t thread;
    if (pipe(waker) || pthread_create(&thread, NULL, listen_to, NULL)) {
        display = NULL;
        return;
    }
    pthread_detach(thread);
}

// Whether there is an X server. Everything below needs `enter` before and `leave` after.
static bool enter(void) {
    static pthread_once_t once = PTHREAD_ONCE_INIT;
    pthread_once(&once, connect_once);
    if (!display) return false;
    pthread_mutex_lock(&lock);
    failed = 0;
    return true;
}

static void leave(void) {
    pXFlush(display);
    bool more = pXPending(display) > 0;
    pthread_mutex_unlock(&lock);
    // Answers can bring events along, for which the thread doesn't wake by itself.
    if (more) {
        ssize_t sent = write(waker[1], "", 1);
        (void)sent;
    }
}

// A property of a window as 32-bit numbers. Free it with XFree.
static unsigned long read_numbers(Window window, const char *name, long **out) {
    Atom kind;
    int size;
    unsigned long count = 0, after;
    unsigned char *data = NULL;
    *out = NULL;
    if (pXGetWindowProperty(display, window, atom(name), 0, 4096, False, AnyPropertyType, &kind, &size, &count, &after, &data) != Success) return 0;
    if (size != 32 || !count) {
        if (data) pXFree(data);
        return 0;
    }
    *out = (long *)(void *)data;
    return count;
}

static long read_number(Window window, const char *name) {
    long *values, value = 0;
    if (read_numbers(window, name, &values)) value = values[0], pXFree(values);
    return value;
}

// The window

static Window ours;

static Window find_window(Window under, int depth) {
    Window parent, top, *children = NULL, found = 0;
    unsigned count = 0;
    if (!pXQueryTree(display, under, &top, &parent, &children, &count)) return 0;
    for (unsigned i = count; i > 0 && !found; i--) {
        XWindowAttributes about;
        if (children[i - 1] == own || !pXGetWindowAttributes(display, children[i - 1], &about) || about.override_redirect) continue;
        if (read_number(children[i - 1], "_NET_WM_PID") == getpid()) found = children[i - 1];
        else if (depth) found = find_window(children[i - 1], depth - 1);
    }
    if (children) pXFree(children);
    return found;
}

static Window our_window(void) {
    XWindowAttributes about;
    if (!ours || !pXGetWindowAttributes(display, ours, &about)) ours = find_window(root, 2);
    return ours;
}

static void tell_manager(Window window, const char *what, long a, long b, long c, long d) {
    XEvent event = {.xclient = {.type = ClientMessage, .window = window, .message_type = atom(what), .format = 32, .data.l = {a, b, c, d}}};
    pXSendEvent(display, root, False, SubstructureRedirectMask | SubstructureNotifyMask, &event);
}

static const uint8_t ICON[] = {
#embed "icon.rgba"
};
enum { ICON_SIDE = 64 };
_Static_assert(sizeof ICON == ICON_SIDE * ICON_SIDE * 4, "The icon is 64 pixels wide");

bool s4ts_window_dress(uint64_t host, bool clear, bool dark) {
    (void)host, (void)clear;
    if (!enter()) return false;
    Window window = our_window();
    if (window) {
        static unsigned long icon[2 + ICON_SIDE * ICON_SIDE] = {ICON_SIDE, ICON_SIDE};
        for (size_t i = 0; i < ICON_SIDE * ICON_SIDE; i++) {
            const uint8_t *at = ICON + 4 * i;
            icon[2 + i] = (unsigned long)at[3] << 24 | (unsigned long)at[0] << 16 | (unsigned long)at[1] << 8 | at[2];
        }
        pXChangeProperty(display, window, atom("_NET_WM_ICON"), XA_CARDINAL, 32, PropModeReplace, (unsigned char *)icon, 2 + ICON_SIDE * ICON_SIDE);
        const char *kind = dark ? "dark" : "light";
        pXChangeProperty(display, window, atom("_GTK_THEME_VARIANT"), atom("UTF8_STRING"), 8, PropModeReplace, (const unsigned char *)kind, (int)strlen(kind));
        const char class[] = "S4TS\0S4TS";  // As its .desktop file says.
        pXChangeProperty(display, window, XA_WM_CLASS, XA_STRING, 8, PropModeReplace, (const unsigned char *)class, sizeof class);
    }
    leave();
    return window != 0;
}

static struct { bool on; int x, y, left, top; } drag;

static void mouse(Window *child, int *x, int *y, unsigned *mask) {
    Window top;
    int inner_x, inner_y;
    pXQueryPointer(display, root, &top, child, x, y, &inner_x, &inner_y, mask);
}

// The UI library holds the mouse while the button is down, so no window manager could move the
// window. S4TS does that itself.
void s4ts_window_drag(uint64_t host) {
    (void)host;
    if (!enter()) return;
    Window window = our_window(), child;
    unsigned mask = 0;
    if (window) {
        mouse(&child, &drag.x, &drag.y, &mask);
        long *frame;
        pXTranslateCoordinates(display, window, root, 0, 0, &drag.left, &drag.top, &child);
        if (read_numbers(window, "_NET_FRAME_EXTENTS", &frame) >= 4) drag.left -= (int)frame[0], drag.top -= (int)frame[2];
        if (frame) pXFree(frame);
        drag.on = mask & Button1Mask;
    }
    leave();
}

static bool filled(Window window) {
    long *states;
    unsigned long count = read_numbers(window, "_NET_WM_STATE", &states);
    bool high = false, wide = false;
    for (unsigned long i = 0; i < count; i++) {
        high |= (Atom)states[i] == atom("_NET_WM_STATE_MAXIMIZED_VERT");
        wide |= (Atom)states[i] == atom("_NET_WM_STATE_MAXIMIZED_HORZ");
    }
    if (states) pXFree(states);
    return high && wide;
}

// Where the window is while it doesn't fill the display, in points, and whether it does. Window
// managers forget both when a window is hidden, and put it somewhere else when it comes back.
static struct { int32_t area[4]; bool filled, known, wanted; } place;

static bool hidden(Window window) {
    XWindowAttributes about;
    return read_number(window, "WM_STATE") == 0 && (!pXGetWindowAttributes(display, window, &about) || about.map_state != IsViewable);
}

static void look_where(Window window) {
    XWindowAttributes about;
    if (place.wanted || !pXGetWindowAttributes(display, window, &about) || about.map_state != IsViewable) return;
    place.filled = filled(window);
    if (place.filled) return;
    int left = 0, top = 0;
    long *frame;
    Window child;
    pXTranslateCoordinates(display, window, root, 0, 0, &left, &top, &child);
    if (read_numbers(window, "_NET_FRAME_EXTENTS", &frame) >= 4) left -= (int)frame[0], top -= (int)frame[2];
    if (frame) pXFree(frame);
    int now[] = {left, top, about.width, about.height};
    for (int i = 0; i < 4; i++) place.area[i] = (int32_t)lroundf((float)now[i] / scale);
    place.known = true;
}

static void put_back(Window window) {
    long given;
    XSizeHints hints = {0};
    pXGetWMNormalHints(display, window, &hints, &given);
    hints.flags |= USPosition;  // As if the user had put it there.
    hints.x = (int)lroundf((float)place.area[0] * scale), hints.y = (int)lroundf((float)place.area[1] * scale);
    pXSetWMNormalHints(display, window, &hints);
    pXMoveResizeWindow(display, window, hints.x, hints.y, (unsigned)lroundf((float)place.area[2] * scale), (unsigned)lroundf((float)place.area[3] * scale));
    place.wanted = hidden(window);
    if (!place.wanted && place.filled) tell_manager(window, "_NET_WM_STATE", 1, (long)atom("_NET_WM_STATE_MAXIMIZED_VERT"), (long)atom("_NET_WM_STATE_MAXIMIZED_HORZ"), 1);
}

int32_t s4ts_window_place(uint64_t host, int32_t *out, size_t room) {
    (void)host;
    if (room < 4 || !enter()) return 0;
    Window window = our_window();
    if (window) look_where(window);
    memcpy(out, place.area, sizeof place.area);
    int32_t how = !window || !place.known ? 0 : place.filled ? 2 : 1;
    leave();
    return how;
}

void s4ts_window_move(uint64_t host, int32_t left, int32_t top, int32_t width, int32_t height, bool zoomed) {
    (void)host;
    if (!enter()) return;
    Window window = our_window();
    memcpy(place.area, (int32_t[]){left, top, width, height}, sizeof place.area);
    place.filled = zoomed, place.known = true;
    if (window) {
        pXSelectInput(display, window, StructureNotifyMask);
        put_back(window);
    }
    leave();
}

void s4ts_window_show(uint64_t host) {
    (void)host;
    if (!enter()) return;
    Window window = our_window();
    if (window && hidden(window) && place.known) put_back(window);
    else if (window) tell_manager(window, "_NET_ACTIVE_WINDOW", 2, CurrentTime, 0, 0);
    leave();
}

uint64_t s4ts_displays(int32_t *out, size_t room) {
    if (!enter()) return 0;
    long *area = NULL, whole[] = {0, 0, DisplayWidth(display, DefaultScreen(display)), DisplayHeight(display, DefaultScreen(display))};
    if (read_numbers(root, "_NET_WORKAREA", &area) >= 4) memcpy(whole, area, sizeof whole);
    if (area) pXFree(area);
    int count = 0;
    XRRMonitorInfo *monitors = pXRRGetMonitors ? pXRRGetMonitors(display, root, True, &count) : NULL;
    size_t found = 0;
    // The main one first.
    for (int turn = 0; turn < 2; turn++) {
        for (int i = 0; i < count && (found + 1) * 4 <= room; i++) {
            if ((monitors[i].primary ? 0 : 1) != turn) continue;
            long left = monitors[i].x > whole[0] ? monitors[i].x : whole[0], top = monitors[i].y > whole[1] ? monitors[i].y : whole[1];
            long right = monitors[i].x + monitors[i].width, bottom = monitors[i].y + monitors[i].height;
            if (right > whole[0] + whole[2]) right = whole[0] + whole[2];
            if (bottom > whole[1] + whole[3]) bottom = whole[1] + whole[3];
            if (right <= left || bottom <= top) continue;
            long rect[] = {left, top, right - left, bottom - top};
            for (int j = 0; j < 4; j++) out[4 * found + (size_t)j] = (int32_t)lroundf((float)rect[j] / scale);
            found++;
        }
    }
    if (!found && room >= 4) {
        for (int j = 0; j < 4; j++) out[j] = (int32_t)lroundf((float)whole[j] / scale);
        found = 1;
    }
    if (monitors) pXRRFreeMonitors(monitors);
    leave();
    return found;
}

int64_t s4ts_window_quiet(uint64_t host) {
    (void)host;
    if (!enter()) return 0;
    int64_t window = (int64_t)our_window();
    leave();
    return window;
}

// The shortcut

static struct { int code, escape; unsigned modifiers; bool on, active, down, escaping; } shortcut;

static const struct { const char *name; KeySym sym; } NAMED[] = {
    {"Space", XK_space}, {"Return", XK_Return}, {"Backspace", XK_BackSpace}, {"Del", XK_Delete}, {"Home", XK_Home}, {"End", XK_End},
    {"PgUp", XK_Page_Up}, {"PgDown", XK_Page_Down}, {"Left", XK_Left}, {"Right", XK_Right}, {"Up", XK_Up}, {"Down", XK_Down},
};
static const struct { unsigned flag, mask; KeySym left, right; } MODIFIERS[] = {
    {CONTROL, ControlMask, XK_Control_L, XK_Control_R}, {ALT, Mod1Mask, XK_Alt_L, XK_Alt_R},
    {SHIFT, ShiftMask, XK_Shift_L, XK_Shift_R}, {SUPER, Mod4Mask, XK_Super_L, XK_Super_R},
};
enum { ALL_MODIFIERS = ControlMask | Mod1Mask | ShiftMask | Mod4Mask };

static void let_go(void) {
    if (shortcut.active) s4ts_happened(S4TS_RELEASED, 0);
    shortcut.active = false;
}

static void release_keys(void) {
    if (shortcut.on) pXUngrabKey(display, shortcut.code, AnyModifier, root);
    shortcut.on = shortcut.down = false;
    let_go();
}

void s4ts_shortcut_stop(void) {
    if (!enter()) return;
    release_keys();
    leave();
}

// Caps Lock and Num Lock would make it another combination, so all of them are taken.
static int take_keys(void) {
    unsigned masks[16] = {shortcut.modifiers};
    size_t count = 1;
    XModifierKeymap *map = pXGetModifierMapping(display);
    for (int bit = 0; map && bit < 8 && count <= 8; bit++) {
        for (int i = 0; i < map->max_keypermod; i++) {
            KeyCode code = map->modifiermap[bit * map->max_keypermod + i];
            KeySym sym = code ? pXKeycodeToKeysym(display, code, 0) : 0;
            if (sym != XK_Caps_Lock && sym != XK_Num_Lock && sym != XK_Scroll_Lock) continue;
            for (size_t j = 0, before = count; j < before; j++) masks[count++] = masks[j] | 1u << bit;
            break;
        }
    }
    if (map) pXFreeModifiermap(map);
    pXSync(display, False);
    failed = 0;
    for (size_t i = 0; i < count; i++) pXGrabKey(display, shortcut.code, masks[i], root, False, GrabModeAsync, GrabModeAsync);
    pXSync(display, False);
    if (failed) pXUngrabKey(display, shortcut.code, AnyModifier, root);
    return failed ? TAKEN : OK;
}

int32_t s4ts_shortcut_start(const uint8_t *name, size_t size, uint32_t modifiers) {
    if (wayland) return WAYLAND;
    if (!enter()) return UNAVAILABLE;
    release_keys();
    KeySym sym = 0;
    char *text = s4ts_string(name, size);
    for (size_t i = 0; text && i < sizeof NAMED / sizeof *NAMED; i++) if (!strcmp(NAMED[i].name, text)) sym = NAMED[i].sym;
    if (text && !sym) {
        if (size == 1) text[0] = (char)tolower(text[0]);
        sym = pXStringToKeysym(text);
    }
    free(text);
    shortcut.code = sym ? pXKeysymToKeycode(display, sym) : 0;
    shortcut.escape = pXKeysymToKeycode(display, XK_Escape);
    shortcut.modifiers = 0;
    for (size_t i = 0; i < 4; i++) if (modifiers & MODIFIERS[i].flag) shortcut.modifiers |= MODIFIERS[i].mask;
    int32_t problem = shortcut.code ? take_keys() : NO_SUCH_KEY;
    shortcut.on = !problem;
    leave();
    return problem;
}

// While the key is down, the server sends every key to S4TS only, so its repeats type nothing.
static void on_key(const XKeyEvent *event) {
    bool down = event->type == KeyPress;
    unsigned held = event->state & ALL_MODIFIERS;
    if ((int)event->keycode == shortcut.code) {
        bool again = shortcut.down;
        shortcut.down = down;
        if (down && !again && held == shortcut.modifiers) {
            shortcut.active = true;
            s4ts_happened(S4TS_PRESSED, 0);
            return;
        }
    }
    // The state is the one from before the event.
    for (size_t i = 0; i < 4 && !down; i++) {
        if (event->keycode == pXKeysymToKeycode(display, MODIFIERS[i].left) || event->keycode == pXKeysymToKeycode(display, MODIFIERS[i].right)) held &= ~MODIFIERS[i].mask;
    }
    if (!shortcut.down || (held & shortcut.modifiers) != shortcut.modifiers) let_go();
}

// The window under the mouse, as deep as ours could be.
static bool over_window(int x, int y, int *across, int *along) {
    Window at = root, window = our_window(), child;
    for (int depth = 0; window && depth < 6 && at != window; depth++) {
        int inner_x, inner_y;
        if (!pXTranslateCoordinates(display, root, at, x, y, &inner_x, &inner_y, &child) || !child) return false;
        at = child;
    }
    return window && at == window && pXTranslateCoordinates(display, root, window, x, y, across, along, &child);
}

static int64_t milliseconds(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static int64_t quit_pressed;

// For the UI library, Ctrl+Q closes the window like its button does. This tells the two apart.
bool s4ts_quit_pressed(void) {
    if (!enter()) return false;
    Window child;
    int x, y, code = pXKeysymToKeycode(display, XK_q);
    unsigned mask;
    char keys[32];
    mouse(&child, &x, &y, &mask);
    pXQueryKeymap(display, keys);
    bool pressed = (code && mask & ControlMask && keys[code / 8] >> code % 8 & 1) || milliseconds() - quit_pressed < 500;
    leave();
    return pressed;
}

static void on_raw(const XIRawEvent *event, int kind) {
    int x, y, across, along;
    unsigned mask;
    Window child;
    if (kind == XI_RawKeyPress || kind == XI_RawKeyRelease) {
        bool down = kind == XI_RawKeyPress;
        if (down && event->detail == pXKeysymToKeycode(display, XK_q)) {
            mouse(&child, &x, &y, &mask);
            if (mask & ControlMask) quit_pressed = milliseconds();
        }
        if (event->detail != shortcut.escape || !shortcut.escape) return;
        if (down && !shortcut.escaping) s4ts_happened(S4TS_CANCELLED, 0);
        shortcut.escaping = down;
    } else if (kind == XI_RawButtonPress && event->detail == 1) {
        mouse(&child, &x, &y, &mask);
        if (over_window(x, y, &across, &along)) s4ts_happened(S4TS_DOWN, (uint32_t)((float)across / scale) | (uint32_t)((float)along / scale) << 16);
    } else if (kind == XI_RawButtonRelease && event->detail == 1) drag.on = false;
    else if (kind == XI_RawMotion && drag.on) {
        mouse(&child, &x, &y, &mask);
        drag.on = mask & Button1Mask;
        if (drag.on && our_window()) pXMoveWindow(display, ours, drag.left + x - drag.x, drag.top + y - drag.y);
    }
}

bool s4ts_keys_watch(bool on) { return !on; }  // The window's own key events do.
bool s4ts_allow_shortcut(void) { return true; }
bool s4ts_allow_paste(void) { return true; }

static bool modifiers_held(void) {
    Window child;
    int x, y;
    unsigned mask = 0;
    mouse(&child, &x, &y, &mask);
    return mask & ALL_MODIFIERS;
}

bool s4ts_modifiers_down(void) {
    if (!enter()) return false;
    bool down = modifiers_held();
    leave();
    return down;
}

// The clipboard. An X11 app keeps what it copied, and hands it out when another app asks.

enum { KINDS = 24, MOST = 32 * 1024 * 1024 };
struct content { size_t count, total; struct { Atom kind, type; int format; size_t size; uint8_t *data; } parts[KINDS]; };
static struct content shown, loan;
static bool lent;

static void drop(struct content *content) {
    for (size_t i = 0; i < content->count; i++) free(content->parts[i].data);
    *content = (struct content){0};
}

static bool add(struct content *content, Atom kind, Atom type, int format, const void *data, size_t size) {
    if (content->count == KINDS || content->total + size > MOST) return false;
    uint8_t *copy = malloc(size + 1);
    if (!copy) return false;
    if (size) memcpy(copy, data, size);
    content->parts[content->count].kind = kind, content->parts[content->count].type = type;
    content->parts[content->count].format = format, content->parts[content->count].size = size;
    content->parts[content->count++].data = copy;
    content->total += size;
    return true;
}

static void add_text(struct content *content, const uint8_t *text, size_t size) {
    const char *kinds[] = {"UTF8_STRING", "text/plain;charset=utf-8", "text/plain", "TEXT", "STRING"};
    for (size_t i = 0; i < 5; i++) {
        Atom kind = atom(kinds[i]);
        add(content, kind, i ? kind : atom("UTF8_STRING"), 8, text, size);
    }
}

static bool ours_now(void) { return pXGetSelectionOwner(display, atom("CLIPBOARD")) == own; }

static bool show(void) {
    pXSetSelectionOwner(display, atom("CLIPBOARD"), own, CurrentTime);
    return ours_now();
}

// Another app wants what was copied.
static void on_request(const XSelectionRequestEvent *wanted) {
    Atom into = wanted->property ? wanted->property : wanted->target;
    XEvent answer = {.xselection = {.type = SelectionNotify, .requestor = wanted->requestor, .selection = wanted->selection,
                                    .target = wanted->target, .time = wanted->time}};
    if (wanted->target == atom("TARGETS")) {
        Atom kinds[KINDS + 1] = {atom("TARGETS")};
        for (size_t i = 0; i < shown.count; i++) kinds[i + 1] = shown.parts[i].kind;
        pXChangeProperty(display, wanted->requestor, into, XA_ATOM, 32, PropModeReplace, (unsigned char *)kinds, (int)shown.count + 1);
        answer.xselection.property = into;
    }
    long most = pXExtendedMaxRequestSize(display);
    size_t step = (size_t)(most ? most : pXMaxRequestSize(display)) * 4 - 1024;
    if (step > 1 << 20) step = 1 << 20;
    for (size_t i = 0; i < shown.count; i++) {
        if (shown.parts[i].kind != wanted->target) continue;
        // Xlib takes 32-bit parts as longs, and hands them over as such too.
        size_t unit = shown.parts[i].format == 32 ? sizeof(long) : (size_t)shown.parts[i].format / 8, at = 0;
        do {
            size_t part = shown.parts[i].size - at < step ? shown.parts[i].size - at : step / 8 * 8;
            pXChangeProperty(display, wanted->requestor, into, shown.parts[i].type, shown.parts[i].format, at ? PropModeAppend : PropModeReplace,
                             shown.parts[i].data + at, (int)(part / unit));
            at += part;
        } while (at < shown.parts[i].size);
        answer.xselection.property = into;
        break;
    }
    pXSendEvent(display, wanted->requestor, False, NoEventMask, &answer);
}

static void handle(XEvent *event) {
    if (event->type == ConfigureNotify && ours && event->xconfigure.window == ours) {
        while (pXCheckTypedWindowEvent(display, ours, ConfigureNotify, event)) {}
        look_where(ours);
    } else if (event->type == MapNotify && ours && event->xmap.window == ours && place.wanted) put_back(ours);
    if (event->type == KeyPress || event->type == KeyRelease) on_key(&event->xkey);
    else if (event->type == SelectionRequest) on_request(&event->xselectionrequest);
    else if (event->type == SelectionClear && event->xselectionclear.selection == atom("CLIPBOARD") && !ours_now()) {
        drop(&shown), drop(&loan);
        lent = false;
    } else if (event->type == GenericEvent && event->xcookie.extension == input_code && pXGetEventData(display, &event->xcookie)) {
        on_raw(event->xcookie.data, event->xcookie.evtype);
        pXFreeEventData(display, &event->xcookie);
    }
}

static void *listen_to(void *unused) {
    (void)unused;
    struct pollfd sources[] = {{.fd = ConnectionNumber(display), .events = POLLIN}, {.fd = waker[0], .events = POLLIN}};
    for (;;) {
        poll(sources, 2, -1);
        char spare[64];
        if (sources[1].revents) {
            ssize_t got = read(waker[0], spare, sizeof spare);
            (void)got;
        }
        pthread_mutex_lock(&lock);
        while (pXPending(display) > 0) {
            XEvent event;
            pXNextEvent(display, &event);
            handle(&event);
        }
        pXFlush(display);
        pthread_mutex_unlock(&lock);
    }
}

static double seconds(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (double)now.tv_sec + (double)now.tv_nsec / 1e9;
}

// Wait for an event of the hidden window. Keys that come meanwhile are dealt with afterwards.
static bool await(int type, XEvent *event, double until) {
    while (!pXCheckTypedWindowEvent(display, own, type, event)) {
        double left = until - seconds();
        if (left <= 0) return false;
        XEvent request;  // The app that has the clipboard could ask for something itself.
        if (pXCheckTypedEvent(display, SelectionRequest, &request)) on_request(&request.xselectionrequest);
        pXFlush(display);
        poll(&(struct pollfd){.fd = ConnectionNumber(display), .events = POLLIN}, 1, left > 0.02 ? 20 : (int)(left * 1000));
    }
    return true;
}

// What an app has copied, as one of its kinds. Large ones come in parts.
static bool ask_for(struct content *into, Atom kind, double until) {
    Atom place = atom("S4TS_CLIPBOARD"), type;
    XEvent event;
    int format;
    unsigned long count, after;
    unsigned char *data = NULL;
    while (pXCheckTypedWindowEvent(display, own, PropertyNotify, &event)) {}
    pXDeleteProperty(display, own, place);
    pXConvertSelection(display, atom("CLIPBOARD"), kind, place, own, CurrentTime);
    if (!await(SelectionNotify, &event, until) || !event.xselection.property || event.xselection.target != kind) return false;
    if (pXGetWindowProperty(display, own, place, 0, MOST / 4, True, AnyPropertyType, &type, &format, &count, &after, &data) != Success || !data) return false;
    size_t unit = format == 32 ? sizeof(long) : (size_t)format / 8;
    if (type != atom("INCR")) {
        bool fine = !after && add(into, kind, type, format, data, count * unit);
        pXFree(data);
        return fine;
    }
    pXFree(data);
    uint8_t *all = NULL;
    size_t size = 0;
    bool fine = false;
    while (size < MOST) {
        do {
            if (!await(PropertyNotify, &event, until)) goto done;
        } while (event.xproperty.atom != place || event.xproperty.state != PropertyNewValue);
        if (pXGetWindowProperty(display, own, place, 0, MOST / 4, True, AnyPropertyType, &type, &format, &count, &after, &data) != Success) goto done;
        unit = format == 32 ? sizeof(long) : (size_t)format / 8;
        if (!count) {
            fine = add(into, kind, type, format ? format : 8, all, size);
            if (data) pXFree(data);
            break;
        }
        uint8_t *more = realloc(all, size + count * unit);
        if (more) memcpy(more + size, data, count * unit), all = more, size += count * unit;
        pXFree(data);
        if (!more) break;
    }
done:
    free(all);
    return fine;
}

// Copies what is on the clipboard, in all of its kinds, so that it can come back.
static void borrow(void) {
    drop(&loan);
    if (ours_now()) {
        loan = shown;
        shown = (struct content){0};
        return;
    }
    if (!pXGetSelectionOwner(display, atom("CLIPBOARD"))) return;
    struct content kinds = {0};
    double until = seconds() + 1;
    if (ask_for(&kinds, atom("TARGETS"), until)) {
        const Atom *list = (const Atom *)(const void *)kinds.parts[0].data;
        const char *skipped[] = {"TARGETS", "MULTIPLE", "TIMESTAMP", "DELETE", "SAVE_TARGETS", "INSERT_SELECTION", "INSERT_PROPERTY"};
        for (size_t i = 0; i < kinds.parts[0].size / sizeof(Atom); i++) {
            bool skip = false;
            for (size_t j = 0; j < sizeof skipped / sizeof *skipped; j++) skip |= list[i] == atom(skipped[j]);
            if (!skip && !ask_for(&loan, list[i], until) && seconds() >= until) break;
        }
    } else ask_for(&loan, atom("UTF8_STRING"), seconds() + 0.5);
    drop(&kinds);
}

static void give_back(void) {
    if (lent && ours_now()) {
        drop(&shown);
        if (loan.count) {
            shown = loan;
            loan = (struct content){0};
            show();
        } else pXSetSelectionOwner(display, atom("CLIPBOARD"), None, CurrentTime);
    }
    drop(&loan);
    lent = false;
}

void s4ts_clipboard_restore(void) {
    if (!enter()) return;
    give_back();
    leave();
}

extern uint64_t blood_ui_clipboard_write(uint64_t host, const uint8_t *text, uint64_t size);

bool s4ts_clipboard_write(const uint8_t *text, size_t size) {
    if (!enter()) return blood_ui_clipboard_write(s4ts_window(), text, size);
    drop(&loan), drop(&shown);
    lent = false;
    add_text(&shown, text, size);
    bool fine = show();
    leave();
    return fine;
}

// What was copied goes away with the app that has it, unless the desktop's clipboard keeps it.
void s4ts_clipboard_hand_over(void) {
    if (!display || !enter()) return;
    if (lent) give_back();
    XEvent event;
    if (ours_now() && pXGetSelectionOwner(display, atom("CLIPBOARD_MANAGER"))) {
        pXConvertSelection(display, atom("CLIPBOARD_MANAGER"), atom("SAVE_TARGETS"), None, own, CurrentTime);
        await(SelectionNotify, &event, seconds() + 1);
    }
    leave();
}

// Pasting

static struct target { long process, window; } target;

static struct target front(void) {
    struct target found = {.window = read_number(root, "_NET_ACTIVE_WINDOW")};
    if (found.window) found.process = read_number((Window)found.window, "_NET_WM_PID");
    return found;
}

bool s4ts_target_remember(void) {
    target = (struct target){0};
    if (wayland || !enter()) return false;
    target = front();
    if (target.process == getpid()) target.process = 0;
    leave();
    return target.process != 0;
}

static bool target_in_front(void) {
    struct target now = front();
    return target.process && now.process == target.process && now.window == target.window;
}

enum { PASTED = 0, NO_TARGET, MOVED, PASTE_NOT_ALLOWED, KEYS_HELD, CLIPBOARD_BUSY, NOT_PASTED };

static int32_t paste(const uint8_t *text, size_t size) {
    if (!target_in_front()) return MOVED;
    if (!pXTestFakeKeyEvent) return NOT_PASTED;
    int code = pXKeysymToKeycode(display, XK_v), control = pXKeysymToKeycode(display, XK_Control_L);
    if (!code) code = 55;  // Where V is on most keyboards.
    if (modifiers_held()) return KEYS_HELD;
    if (!lent || !ours_now()) borrow();  // Otherwise the loan is from the last line, and what it holds is older.
    drop(&shown);
    add_text(&shown, text, size);
    add(&shown, atom("x-kde-passwordManagerHint"), atom("x-kde-passwordManagerHint"), 8, "secret", 6);
    lent = true;
    bool written = show();
    if (!written || !target_in_front()) {
        give_back();
        return written ? MOVED : CLIPBOARD_BUSY;
    }
    pXTestFakeKeyEvent(display, (unsigned)control, True, 0);
    pXTestFakeKeyEvent(display, (unsigned)code, True, 0);
    pXTestFakeKeyEvent(display, (unsigned)code, False, 0);
    pXTestFakeKeyEvent(display, (unsigned)control, False, 0);
    return PASTED;
}

int32_t s4ts_paste(const uint8_t *text, size_t size) {
    if (!target.process) return NO_TARGET;
    if (!enter()) return NOT_PASTED;
    int32_t problem = paste(text, size);
    leave();
    return problem;
}

// The rest

bool s4ts_microphone_allowed(void) { return true; }

static locale_t here(void) {
    static locale_t found;
    if (!found) found = newlocale(LC_TIME_MASK, "", 0);
    if (!found) found = newlocale(LC_TIME_MASK, "C", 0);
    return found;
}

uint64_t s4ts_moment(int64_t moment, bool date) {
    time_t when = (time_t)moment;
    struct tm then;
    char text[200];
    if (!localtime_r(&when, &then)) return 0;
    const char *usual = nl_langinfo_l(T_FMT, here()), *order = nl_langinfo_l(D_FMT, here());
    bool halves = strstr(usual, "%r") || strstr(usual, "%I") || strstr(usual, "%l") || strstr(usual, "%p");
    const char *month_first = strstr(order, "%m"), *day = strstr(order, "%d");
    const char *format = !date ? (halves ? "%-I:%M %p" : "%H:%M") : month_first && day && month_first < day ? "%A, %B %-d, %Y" : "%A, %-d %B %Y";
    return strftime_l(text, sizeof text, format, &then, here()) ? s4ts_text(text) : 0;
}

int64_t s4ts_days_ago(int64_t moment) {
    time_t when = (time_t)moment, now = time(NULL);
    struct tm then, today;
    if (!localtime_r(&when, &then) || !localtime_r(&now, &today)) return 0;
    then.tm_hour = today.tm_hour = 12, then.tm_min = today.tm_min = 0, then.tm_sec = today.tm_sec = 0;
    return llround(difftime(mktime(&today), mktime(&then)) / 86400);
}

static void *wait_for(void *process) {
    int status;
    waitpid((pid_t)(intptr_t)process, &status, 0);
    return NULL;
}

bool s4ts_open_url(const uint8_t *text, size_t size) {
    extern char **environ;
    char *url = s4ts_string(text, size), display_too[200], *command[] = {"env", display_too, "xdg-open", url, NULL};
    const char *there = getenv("S4TS_WAYLAND_DISPLAY");
    snprintf(display_too, sizeof display_too, "WAYLAND_DISPLAY=%s", there ? there : "");
    char **words = there ? command : command + 2;
    pid_t process;
    bool fine = url && !posix_spawnp(&process, words[0], NULL, NULL, words, environ);
    free(url);
    pthread_t thread;
    if (fine && !pthread_create(&thread, NULL, wait_for, (void *)(intptr_t)process)) pthread_detach(thread);
    return fine;
}
