// What the window needs beyond the UI library: the glass, its place, the menu bar and the looks
// of the system. All of it is for the main thread.
#import <AVFoundation/AVFoundation.h>
#import <AppKit/AppKit.h>
#import <UserNotifications/UserNotifications.h>
#include "s4ts.h"

extern void *blood_mac_nswindow(uint64_t host);

static NSWindow *window_of(uint64_t host) { return (__bridge NSWindow *)blood_mac_nswindow(host); }

static NSString *string(const uint8_t *text, size_t size) {
    return [[NSString alloc] initWithBytes:text length:size encoding:NSUTF8StringEncoding] ?: @"";
}

static NSRect restored;  // Where the window goes when it no longer fills the display.

// A window that fills the display doesn't tell where it was before, so note each place where it stays.
// On its way there, while the system animates it, it doesn't count as filling the display yet.
static void watch_place(NSWindow *window) {
    static __weak NSWindow *watched;
    static uint64_t changes;
    if (watched == window) return;
    watched = window;
    void (^note)(NSNotification *) = ^(NSNotification *what) {
        uint64_t change = ++changes;
        NSWindow *moved = what.object;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 400 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
            if (change == changes && !moved.zoomed && !(moved.styleMask & NSWindowStyleMaskFullScreen)) restored = moved.frame;
        });
    };
    for (NSString *name in @[NSWindowDidMoveNotification, NSWindowDidResizeNotification])
        [NSNotificationCenter.defaultCenter addObserverForName:name object:window queue:nil usingBlock:note];
    // Nothing is behind it in full screen, so the shell is painted there.
    for (NSString *name in @[NSWindowDidEnterFullScreenNotification, NSWindowDidExitFullScreenNotification])
        [NSNotificationCenter.defaultCenter addObserverForName:name object:window queue:nil usingBlock:^(NSNotification *what) {
            (void)what;
            s4ts_happened(S4TS_LOOK, 0);
        }];
}

static NSEvent *pressed;  // The last press of the button in the window.

// Say when the window is pressed, as S4TS knows which parts of the glass are empty.
static void watch_presses(NSWindow *window) {
    static __weak NSWindow *watched;
    static id watching;
    watched = window;
    if (watching) return;
    watching = [NSEvent addLocalMonitorForEventsMatchingMask:NSEventMaskLeftMouseDown handler:^NSEvent *(NSEvent *event) {
        NSPoint at = event.locationInWindow;
        // The system moves the window by its title bar.
        if (event.window == watched && NSPointInRect(at, watched.contentLayoutRect)) {
            pressed = event;
            s4ts_happened(S4TS_DOWN, (uint32_t)at.x | (uint32_t)(watched.contentView.bounds.size.height - at.y) << 16);
        }
        return event;
    }];
}

// The window's own buttons move in, to where the corner of the shell leaves room for them.
bool s4ts_window_dress(uint64_t host, bool clear, bool dark) {
    (void)dark;
    NSWindow *window = window_of(host);
    if (!window) return false;
    watch_presses(window);
    watch_place(window);
    if (!window.toolbar) {
        window.toolbar = [[NSToolbar alloc] initWithIdentifier:@"shell"];
        window.toolbarStyle = NSWindowToolbarStyleUnifiedCompact;
    }
    window.toolbar.visible = !(window.styleMask & NSWindowStyleMaskFullScreen);
    window.opaque = !clear;
    window.backgroundColor = clear ? NSColor.clearColor : NSColor.windowBackgroundColor;
    [window invalidateShadow];
    return true;
}

// An empty part of the glass was pressed: move the window along with the pointer.
void s4ts_window_drag(uint64_t host) {
    NSEvent *event = pressed;
    pressed = nil;
    if (!event || !(NSEvent.pressedMouseButtons & 1)) return;
    if (event.clickCount == 2) [window_of(host) performZoom:nil];
    else [window_of(host) performWindowDragWithEvent:event];
}

void s4ts_window_show(uint64_t host) {
    NSWindow *window = window_of(host);
    if (window.miniaturized) [window deminiaturize:nil];
    [window makeKeyAndOrderFront:nil];
    [NSApp activate];
}

// Left, top, width and height in points, from the top left of the main display, as S4TS 2 did.
static void flipped(NSRect rect, int32_t *out) {
    double height = NSScreen.screens.firstObject.frame.size.height;
    out[0] = (int32_t)lround(rect.origin.x), out[1] = (int32_t)lround(height - NSMaxY(rect));
    out[2] = (int32_t)lround(rect.size.width), out[3] = (int32_t)lround(rect.size.height);
}

