// What a Linux desktop offers over D-Bus: the icon in the tray with its menu, notes, whether it is
// dark, and the dialog for files. libdbus is loaded when S4TS starts, and without it there is none
// of this. One thread listens, and any thread may call.
#define _GNU_SOURCE
#include "s4ts.h"

#include <ctype.h>
#include <dlfcn.h>
#include <poll.h>
#include <pthread.h>
#include <spawn.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

typedef struct DBusConnection DBusConnection;
typedef struct DBusMessage DBusMessage;
typedef struct { const char *name, *message; unsigned bits; void *padding; } DBusError;
typedef union { void *align; char room[128]; } Iter;  // Larger than the library's own.
typedef unsigned Bool;

#define BUS(use) \
    use(Bool, dbus_threads_init_default, (void)) \
    use(DBusConnection *, dbus_bus_get_private, (int, DBusError *)) \
    use(void, dbus_connection_set_exit_on_disconnect, (DBusConnection *, Bool)) \
    use(Bool, dbus_connection_get_unix_fd, (DBusConnection *, int *)) \
    use(Bool, dbus_connection_read_write, (DBusConnection *, int)) \
    use(DBusMessage *, dbus_connection_pop_message, (DBusConnection *)) \
    use(Bool, dbus_connection_send, (DBusConnection *, DBusMessage *, uint32_t *)) \
    use(void, dbus_connection_flush, (DBusConnection *)) \
    use(DBusMessage *, dbus_connection_send_with_reply_and_block, (DBusConnection *, DBusMessage *, int, DBusError *)) \
    use(void, dbus_error_init, (DBusError *)) \
    use(void, dbus_error_free, (DBusError *)) \
    use(const char *, dbus_bus_get_unique_name, (DBusConnection *)) \
    use(void, dbus_bus_add_match, (DBusConnection *, const char *, DBusError *)) \
    use(DBusMessage *, dbus_message_new_method_call, (const char *, const char *, const char *, const char *)) \
    use(DBusMessage *, dbus_message_new_method_return, (DBusMessage *)) \
    use(DBusMessage *, dbus_message_new_error, (DBusMessage *, const char *, const char *)) \
    use(DBusMessage *, dbus_message_new_signal, (const char *, const char *, const char *)) \
    use(void, dbus_message_unref, (DBusMessage *)) \
    use(int, dbus_message_get_type, (DBusMessage *)) \
    use(const char *, dbus_message_get_path, (DBusMessage *)) \
    use(const char *, dbus_message_get_interface, (DBusMessage *)) \
    use(const char *, dbus_message_get_member, (DBusMessage *)) \
    use(Bool, dbus_message_get_no_reply, (DBusMessage *)) \
    use(Bool, dbus_message_iter_init, (DBusMessage *, Iter *)) \
    use(void, dbus_message_iter_init_append, (DBusMessage *, Iter *)) \
    use(int, dbus_message_iter_get_arg_type, (Iter *)) \
    use(void, dbus_message_iter_get_basic, (Iter *, void *)) \
    use(void, dbus_message_iter_recurse, (Iter *, Iter *)) \
    use(Bool, dbus_message_iter_next, (Iter *)) \
    use(Bool, dbus_message_iter_append_basic, (Iter *, int, const void *)) \
    use(Bool, dbus_message_iter_append_fixed_array, (Iter *, int, const void *, int)) \
    use(Bool, dbus_message_iter_open_container, (Iter *, int, const char *, Iter *)) \
    use(Bool, dbus_message_iter_close_container, (Iter *, Iter *))
#define DECLARE(type, name, takes) static type (*name) takes;
BUS(DECLARE)

enum { METHOD_CALL = 1, SIGNAL = 4 };
#define ITEM "org.kde.StatusNotifierItem"
#define MENU "com.canonical.dbusmenu"
#define WATCHER "org.kde.StatusNotifierWatcher"
#define PORTAL "org.freedesktop.portal.Desktop"
#define PORTAL_PATH "/org/freedesktop/portal/desktop"
#define PROPERTIES "org.freedesktop.DBus.Properties"

static DBusConnection *bus;
static void *listen_to(void *unused);

