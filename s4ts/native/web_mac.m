// HTTPS through the system, and the keychain.
#import <Foundation/Foundation.h>
#import <Security/Security.h>
#include "s4ts.h"

enum { OK = 0, OFFLINE, TIMED_OUT, LOST, TOO_BIG, STOPPED, NOT_WRITTEN };

static NSString *string(const uint8_t *text, size_t size) {
    return [[NSString alloc] initWithBytes:text length:size encoding:NSUTF8StringEncoding] ?: @"";
}

@interface S4TSRequest : NSObject <NSURLSessionDataDelegate>
@property NSMutableData *reply;
@property NSFileHandle *file;
@property NSHTTPURLResponse *answer;
@property NSError *error;
@property dispatch_semaphore_t done;
@property bool follow, tooBig, unwritten;
@property uint64_t most, received, already, flag;
@end

@implementation S4TSRequest
- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task willPerformHTTPRedirection:(NSHTTPURLResponse *)response
        newRequest:(NSURLRequest *)request completionHandler:(void (^)(NSURLRequest *))go {
    // Following one could hand the key to another host.
    go(self.follow && [request.URL.scheme isEqualToString:@"https"] ? request : nil);
}
- (void)URLSession:(NSURLSession *)session dataTask:(NSURLSessionDataTask *)task didReceiveResponse:(NSURLResponse *)response
 completionHandler:(void (^)(NSURLSessionResponseDisposition))go {
    self.answer = (NSHTTPURLResponse *)response;
    if (self.file && self.answer.statusCode == 200) {  // The server starts over.
        self.already = 0;
        [self.file truncateAtOffset:0 error:nil];
    } else if (self.file && self.answer.statusCode != 206) self.file = nil;
    go(NSURLSessionResponseAllow);
}
- (void)URLSession:(NSURLSession *)session dataTask:(NSURLSessionDataTask *)task didReceiveData:(NSData *)data {
    self.received += data.length;
    if (self.already + self.received > self.most) {
        self.tooBig = true;
        [task cancel];
    } else if (self.file) {
        if (![self.file writeData:data error:nil]) {
            self.unwritten = true;
            [task cancel];
        }
        s4ts_flag_report(self.flag, (float)((double)(self.already + self.received) / (double)self.most));
    } else [self.reply appendData:data];
}
- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task didCompleteWithError:(NSError *)error {
    self.error = error;
    dispatch_semaphore_signal(self.done);
}
@end

static int32_t run(S4TSRequest *request, NSMutableURLRequest *what, double quiet, double total) {
    NSURLSessionConfiguration *options = NSURLSessionConfiguration.ephemeralSessionConfiguration;
    options.timeoutIntervalForRequest = quiet;
    options.timeoutIntervalForResource = total;
    options.waitsForConnectivity = NO;
    options.HTTPShouldSetCookies = NO;
    options.URLCache = nil;
    request.done = dispatch_semaphore_create(0);
    NSURLSession *session = [NSURLSession sessionWithConfiguration:options delegate:request delegateQueue:nil];
    NSURLSessionDataTask *task = [session dataTaskWithRequest:what];
    [task resume];
    bool stopped = false;
    while (dispatch_semaphore_wait(request.done, dispatch_time(DISPATCH_TIME_NOW, 50 * NSEC_PER_MSEC))) {
        if (!stopped && s4ts_flag_is_set(request.flag)) {
            stopped = true;
            [task cancel];
        }
    }
    [session finishTasksAndInvalidate];
    if (stopped) return STOPPED;
    if (request.tooBig) return TOO_BIG;
    if (request.unwritten) return NOT_WRITTEN;
    if (!request.error) return OK;
    switch (request.error.code) {
        case NSURLErrorTimedOut: return TIMED_OUT;
        case NSURLErrorNetworkConnectionLost: return LOST;
        default: return request.answer ? LOST : OFFLINE;
    }
}

static NSMutableURLRequest *ask(const uint8_t *url, size_t url_size, const uint8_t *headers, size_t headers_size) {
    NSURL *address = [NSURL URLWithString:string(url, url_size)];
    if (!address || ![address.scheme isEqualToString:@"https"]) return nil;
    NSMutableURLRequest *request = [NSMutableURLRequest requestWithURL:address];
    for (NSString *line in [string(headers, headers_size) componentsSeparatedByString:@"\n"]) {
        NSRange colon = [line rangeOfString:@": "];
        if (colon.length) [request setValue:[line substringFromIndex:NSMaxRange(colon)] forHTTPHeaderField:[line substringToIndex:colon.location]];
    }
    return request;
}

