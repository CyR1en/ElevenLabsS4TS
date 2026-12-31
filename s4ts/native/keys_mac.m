// The shortcut that works in every app, and pasting into the app in front. Key events are only
// compared with the shortcut: they are never kept or passed on. All of it is for the main thread.
#import <AppKit/AppKit.h>
#import <Carbon/Carbon.h>
#include "s4ts.h"

enum { COMMAND = 1, CONTROL = 2, OPTION = 4, SHIFT = 8 };
enum { OK = 0, NOT_ALLOWED, NO_SUCH_KEY, TAKEN, UNAVAILABLE };

static struct { int key, modifiers; CFMachPortRef tap; CFRunLoopSourceRef source; bool active, down, escape; } shortcut;

static const struct { const char *name; int code; } NAMED[] = {
    {"Space", kVK_Space}, {"Return", kVK_Return}, {"Backspace", kVK_Delete}, {"Del", kVK_ForwardDelete}, {"Home", kVK_Home},
    {"End", kVK_End}, {"PgUp", kVK_PageUp}, {"PgDown", kVK_PageDown}, {"Left", kVK_LeftArrow}, {"Right", kVK_RightArrow},
    {"Up", kVK_UpArrow}, {"Down", kVK_DownArrow}, {"F1", kVK_F1}, {"F2", kVK_F2}, {"F3", kVK_F3}, {"F4", kVK_F4}, {"F5", kVK_F5},
    {"F6", kVK_F6}, {"F7", kVK_F7}, {"F8", kVK_F8}, {"F9", kVK_F9}, {"F10", kVK_F10}, {"F11", kVK_F11}, {"F12", kVK_F12},
    {"F13", kVK_F13}, {"F14", kVK_F14}, {"F15", kVK_F15}, {"F16", kVK_F16}, {"F17", kVK_F17}, {"F18", kVK_F18}, {"F19", kVK_F19},
    {"F20", kVK_F20},
};

// The key that types a letter or digit in the current layout, plain, with Command or with Shift.
static int key_that_types(UniChar wanted, int layers) {
    TISInputSourceRef source = TISCopyCurrentKeyboardLayoutInputSource();
    CFDataRef data = source ? TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData) : NULL;
    int found = -1;
    const UInt32 states[] = {0, cmdKey >> 8, shiftKey >> 8};
    for (int layer = 0; data && layer < 3 && found < 0; layer++) {
        if (!(layers & 1 << layer)) continue;
        for (int code = 0; code < 51 && found < 0; code++) {
            UInt32 dead = 0;
            UniChar typed[4];
            UniCharCount count = 0;
            UCKeyTranslate((const UCKeyboardLayout *)CFDataGetBytePtr(data), (UInt16)code, kUCKeyActionDisplay, states[layer],
                           LMGetKbdType(), kUCKeyTranslateNoDeadKeysMask, &dead, 4, &count, typed);
            if (count == 1 && typed[0] == wanted) found = code;
        }
    }
    if (source) CFRelease(source);
    return found;
}

static int held(CGEventFlags flags) {
    return (flags & kCGEventFlagMaskCommand ? COMMAND : 0) | (flags & kCGEventFlagMaskControl ? CONTROL : 0) |
           (flags & kCGEventFlagMaskAlternate ? OPTION : 0) | (flags & kCGEventFlagMaskShift ? SHIFT : 0);
}

static void let_go(void) {
    if (shortcut.active) s4ts_happened(S4TS_RELEASED, 0);
    shortcut.active = false;
}

static CGEventRef watch(CGEventTapProxy proxy, CGEventType kind, CGEventRef event, void *data) {
    (void)proxy, (void)data;
    if (kind == kCGEventTapDisabledByTimeout || kind == kCGEventTapDisabledByUserInput) {
        shortcut.down = shortcut.escape = false;
        let_go();
        CGEventTapEnable(shortcut.tap, true);
        return event;
    }
    if (CGEventGetIntegerValueField(event, kCGKeyboardEventAutorepeat)) return event;
    int modifiers = held(CGEventGetFlags(event));
    bool down = kind == kCGEventKeyDown;
    int code = kind == kCGEventFlagsChanged ? -1 : (int)CGEventGetIntegerValueField(event, kCGKeyboardEventKeycode);
    if (code == kVK_Escape) {
        if (down && !shortcut.escape) s4ts_happened(S4TS_CANCELLED, 0);
        shortcut.escape = down;
        return event;
    }
    if (code == shortcut.key) {
        bool again = shortcut.down;
        shortcut.down = down;
        if (down && !again && modifiers == shortcut.modifiers) {
            shortcut.active = true;
            s4ts_happened(S4TS_PRESSED, 0);
            return event;
        }
    }
    if (!shortcut.down || (modifiers & shortcut.modifiers) != shortcut.modifiers) let_go();
    return event;
}