static void connect_once(void) {
    void *library = dlopen("libdbus-1.so.3", RTLD_NOW);
    if (!library) return;
#define FIND(type, name, takes) if (!(name = (type (*) takes)dlsym(library, #name))) return;
    BUS(FIND)
    dbus_threads_init_default();
    DBusError error;
    dbus_error_init(&error);
    DBusConnection *found = dbus_bus_get_private(0, &error);
    dbus_error_free(&error);
    if (!found) return;
    dbus_connection_set_exit_on_disconnect(found, 0);
    bus = found;
    pthread_t thread;
    if (pthread_create(&thread, NULL, listen_to, NULL)) bus = NULL;
    else pthread_detach(thread);
}

static bool ready(void) {
    static pthread_once_t once = PTHREAD_ONCE_INIT;
    pthread_once(&once, connect_once);
    return bus != NULL;
}

// Writing

static void put_text(Iter *at, const char *text) { dbus_message_iter_append_basic(at, 's', &text); }
static void put_path(Iter *at, const char *path) { dbus_message_iter_append_basic(at, 'o', &path); }
static void put_bool(Iter *at, bool on) { dbus_message_iter_append_basic(at, 'b', &(Bool){on}); }
static void put_int(Iter *at, int32_t value) { dbus_message_iter_append_basic(at, 'i', &value); }
static void put_uint(Iter *at, uint32_t value) { dbus_message_iter_append_basic(at, 'u', &value); }