// 0 if there is no window, 1 as usual, 2 if it fills the display.
int32_t s4ts_window_place(uint64_t host, int32_t *out, size_t room) {
    NSWindow *window = window_of(host);
    if (!window || room < 4) return 0;
    bool full = window.styleMask & NSWindowStyleMaskFullScreen, zoomed = !full && window.zoomed;
    if (!full && !zoomed) restored = window.frame;
    flipped(full || zoomed ? restored : window.frame, out);
    return zoomed ? 2 : 1;
}

void s4ts_window_move(uint64_t host, int32_t left, int32_t top, int32_t width, int32_t height, bool zoomed) {
    double display = NSScreen.screens.firstObject.frame.size.height;
    restored = NSMakeRect(left, display - top - height, width, height);
    [window_of(host) setFrame:restored display:YES];
    if (zoomed) [window_of(host) zoom:nil];
}

// The free area of each display, the main one first. Returns how many there are.
uint64_t s4ts_displays(int32_t *out, size_t room) {
    size_t count = 0;
    for (NSScreen *screen in NSScreen.screens) {
        if ((count + 1) * 4 > room) break;
        flipped(screen.visibleFrame, out + 4 * count++);
    }
    return count;
}

// Only for tests: below every other window, where it bothers nobody. Returns the window's number.
int64_t s4ts_window_quiet(uint64_t host) {
    NSWindow *window = window_of(host);
    if (!window) return 0;
    // The UI library makes S4TS the active app as it shows the window, which this kind of app can't be.
    [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 200 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
        [window orderFrontRegardless];
    });
    window.level = -5;
    window.collectionBehavior = NSWindowCollectionBehaviorStationary | NSWindowCollectionBehaviorIgnoresCycle;
    return window.windowNumber;
}

enum { DARK = 1, STILL = 2, SOLID = 4 };

uint32_t s4ts_look(void) {
    NSAppearanceName match = [NSApp.effectiveAppearance bestMatchFromAppearancesWithNames:@[NSAppearanceNameAqua, NSAppearanceNameDarkAqua]];
    NSWorkspace *space = NSWorkspace.sharedWorkspace;
    bool full = false;
    for (NSWindow *window in NSApp.windows) full = full || (window.styleMask & NSWindowStyleMaskFullScreen);
    return ([match isEqualToString:NSAppearanceNameDarkAqua] ? DARK : 0) |
           (space.accessibilityDisplayShouldReduceMotion ? STILL : 0) |
           (space.accessibilityDisplayShouldReduceTransparency || full ? SOLID : 0);
}

@interface S4TSMenuBar : NSObject <NSMenuDelegate>
@end

static NSStatusItem *item;

@implementation S4TSMenuBar
- (void)chosen:(NSMenuItem *)sender { s4ts_happened(S4TS_MENU, (uint32_t)sender.tag); }
- (void)observeValueForKeyPath:(NSString *)path ofObject:(id)object change:(NSDictionary *)change context:(void *)context {
    (void)path, (void)object, (void)change, (void)context;
    s4ts_happened(S4TS_LOOK, 0);
}
- (void)looks:(NSNotification *)note {
    (void)note;
    s4ts_happened(S4TS_LOOK, 0);
}
// Someone switched to S4TS, or clicked it in the Dock, while its window was closed.
- (void)front:(NSNotification *)note {
    (void)note;
    for (NSWindow *window in NSApp.windows) if (window.canBecomeMainWindow && (window.visible || window.miniaturized)) return;
    s4ts_happened(S4TS_SHOW, 0);
}
@end

static S4TSMenuBar *helper(void) {
    static S4TSMenuBar *made;
    if (!made) made = [S4TSMenuBar new];
    return made;
}

// Say when the system changes between light and dark, or how much moves and shows through, and when
// a closed window is wanted back.
void s4ts_look_watch(void) {
    static bool watching;
    if (watching) return;
    watching = true;
    [NSApp addObserver:helper() forKeyPath:@"effectiveAppearance" options:0 context:NULL];
    [NSWorkspace.sharedWorkspace.notificationCenter addObserver:helper() selector:@selector(looks:)
        name:NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification object:nil];
    [NSNotificationCenter.defaultCenter addObserver:helper() selector:@selector(front:) name:NSApplicationDidBecomeActiveNotification object:nil];
}

// The icon is as white RGBA, of which macOS only uses how dense it is.
bool s4ts_tray_show(const uint8_t *pixels, size_t size, uint32_t side) {
    if (item || size < (size_t)side * side * 4) return item != nil;
    NSBitmapImageRep *picture = [[NSBitmapImageRep alloc] initWithBitmapDataPlanes:NULL pixelsWide:side pixelsHigh:side bitsPerSample:8
        samplesPerPixel:4 hasAlpha:YES isPlanar:NO colorSpaceName:NSDeviceRGBColorSpace bitmapFormat:NSBitmapFormatAlphaNonpremultiplied
        bytesPerRow:side * 4 bitsPerPixel:32];
    memcpy(picture.bitmapData, pixels, (size_t)side * side * 4);
    NSImage *icon = [[NSImage alloc] initWithSize:NSMakeSize(18, 18)];
    [icon addRepresentation:picture];
    icon.template = YES;
    item = [NSStatusBar.systemStatusBar statusItemWithLength:NSSquareStatusItemLength];
    item.button.image = icon;
    item.button.accessibilityLabel = @"S4TS";
    return true;
}