void s4ts_shortcut_stop(void) {
    if (shortcut.tap) {
        CGEventTapEnable(shortcut.tap, false);
        CFRunLoopRemoveSource(CFRunLoopGetMain(), shortcut.source, kCFRunLoopCommonModes);
        CFMachPortInvalidate(shortcut.tap);
        CFRelease(shortcut.source);
        CFRelease(shortcut.tap);
        shortcut.tap = NULL;
    }
    let_go();
}

// `name` is the key as Blood writes it: "Space", "F5", "A" or "7".
int32_t s4ts_shortcut_start(const uint8_t *name, size_t size, uint32_t modifiers) {
    s4ts_shortcut_stop();
    int code = -1;
    for (size_t i = 0; i < sizeof NAMED / sizeof *NAMED; i++) {
        if (strlen(NAMED[i].name) == size && !memcmp(NAMED[i].name, name, size)) code = NAMED[i].code;
    }
    if (code < 0 && size == 1) code = key_that_types((UniChar)tolower(name[0]), 7);
    if (code < 0) return NO_SUCH_KEY;
    if (!CGPreflightListenEventAccess() && !AXIsProcessTrusted()) return NOT_ALLOWED;
    shortcut.key = code, shortcut.modifiers = (int)modifiers;
    shortcut.active = shortcut.down = shortcut.escape = false;
    CGEventMask kinds = CGEventMaskBit(kCGEventKeyDown) | CGEventMaskBit(kCGEventKeyUp) | CGEventMaskBit(kCGEventFlagsChanged);
    shortcut.tap = CGEventTapCreate(kCGSessionEventTap, kCGHeadInsertEventTap, kCGEventTapOptionListenOnly, kinds, watch, NULL);
    if (!shortcut.tap) return NOT_ALLOWED;
    shortcut.source = CFMachPortCreateRunLoopSource(NULL, shortcut.tap, 0);
    CFRunLoopAddSource(CFRunLoopGetMain(), shortcut.source, kCFRunLoopCommonModes);
    CGEventTapEnable(shortcut.tap, true);
    return OK;
}

// What a key types by itself, or with Command where that differs, as a capital letter.
static uint32_t typed_by(NSEvent *event) {
    for (int layer = 0; layer < 2; layer++) {
        NSString *text = [event charactersByApplyingModifiers:layer ? NSEventModifierFlagCommand : 0].uppercaseString;
        unichar c = text.length ? [text characterAtIndex:0] : 0;
        if ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || (layer && c)) return c;
    }
    return 0;
}

// Report each combination that is pressed in S4TS, for the field that asks for one: the modifiers,
// then the number of a key with a name, then the letter of any other. Tab and Escape still work.
bool s4ts_keys_watch(bool on) {
    static id watching;
    if (watching && !on) {
        [NSEvent removeMonitor:watching];
        watching = nil;
    } else if (on && !watching) {
        watching = [NSEvent addLocalMonitorForEventsMatchingMask:NSEventMaskKeyDown handler:^NSEvent *(NSEvent *event) {
            if (event.keyCode == kVK_Tab || event.keyCode == kVK_Escape) return event;
            uint32_t which = (uint32_t)held(event.CGEvent ? CGEventGetFlags(event.CGEvent) : 0), name = 0;
            for (uint32_t i = 0; i < sizeof NAMED / sizeof *NAMED; i++) {
                if (NAMED[i].code == event.keyCode) name = i + 1;
            }
            if (!event.ARepeat) s4ts_happened(S4TS_KEYS, which | name << 8 | (name ? 0 : typed_by(event)) << 16);
            return nil;
        }];
    }
    return true;
}

// Only asks when someone pressed the button for it.
bool s4ts_allow_shortcut(void) { return CGPreflightListenEventAccess() || CGRequestListenEventAccess(); }
bool s4ts_allow_paste(void) { return CGPreflightPostEventAccess() || CGRequestPostEventAccess(); }

bool s4ts_modifiers_down(void) { return held(CGEventSourceFlagsState(kCGEventSourceStateCombinedSessionState)) != 0; }