// Sends `body`, or only asks if there is none. `quiet` is how long the server may say nothing.
int32_t s4ts_web(const uint8_t *url, size_t url_size, const uint8_t *headers, size_t headers_size, const uint8_t *body, size_t body_size,
                 bool follow, uint32_t quiet, uint32_t total, uint64_t most, uint64_t flag, uint32_t *status, uint64_t *reply) {
    *status = 0, *reply = 0;
    @autoreleasepool {
        NSMutableURLRequest *what = ask(url, url_size, headers, headers_size);
        if (!what) return OFFLINE;
        if (body_size) {
            what.HTTPMethod = @"POST";
            what.HTTPBody = [NSData dataWithBytes:body length:body_size];
        }
        S4TSRequest *request = [S4TSRequest new];
        request.reply = [NSMutableData data];
        request.follow = follow, request.most = most, request.flag = flag;
        int32_t problem = run(request, what, quiet, total);
        if (problem) return problem;
        *status = (uint32_t)request.answer.statusCode;
        *reply = s4ts_bytes_copy(request.reply.bytes, request.reply.length);
        return OK;
    }
}

// Downloads to a file, going on where an earlier try stopped. Reports how much there is, from 0 to 1.
int32_t s4ts_web_save(const uint8_t *url, size_t url_size, const uint8_t *path, size_t path_size, uint64_t size, uint64_t flag, uint32_t *status) {
    *status = 0;
    @autoreleasepool {
        NSMutableURLRequest *what = ask(url, url_size, NULL, 0);
        if (!what) return OFFLINE;
        NSString *file = string(path, path_size);
        if (![NSFileManager.defaultManager fileExistsAtPath:file]) [NSFileManager.defaultManager createFileAtPath:file contents:nil attributes:nil];
        S4TSRequest *request = [S4TSRequest new];
        request.file = [NSFileHandle fileHandleForWritingAtPath:file];
        unsigned long long already = 0;
        if (!request.file || ![request.file seekToEndReturningOffset:&already error:nil]) return NOT_WRITTEN;
        if (already >= size) {
            already = 0;
            if (![request.file truncateAtOffset:0 error:nil]) return NOT_WRITTEN;
        }
        if (already) [what setValue:[NSString stringWithFormat:@"bytes=%llu-", already] forHTTPHeaderField:@"Range"];
        request.already = already, request.follow = true, request.most = size, request.flag = flag;
        int32_t problem = run(request, what, 60, 24 * 60 * 60);
        *status = (uint32_t)request.answer.statusCode;
        return problem;
    }
}

// Each key is an entry of the login keychain, where S4TS 2 kept it too.
static NSMutableDictionary *entry(const uint8_t *name, size_t size) {
    return [@{(id)kSecClass: (id)kSecClassGenericPassword, (id)kSecAttrService: @"S4TS", (id)kSecAttrAccount: string(name, size)} mutableCopy];
}

uint64_t s4ts_key_read(const uint8_t *name, size_t size) {
    @autoreleasepool {
        NSMutableDictionary *query = entry(name, size);
        query[(id)kSecReturnData] = @YES;
        CFTypeRef found = NULL;
        if (SecItemCopyMatching((CFDictionaryRef)query, &found) != errSecSuccess) return 0;
        NSData *data = CFBridgingRelease(found);
        return s4ts_bytes_copy(data.bytes, data.length);
    }
}

bool s4ts_key_write(const uint8_t *name, size_t size, const uint8_t *value, size_t value_size) {
    @autoreleasepool {
        NSMutableDictionary *query = entry(name, size);
        if (!value_size) {
            OSStatus status = SecItemDelete((CFDictionaryRef)query);
            return status == errSecSuccess || status == errSecItemNotFound;
        }
        NSDictionary *change = @{(id)kSecValueData: [NSData dataWithBytes:value length:value_size]};
        OSStatus status = SecItemUpdate((CFDictionaryRef)query, (CFDictionaryRef)change);
        if (status == errSecItemNotFound) {
            [query addEntriesFromDictionary:change];
            status = SecItemAdd((CFDictionaryRef)query, NULL);
        }
        return status == errSecSuccess;
    }
}