// One value inside of another: 'a' for a list, 'r' for a group, 'e' for an entry, 'v' for any type.
#define WITHIN(outer, kind, holds, inner) \
    for (Iter inner, *once_##inner = (dbus_message_iter_open_container(outer, kind, holds, &inner), &inner); once_##inner; \
         dbus_message_iter_close_container(outer, &inner), once_##inner = NULL)

static void entry_text(Iter *list, const char *name, const char *type, const char *text) {
    WITHIN(list, 'e', NULL, entry) {
        put_text(&entry, name);
        WITHIN(&entry, 'v', type, value) dbus_message_iter_append_basic(&value, type[0], &text);
    }
}

static void entry_bool(Iter *list, const char *name, bool on) {
    WITHIN(list, 'e', NULL, entry) {
        put_text(&entry, name);
        WITHIN(&entry, 'v', "b", value) put_bool(&value, on);
    }
}

static void send(DBusMessage *message) {
    if (!message) return;
    dbus_connection_send(bus, message, NULL);
    dbus_connection_flush(bus);
    dbus_message_unref(message);
}

static DBusMessage *ask(DBusMessage *message, int wait_ms) {
    DBusError error;
    dbus_error_init(&error);
    DBusMessage *answer = dbus_connection_send_with_reply_and_block(bus, message, wait_ms, &error);
    dbus_error_free(&error);
    dbus_message_unref(message);
    return answer;
}

// The tray

struct entry { int32_t id; bool enabled; char *text; };
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static struct entry entries[32];
static size_t entry_count;
static uint32_t revision = 1;
static char tip[200] = "S4TS";
static atomic_bool shown;

static const uint8_t ICON[] = {
#embed "icon.rgba"
};
enum { ICON_SIDE = 64 };

static bool announce(void) {
    DBusMessage *call = dbus_message_new_method_call(WATCHER, "/StatusNotifierWatcher", WATCHER, "RegisterStatusNotifierItem");
    Iter at;
    dbus_message_iter_init_append(call, &at);
    put_text(&at, dbus_bus_get_unique_name(bus));
    DBusMessage *answer = ask(call, 2000);
    if (answer) dbus_message_unref(answer);
    return answer != NULL;
}

bool s4ts_tray_show(const uint8_t *pixels, size_t size, uint32_t side) {
    (void)pixels, (void)size, (void)side;  // This tray has colours, so it gets the app's icon.
    if (!ready()) return false;
    if (atomic_load(&shown)) return true;
    static bool watching;
    if (!watching) dbus_bus_add_match(bus, "type='signal',sender='org.freedesktop.DBus',member='NameOwnerChanged',arg0='" WATCHER "'", NULL);
    watching = true;
    atomic_store(&shown, true);
    if (!announce()) atomic_store(&shown, false);
    return atomic_load(&shown);
}

static void changed(const char *path, const char *interface, const char *name) { send(dbus_message_new_signal(path, interface, name)); }

void s4ts_tray_hide(void) {
    if (!atomic_exchange(&shown, false)) return;
    DBusMessage *signal = dbus_message_new_signal("/StatusNotifierItem", ITEM, "NewStatus");
    Iter at;
    dbus_message_iter_init_append(signal, &at);
    put_text(&at, "Passive");
    send(signal);
}

void s4ts_tray_menu(const uint8_t *text, size_t size, const uint8_t *hint, size_t hint_size) {
    if (!ready()) return;
    char *all = s4ts_string(text, size), *rest = all;
    pthread_mutex_lock(&lock);
    for (size_t i = 0; i < entry_count; i++) free(entries[i].text);
    entry_count = 0;
    for (char *line; (line = strsep(&rest, "\n")) && entry_count < sizeof entries / sizeof *entries;) {
        char *id = strsep(&line, "\t"), *enabled = strsep(&line, "\t");
        // Two in a row would be the same line, so rules get numbers of their own.
        entries[entry_count] = line ? (struct entry){atoi(id), enabled[0] == '1', strdup(line)} : (struct entry){100 + (int32_t)entry_count, true, NULL};
        entry_count++;
    }
    snprintf(tip, sizeof tip, "%.*s", (int)hint_size, (const char *)hint);
    uint32_t now = ++revision;
    pthread_mutex_unlock(&lock);
    free(all);
    if (!atomic_load(&shown)) return;
    DBusMessage *signal = dbus_message_new_signal("/MenuBar", MENU, "LayoutUpdated");
    Iter at;
    dbus_message_iter_init_append(signal, &at);
    put_uint(&at, now);
    put_int(&at, 0);
    send(signal);
    changed("/StatusNotifierItem", ITEM, "NewToolTip");
}

static void put_picture(Iter *at) {
    static uint8_t argb[sizeof ICON];
    if (!argb[4 * (ICON_SIDE * ICON_SIDE / 2 + ICON_SIDE / 2)]) {
        for (size_t i = 0; i < sizeof ICON; i += 4) argb[i] = ICON[i + 3], argb[i + 1] = ICON[i], argb[i + 2] = ICON[i + 1], argb[i + 3] = ICON[i + 2];
    }
    const uint8_t *data = argb;
    WITHIN(at, 'a', "(iiay)", pictures) WITHIN(&pictures, 'r', NULL, picture) {
        put_int(&picture, ICON_SIDE);
        put_int(&picture, ICON_SIDE);
        WITHIN(&picture, 'a', "y", bytes) dbus_message_iter_append_fixed_array(&bytes, 'y', &data, sizeof argb);
    }
}

// Each property of the icon, as a value of any type.
static const char *const ITEM_HAS[] = {"Category", "Id", "Title", "Status", "WindowId", "IconName", "IconPixmap", "ToolTip", "ItemIsMenu", "Menu"};

static bool put_property(Iter *at, const char *name) {
    const char *text = !strcmp(name, "Category") ? "ApplicationStatus" : !strcmp(name, "Id") || !strcmp(name, "Title") ? "S4TS"
        : !strcmp(name, "Status") ? (atomic_load(&shown) ? "Active" : "Passive") : !strcmp(name, "IconName") ? "" : NULL;
    if (text) WITHIN(at, 'v', "s", value) put_text(&value, text);
    else if (!strcmp(name, "WindowId")) WITHIN(at, 'v', "i", value) put_int(&value, 0);
    else if (!strcmp(name, "ItemIsMenu")) WITHIN(at, 'v', "b", value) put_bool(&value, false);
    else if (!strcmp(name, "Menu")) WITHIN(at, 'v', "o", value) put_path(&value, "/MenuBar");
    else if (!strcmp(name, "IconPixmap")) WITHIN(at, 'v', "a(iiay)", value) put_picture(&value);
    else if (!strcmp(name, "ToolTip")) {
        pthread_mutex_lock(&lock);
        WITHIN(at, 'v', "(sa(iiay)ss)", value) WITHIN(&value, 'r', NULL, parts) {
            put_text(&parts, "");
            WITHIN(&parts, 'a', "(iiay)", none) {}
            put_text(&parts, tip);
            put_text(&parts, "");
        }
        pthread_mutex_unlock(&lock);
    } else return false;
    return true;
}

static void put_entry_properties(Iter *at, const struct entry *entry) {
    WITHIN(at, 'a', "{sv}", list) {
        if (!entry) entry_text(&list, "children-display", "s", "submenu");
        else if (!entry->text) entry_text(&list, "type", "s", "separator");
        else {
            entry_text(&list, "label", "s", entry->text);
            entry_bool(&list, "enabled", entry->enabled);
        }
    }
}

static void put_entry(Iter *at, const struct entry *entry, bool deeper) {
    WITHIN(at, 'r', NULL, parts) {
        put_int(&parts, entry ? entry->id : 0);
        put_entry_properties(&parts, entry);
        WITHIN(&parts, 'a', "v", children) {
            for (size_t i = 0; !entry && deeper && i < entry_count; i++) WITHIN(&children, 'v', "(ia{sv}av)", child) put_entry(&child, &entries[i], false);
        }
    }
}

static int32_t read_int(Iter *at) {
    int32_t value = 0;
    if (dbus_message_iter_get_arg_type(at) == 'i') dbus_message_iter_get_basic(at, &value);
    dbus_message_iter_next(at);
    return value;
}

static const char *read_text(Iter *at) {
    const char *text = "";
    int type = dbus_message_iter_get_arg_type(at);
    if (type == 's' || type == 'o') dbus_message_iter_get_basic(at, &text);
    dbus_message_iter_next(at);
    return text;
}

static void clicked(Iter *at) {
    int32_t id = read_int(at);
    if (!strcmp(read_text(at), "clicked")) s4ts_happened(S4TS_MENU, (uint32_t)id);
}

static DBusMessage *answer_menu(DBusMessage *call, const char *name, Iter *in, bool has) {
    DBusMessage *answer = dbus_message_new_method_return(call);
    Iter at;
    dbus_message_iter_init_append(answer, &at);
    pthread_mutex_lock(&lock);
    if (!strcmp(name, "GetLayout")) {
        int32_t from = has ? read_int(in) : 0;
        const struct entry *entry = NULL;
        for (size_t i = 0; i < entry_count; i++) if (from && entries[i].id == from) entry = &entries[i];
        put_uint(&at, revision);
        put_entry(&at, entry, true);
    } else if (!strcmp(name, "GetGroupProperties")) {
        WITHIN(&at, 'a', "(ia{sv})", list) {
            Iter wanted;
            if (has) dbus_message_iter_recurse(in, &wanted);
            bool all = !has || dbus_message_iter_get_arg_type(&wanted) != 'i';
            for (int32_t id = 0; all || dbus_message_iter_get_arg_type(&wanted) == 'i'; id++) {
                size_t which = (size_t)id;
                if (!all) {
                    id = read_int(&wanted);
                    for (which = 0; which < entry_count && entries[which].id != id;) which++;
                }
                if (which < entry_count) WITHIN(&list, 'r', NULL, pair) {
                    put_int(&pair, entries[which].id);
                    put_entry_properties(&pair, &entries[which]);
                }
                if (all && which >= entry_count) break;
            }
        }
    } else if (!strcmp(name, "GetProperty")) WITHIN(&at, 'v', "s", value) put_text(&value, "");
    else if (!strcmp(name, "AboutToShow")) put_bool(&at, false);
    else if (!strcmp(name, "AboutToShowGroup")) {
        WITHIN(&at, 'a', "i", updated) {}
        WITHIN(&at, 'a', "i", unknown) {}
    } else if (!strcmp(name, "Event") && has) clicked(in);
    else if (!strcmp(name, "EventGroup") && has) {
        Iter list, one;
        for (dbus_message_iter_recurse(in, &list); dbus_message_iter_get_arg_type(&list) == 'r'; dbus_message_iter_next(&list)) {
            dbus_message_iter_recurse(&list, &one);
            clicked(&one);
        }
        WITHIN(&at, 'a', "i", unknown) {}
    }
    pthread_mutex_unlock(&lock);
    return answer;
}

static void put_menu_property(Iter *at, const char *name) {
    if (!strcmp(name, "Version")) WITHIN(at, 'v', "u", value) put_uint(&value, 3);
    else if (!strcmp(name, "IconThemePath")) WITHIN(at, 'v', "as", value) WITHIN(&value, 'a', "s", none) {}
    else WITHIN(at, 'v', "s", value) put_text(&value, !strcmp(name, "TextDirection") ? "ltr" : "normal");
}

static DBusMessage *answer_properties(DBusMessage *call, const char *name, Iter *in, bool has) {
    bool item = !strcmp(has ? read_text(in) : "", ITEM);
    static const char *const MENU_HAS[] = {"Version", "TextDirection", "Status", "IconThemePath"};
    DBusMessage *answer = dbus_message_new_method_return(call);
    Iter at;
    dbus_message_iter_init_append(answer, &at);
    if (!strcmp(name, "GetAll")) {
        WITHIN(&at, 'a', "{sv}", list) {
            for (size_t i = 0; i < (item ? sizeof ITEM_HAS / sizeof *ITEM_HAS : sizeof MENU_HAS / sizeof *MENU_HAS); i++) WITHIN(&list, 'e', NULL, entry) {
                put_text(&entry, item ? ITEM_HAS[i] : MENU_HAS[i]);
                if (item) put_property(&entry, ITEM_HAS[i]);
                else put_menu_property(&entry, MENU_HAS[i]);
            }
        }
    } else if (!strcmp(name, "Get")) {
        const char *which = read_text(in);
        if (!item) put_menu_property(&at, which);
        else if (!put_property(&at, which)) {
            dbus_message_unref(answer);
            return dbus_message_new_error(call, "org.freedesktop.DBus.Error.UnknownProperty", which);
        }
    }
    return answer;
}

#define METHOD(name, args) "<method name='" name "'>" args "</method>"
#define IN(type) "<arg type='" type "' direction='in'/>"
#define OUT(type) "<arg type='" type "' direction='out'/>"
#define PROPERTY(name, type) "<property name='" name "' type='" type "' access='read'/>"
static const char ITEM_XML[] = "<node><interface name='" ITEM "'>" METHOD("Activate", IN("i") IN("i")) METHOD("SecondaryActivate", IN("i") IN("i"))
    METHOD("ContextMenu", IN("i") IN("i")) METHOD("Scroll", IN("i") IN("s")) PROPERTY("Category", "s") PROPERTY("Id", "s") PROPERTY("Title", "s")
    PROPERTY("Status", "s") PROPERTY("WindowId", "i") PROPERTY("IconName", "s") PROPERTY("IconPixmap", "a(iiay)") PROPERTY("ToolTip", "(sa(iiay)ss)")
    PROPERTY("ItemIsMenu", "b") PROPERTY("Menu", "o") "<signal name='NewToolTip'/><signal name='NewIcon'/><signal name='NewStatus'><arg type='s'/></signal></interface></node>";
static const char MENU_XML[] = "<node><interface name='" MENU "'>" METHOD("GetLayout", IN("i") IN("i") IN("as") OUT("u") OUT("(ia{sv}av)"))
    METHOD("GetGroupProperties", IN("ai") IN("as") OUT("a(ia{sv})")) METHOD("GetProperty", IN("i") IN("s") OUT("v")) METHOD("Event", IN("i") IN("s") IN("v") IN("u"))
    METHOD("EventGroup", IN("a(isvu)") OUT("ai")) METHOD("AboutToShow", IN("i") OUT("b")) METHOD("AboutToShowGroup", IN("ai") OUT("ai") OUT("ai"))
    PROPERTY("Version", "u") PROPERTY("TextDirection", "s") PROPERTY("Status", "s") PROPERTY("IconThemePath", "as")
    "<signal name='LayoutUpdated'><arg type='u'/><arg type='i'/></signal></interface></node>";

static DBusMessage *answer(DBusMessage *call) {
    const char *path = dbus_message_get_path(call), *interface = dbus_message_get_interface(call), *name = dbus_message_get_member(call);
    if (!path || !name) return NULL;
    if (!interface) interface = "";
    Iter in;
    bool has = dbus_message_iter_init(call, &in), item = !strcmp(path, "/StatusNotifierItem"), menu = !strcmp(path, "/MenuBar");
    if (!strcmp(interface, PROPERTIES) && (item || menu)) return answer_properties(call, name, &in, has);
    if (!strcmp(name, "Introspect")) {
        DBusMessage *text = dbus_message_new_method_return(call);
        Iter at;
        dbus_message_iter_init_append(text, &at);
        put_text(&at, item ? ITEM_XML : menu ? MENU_XML : "<node><node name='StatusNotifierItem'/><node name='MenuBar'/></node>");
        return text;
    }
    if (menu) return answer_menu(call, name, &in, has);
    if (item) {
        if (!strcmp(name, "Activate")) s4ts_happened(S4TS_SHOW, 0);
        return dbus_message_new_method_return(call);
    }
    return dbus_message_new_error(call, "org.freedesktop.DBus.Error.UnknownObject", "There is nothing here.");
}

// Notes

static bool note(const uint8_t *title, size_t title_size, const uint8_t *text, size_t text_size) {
    if (!ready()) return false;
    char *head = s4ts_string(title, title_size), *body = s4ts_string(text, text_size);
    DBusMessage *call = dbus_message_new_method_call("org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications", "Notify");
    Iter at;
    dbus_message_iter_init_append(call, &at);
    put_text(&at, "S4TS");
    put_uint(&at, 0);
    put_text(&at, "s4ts");
    put_text(&at, head ? head : "");
    put_text(&at, body ? body : "");
    WITHIN(&at, 'a', "s", actions) {}
    WITHIN(&at, 'a', "{sv}", hints) entry_text(&hints, "desktop-entry", "s", "s4ts");
    put_int(&at, -1);
    free(head), free(body);
    DBusMessage *reply = ask(call, 2000);
    if (reply) dbus_message_unref(reply);
    return reply != NULL;
}

bool s4ts_tray_say(const uint8_t *title, size_t title_size, const uint8_t *text, size_t text_size) { return note(title, title_size, text, text_size); }
void s4ts_alert(const uint8_t *title, size_t title_size, const uint8_t *text, size_t text_size) { note(title, title_size, text, text_size); }

// The looks of the system

enum { DARK = 1, STILL = 2, SOLID = 4 };

// A setting of the desktop as a number. Fallback if there is none.
static uint32_t setting(const char *space, const char *name, uint32_t fallback) {
    DBusMessage *call = dbus_message_new_method_call(PORTAL, PORTAL_PATH, "org.freedesktop.portal.Settings", "Read");
    Iter at, inner;
    dbus_message_iter_init_append(call, &at);
    put_text(&at, space);
    put_text(&at, name);
    DBusMessage *reply = ask(call, 1000);
    if (!reply) return fallback;
    if (dbus_message_iter_init(reply, &at)) {
        while (dbus_message_iter_get_arg_type(&at) == 'v') {
            dbus_message_iter_recurse(&at, &inner);
            at = inner;
        }
        int type = dbus_message_iter_get_arg_type(&at);
        if (type == 'u' || type == 'b' || type == 'i') dbus_message_iter_get_basic(&at, &fallback);
    }
    dbus_message_unref(reply);
    return fallback;
}

uint32_t s4ts_look(void) {
    const char *theme = getenv("GTK_THEME");
    bool dark = theme && strstr(theme, "dark"), moves = true;
    if (ready()) {
        dark = setting("org.freedesktop.appearance", "color-scheme", dark) == 1;
        moves = setting("org.gnome.desktop.interface", "enable-animations", 1) && !setting("org.freedesktop.appearance", "reduced-motion", 0);
    }
    return (dark ? DARK : 0) | (moves ? 0 : STILL) | SOLID;
}

void s4ts_look_watch(void) {
    if (ready()) dbus_bus_add_match(bus, "type='signal',interface='org.freedesktop.portal.Settings',member='SettingChanged'", NULL);
}

// The dialog for files. It answers with S4TS_CHOSEN, and then s4ts_chosen_file has the path.

static char *chosen, request[256];

static void done_choosing(char *path) {
    pthread_mutex_lock(&lock);
    free(chosen);
    chosen = path;
    pthread_mutex_unlock(&lock);
    s4ts_happened(S4TS_CHOSEN, 0);
}

uint64_t s4ts_chosen_file(void) {
    pthread_mutex_lock(&lock);
    uint64_t path = s4ts_text(chosen);
    free(chosen);
    chosen = NULL;
    pthread_mutex_unlock(&lock);
    return path;
}

static char *path_of(const char *uri) {
    if (strncmp(uri, "file://", 7)) return NULL;
    const char *from = strchr(uri + 7, '/');
    char *path = from ? strdup(from) : NULL, *to = path;
    for (const char *at = path; at && *at; at++) {
        unsigned byte;
        if (*at == '%' && isxdigit((unsigned char)at[1]) && isxdigit((unsigned char)at[2]) && sscanf(at + 1, "%2x", &byte) == 1) *to++ = (char)byte, at += 2;
        else *to++ = *at;
    }
    if (to) *to = 0;
    return path;
}

static void on_response(DBusMessage *signal) {
    Iter at, list, entry, value, uris;
    uint32_t code = 1;
    char *path = NULL;
    if (!dbus_message_iter_init(signal, &at) || dbus_message_iter_get_arg_type(&at) != 'u') return;
    dbus_message_iter_get_basic(&at, &code);
    dbus_message_iter_next(&at);
    if (!code && dbus_message_iter_get_arg_type(&at) == 'a') {
        for (dbus_message_iter_recurse(&at, &list); dbus_message_iter_get_arg_type(&list) == 'e'; dbus_message_iter_next(&list)) {
            dbus_message_iter_recurse(&list, &entry);
            if (strcmp(read_text(&entry), "uris") || dbus_message_iter_get_arg_type(&entry) != 'v') continue;
            dbus_message_iter_recurse(&entry, &value);
            if (dbus_message_iter_get_arg_type(&value) != 'a') continue;
            dbus_message_iter_recurse(&value, &uris);
            if (dbus_message_iter_get_arg_type(&uris) == 's' && !path) path = path_of(read_text(&uris));
        }
    }
    done_choosing(path);
}

struct wish { char *title, *name, *kinds; };

static bool ask_portal(const struct wish *wish) {
    if (!ready()) return false;
    static int count;
    char token[32], place[256];
    snprintf(token, sizeof token, "s4ts%d", ++count);
    // The answer comes from an address that the desktop makes of our own.
    snprintf(place, sizeof place, "/org/freedesktop/portal/desktop/request/%s/%s", dbus_bus_get_unique_name(bus) + 1, token);
    for (char *at = place; *at; at++) if (*at == '.') *at = '_';
    pthread_mutex_lock(&lock);
    snprintf(request, sizeof request, "%s", place);
    pthread_mutex_unlock(&lock);
    static bool watching;
    if (!watching) dbus_bus_add_match(bus, "type='signal',interface='org.freedesktop.portal.Request',member='Response'", NULL);
    watching = true;
    DBusMessage *call = dbus_message_new_method_call(PORTAL, PORTAL_PATH, "org.freedesktop.portal.FileChooser", wish->name[0] ? "SaveFile" : "OpenFile");
    Iter at;
    dbus_message_iter_init_append(call, &at);
    put_text(&at, "");
    put_text(&at, wish->title);
    WITHIN(&at, 'a', "{sv}", options) {
        entry_text(&options, "handle_token", "s", token);
        entry_bool(&options, "modal", true);
        if (wish->name[0]) entry_text(&options, "current_name", "s", wish->name);
        WITHIN(&options, 'e', NULL, entry) {
            put_text(&entry, "filters");
            WITHIN(&entry, 'v', "a(sa(us))", value) WITHIN(&value, 'a', "(sa(us))", filters) WITHIN(&filters, 'r', NULL, filter) {
                put_text(&filter, wish->kinds);
                WITHIN(&filter, 'a', "(us)", patterns) {
                    char *kinds = strdup(wish->kinds), *rest = kinds;
                    for (char *kind; (kind = strsep(&rest, " "));) {
                        // Desktops tell upper case from lower.
                        char pattern[64] = "*.";
                        for (size_t i = 0, to = 2; kind[i] && to + 5 < sizeof pattern; i++, to += 4) snprintf(pattern + to, 5, "[%c%c]", tolower(kind[i]), toupper(kind[i]));
                        WITHIN(&patterns, 'r', NULL, one) {
                            put_uint(&one, 0);
                            put_text(&one, pattern);
                        }
                    }
                    free(kinds);
                }
            }
        }
    }
    DBusMessage *reply = ask(call, 10000);
    if (reply) dbus_message_unref(reply);
    return reply != NULL;
}

// Without a portal, one of these may be there.
static bool ask_program(const struct wish *wish) {
    extern char **environ;
    char title[300], name[300], filter[200] = "";
    snprintf(title, sizeof title, "--title=%s", wish->title);
    snprintf(name, sizeof name, "--filename=%s", wish->name);
    for (const char *at = wish->kinds; *at;) {
        size_t size = strcspn(at, " "), used = strlen(filter);
        snprintf(filter + used, sizeof filter - used, "%s*.%.*s", used ? " " : "", (int)size, at);
        at += size + (at[size] != 0);
    }
    char kinds[240];
    snprintf(kinds, sizeof kinds, "--file-filter=%s", filter);
    char *zenity_open[] = {"zenity", "--file-selection", title, kinds, NULL}, *zenity_save[] = {"zenity", "--file-selection", "--save", "--confirm-overwrite", title, name, NULL};
    char *kde_open[] = {"kdialog", "--title", wish->title, "--getopenfilename", ".", filter, NULL}, *kde_save[] = {"kdialog", "--title", wish->title, "--getsavefilename", wish->name, NULL};
    char **tries[] = {wish->name[0] ? zenity_save : zenity_open, wish->name[0] ? kde_save : kde_open};
    for (int i = 0; i < 2; i++) {
        int ends[2], status;
        pid_t process;
        if (pipe(ends)) return false;
        posix_spawn_file_actions_t actions;
        posix_spawn_file_actions_init(&actions);
        posix_spawn_file_actions_adddup2(&actions, ends[1], 1);
        posix_spawn_file_actions_addclose(&actions, ends[0]);
        int problem = posix_spawnp(&process, tries[i][0], &actions, NULL, tries[i], environ);
        posix_spawn_file_actions_destroy(&actions);
        close(ends[1]);
        char path[4096];
        size_t size = 0;
        for (ssize_t got; !problem && size < sizeof path - 1 && (got = read(ends[0], path + size, sizeof path - 1 - size)) > 0;) size += (size_t)got;
        close(ends[0]);
        if (problem || waitpid(process, &status, 0) < 0 || WEXITSTATUS(status) == 127) continue;
        while (size && path[size - 1] == '\n') size--;
        path[size] = 0;
        done_choosing(size && !WEXITSTATUS(status) ? strdup(path) : NULL);
        return true;
    }
    return false;
}

static void *choose(void *given) {
    struct wish *wish = given;
    if (!ask_portal(wish) && !ask_program(wish)) done_choosing(strdup("?"));
    free(wish->title), free(wish->name), free(wish->kinds), free(wish);
    return NULL;
}

// With a name, it is to save a file. `kinds` are the endings, with spaces between them. A path of
// "?" says that there is no such dialog here.
bool s4ts_choose_file(const uint8_t *title, size_t title_size, const uint8_t *name, size_t name_size, const uint8_t *kinds, size_t kinds_size) {
    struct wish *wish = malloc(sizeof *wish);
    *wish = (struct wish){s4ts_string(title, title_size), s4ts_string(name, name_size), s4ts_string(kinds, kinds_size)};
    pthread_t thread;
    if (pthread_create(&thread, NULL, choose, wish)) return false;
    pthread_detach(thread);
    return true;
}

// Listening

static void *announce_again(void *unused) {
    (void)unused;
    announce();
    return NULL;
}

static void on_signal(DBusMessage *signal) {
    const char *name = dbus_message_get_member(signal), *path = dbus_message_get_path(signal);
    Iter at;
    if (!name || !path) return;
    if (!strcmp(name, "SettingChanged")) s4ts_happened(S4TS_LOOK, 0);
    else if (!strcmp(name, "Response")) {
        pthread_mutex_lock(&lock);
        bool mine = !strcmp(path, request);
        if (mine) request[0] = 0;
        pthread_mutex_unlock(&lock);
        if (mine) on_response(signal);
    } else if (!strcmp(name, "NameOwnerChanged") && atomic_load(&shown) && dbus_message_iter_init(signal, &at)) {
        read_text(&at), read_text(&at);
        // The tray has started again. It answers through this thread, so another one has to ask.
        pthread_t thread;
        if (read_text(&at)[0] && !pthread_create(&thread, NULL, announce_again, NULL)) pthread_detach(thread);
    }
}

static void *listen_to(void *unused) {
    (void)unused;
    struct pollfd source = {.events = POLLIN};
    if (!dbus_connection_get_unix_fd(bus, &source.fd)) return NULL;
    for (;;) {
        // Another thread that waits for an answer can read a message for this one, so it looks often.
        poll(&source, 1, 100);
        if (!dbus_connection_read_write(bus, 0)) return NULL;
        for (DBusMessage *message; (message = dbus_connection_pop_message(bus)); dbus_message_unref(message)) {
            int type = dbus_message_get_type(message);
            if (type == METHOD_CALL) {
                DBusMessage *reply = answer(message);
                if (reply && dbus_message_get_no_reply(message)) dbus_message_unref(reply);
                else send(reply);
            } else if (type == SIGNAL) on_signal(message);
        }
    }
}