// The app in front, its first window, and the first window of all. The last is right even while
// the user is switching to another app.
struct target { int64_t process, window, first; };

static struct target front(void) {
    struct target target = {0};
    NSRunningApplication *app = NSWorkspace.sharedWorkspace.frontmostApplication;
    if (!app) return target;
    target.process = app.processIdentifier;
    CGWindowListOption which = kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements;
    NSArray *windows = CFBridgingRelease(CGWindowListCopyWindowInfo(which, kCGNullWindowID));
    for (NSDictionary *window in windows) {
        if ([window[(id)kCGWindowLayer] intValue]) continue;
        int64_t number = [window[(id)kCGWindowNumber] longLongValue];
        if (!target.first) target.first = number;
        if (!target.window && [window[(id)kCGWindowOwnerPID] longLongValue] == target.process) target.window = number;
    }
    return target;
}

static struct target target;

// Remember where to paste. False if that is S4TS itself, or nobody can tell.
bool s4ts_target_remember(void) {
    target = front();
    if (target.process == getpid()) target.process = 0;
    return target.process != 0;
}

static bool target_in_front(void) {
    struct target now = front();
    return target.process && now.process == target.process && now.window == target.window && now.first == target.first;
}

// What was on the clipboard before S4TS borrowed it.
static struct { NSArray<NSPasteboardItem *> *items; NSInteger change; bool on; } loan;

static bool still_ours(void) { return loan.on && NSPasteboard.generalPasteboard.changeCount == loan.change; }

void s4ts_clipboard_restore(void) {
    if (still_ours()) {
        [NSPasteboard.generalPasteboard clearContents];
        if (loan.items.count) [NSPasteboard.generalPasteboard writeObjects:loan.items];
    }
    loan.on = false, loan.items = nil;
}

static NSString *string(const uint8_t *text, size_t size) {
    return [[NSString alloc] initWithBytes:text length:size encoding:NSUTF8StringEncoding] ?: @"";
}

bool s4ts_clipboard_write(const uint8_t *text, size_t size) {
    loan.on = false, loan.items = nil;
    [NSPasteboard.generalPasteboard clearContents];
    return [NSPasteboard.generalPasteboard setString:string(text, size) forType:NSPasteboardTypeString];
}

enum { PASTED = 0, NO_TARGET, MOVED, PASTE_NOT_ALLOWED, KEYS_HELD, CLIPBOARD_BUSY, NOT_PASTED };

// Nothing is sent unless the same window is still in front. Call s4ts_clipboard_restore a second
// later, when the app has read the text.
int32_t s4ts_paste(const uint8_t *text, size_t size) {
    if (!target.process) return NO_TARGET;
    if (!target_in_front()) return MOVED;
    if (!CGPreflightPostEventAccess()) return PASTE_NOT_ALLOWED;
    int code = key_that_types('v', 2);
    if (code < 0) code = kVK_ANSI_V;
    if (s4ts_modifiers_down()) return KEYS_HELD;
    NSPasteboard *board = NSPasteboard.generalPasteboard;
    if (!still_ours()) {  // Otherwise the loan is from the last line, and what it holds is older.
        NSMutableArray *items = [NSMutableArray array];
        for (NSPasteboardItem *item in board.pasteboardItems) {
            NSPasteboardItem *copy = [NSPasteboardItem new];
            for (NSPasteboardType type in item.types) {
                NSData *data = [item dataForType:type];
                if (data) [copy setData:data forType:type];
            }
            [items addObject:copy];
        }
        loan.items = items;
    }
    NSPasteboardItem *item = [NSPasteboardItem new];
    [item setString:string(text, size) forType:NSPasteboardTypeString];
    [item setString:@"" forType:@"org.nspasteboard.TransientType"];
    [board clearContents];
    bool written = [board writeObjects:@[item]];
    loan.change = board.changeCount, loan.on = true;
    if (!written || !target_in_front()) {
        s4ts_clipboard_restore();
        return written ? MOVED : CLIPBOARD_BUSY;
    }
    for (int down = 1; down >= 0; down--) {
        CGEventRef event = CGEventCreateKeyboardEvent(NULL, (CGKeyCode)code, down);
        if (!event) {
            s4ts_clipboard_restore();
            return NOT_PASTED;
        }
        CGEventSetFlags(event, kCGEventFlagMaskCommand);
        CGEventPost(kCGHIDEventTap, event);
        CFRelease(event);
    }
    return PASTED;
}