void s4ts_tray_hide(void) {
    if (item) [NSStatusBar.systemStatusBar removeStatusItem:item];
    item = nil;
}

// One line for each entry: its number, 1 if it can be chosen, and its words. An empty line is a rule.
void s4ts_tray_menu(const uint8_t *text, size_t size, const uint8_t *tip, size_t tip_size) {
    NSMenu *menu = [NSMenu new];
    menu.autoenablesItems = NO;
    for (NSString *line in [string(text, size) componentsSeparatedByString:@"\n"]) {
        NSArray<NSString *> *parts = [line componentsSeparatedByString:@"\t"];
        if (parts.count < 3) {
            [menu addItem:NSMenuItem.separatorItem];
            continue;
        }
        NSMenuItem *entry = [[NSMenuItem alloc] initWithTitle:parts[2] action:@selector(chosen:) keyEquivalent:@""];
        entry.target = helper();
        entry.tag = parts[0].integerValue;
        entry.enabled = [parts[1] isEqualToString:@"1"];
        [menu addItem:entry];
    }
    item.menu = menu;
    item.button.toolTip = string(tip, tip_size);
}

// A note from S4TS beside the menu bar. Only a packaged app may show one.
bool s4ts_tray_say(const uint8_t *title, size_t title_size, const uint8_t *text, size_t text_size) {
    if (!NSBundle.mainBundle.bundleIdentifier) return false;
    UNMutableNotificationContent *note = [UNMutableNotificationContent new];
    note.title = string(title, title_size);
    note.body = string(text, text_size);
    UNUserNotificationCenter *center = UNUserNotificationCenter.currentNotificationCenter;
    [center requestAuthorizationWithOptions:UNAuthorizationOptionAlert completionHandler:^(BOOL allowed, NSError *error) {
        (void)error;
        if (!allowed) return;
        [center addNotificationRequest:[UNNotificationRequest requestWithIdentifier:@"note" content:note trigger:nil] withCompletionHandler:nil];
    }];
    return true;
}

// Something went wrong before there was a window.
void s4ts_alert(const uint8_t *title, size_t title_size, const uint8_t *text, size_t text_size) {
    [NSApplication sharedApplication];
    NSAlert *alert = [NSAlert new];
    alert.messageText = string(title, title_size);
    alert.informativeText = string(text, text_size);
    [NSApp activate];
    [alert runModal];
}

// Whether the microphone may be used. Asks the first time, and waits for the answer. Not for the
// main thread.
bool s4ts_microphone_allowed(void) {
    AVAuthorizationStatus status = [AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeAudio];
    if (status == AVAuthorizationStatusAuthorized) return true;
    if (status != AVAuthorizationStatusNotDetermined) return false;
    // Without its reason in the app's own description, macOS would end S4TS for asking.
    if (![NSBundle.mainBundle objectForInfoDictionaryKey:@"NSMicrophoneUsageDescription"]) return true;
    dispatch_semaphore_t answered = dispatch_semaphore_create(0);
    __block bool allowed = false;
    [AVCaptureDevice requestAccessForMediaType:AVMediaTypeAudio completionHandler:^(BOOL yes) {
        allowed = yes;
        dispatch_semaphore_signal(answered);
    }];
    dispatch_semaphore_wait(answered, DISPATCH_TIME_FOREVER);
    return allowed;
}

// A moment in the user's own way of writing it: the time of day, or the whole date.
uint64_t s4ts_moment(int64_t seconds, bool date) {
    NSDate *when = [NSDate dateWithTimeIntervalSince1970:seconds];
    NSString *text = [NSDateFormatter localizedStringFromDate:when dateStyle:date ? NSDateFormatterFullStyle : NSDateFormatterNoStyle
                                                    timeStyle:date ? NSDateFormatterNoStyle : NSDateFormatterShortStyle];
    return s4ts_text(text.UTF8String);
}

// How many days ago that was, by the calendar here. Today is 0.
int64_t s4ts_days_ago(int64_t seconds) {
    NSCalendar *calendar = NSCalendar.currentCalendar;
    NSDate *then = [calendar startOfDayForDate:[NSDate dateWithTimeIntervalSince1970:seconds]];
    NSDate *today = [calendar startOfDayForDate:NSDate.date];
    return [calendar components:NSCalendarUnitDay fromDate:then toDate:today options:0].day;
}
