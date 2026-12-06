// ProxymityHost.m  (STAGED, NOT INSTALLED)
//
// One source, two compile-time builds. Exactly one of the two macros must be defined.
//   Production (no step engine, no test hooks, no test strings):
//     clang -fobjc-arc -Wall -Wno-deprecated-declarations -DPROXY_PRODUCTION=1 -framework Cocoa -framework WebKit \
//       -o Proxymity ProxymityHost.m
//   Test (hidden window, simulated folder grant, test step engine, legacy 5-argument step mode):
//     clang -fobjc-arc -Wall -Wno-deprecated-declarations -DPROXY_TEST_BUILD=1 -framework Cocoa -framework WebKit \
//       -o Proxymity-test ProxymityHost.m
//
// Production usage:  Proxymity <python> <backend_prod.py> <page.html> <data dir>
//   supervisor.py must sit next to the backend. Host files (lock, log, settings, backend settings) live in <data dir>.
//   The run root is a host-owned compile-time default (proxymity-workflow/runs/production).
// Test usage:
//   Proxymity-test [--test-hidden] [--test-grant-dir D] [--test-run-root D] [--test-snapshot F]
//                         [--test-steps F] [--test-out D] <python> <backend_prod.py> <page.html> <data dir>
//   Proxymity-test <supervisor.py> <backend.py> <candidate.html> <steps.json> <outdir>   (legacy step engine)
//
// Authority model: the page is untrusted. It sends {action,payload} through the validated bridge only. Folder choices
// come from the host's own chooser (or the test grant directory in the test build) and reach the backend only as
// host-only `grant` / `choose_run` messages. The backend may name an item to open in a top-level `open_path`; the host
// strips it from every reply and opens it only inside the currently granted output or run root (symlinks resolved).

#if defined(PROXY_PRODUCTION) == defined(PROXY_TEST_BUILD)
#error "define exactly one of PROXY_PRODUCTION or PROXY_TEST_BUILD"
#endif

#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>
#include <limits.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <sys/file.h>
#include <sys/select.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <errno.h>
#include <signal.h>
#include <fcntl.h>

#ifndef PROXY_DEFAULT_RUN_ROOT
#ifdef PROXY_RELEASE
#define PROXY_DEFAULT_RUN_ROOT ""
#else
#error "non-release builds must pass -DPROXY_DEFAULT_RUN_ROOT='\"/path/to/runs\"'"
#endif
#endif

static const NSUInteger kMaxRequestBytes    = 8192;
static const NSUInteger kMaxReplyBytes      = 2097152; /* 2 MiB: bounded media data URIs in state */
static const NSUInteger kMaxQueuedRequests  = 32;
static const NSUInteger kMaxRecentIds       = 512;
static const NSTimeInterval kRequestTimeout = 20.0;
static const NSTimeInterval kShutdownWait   = 15.0;
static const unsigned long long kLogCapBytes  = 512ULL * 1024ULL;
static const unsigned long long kLogKeepBytes = 256ULL * 1024ULL;

static NSString *gLogPath  = nil;
static int       gExitCode = 0;

static double _monotonicNow(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

// ---------------------------------------------------------------------------
// Host log: one file in the data dir, size-capped (keeps the newest 256 KiB once it passes 512 KiB).
// It never records renderer text, tokens or full folder paths (basenames only).
// ---------------------------------------------------------------------------

static void trimLogToTail(NSString *path) {
    NSDictionary *attr = [NSFileManager.defaultManager attributesOfItemAtPath:path error:nil];
    unsigned long long size = attr.fileSize;
    if (size <= kLogCapBytes) return;
    NSFileHandle *fh = [NSFileHandle fileHandleForReadingAtPath:path];
    if (!fh) return;
    [fh seekToFileOffset:size - kLogKeepBytes];
    NSData *tail = [fh readDataToEndOfFile];
    [fh closeFile];
    NSString *tmp = [path stringByAppendingString:@".tmp"];
    if ([tail writeToFile:tmp atomically:NO]) {
        rename(tmp.fileSystemRepresentation, path.fileSystemRepresentation);
    }
}

static void hostLog(NSString *msg) {
    if (!gLogPath) return;
    if (![NSFileManager.defaultManager fileExistsAtPath:gLogPath]) {
        [NSFileManager.defaultManager createFileAtPath:gLogPath contents:nil attributes:@{ NSFilePosixPermissions: @0600 }];
    }
    trimLogToTail(gLogPath);
    NSString *line = [NSString stringWithFormat:@"%@ %@\n", NSDate.date.description, msg];
    NSFileHandle *fh = [NSFileHandle fileHandleForWritingAtPath:gLogPath];
    if (!fh) return;
    [fh seekToEndOfFile];
    [fh writeData:[line dataUsingEncoding:NSUTF8StringEncoding]];
    [fh closeFile];
}

// ---------------------------------------------------------------------------
// Single instance: flock on <data>/host.lock (never deleted). The holder writes its pid into the file.
// Returns 0 = acquired, 1 = another instance holds it (its pid in *holder), -1 = error.
// ---------------------------------------------------------------------------

static int acquireInstanceLock(NSString *dataDir, pid_t *holder) {
    NSString *path = [dataDir stringByAppendingPathComponent:@"host.lock"];
    int fd = open(path.fileSystemRepresentation, O_RDWR | O_CREAT | O_CLOEXEC, 0600);
    if (fd < 0) return -1;
    if (flock(fd, LOCK_EX | LOCK_NB) != 0) {
        char buf[32] = {0};
        lseek(fd, 0, SEEK_SET);
        ssize_t n = read(fd, buf, sizeof(buf) - 1);
        if (holder && n > 0) *holder = (pid_t)atoi(buf);
        close(fd);
        return 1;
    }
    ftruncate(fd, 0);
    lseek(fd, 0, SEEK_SET);
    char out[32];
    int len = snprintf(out, sizeof(out), "%d\n", (int)getpid());
    if (len > 0) { ssize_t w = write(fd, out, (size_t)len); (void)w; }
    return 0;   // fd stays open for the process lifetime; O_CLOEXEC keeps it away from children
}

static BOOL isDirectoryPath(NSString *p) {
    BOOL isDir = NO;
    return p && [NSFileManager.defaultManager fileExistsAtPath:p isDirectory:&isDir] && isDir;
}

static BOOL pathIsInside(NSString *child, NSString *root) {
    if (!child || !root) return NO;
    if ([child isEqualToString:root]) return YES;
    NSString *prefix = [root hasSuffix:@"/"] ? root : [root stringByAppendingString:@"/"];
    return [child hasPrefix:prefix];
}

// ---------------------------------------------------------------------------
// Test-only state (test build only; never compiled into the production binary)
// ---------------------------------------------------------------------------

#if PROXY_TEST_BUILD
static NSMutableArray *gTestDelivered = nil;   // every reply delivered to the page
static NSMutableArray *gTestEvents    = nil;   // host decisions: opens, refusals, alerts
static NSString       *gTestOut       = nil;
static NSMutableArray *gStepLog = nil;   // test step results
#endif

// ---------------------------------------------------------------------------
// ProxyHost
// ---------------------------------------------------------------------------

@interface ProxyHost : NSObject <WKScriptMessageHandler, WKNavigationDelegate, WKUIDelegate, NSWindowDelegate, NSApplicationDelegate>
@property (nonatomic, strong) NSWindow       *window;
@property (nonatomic, strong) WKWebView      *web;
@property (nonatomic, strong) NSTask         *task;
@property (nonatomic, strong) NSPipe         *toChild;
@property (nonatomic, strong) NSPipe         *fromChild;
@property (nonatomic, copy)   NSString       *token;
@property (nonatomic, copy)   NSString       *allowedURL;
@property (nonatomic, copy)   NSString       *pythonPath;
@property (nonatomic, copy)   NSString       *backendPath;
@property (nonatomic, copy)   NSString       *supervisorPath;
@property (nonatomic, copy)   NSString       *dataDir;
@property (nonatomic, copy)   NSString       *runRoot;        // host-owned, absolute, created at start
@property (nonatomic, strong) id              mediaScheme;     // proxymedia:// handler, main queue only
@property (nonatomic, copy)   NSString       *grantedOutput;  // main queue; set only after the backend accepted a grant
@property (nonatomic, copy)   NSString       *grantedRun;     // main queue; set together with grantedOutput
@property (nonatomic, strong) dispatch_queue_t ioQueue;
@property (nonatomic, assign) NSUInteger     pendingCount;    // main queue
@property (nonatomic, assign) BOOL           backendDead;     // ioQueue only
@property (nonatomic, assign) NSUInteger     staleReplies;    // ioQueue only: replies the backend still owes for requests that timed out
@property (nonatomic, assign) BOOL           readTimedOut;    // ioQueue only: the last line read ended because the deadline passed
@property (nonatomic, strong) NSMutableData  *readCarry;      // ioQueue only: bytes read past a reply's newline
@property (nonatomic, assign) BOOL           closing;         // main queue
@property (nonatomic, assign) BOOL           shutdownStarted; // main queue
@property (nonatomic, assign) BOOL           shutdownDone;    // main queue
@property (nonatomic, assign) BOOL           terminatePending;
@property (nonatomic, assign) BOOL           unexpectedHandled;
@property (nonatomic, assign) BOOL           chooserOpen;
@property (nonatomic, strong) NSMutableDictionary *idLedger;  // main queue
@property (nonatomic, strong) NSMutableArray      *idOrder;   // main queue
#if PROXY_TEST_BUILD
@property (nonatomic, assign) BOOL           legacyRaw;       // legacy step mode: raw wire, startFixture
@property (nonatomic, assign) BOOL           testMode;
@property (nonatomic, copy)   NSString       *testGrantDir;   // simulated chooser result
#endif
@end

// Private methods (declared here so every call site is checked).
@interface ProxyHost ()
- (NSString *)_realpath:(NSString *)p;
- (BOOL)_isUsableOutput:(NSString *)real;
- (void)_deliverObject:(NSDictionary *)obj;
- (void)_completeRequest:(NSString *)rid tracked:(BOOL)tracked reply:(NSDictionary *)reply;
- (BOOL)_isValidRequestId:(NSString *)rid;
- (void)_chooseFolderFor:(NSString *)action rid:(NSString *)rid tracked:(BOOL)tracked;
- (void)_chooserResult:(NSString *)action path:(NSString *)path rid:(NSString *)rid tracked:(BOOL)tracked;
- (NSString *)_openValidated:(NSString *)path;
- (NSString *)_rememberedOutput;
- (void)_rememberOutput:(NSString *)real;
- (void)_hostGrantOutput:(NSString *)out run:(NSString *)run completion:(void (^)(NSDictionary *, NSString *))done;
- (void)_hostChooseRun:(NSString *)run completion:(void (^)(NSDictionary *, NSString *))done;
- (void)_ioSend:(NSDictionary *)envelope completion:(void (^)(NSDictionary *, NSString *))done;
- (void)_sendRequest:(NSData *)requestData completion:(void (^)(NSString *, NSString *))completion;
- (NSData *)_readLineWithDeadline:(double)deadline fd:(int)fd;
- (BOOL)_startBackend:(NSArray *)backendArgs stderrPath:(NSString *)errPath;
- (void)_grantRememberedAtStart;
- (void)_taskEnded:(int)status;
- (void)_shutdownFinished;
- (BOOL)_waitForChild:(pid_t)pid seconds:(NSTimeInterval)seconds;
#if PROXY_TEST_BUILD
- (void)_writeTestResults;
#endif
- (void)_beginShutdown:(NSString *)reason;
#if PROXY_TEST_BUILD
- (void)finishLegacy:(int)status;
#endif
@end

@implementation ProxyHost

- (instancetype)init {
    self = [super init];
    if (self) {
        _ioQueue = dispatch_queue_create("proxy.io", DISPATCH_QUEUE_SERIAL);
        _idLedger = [NSMutableDictionary dictionary];
        _idOrder = [NSMutableArray array];
#if PROXY_TEST_BUILD
        gTestDelivered = [NSMutableArray array];
        gTestEvents = [NSMutableArray array];
#endif
    }
    return self;
}

// ---- paths ------------------------------------------------------------------

- (NSString *)_realpath:(NSString *)p {
    if (p.length == 0) return nil;
    char buf[PATH_MAX];
    if (!realpath(p.fileSystemRepresentation, buf)) return nil;
    return [NSString stringWithUTF8String:buf];
}

- (BOOL)_isUsableOutput:(NSString *)real {
    return real && isDirectoryPath(real) && access(real.fileSystemRepresentation, W_OK) == 0;
}

// ---- page bridge (main queue) ------------------------------------------------

- (void)_deliverObject:(NSDictionary *)obj {
    NSAssert(NSThread.isMainThread, @"deliver on main only");
    NSData *data = [NSJSONSerialization dataWithJSONObject:obj options:0 error:nil];
    if (!data) return;
    NSString *safeJSON = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
    if (!safeJSON) return;
#if PROXY_TEST_BUILD
    [gTestDelivered addObject:obj];
#endif
    [self.web evaluateJavaScript:[NSString stringWithFormat:@"receiveBridge(%@)", safeJSON] completionHandler:nil];
}

- (void)_completeRequest:(NSString *)rid tracked:(BOOL)tracked reply:(NSDictionary *)reply {
    NSAssert(NSThread.isMainThread, @"complete on main only");
    NSUInteger waiting = 0;
    if (tracked && rid) {
        waiting = [self.idLedger[rid][@"waiting"] unsignedIntegerValue];
        self.idLedger[rid] = @{ @"state": @"done", @"reply": reply };
        [self.idOrder addObject:rid];
        while (self.idOrder.count > kMaxRecentIds) {
            [self.idLedger removeObjectForKey:self.idOrder.firstObject];
            [self.idOrder removeObjectAtIndex:0];
        }
    }
    [self _deliverObject:reply];
    for (NSUInteger i = 0; i < waiting; i++) {
        NSMutableDictionary *dup = [reply mutableCopy];
        dup[@"duplicate"] = @YES;
        [self _deliverObject:dup];
    }
}

- (BOOL)_isValidRequestId:(NSString *)rid {
    if (rid.length < 8 || rid.length > 64) return NO;
    NSCharacterSet *allowed = [NSCharacterSet characterSetWithCharactersInString:
        @"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-"];
    return [rid rangeOfCharacterFromSet:allowed.invertedSet].location == NSNotFound;
}

- (void)userContentController:(WKUserContentController *)controller
      didReceiveScriptMessage:(WKScriptMessage *)message
{
    NSAssert(NSThread.isMainThread, @"expected main thread");
    if (self.closing) return;
    // Only the main frame may speak to the host. Subframe messages are dropped and logged.
    if (!message.frameInfo.isMainFrame) {
        hostLog(@"refused: bridge message from a non-main frame");
#if PROXY_TEST_BUILD
        [gTestEvents addObject:@{ @"event": @"refused_subframe_message" }];
#endif
        return;
    }
    if (![message.body isKindOfClass:NSDictionary.class]) return;
    NSDictionary *body = (NSDictionary *)message.body;
    if (body.count != 2) return;
    if (![body[@"token"] isEqual:self.token]) { hostLog(@"refused: bridge token mismatch"); return; }
    if (![body[@"request"] isKindOfClass:NSDictionary.class]) return;

    // Request id: required, validated, removed before forwarding (the backend receives exactly {action,payload}).
    NSMutableDictionary *req = [(NSDictionary *)body[@"request"] mutableCopy];
    id rawId = req[@"id"];
    [req removeObjectForKey:@"id"];
    NSString *rid = [rawId isKindOfClass:NSString.class] ? (NSString *)rawId : nil;
    if (![self _isValidRequestId:rid]) {
        [self _deliverObject:@{ @"ok": @NO, @"error": @"request id missing or invalid; not executed" }];
        return;
    }
    NSString *action = [req[@"action"] isKindOfClass:NSString.class] ? (NSString *)req[@"action"] : @"";
    if (![req[@"payload"] isKindOfClass:NSDictionary.class]) {
        [self _deliverObject:@{ @"ok": @NO, @"error": @"request payload missing", @"request_id": rid }];
        return;
    }
    BOOL tracked = ![action isEqualToString:@"state"];   // state polls are answered fresh and never recorded

    if (tracked) {
        NSDictionary *entry = self.idLedger[rid];
        if (entry) {
            if ([entry[@"state"] isEqualToString:@"pending"]) {
                NSUInteger waiting = [entry[@"waiting"] unsignedIntegerValue];
                self.idLedger[rid] = @{ @"state": @"pending", @"waiting": @(waiting + 1) };
            } else {
                NSMutableDictionary *dup = [entry[@"reply"] mutableCopy];
                dup[@"duplicate"] = @YES;
                [self _deliverObject:dup];
            }
            return;
        }
    }

    // Host-owned folder choosers: the page asks, the host decides. Nothing from the page is used as a path.
#if PROXY_TEST_BUILD
    BOOL legacyStep = self.legacyRaw;   // legacy visual-gate mode keeps the old page-side chooser stub
#else
    BOOL legacyStep = NO;
#endif
    if (!legacyStep && ([action isEqualToString:@"choose_output"] || [action isEqualToString:@"choose_run"])) {
        if ([req[@"payload"] count] != 0) {
            [self _completeRequest:rid tracked:NO reply:@{ @"ok": @NO, @"error": @"Payload not allowed", @"request_id": rid }];
            return;
        }
        if (self.chooserOpen) {
            [self _completeRequest:rid tracked:NO reply:@{ @"ok": @NO, @"error": @"A folder dialog is already open", @"request_id": rid }];
            return;
        }
        if (tracked) self.idLedger[rid] = @{ @"state": @"pending", @"waiting": @0 };
        [self _chooseFolderFor:action rid:rid tracked:tracked];
        return;
    }
    if (!legacyStep && [action isEqualToString:@"burnin_import_file"]) {
        if ([req[@"payload"] count] != 0) {
            [self _completeRequest:rid tracked:NO reply:@{ @"ok": @NO, @"error": @"Payload not allowed", @"request_id": rid }];
            return;
        }
        if (self.chooserOpen) {
            [self _completeRequest:rid tracked:NO reply:@{ @"ok": @NO, @"error": @"A folder dialog is already open", @"request_id": rid }];
            return;
        }
        if (tracked) self.idLedger[rid] = @{ @"state": @"pending", @"waiting": @0 };
        [self _chooseBurninFileFor:rid tracked:tracked];
        return;
    }

    if (self.pendingCount >= kMaxQueuedRequests) {
        [self _deliverObject:@{ @"ok": @NO, @"error": @"request queue full", @"request_id": rid }];
        return;
    }
    self.pendingCount++;
    if (tracked) self.idLedger[rid] = @{ @"state": @"pending", @"waiting": @0 };

    NSDictionary *envelope;
#if PROXY_TEST_BUILD
    envelope = self.legacyRaw ? req : @{ @"kind": @"renderer", @"request": req };
#else
    envelope = @{ @"kind": @"renderer", @"request": req };
#endif

    __weak ProxyHost *weakSelf = self;
    [self _ioSend:envelope completion:^(NSDictionary *reply, NSString *errorMsg) {
        ProxyHost *s = weakSelf;
        if (!s) return;
        if (s.pendingCount > 0) s.pendingCount--;
        if (s.closing) return;
        if (errorMsg || !reply) {
            [s _completeRequest:rid tracked:tracked reply:@{ @"ok": @NO, @"error": errorMsg ?: @"no reply", @"request_id": rid }];
            return;
        }
        NSMutableDictionary *out = [reply mutableCopy];
        id openPath = out[@"open_path"];
        [out removeObjectForKey:@"open_path"];   // never reaches the page
        if ([openPath isKindOfClass:NSString.class]) {
            NSString *why = [s _openValidated:openPath];
            if (why) out = [@{ @"ok": @NO, @"error": why } mutableCopy];
        }
        out[@"request_id"] = rid;
        [s _completeRequest:rid tracked:tracked reply:out];
    }];
}

// ---- host-owned choosers -----------------------------------------------------

- (void)_chooseFolderFor:(NSString *)action rid:(NSString *)rid tracked:(BOOL)tracked {
    NSAssert(NSThread.isMainThread, @"choose on main only");
    self.chooserOpen = YES;
#if PROXY_TEST_BUILD
    if (self.testGrantDir) {   // simulated NSOpenPanel result: no dialog, no focus
        [self _chooserResult:action path:self.testGrantDir rid:rid tracked:tracked];
        return;
    }
#endif
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.canChooseDirectories = YES;
    panel.canChooseFiles = NO;
    panel.canCreateDirectories = YES;
    panel.allowsMultipleSelection = NO;
    panel.prompt = @"Choose";
    panel.message = [action isEqualToString:@"choose_output"]
        ? @"Choose the folder for proxies and dailies."
        : @"Choose a saved run folder to resume or retry.";
    void (^finish)(NSModalResponse) = ^(NSModalResponse response) {
        NSString *path = (response == NSModalResponseOK) ? panel.URL.path : nil;
        [self _chooserResult:action path:path rid:rid tracked:tracked];
    };
    if (self.window) {
        [panel beginSheetModalForWindow:self.window completionHandler:finish];
    } else {
        [panel beginWithCompletionHandler:finish];
    }
}

- (void)_chooserResult:(NSString *)action path:(NSString *)path rid:(NSString *)rid tracked:(BOOL)tracked {
    NSAssert(NSThread.isMainThread, @"chooser result on main only");
    self.chooserOpen = NO;
    if (!path) {
        [self _completeRequest:rid tracked:tracked reply:@{ @"ok": @NO, @"error": @"Folder choice cancelled", @"request_id": rid }];
        return;
    }
    NSString *real = [self _realpath:path];
    BOOL isOutput = [action isEqualToString:@"choose_output"];
    BOOL usable = NO;
    if (isOutput) {
        usable = [self _isUsableOutput:real];
    } else {
        NSString *run = self.grantedRun ? [self _realpath:self.grantedRun] : nil;
        usable = real && isDirectoryPath(real) && pathIsInside(real, run);
    }
    if (!usable) {
        hostLog([NSString stringWithFormat:@"%@ refused: folder is not an existing writable folder in the allowed root (name %@)",
                 action, path.lastPathComponent]);
        [self _completeRequest:rid tracked:tracked reply:@{ @"ok": @NO, @"request_id": rid,
            @"error": isOutput ? @"That folder cannot be used. Choose an existing, writable folder."
                               : @"That folder cannot be used. Choose a saved run folder inside the run root." }];
        return;
    }
    if (isOutput) {
        NSString *run = [self _realpath:self.runRoot];
        [self _hostGrantOutput:real run:run completion:^(NSDictionary *reply, NSString *errorMsg) {
            BOOL ok = [reply[@"ok"] boolValue];
            if (ok) {
                self.grantedOutput = real;
                self.grantedRun = run;
                [self _rememberOutput:real];
                hostLog([NSString stringWithFormat:@"output folder granted (name %@)", real.lastPathComponent]);
            } else {
                hostLog([NSString stringWithFormat:@"output grant refused by backend: %@", errorMsg ?: reply[@"error"] ?: @"unknown"]);
            }
            NSMutableDictionary *out = [(reply ?: @{ @"ok": @NO, @"error": errorMsg ?: @"no reply" }) mutableCopy];
            [out removeObjectForKey:@"open_path"];
            out[@"request_id"] = rid;
            [self _completeRequest:rid tracked:tracked reply:out];
        }];
    } else {
        [self _hostChooseRun:real completion:^(NSDictionary *reply, NSString *errorMsg) {
            NSMutableDictionary *out = [(reply ?: @{ @"ok": @NO, @"error": errorMsg ?: @"no reply" }) mutableCopy];
            [out removeObjectForKey:@"open_path"];
            out[@"request_id"] = rid;
            [self _completeRequest:rid tracked:tracked reply:out];
        }];
    }
}

- (void)_chooseBurninFileFor:(NSString *)rid tracked:(BOOL)tracked {
    NSAssert(NSThread.isMainThread, @"choose on main only");
    self.chooserOpen = YES;
#if PROXY_TEST_BUILD
    if (self.testGrantDir) {
        NSString *simPath = self.testGrantDir;
        if (isDirectoryPath(simPath)) {
            NSString *cand = [simPath stringByAppendingPathComponent:@"preset.xml"];
            simPath = [NSFileManager.defaultManager fileExistsAtPath:cand] ? cand : nil;
        }
        [self _burninFileResult:simPath rid:rid tracked:tracked];
        return;
    }
#endif
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.canChooseDirectories = NO;
    panel.canChooseFiles = YES;
    panel.allowsMultipleSelection = NO;
    panel.allowedFileTypes = @[ @"xml", @"preset" ];
    panel.prompt = @"Import";
    panel.message = @"Choose a DaVinci Resolve Data Burn-In preset (.xml or .preset).";
    void (^finish)(NSModalResponse) = ^(NSModalResponse response) {
        NSString *path = (response == NSModalResponseOK) ? panel.URL.path : nil;
        [self _burninFileResult:path rid:rid tracked:tracked];
    };
    if (self.window) {
        [panel beginSheetModalForWindow:self.window completionHandler:finish];
    } else {
        [panel beginWithCompletionHandler:finish];
    }
}

- (void)_burninFileResult:(NSString *)path rid:(NSString *)rid tracked:(BOOL)tracked {
    NSAssert(NSThread.isMainThread, @"burnin file result on main only");
    self.chooserOpen = NO;
    if (!path) {
        NSDictionary *env = @{ @"kind": @"renderer", @"request": @{ @"action": @"state", @"payload": @{} } };
        [self _ioSend:env completion:^(NSDictionary *reply, NSString *errorMsg) {
            NSMutableDictionary *out = [(reply ?: @{ @"ok": @NO, @"error": errorMsg ?: @"no reply" }) mutableCopy];
            [out removeObjectForKey:@"open_path"];
            out[@"request_id"] = rid;
            [self _completeRequest:rid tracked:tracked reply:out];
        }];
        return;
    }
    static const NSUInteger kMaxBurninFileBytes = 524288;
    if (isDirectoryPath(path)) {
        [self _completeRequest:rid tracked:tracked reply:@{ @"ok": @NO, @"error": @"That file cannot be used", @"request_id": rid }];
        return;
    }
    NSFileHandle *fh = [NSFileHandle fileHandleForReadingAtPath:path];
    if (!fh) {
        [self _completeRequest:rid tracked:tracked reply:@{ @"ok": @NO, @"error": @"Could not read the preset file", @"request_id": rid }];
        return;
    }
    NSData *data = [fh readDataOfLength:kMaxBurninFileBytes + 1];
    [fh closeFile];
    if (!data) {
        [self _completeRequest:rid tracked:tracked reply:@{ @"ok": @NO, @"error": @"Could not read the preset file", @"request_id": rid }];
        return;
    }
    if (data.length > kMaxBurninFileBytes) {
        [self _completeRequest:rid tracked:tracked reply:@{ @"ok": @NO, @"error": @"Preset file is too large (max 512 KB)", @"request_id": rid }];
        return;
    }
    NSString *name = path.lastPathComponent ?: @"";
    if (name.length == 0) {
        [self _completeRequest:rid tracked:tracked reply:@{ @"ok": @NO, @"error": @"That file cannot be used", @"request_id": rid }];
        return;
    }
    NSString *b64 = [data base64EncodedStringWithOptions:0] ?: @"";
    NSDictionary *env = @{ @"kind": @"burnin_file", @"payload": @{ @"name": name, @"xml_base64": b64 } };
    [self _ioSend:env completion:^(NSDictionary *reply, NSString *errorMsg) {
        NSMutableDictionary *out = [(reply ?: @{ @"ok": @NO, @"error": errorMsg ?: @"no reply" }) mutableCopy];
        [out removeObjectForKey:@"open_path"];
        out[@"request_id"] = rid;
        [self _completeRequest:rid tracked:tracked reply:out];
    }];
}

- (void)_grantRememberedAtStart {
    NSString *remembered = [self _rememberedOutput];
    NSString *real = remembered ? [self _realpath:remembered] : nil;
    if (!real) { hostLog(@"no remembered output folder"); return; }
    if (![self _isUsableOutput:real]) {
        hostLog(@"remembered output folder not re-granted (missing or not writable)");
        return;
    }
    NSString *run = [self _realpath:self.runRoot];
    [self _hostGrantOutput:real run:run completion:^(NSDictionary *reply, NSString *errorMsg) {
        if ([reply[@"ok"] boolValue]) {
            self.grantedOutput = real;
            self.grantedRun = run;
            hostLog(@"remembered output folder re-granted at start");
        } else {
            hostLog([NSString stringWithFormat:@"remembered output not re-granted: %@", errorMsg ?: reply[@"error"] ?: @"refused"]);
        }
    }];
}

// ---- open actions (the host decides; the backend only names the item) -------------

- (NSString *)_openValidated:(NSString *)path {
    NSAssert(NSThread.isMainThread, @"open on main only");
    NSString *real = [self _realpath:path];
    NSString *out = self.grantedOutput ? [self _realpath:self.grantedOutput] : nil;
    NSString *run = self.grantedRun ? [self _realpath:self.grantedRun] : nil;
    BOOL inside = real && (pathIsInside(real, out) || pathIsInside(real, run));
    if (!inside) {
        hostLog(@"open refused: item is outside the granted output and run folders");
#if PROXY_TEST_BUILD
        [gTestEvents addObject:@{ @"event": @"open_refused", @"name": path.lastPathComponent ?: @"" }];
#endif
        return @"Open refused: that item is outside the granted output and run folders.";
    }
#if PROXY_TEST_BUILD
    [gTestEvents addObject:@{ @"event": @"open_allowed_not_launched", @"name": real.lastPathComponent ?: @"" }];
    hostLog(@"open allowed (test build: not launched)");
    return nil;
#else
    [NSWorkspace.sharedWorkspace openURL:[NSURL fileURLWithPath:real]];
    hostLog(@"opened item inside the granted folders");
    return nil;
#endif
}

// ---- remembered output (host-owned settings file) ---------------------------------

- (NSString *)_rememberedOutput {
    NSData *d = [NSData dataWithContentsOfFile:[self.dataDir stringByAppendingPathComponent:@"settings.json"]];
    if (!d) return nil;
    id obj = [NSJSONSerialization JSONObjectWithData:d options:0 error:nil];
    id value = [obj isKindOfClass:NSDictionary.class] ? ((NSDictionary *)obj)[@"output_dir"] : nil;
    return [value isKindOfClass:NSString.class] ? value : nil;
}

- (void)_rememberOutput:(NSString *)real {
    NSData *d = [NSJSONSerialization dataWithJSONObject:@{ @"output_dir": real } options:0 error:nil];
    if (d) [d writeToFile:[self.dataDir stringByAppendingPathComponent:@"settings.json"] atomically:YES];
}

// ---- host-only messages to the backend (serialised on the io queue) ---------------

- (void)_hostGrantOutput:(NSString *)out run:(NSString *)run completion:(void (^)(NSDictionary *, NSString *))done {
    NSDictionary *msg = @{ @"kind": @"grant", @"payload": @{ @"output_dir": out ?: @"", @"run_root": run ?: @"" } };
    [self _ioSend:msg completion:done];
}

- (void)_hostChooseRun:(NSString *)run completion:(void (^)(NSDictionary *, NSString *))done {
    NSDictionary *msg = @{ @"kind": @"choose_run", @"payload": @{ @"run_dir": run ?: @"" } };
    [self _ioSend:msg completion:done];
}

// Serialises one envelope on the io queue and delivers the parsed reply on the main queue.
- (void)_ioSend:(NSDictionary *)envelope completion:(void (^)(NSDictionary *, NSString *))done {
    NSData *data = [NSJSONSerialization dataWithJSONObject:envelope options:0 error:nil];
    if (!data || data.length == 0 || data.length > kMaxRequestBytes) {
        dispatch_async(dispatch_get_main_queue(), ^{ done(nil, @"request too large"); });
        return;
    }
    __weak ProxyHost *weakSelf = self;
    dispatch_async(self.ioQueue, ^{
        ProxyHost *s = weakSelf;
        if (!s) return;
        if (s.backendDead) {
            dispatch_async(dispatch_get_main_queue(), ^{ done(nil, @"backend unavailable"); });
            return;
        }
        [s _sendRequest:data completion:^(NSString *safeJSON, NSString *errorMsg) {
            NSDictionary *reply = nil;
            NSString *err = errorMsg;
            if (safeJSON) {
                NSData *d = [safeJSON dataUsingEncoding:NSUTF8StringEncoding];
                id parsed = d ? [NSJSONSerialization JSONObjectWithData:d options:0 error:nil] : nil;
                if ([parsed isKindOfClass:NSDictionary.class]) reply = parsed;
                else err = @"backend reply not an object";
            }
            dispatch_async(dispatch_get_main_queue(), ^{ done(reply, err); });
        }];
    });
}

// ---- backend I/O (io queue only) -----------------------------------------------------

- (void)_sendRequest:(NSData *)requestData
          completion:(void (^)(NSString *safeJSON, NSString *errorMsg))completion
{
    NSMutableData *line = [requestData mutableCopy];
    [line appendBytes:"\n" length:1];

    // A request still queued when the window closes can find the pipes already closed by shutdown: that raises an Objective-C
    // exception (NSFileHandleOperationException) which would abort the whole host. Treat it as a dead backend instead.
    int writeFD = -1, readFD = -1;
    @try {
        writeFD = self.toChild.fileHandleForWriting.fileDescriptor;
        readFD  = self.fromChild.fileHandleForReading.fileDescriptor;
    } @catch (NSException *exception) {
        writeFD = -1;
    }
    if (writeFD < 0 || readFD < 0) {
        self.backendDead = YES;
        completion(nil, @"backend closed");
        return;
    }

    // A request that timed out is not a dead backend: Resolve can keep the backend waiting for tens of seconds while it is busy
    // (decoding, caching, loading). The backend still owes one reply for it. Collect owed replies first so a late reply is never
    // taken for the answer to a newer request; while it is still owed, answer "busy" at once instead of piling up requests.
    while (self.staleReplies > 0) {
        NSData *late = [self _readLineWithDeadline:_monotonicNow() + 0.25 fd:readFD];
        if (!late) break;
        self.staleReplies--;
    }
    if (self.staleReplies > 0) {
        if (!self.readTimedOut || !self.task.isRunning) { self.backendDead = YES; completion(nil, @"backend closed"); return; }
        completion(nil, @"Resolve is slow to answer right now; the app is waiting and will carry on");
        return;
    }

    int origWriteFlags = fcntl(writeFD, F_GETFL, 0);
    if (origWriteFlags >= 0) fcntl(writeFD, F_SETFL, origWriteFlags | O_NONBLOCK);

    double deadline = _monotonicNow() + kRequestTimeout;
    const uint8_t *writePtr = (const uint8_t *)line.bytes;
    NSUInteger writeRemaining = line.length;
    BOOL writeFailed = NO;
    NSString *writeError = nil;

    while (writeRemaining > 0) {
        double remaining = deadline - _monotonicNow();
        if (remaining <= 0.0) { writeFailed = YES; writeError = @"backend write timeout"; break; }
        fd_set writefds;
        FD_ZERO(&writefds);
        FD_SET(writeFD, &writefds);
        struct timeval tv;
        tv.tv_sec = (time_t)remaining;
        tv.tv_usec = (suseconds_t)((remaining - (double)tv.tv_sec) * 1e6);
        if (tv.tv_usec < 0) tv.tv_usec = 0;
        int sel = select(writeFD + 1, NULL, &writefds, NULL, &tv);
        if (sel < 0) {
            if (errno == EINTR) continue;
            writeFailed = YES; writeError = @"backend write select error"; break;
        }
        if (sel == 0) { writeFailed = YES; writeError = @"backend write timeout"; break; }
        ssize_t n = write(writeFD, writePtr, writeRemaining);
        if (n < 0) {
            if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK) continue;
            writeFailed = YES; writeError = (errno == EPIPE) ? @"backend pipe broken" : @"backend write error"; break;
        }
        writePtr += n;
        writeRemaining -= (NSUInteger)n;
    }
    if (origWriteFlags >= 0) fcntl(writeFD, F_SETFL, origWriteFlags);

    if (writeFailed) {
        self.backendDead = YES;
        completion(nil, writeError);
        return;
    }
    NSData *reply = [self _readLineWithDeadline:deadline fd:readFD];
    if (!reply) {
        if (self.readTimedOut && self.task.isRunning) {
            self.staleReplies += 1;   // still alive and still working on it: not dead
            completion(nil, @"Resolve is slow to answer right now; the app is waiting and will carry on");
            return;
        }
        self.backendDead = YES;
        completion(nil, @"backend timeout or I/O error");
        return;
    }
    NSError *jsonErr = nil;
    id parsed = [NSJSONSerialization JSONObjectWithData:reply options:0 error:&jsonErr];
    if (!parsed || jsonErr) {
        self.backendDead = YES;
        completion(nil, @"backend malformed reply");
        return;
    }
    NSData *safe = [NSJSONSerialization dataWithJSONObject:parsed options:0 error:&jsonErr];
    NSString *safeJSON = safe ? [[NSString alloc] initWithData:safe encoding:NSUTF8StringEncoding] : nil;
    if (!safeJSON) {
        self.backendDead = YES;
        completion(nil, @"backend reply re-serialisation failed");
        return;
    }
    completion(safeJSON, nil);
}

- (NSData *)_readLineWithDeadline:(double)deadline fd:(int)fd {
    // Chunked read (was one read() per byte: ~260,000 system calls for a 130 KB reply). Bytes after the newline are kept for the next
    // call; the one-line-per-reply bound (kMaxReplyBytes) and the deadline are unchanged. ioQueue only.
    NSMutableData *buf = self.readCarry ? self.readCarry : [NSMutableData dataWithCapacity:65536];
    self.readCarry = nil;
    self.readTimedOut = NO;
    for (;;) {
        const uint8_t *bytes = buf.bytes;
        const uint8_t *nl = buf.length ? memchr(bytes, '\n', buf.length) : NULL;
        if (nl) {
            NSUInteger len = (NSUInteger)(nl - bytes);
            if (len > kMaxReplyBytes) return nil;
            NSData *line = [buf subdataWithRange:NSMakeRange(0, len)];
            if (buf.length > len + 1) self.readCarry = [NSMutableData dataWithData:[buf subdataWithRange:NSMakeRange(len + 1, buf.length - len - 1)]];
            return line;
        }
        if (buf.length > kMaxReplyBytes) return nil;
        double remaining = deadline - _monotonicNow();
        if (remaining <= 0.0) { self.readTimedOut = YES; self.readCarry = buf.length ? buf : nil; return nil; }
        struct timeval tv;
        tv.tv_sec = (time_t)remaining;
        tv.tv_usec = (suseconds_t)((remaining - (double)tv.tv_sec) * 1e6);
        if (tv.tv_usec < 0) tv.tv_usec = 0;
        fd_set readfds;
        FD_ZERO(&readfds);
        FD_SET(fd, &readfds);
        int ret = select(fd + 1, &readfds, NULL, NULL, &tv);
        if (ret < 0) {
            if (errno == EINTR) continue;
            return nil;
        }
        if (ret == 0) { self.readTimedOut = YES; self.readCarry = buf.length ? buf : nil; return nil; }   // keep a half-read reply for next time
        uint8_t chunk[65536];
        ssize_t n = read(fd, chunk, sizeof chunk);
        if (n < 0) {
            if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK) continue;
            return nil;
        }
        if (n == 0) return nil;
        [buf appendBytes:chunk length:(NSUInteger)n];
    }
}

// ---- backend process ----------------------------------------------------------------------

- (BOOL)_startBackend:(NSArray *)backendArgs stderrPath:(NSString *)errPath {
    NSFileHandle *errFH = nil;
    if (errPath) {
        NSFileManager *fm = NSFileManager.defaultManager;
        if (![fm fileExistsAtPath:errPath]) [fm createFileAtPath:errPath contents:nil attributes:@{ NSFilePosixPermissions: @0600 }];
        errFH = [NSFileHandle fileHandleForWritingAtPath:errPath];
        [errFH seekToEndOfFile];
    }
    self.toChild = [NSPipe pipe];
    self.fromChild = [NSPipe pipe];
    self.task = [NSTask new];
    self.task.executableURL = [NSURL fileURLWithPath:self.pythonPath];
    self.task.arguments = [@[self.supervisorPath, self.backendPath] arrayByAddingObjectsFromArray:backendArgs];
    self.task.standardInput = self.toChild;
    self.task.standardOutput = self.fromChild;
    self.task.standardError = errFH ?: [NSFileHandle fileHandleWithStandardError];
    NSMutableDictionary *env = [NSProcessInfo.processInfo.environment mutableCopy];
    env[@"PROXY_SUPERVISOR_REPORT"] = [self.dataDir stringByAppendingPathComponent:@"supervisor-shutdown.json"];
    self.task.environment = env;

    __weak ProxyHost *weakSelf = self;
    self.task.terminationHandler = ^(NSTask *t) {
        int status = t.terminationStatus;
        dispatch_async(dispatch_get_main_queue(), ^{
            ProxyHost *s = weakSelf;
            if (!s) return;
            dispatch_async(s.ioQueue, ^{ s.backendDead = YES; });
            [s _taskEnded:status];
        });
    };
    NSError *err = nil;
    @try {
        if (![self.task launchAndReturnError:&err]) {
            hostLog([NSString stringWithFormat:@"backend launch failed: %@", err.localizedDescription]);
            return NO;
        }
    } @catch (NSException *ex) {
        hostLog([NSString stringWithFormat:@"backend launch exception: %@", ex.name]);
        return NO;
    }
    hostLog([NSString stringWithFormat:@"backend started (supervisor pid %d)", (int)self.task.processIdentifier]);
    return YES;
}

- (void)_taskEnded:(int)status {
    NSAssert(NSThread.isMainThread, @"main only");
    if (self.closing || self.unexpectedHandled) return;   // a normal shutdown reports itself
#if PROXY_TEST_BUILD
    if (self.legacyRaw) return;
#endif
    self.unexpectedHandled = YES;
    gExitCode = 1;
    // The supervisor writes the backend's own return code to its report before it ends (its own status is always 9).
    NSData *rd = [NSData dataWithContentsOfFile:[self.dataDir stringByAppendingPathComponent:@"supervisor-shutdown.json"]];
    id rep = rd ? [NSJSONSerialization JSONObjectWithData:rd options:0 error:nil] : nil;
    NSString *detail = @"";
    if ([rep isKindOfClass:NSDictionary.class]) {
        id code = ((NSDictionary *)rep)[@"backend_returncode"];
        detail = [NSString stringWithFormat:@" Backend exit code: %@.", code ?: @"unknown"];
    }
    hostLog([NSString stringWithFormat:@"backend stopped unexpectedly (supervisor status %d)%@", status, detail]);
    NSString *msg = [NSString stringWithFormat:
        @"The Proxymity backend stopped unexpectedly.%@ Any running job has been stopped. "
        @"The app will now close. Log: %@", detail, gLogPath ?: @"(unavailable)"];
#if PROXY_TEST_BUILD
    if (self.testMode) {
        [gTestEvents addObject:@{ @"event": @"alert_recorded_not_shown", @"text": msg }];
    } else
#endif
    {
        NSAlert *alert = [NSAlert new];
        alert.messageText = @"Proxymity stopped";
        alert.informativeText = msg;
        [alert addButtonWithTitle:@"OK"];
        [alert runModal];
    }
    [self _beginShutdown:@"backend stopped unexpectedly"];
}

// ---- shutdown -----------------------------------------------------------------------------

- (void)_beginShutdown:(NSString *)reason {
    NSAssert(NSThread.isMainThread, @"shutdown on main only");
    if (self.shutdownStarted) return;
    self.shutdownStarted = YES;
    self.closing = YES;
    hostLog([NSString stringWithFormat:@"shutdown: %@", reason]);
    self.task.terminationHandler = nil;
    @try { [self.toChild.fileHandleForWriting closeFile]; } @catch (NSException *ex) {}   // EOF to the supervisor
    NSTask *owned = self.task;
    if (!owned) {
        dispatch_async(dispatch_get_main_queue(), ^{ [self _shutdownFinished]; });
        return;
    }
    pid_t pid = owned.processIdentifier;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        // waitpid, not NSTask waitUntilExit: the latter did not return from a background queue in testing.
        // NSTask may reap the child first; ECHILD then also means the supervisor has ended.
        BOOL gone = [self _waitForChild:pid seconds:kShutdownWait];
        if (!gone) {
            hostLog(@"supervisor did not exit within the shutdown wait; SIGKILL to our supervisor (backend watchdog stops its tree)");
            kill(pid, SIGKILL);
            if (gExitCode == 0) gExitCode = 1;
            (void)[self _waitForChild:pid seconds:5.0];
        }
        dispatch_async(dispatch_get_main_queue(), ^{ [self _shutdownFinished]; });
    });
}

- (BOOL)_waitForChild:(pid_t)pid seconds:(NSTimeInterval)seconds {
    double start = _monotonicNow();
    while (_monotonicNow() - start < seconds) {
        int st = 0;
        pid_t r = waitpid(pid, &st, WNOHANG);
        if (r == pid || (r == -1 && errno == ECHILD)) return YES;
        usleep(100000);
    }
    return NO;
}

- (void)_shutdownFinished {
    NSData *d = [NSData dataWithContentsOfFile:[self.dataDir stringByAppendingPathComponent:@"supervisor-shutdown.json"]];
    id rep = d ? [NSJSONSerialization JSONObjectWithData:d options:0 error:nil] : nil;
    if ([rep isKindOfClass:NSDictionary.class]) {
        id survivors = ((NSDictionary *)rep)[@"survivors"];
        NSString *count = [survivors isKindOfClass:NSArray.class] ? [NSString stringWithFormat:@"%lu", (unsigned long)[survivors count]] : @"n/a";
        hostLog([NSString stringWithFormat:@"supervisor shutdown report: survivors=%@", count]);
    }
    self.shutdownDone = YES;
    hostLog(@"shutdown complete");
#if PROXY_TEST_BUILD
    [self _writeTestResults];
#endif
    if (self.terminatePending) {
        [NSApp replyToApplicationShouldTerminate:YES];
    } else {
        exit(gExitCode);
    }
}

#if PROXY_TEST_BUILD
// Legacy step mode keeps the original finish path (supervisor wait, then exit).
- (void)finishLegacy:(int)status {
    NSAssert(NSThread.isMainThread, @"finish on main thread");
    if (self.closing) return;
    self.closing = YES;
    @try { self.task.terminationHandler = nil; } @catch (...) {}
    @try { [self.toChild.fileHandleForWriting closeFile]; } @catch (...) {}
    NSTask *ownedTask = self.task;
    self.task = nil;
    __block int finalStatus = status;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        dispatch_semaphore_t sem = dispatch_semaphore_create(0);
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
            @try { [ownedTask waitUntilExit]; } @catch (...) {}
            dispatch_semaphore_signal(sem);
        });
        long waited = dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, 5 * (int64_t)NSEC_PER_SEC));
        if (waited != 0) {
            hostLog(@"supervisor did not finish; ownership cleanup unproven");
            finalStatus = 1;
        }
        exit(finalStatus);
    });
}

#endif

// ---- window, application and page lifecycle ----------------------------------------------

- (BOOL)windowShouldClose:(NSWindow *)sender { return YES; }

- (void)windowWillClose:(NSNotification *)note {
    hostLog(@"window closed");
    [self _beginShutdown:@"window closed"];
}

- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)sender {
    if (self.shutdownDone) return NSTerminateNow;
    self.terminatePending = YES;
    [self _beginShutdown:@"quit requested"];
    return NSTerminateLater;
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender { return YES; }

// ---- navigation and new windows (main frame, one exact URL; blank subframes only) --------

- (void)webView:(WKWebView *)web
decidePolicyForNavigationAction:(WKNavigationAction *)action
decisionHandler:(void (^)(WKNavigationActionPolicy))decision
{
    NSString *url = action.request.URL.absoluteString;
    BOOL mainAllowed = action.targetFrame.isMainFrame && self.allowedURL && [url isEqualToString:self.allowedURL];
    BOOL subframeBlank = action.targetFrame != nil && !action.targetFrame.isMainFrame && [url isEqualToString:@"about:blank"];
    if (!mainAllowed && !subframeBlank) {
        hostLog(@"refused navigation");
#if PROXY_TEST_BUILD
        [gTestEvents addObject:@{ @"event": @"refused_navigation" }];
#endif
    }
    decision((mainAllowed || subframeBlank) ? WKNavigationActionPolicyAllow : WKNavigationActionPolicyCancel);
}

- (WKWebView *)webView:(WKWebView *)web
createWebViewWithConfiguration:(WKWebViewConfiguration *)configuration
   forNavigationAction:(WKNavigationAction *)navigationAction
        windowFeatures:(WKWindowFeatures *)windowFeatures
{
    hostLog(@"refused: window.open or new window");
#if PROXY_TEST_BUILD
    [gTestEvents addObject:@{ @"event": @"refused_new_window" }];
#endif
    return nil;
}

- (void)webView:(WKWebView *)web didFinishNavigation:(WKNavigation *)navigation {
    NSError *err = nil;
    NSData *encoded = [NSJSONSerialization dataWithJSONObject:@[self.token] options:0 error:&err];
    NSString *s = encoded ? [[NSString alloc] initWithData:encoded encoding:NSUTF8StringEncoding] : nil;
    if (!s) { hostLog(@"token encoding failed"); return; }
#if PROXY_TEST_BUILD
    NSString *fn = self.legacyRaw ? @"startFixture" : @"startProduction";
#else
    NSString *fn = @"startProduction";
#endif
    [web evaluateJavaScript:[NSString stringWithFormat:@"%@(%@[0])", fn, s] completionHandler:nil];
}

// ---- test-only results (test build only) ----------------------------------------------------

#if PROXY_TEST_BUILD
- (void)_writeTestResults {
    NSString *dir = gTestOut ?: self.dataDir;
    NSMutableDictionary *out = [NSMutableDictionary dictionary];
    out[@"supervisor_pid"] = @((int)self.task.processIdentifier);
    out[@"events"] = gTestEvents ?: @[];
    out[@"steps_log"] = gStepLog ?: @[];
    out[@"exit_code"] = @(gExitCode);
    NSData *d = [NSJSONSerialization dataWithJSONObject:out options:NSJSONWritingPrettyPrinted error:nil];
    [d writeToFile:[dir stringByAppendingPathComponent:@"test-results.json"] atomically:YES];
    NSData *dl = [NSJSONSerialization dataWithJSONObject:(gTestDelivered ?: @[]) options:0 error:nil];
    [dl writeToFile:[dir stringByAppendingPathComponent:@"delivered.json"] atomically:YES];
}
#endif

@end

// ---------------------------------------------------------------------------
// Menu (production and test): App, Edit (standard responder selectors), Window
// ---------------------------------------------------------------------------

// ---- proxymedia:// (finished proxies only) -------------------------------------------------------
// The page gets opaque ids only. The backend maps id -> path for the current run's published outputs (host-only
// media_resolve message); this class re-checks the real path against the granted output root before it reads.
// Reads are read-only, chunked (256 KiB, one chunk in flight), with HTTP Range (206/416) and no directory listing.
// WKURLSchemeTask carries no frame information; the page has no frames and its CSP is default-src 'none'.
static NSString *const kMediaScheme = @"proxymedia";
static const NSUInteger kMediaChunkBytes = 262144;

static dispatch_queue_t mediaReadQueue(void) {
    static dispatch_queue_t q;
    static dispatch_once_t once;
    dispatch_once(&once, ^{ q = dispatch_queue_create("proxy.media.read", DISPATCH_QUEUE_SERIAL); });
    return q;
}

static BOOL mediaIdShapeOK(NSString *pid) {
    if (pid.length != 25 || ![pid hasPrefix:@"p"]) return NO;
    for (NSUInteger i = 1; i < pid.length; i++) {
        unichar c = [pid characterAtIndex:i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return NO;
    }
    return YES;
}

static BOOL mediaDigitsOK(NSString *s, NSUInteger maxLen) {
    if (s.length == 0 || s.length > maxLen) return NO;
    for (NSUInteger i = 0; i < s.length; i++) {
        unichar c = [s characterAtIndex:i];
        if (c < '0' || c > '9') return NO;
    }
    return YES;
}

@interface ProxyMediaTask : NSObject
@property (nonatomic, strong) id<WKURLSchemeTask> task;
@property (nonatomic, assign) BOOL stopped;
@property (nonatomic, strong) NSFileHandle *file;
@property (nonatomic, assign) unsigned long long next;
@property (nonatomic, assign) unsigned long long last;
@end
@implementation ProxyMediaTask
@end

@interface ProxyMediaSchemeHandler : NSObject <WKURLSchemeHandler>
@property (nonatomic, weak) ProxyHost *host;
@property (nonatomic, strong) NSMutableDictionary<NSValue *, ProxyMediaTask *> *active;
@end

@implementation ProxyMediaSchemeHandler

- (instancetype)init {
    self = [super init];
    if (self) _active = [NSMutableDictionary new];
    return self;
}

- (void)_refuse:(ProxyMediaTask *)st code:(NSInteger)code {
    if (st.stopped) return;
#if PROXY_TEST_BUILD
    [gTestEvents addObject:@{ @"event": @"media_refused", @"code": @(code) }];
#endif
    hostLog([NSString stringWithFormat:@"media request refused (status %ld)", (long)code]);
    NSHTTPURLResponse *resp = [[NSHTTPURLResponse alloc] initWithURL:st.task.request.URL statusCode:code
                                                          HTTPVersion:@"HTTP/1.1"
                                                         headerFields:@{ @"Content-Length": @"0", @"Cache-Control": @"no-store" }];
    [st.task didReceiveResponse:resp];
    [st.task didFinish];
    [self.active removeObjectForKey:[NSValue valueWithNonretainedObject:st.task]];
    st.stopped = YES;
}

- (void)webView:(WKWebView *)webView startURLSchemeTask:(id<WKURLSchemeTask>)task {
    ProxyMediaTask *st = [ProxyMediaTask new];
    st.task = task;
    self.active[[NSValue valueWithNonretainedObject:task]] = st;
    NSURL *url = task.request.URL;
    NSString *pid = url.host ?: @"";
    if (![url.scheme isEqualToString:kMediaScheme] || url.path.length > 0 || url.query || url.fragment || !mediaIdShapeOK(pid)) {
        [self _refuse:st code:403];
        return;
    }
    ProxyHost *h = self.host;
    if (!h) { [self _refuse:st code:404]; return; }
    NSString *range = task.request.allHTTPHeaderFields[@"Range"];
    __weak ProxyMediaSchemeHandler *weakSelf = self;
    [h _ioSend:@{ @"kind": @"media_resolve", @"payload": @{ @"id": pid } } completion:^(NSDictionary *reply, NSString *err) {
        ProxyMediaSchemeHandler *s = weakSelf;
        if (!s || st.stopped) return;
        if (![reply isKindOfClass:NSDictionary.class] || ![reply[@"ok"] boolValue] || ![reply[@"path"] isKindOfClass:NSString.class]) {
            NSString *why = [reply isKindOfClass:NSDictionary.class] ? [reply[@"error"] description] : (err ?: @"");
            [s _refuse:st code:[why containsString:@"unknown or expired"] ? 404 : 403];
            return;
        }
        [s _open:st path:reply[@"path"] range:range host:h];
    }];
}

- (void)_open:(ProxyMediaTask *)st path:(NSString *)path range:(NSString *)range host:(ProxyHost *)h {
    NSString *real = [h _realpath:path];
    NSString *out = h.grantedOutput ? [h _realpath:h.grantedOutput] : nil;
    NSDictionary *attrs = real ? [[NSFileManager defaultManager] attributesOfItemAtPath:real error:nil] : nil;
    if (!out || !attrs || ![attrs[NSFileType] isEqualToString:NSFileTypeRegular] || !pathIsInside(real, out)) {
        [self _refuse:st code:403];   // re-check failed: not a regular file inside the granted output (path never logged)
        return;
    }
    unsigned long long size = [attrs[NSFileSize] unsignedLongLongValue];
    unsigned long long start = 0, last = size ? size - 1 : 0;
    NSInteger code = 200;
    if (range.length) {
        if (![range hasPrefix:@"bytes="]) {
            code = 200;  // not a byte range we understand: serve the whole file
        } else {
            NSString *spec = [range substringFromIndex:6];
            NSArray *parts = [spec componentsSeparatedByString:@"-"];
            BOOL bad = (parts.count != 2 || size == 0 || [spec containsString:@","]);
            NSString *a = bad ? nil : parts[0], *b = bad ? nil : parts[1];
            if (!bad && a.length == 0) {                       // suffix: bytes=-N
                if (!mediaDigitsOK(b, 18)) bad = YES;
                else {
                    unsigned long long n = strtoull(b.UTF8String, NULL, 10);
                    if (n == 0) bad = YES;
                    else { start = n >= size ? 0 : size - n; last = size - 1; code = 206; }
                }
            } else if (!bad) {                                 // bytes=A-  or  bytes=A-B
                if (!mediaDigitsOK(a, 18) || (b.length && !mediaDigitsOK(b, 18))) bad = YES;
                else {
                    start = strtoull(a.UTF8String, NULL, 10);
                    last = b.length ? strtoull(b.UTF8String, NULL, 10) : size - 1;
                    if (start >= size || (b.length && last < start)) bad = YES;
                    else { if (last >= size) last = size - 1; code = 206; }
                }
            }
            if (bad) {
                NSDictionary *hdr = @{ @"Content-Range": [NSString stringWithFormat:@"bytes */%llu", size], @"Content-Length": @"0", @"Cache-Control": @"no-store" };
                NSHTTPURLResponse *resp = [[NSHTTPURLResponse alloc] initWithURL:st.task.request.URL statusCode:416 HTTPVersion:@"HTTP/1.1" headerFields:hdr];
                [st.task didReceiveResponse:resp];
                [st.task didFinish];
                [self.active removeObjectForKey:[NSValue valueWithNonretainedObject:st.task]];
                st.stopped = YES;
                return;
            }
        }
    }
    if (size == 0) { last = 0; }
    NSFileHandle *fh = [NSFileHandle fileHandleForReadingAtPath:real];
    if (!fh) { [self _refuse:st code:403]; return; }
    unsigned long long len = size ? (last - start + 1) : 0;
    NSMutableDictionary *hdr = [@{ @"Content-Type": @"video/quicktime", @"Accept-Ranges": @"bytes",
                                   @"Content-Length": [NSString stringWithFormat:@"%llu", len], @"Cache-Control": @"no-store" } mutableCopy];
    if (code == 206) hdr[@"Content-Range"] = [NSString stringWithFormat:@"bytes %llu-%llu/%llu", start, last, size];
    NSHTTPURLResponse *resp = [[NSHTTPURLResponse alloc] initWithURL:st.task.request.URL statusCode:code HTTPVersion:@"HTTP/1.1" headerFields:hdr];
    st.file = fh;
    st.next = start;
    st.last = size ? last : (unsigned long long)-1;
    [st.task didReceiveResponse:resp];
    if (len == 0) { [self _finishTask:st]; return; }
    [self _pump:st];
}

- (void)_finishTask:(ProxyMediaTask *)st {
    if (st.stopped) return;
    st.stopped = YES;
    [st.file closeFile];
    [st.task didFinish];
    [self.active removeObjectForKey:[NSValue valueWithNonretainedObject:st.task]];
}

// One chunk in flight at a time: bounded memory regardless of file size.
- (void)_pump:(ProxyMediaTask *)st {
    if (st.stopped) return;
    if (st.last == (unsigned long long)-1 || st.next > st.last) { [self _finishTask:st]; return; }
    unsigned long long want = MIN((unsigned long long)kMediaChunkBytes, st.last - st.next + 1);
    NSFileHandle *fh = st.file;
    unsigned long long at = st.next;
    __weak ProxyMediaSchemeHandler *weakSelf = self;
    dispatch_async(mediaReadQueue(), ^{
        NSData *chunk = nil;
        @try {
            [fh seekToFileOffset:at];
            chunk = [fh readDataOfLength:(NSUInteger)want];
        } @catch (NSException *e) {
            chunk = nil;
        }
        dispatch_async(dispatch_get_main_queue(), ^{
            ProxyMediaSchemeHandler *s = weakSelf;
            if (!s || st.stopped) return;
            if (!chunk || chunk.length == 0) {
                st.stopped = YES;
                [st.file closeFile];
                [st.task didFailWithError:[NSError errorWithDomain:kMediaScheme code:5 userInfo:nil]];
                [s.active removeObjectForKey:[NSValue valueWithNonretainedObject:st.task]];
                return;
            }
            st.next += chunk.length;
            [st.task didReceiveData:chunk];
            [s _pump:st];
        });
    });
}

- (void)webView:(WKWebView *)webView stopURLSchemeTask:(id<WKURLSchemeTask>)task {
    NSValue *key = [NSValue valueWithNonretainedObject:task];
    ProxyMediaTask *st = self.active[key];
    if (st) st.stopped = YES;
    [self.active removeObjectForKey:key];
}

@end

static NSMenu *buildMainMenu(void) {
    NSMenu *mainMenu = [NSMenu new];

    NSMenuItem *appItem = [NSMenuItem new];
    [mainMenu addItem:appItem];
    NSMenu *appMenu = [[NSMenu alloc] initWithTitle:@"Proxymity"];
    [appMenu addItemWithTitle:@"About Proxymity" action:@selector(orderFrontStandardAboutPanel:) keyEquivalent:@""];
    [appMenu addItem:[NSMenuItem separatorItem]];
    [appMenu addItemWithTitle:@"Quit Proxymity" action:@selector(terminate:) keyEquivalent:@"q"];
    appItem.submenu = appMenu;

    NSMenuItem *editItem = [NSMenuItem new];
    [mainMenu addItem:editItem];
    NSMenu *editMenu = [[NSMenu alloc] initWithTitle:@"Edit"];
    [editMenu addItemWithTitle:@"Undo" action:@selector(undo:) keyEquivalent:@"z"];
    NSMenuItem *redo = [editMenu addItemWithTitle:@"Redo" action:@selector(redo:) keyEquivalent:@"z"];
    redo.keyEquivalentModifierMask = NSEventModifierFlagCommand | NSEventModifierFlagShift;
    [editMenu addItem:[NSMenuItem separatorItem]];
    [editMenu addItemWithTitle:@"Cut" action:@selector(cut:) keyEquivalent:@"x"];
    [editMenu addItemWithTitle:@"Copy" action:@selector(copy:) keyEquivalent:@"c"];
    [editMenu addItemWithTitle:@"Paste" action:@selector(paste:) keyEquivalent:@"v"];
    [editMenu addItemWithTitle:@"Select All" action:@selector(selectAll:) keyEquivalent:@"a"];
    editItem.submenu = editMenu;

    NSMenuItem *windowItem = [NSMenuItem new];
    [mainMenu addItem:windowItem];
    NSMenu *windowMenu = [[NSMenu alloc] initWithTitle:@"Window"];
    [windowMenu addItemWithTitle:@"Minimize" action:@selector(performMiniaturize:) keyEquivalent:@"m"];
    [windowMenu addItemWithTitle:@"Close" action:@selector(performClose:) keyEquivalent:@"w"];
    windowItem.submenu = windowMenu;
    NSApp.windowsMenu = windowMenu;
    return mainMenu;
}

static ProxyHost *gSigHost = nil;

static void installSigtermQuit(void) {
    static dispatch_source_t src = nil;
    signal(SIGTERM, SIG_IGN);
    src = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, SIGTERM, 0, dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0));
    dispatch_source_set_event_handler(src, ^{
        dispatch_async(dispatch_get_main_queue(), ^{ [gSigHost _beginShutdown:@"SIGTERM"]; });
    });
    dispatch_resume(src);
}

// ---------------------------------------------------------------------------
// Test-only step engine and legacy mode (test build only; absent from production)
// ---------------------------------------------------------------------------
#if PROXY_TEST_BUILD

static NSArray        *gSteps      = nil;
static NSUInteger      gIdx        = 0;
static NSUInteger      gFail       = 0;
static NSString       *gOut        = nil;
static ProxyHost      *gHost       = nil;
static NSWindow       *gWin        = nil;
static BOOL            gFinished   = NO;
static BOOL            gLegacy     = NO;

static void runNext(void);

static void recordEntry(NSString *op, NSString *name, id value, NSString *error, BOOL ok) {
    NSMutableDictionary *e = [NSMutableDictionary dictionaryWithDictionary:
        @{ @"op": op ?: @"", @"name": name ?: (op ?: @""), @"ok": @(ok) }];
    if (value) e[@"value"] = value;
    if (error) e[@"error"] = error;
    if (!ok) gFail++;
    [gStepLog addObject:e];
}

static void finishRun(NSString *reason) {
    if (gFinished) return;
    gFinished = YES;
    if (reason) recordEntry(@"host", @"abort", nil, reason, NO);
    if (gLegacy) {
        NSDictionary *out = @{ @"failures": @(gFail), @"steps_total": @(gSteps.count), @"steps_run": @(gIdx), @"log": gStepLog };
        NSData *d = [NSJSONSerialization dataWithJSONObject:out options:NSJSONWritingPrettyPrinted error:nil];
        [d writeToFile:[gOut stringByAppendingPathComponent:@"host-results.json"] atomically:YES];
        [gHost finishLegacy:(gFail ? 1 : 0)];
    } else {
        gExitCode = gFail ? 1 : 0;
        [gHost _beginShutdown:@"test steps complete"];
    }
}

static void pollUntil(NSDictionary *st, NSString *name, double start) {
    double timeoutMs = st[@"timeout_ms"] ? [st[@"timeout_ms"] doubleValue] : 60000.0;
    [gHost.web evaluateJavaScript:st[@"js"] completionHandler:^(id result, NSError *err) {
        BOOL truthy = (!err) && [result isKindOfClass:NSNumber.class] && [result boolValue];
        double elapsed = (_monotonicNow() - start) * 1000.0;
        if (truthy || err || elapsed >= timeoutMs) {
            NSString *why = err ? err.localizedDescription : (truthy ? nil : @"timeout");
            recordEntry(@"until", name, @{ @"met": @(truthy), @"elapsed_ms": @((long)elapsed) }, why, truthy);
            dispatch_async(dispatch_get_main_queue(), ^{ runNext(); });
        } else {
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(100 * NSEC_PER_MSEC)),
                           dispatch_get_main_queue(), ^{ pollUntil(st, name, start); });
        }
    }];
}

static NSDictionary *hostGeometry(void) {
    NSRect f = gWin.frame;
    NSRect c = [gWin contentRectForFrameRect:f];
    NSRect w = gHost.web.frame;
    return @{ @"outer_w": @(f.size.width), @"outer_h": @(f.size.height),
              @"content_w": @(c.size.width), @"content_h": @(c.size.height),
              @"titlebar_h": @(f.size.height - c.size.height),
              @"web_w": @(w.size.width), @"web_h": @(w.size.height) };
}

static NSDictionary *menuProbe(void) {
    NSMutableArray *items = [NSMutableArray array];
    for (NSMenuItem *top in NSApp.mainMenu.itemArray) {
        for (NSMenuItem *it in top.submenu.itemArray) {
            if (!it.title.length) continue;
            [items addObject:@{ @"menu": top.submenu.title ?: @"", @"title": it.title,
                                @"action": it.action ? NSStringFromSelector(it.action) : @"" }];
        }
    }
    // A hidden window is never key, so targetForAction: cannot see the web view here. Ask the web view directly
    // whether it implements each standard Edit selector (the key-window routing is then left to the live window).
    NSMutableDictionary *routes = [NSMutableDictionary dictionary];
    for (NSString *name in @[@"undo:", @"redo:", @"cut:", @"copy:", @"paste:", @"selectAll:"]) {
        SEL sel = NSSelectorFromString(name);
        id appTarget = [NSApp targetForAction:sel];
        routes[name] = @{ @"web_view_implements": @([gHost.web respondsToSelector:sel]),
                          @"app_target_class": appTarget ? NSStringFromClass([appTarget class]) : @"nil",
                          @"key_window_present": @(NSApp.keyWindow != nil) };
    }
    NSResponder *fr = gWin.firstResponder;
    return @{ @"items": items, @"routes": routes,
              @"first_responder_class": fr ? NSStringFromClass([fr class]) : @"nil",
              @"first_responder_is_web": @(fr == gHost.web) };
}

static void runNext(void) {
    if (gFinished) return;
    if (gIdx >= gSteps.count) { finishRun(nil); return; }
    NSDictionary *st = gSteps[gIdx++];
    NSString *op   = st[@"op"] ?: @"";
    NSString *name = st[@"name"] ?: op;

    if ([op isEqualToString:@"wait"]) {
        double ms = [st[@"ms"] doubleValue];
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(ms * NSEC_PER_MSEC)), dispatch_get_main_queue(), ^{ runNext(); });
    } else if ([op isEqualToString:@"geom"]) {
        recordEntry(op, name, hostGeometry(), nil, YES);
        runNext();
    } else if ([op isEqualToString:@"resize"]) {
        NSRect f = gWin.frame;
        double W = [st[@"w"] doubleValue], H = [st[@"h"] doubleValue];
        [gWin setFrame:NSMakeRect(f.origin.x, f.origin.y + f.size.height - H, W, H) display:NO animate:NO];
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(400 * NSEC_PER_MSEC)), dispatch_get_main_queue(), ^{
            recordEntry(op, name, hostGeometry(), nil, YES);
            runNext();
        });
    } else if ([op isEqualToString:@"eval"]) {
        [gHost.web evaluateJavaScript:st[@"js"] completionHandler:^(id result, NSError *err) {
            if (err) recordEntry(op, name, nil, err.localizedDescription, NO);
            else     recordEntry(op, name, result ?: [NSNull null], nil, YES);
            dispatch_async(dispatch_get_main_queue(), ^{ runNext(); });
        }];
    } else if ([op isEqualToString:@"until"]) {
        pollUntil(st, name, _monotonicNow());
    } else if ([op isEqualToString:@"shot"]) {
        NSString *file = st[@"file"];
        [gHost.web takeSnapshotWithConfiguration:nil completionHandler:^(NSImage *img, NSError *err) {
            if (err || !img) {
                recordEntry(op, name, nil, err ? err.localizedDescription : @"no image", NO);
            } else {
                NSBitmapImageRep *rep = [NSBitmapImageRep imageRepWithData:img.TIFFRepresentation];
                NSData *png = rep ? [rep representationUsingType:NSBitmapImageFileTypePNG properties:@{}] : nil;
                BOOL wrote = png && [png writeToFile:[gOut stringByAppendingPathComponent:file] atomically:YES];
                recordEntry(op, name, @{ @"file": file ?: @"", @"px_w": @(rep ? rep.pixelsWide : 0),
                                         @"px_h": @(rep ? rep.pixelsHigh : 0), @"bytes": @(png ? png.length : 0) },
                            wrote ? nil : @"png write failed", wrote);
            }
            dispatch_async(dispatch_get_main_queue(), ^{ runNext(); });
        }];
    } else if (!gLegacy && [op isEqualToString:@"close"]) {
        recordEntry(op, name, nil, nil, YES);
        [gWin close];   // windowWillClose starts the same shutdown as a user close; no further steps run
    } else if (!gLegacy && [op isEqualToString:@"host_open_check"]) {
        NSString *why = [gHost _openValidated:st[@"path"] ?: @""];
        recordEntry(op, name, @{ @"refused": @(why != nil), @"reason": why ?: @"" }, nil, YES);
        dispatch_async(dispatch_get_main_queue(), ^{ runNext(); });
    } else if (!gLegacy && [op isEqualToString:@"menu_probe"]) {
        recordEntry(op, name, menuProbe(), nil, YES);
        runNext();
    } else {
        recordEntry(op, name, nil, @"unknown op", NO);
        runNext();
    }
}

static NSString *absPath(const char *arg) {
    return [[NSString stringWithUTF8String:arg] stringByStandardizingPath];
}

// Legacy: exactly the old visual-gate usage. Same window, same fixture page, same raw wire, same finish path.
static int runLegacy(const char *argv[]) {
    NSString *sup = absPath(argv[1]);
    NSString *backend = absPath(argv[2]);
    NSString *html = absPath(argv[3]);
    NSString *stepsPath = absPath(argv[4]);
    NSString *outDir = absPath(argv[5]);
    [NSFileManager.defaultManager createDirectoryAtPath:outDir withIntermediateDirectories:YES attributes:nil error:nil];
    gOut = outDir;
    gLegacy = YES;
    NSData *stepData = [NSData dataWithContentsOfFile:stepsPath];
    gSteps = stepData ? [NSJSONSerialization JSONObjectWithData:stepData options:0 error:nil] : nil;
    if (![gSteps isKindOfClass:NSArray.class]) { fprintf(stderr, "bad steps file\n"); return 2; }
    gStepLog = [NSMutableArray array];

    NSApplication *app = NSApplication.sharedApplication;
    [app setActivationPolicy:NSApplicationActivationPolicyProhibited];
    ProxyHost *host = [ProxyHost new];
    gHost = host;
    host.legacyRaw = YES;
    host.token = [NSString stringWithFormat:@"%@%@", NSUUID.UUID.UUIDString, NSUUID.UUID.UUIDString];
    host.pythonPath = @"/opt/homebrew/bin/python3";
    host.backendPath = backend;
    host.supervisorPath = sup;
    host.dataDir = outDir;
    host.allowedURL = @"about:blank";
    if (![host _startBackend:@[] stderrPath:nil]) return 1;

    NSUInteger style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                       NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable;
    NSRect content = [NSWindow contentRectForFrameRect:NSMakeRect(60, 60, 960, 614) styleMask:style];
    gWin = [[NSWindow alloc] initWithContentRect:content styleMask:style backing:NSBackingStoreBuffered defer:NO];
    gWin.releasedWhenClosed = NO;
    gWin.title = @"Proxy native visual pilot (hidden, synthetic)";
    WKWebViewConfiguration *config = [WKWebViewConfiguration new];
    WKUserContentController *ucc = [WKUserContentController new];
    [ucc addScriptMessageHandler:host name:@"fixture"];
    config.userContentController = ucc;
    host.web = [[WKWebView alloc] initWithFrame:NSMakeRect(0, 0, content.size.width, content.size.height) configuration:config];
    host.web.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    host.web.navigationDelegate = host;
    gWin.contentView = host.web;
    NSError *readError = nil;
    NSString *page = [NSString stringWithContentsOfFile:html encoding:NSUTF8StringEncoding error:&readError];
    if (!page) { fprintf(stderr, "html read failed\n"); return 1; }
    [host.web loadHTMLString:page baseURL:nil];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(900 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{ finishRun(@"host guard timeout 900 s"); });
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(500 * NSEC_PER_MSEC)), dispatch_get_main_queue(), ^{ runNext(); });
    [app run];
    return 0;
}

#endif  // PROXY_TEST_BUILD

// ---------------------------------------------------------------------------
// main
// ---------------------------------------------------------------------------

#if !PROXY_TEST_BUILD
static NSString *absPath(const char *arg) {
    return [[NSString stringWithUTF8String:arg] stringByStandardizingPath];
}
#endif

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        signal(SIGPIPE, SIG_IGN);
#if !PROXY_TEST_BUILD
        [[NSProcessInfo processInfo] setProcessName:@"Proxymity"];   // the menu bar and Dock show this name, not the executable's file name
#endif
        BOOL hidden = NO;
        int i = 1;
#if PROXY_TEST_BUILD
        NSString *grantDir = nil, *runRootArg = nil, *snapshot = nil, *stepsPath = nil, *outDir = nil;
#endif

#if PROXY_TEST_BUILD
        if (argc == 6 && argv[1][0] != '-') return runLegacy(argv);
        while (i < argc && strncmp(argv[i], "--test-", 7) == 0) {
            if (strcmp(argv[i], "--test-hidden") == 0) { hidden = YES; i += 1; continue; }
            if (i + 1 >= argc) { fprintf(stderr, "missing value for %s\n", argv[i]); return 2; }
            if (strcmp(argv[i], "--test-grant-dir") == 0)      grantDir = absPath(argv[i + 1]);
            else if (strcmp(argv[i], "--test-run-root") == 0)  runRootArg = absPath(argv[i + 1]);
            else if (strcmp(argv[i], "--test-snapshot") == 0)  snapshot = absPath(argv[i + 1]);
            else if (strcmp(argv[i], "--test-steps") == 0)     stepsPath = absPath(argv[i + 1]);
            else if (strcmp(argv[i], "--test-out") == 0)       outDir = absPath(argv[i + 1]);
            else { fprintf(stderr, "unknown test flag\n"); return 2; }
            i += 2;
        }
        if (argc - i != 4) {
            fprintf(stderr, "usage: Proxymity [test flags] <python> <backend_prod.py> <page.html> <data dir>\n");
            return 2;
        }
#else
        if (argc != 5) {
            fprintf(stderr, "usage: Proxymity <python> <backend_prod.py> <page.html> <data dir>\n");
            return 2;
        }
#endif
        NSString *python  = absPath(argv[i]);
        NSString *backend = absPath(argv[i + 1]);
        NSString *html    = absPath(argv[i + 2]);
        NSString *dataDir = absPath(argv[i + 3]);
        NSString *supervisor = [backend.stringByDeletingLastPathComponent stringByAppendingPathComponent:@"supervisor.py"];
        NSFileManager *fm = NSFileManager.defaultManager;
        if (![fm isExecutableFileAtPath:python] || ![fm fileExistsAtPath:backend] ||
            ![fm fileExistsAtPath:html] || ![fm fileExistsAtPath:supervisor]) {
            fprintf(stderr, "missing python, backend, page or supervisor\n");
            return 2;
        }
        if (!isDirectoryPath(dataDir) &&
            ![fm createDirectoryAtPath:dataDir withIntermediateDirectories:YES attributes:@{ NSFilePosixPermissions: @0700 } error:nil]) {
            fprintf(stderr, "data directory cannot be created\n");
            return 2;
        }
        gLogPath = [dataDir stringByAppendingPathComponent:@"host.log"];

        pid_t holder = 0;
        int lock = acquireInstanceLock(dataDir, &holder);
        if (lock < 0) { fprintf(stderr, "cannot open the instance lock\n"); return 2; }
        if (lock == 1) {
            // Another instance owns the lock: raise its window and exit 0 without starting a backend.
            hostLog([NSString stringWithFormat:@"second launch: instance pid %d already running; raising it", (int)holder]);
            if (!hidden) {
                NSRunningApplication *running = holder > 0 ? [NSRunningApplication runningApplicationWithProcessIdentifier:holder] : nil;
                [running activateWithOptions:NSApplicationActivateIgnoringOtherApps];
            }
            printf("already running (pid %d); raised\n", (int)holder);
            return 0;
        }
#if PROXY_TEST_BUILD
        hostLog([NSString stringWithFormat:@"start pid %d (test build)", (int)getpid()]);
#else
        hostLog([NSString stringWithFormat:@"start pid %d", (int)getpid()]);
#endif

        NSApplication *app = NSApplication.sharedApplication;
        [app setActivationPolicy:hidden ? NSApplicationActivationPolicyProhibited : NSApplicationActivationPolicyRegular];
        {   // Dock / app-switcher icon: resources/Proxymity.icns next to the native folder (skipped if absent)
            NSString *icns = [[[html stringByDeletingLastPathComponent] stringByDeletingLastPathComponent]
                              stringByAppendingPathComponent:@"resources/Proxymity.icns"];
            NSImage *icon = [[NSImage alloc] initWithContentsOfFile:icns];
            if (icon) app.applicationIconImage = icon;
        }

        ProxyHost *host = [ProxyHost new];
#if PROXY_TEST_BUILD
        gHost = host;
        host.testMode = YES;
        host.testGrantDir = grantDir;
        gTestOut = outDir ?: dataDir;
        [fm createDirectoryAtPath:gTestOut withIntermediateDirectories:YES attributes:nil error:nil];
        gStepLog = [NSMutableArray array];
#endif
        host.pythonPath = python;
        host.backendPath = backend;
        host.supervisorPath = supervisor;
        host.dataDir = dataDir;
        host.token = [NSString stringWithFormat:@"%@%@", NSUUID.UUID.UUIDString, NSUUID.UUID.UUIDString];
        app.delegate = host;
        gSigHost = host;

#ifdef PROXY_RELEASE
        // Release build: per-user run root, no build-machine path compiled in.
        NSString *runRoot = [NSHomeDirectory() stringByAppendingPathComponent:@"Library/Application Support/Proxymity/runs"];
#else
        NSString *runRoot = @PROXY_DEFAULT_RUN_ROOT;
#endif
#if PROXY_TEST_BUILD
        if (runRootArg) runRoot = runRootArg;
#endif
        [fm createDirectoryAtPath:runRoot withIntermediateDirectories:YES attributes:nil error:nil];
        host.runRoot = [host _realpath:runRoot] ?: runRoot;

        NSMutableArray *backendArgs = [NSMutableArray array];
#if PROXY_TEST_BUILD
        if (snapshot) [backendArgs addObject:snapshot];   // the test entry takes the snapshot path first
#endif
        [backendArgs addObjectsFromArray:@[
            @"--settings", [dataDir stringByAppendingPathComponent:@"backend-settings.json"],
            @"--profiles", [dataDir stringByAppendingPathComponent:@"backend-profiles.json"],
            @"--recent",   [dataDir stringByAppendingPathComponent:@"backend-recent.json"] ]];
        if (![host _startBackend:backendArgs stderrPath:[dataDir stringByAppendingPathComponent:@"backend.log"]]) {
            fprintf(stderr, "backend could not start; see host.log\n");
            return 1;
        }
        [host _grantRememberedAtStart];

        // Window: content 1200x774 by default, minimum 960x614, resizable, frame remembered by name.
        NSUInteger style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                           NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable;
        NSWindow *win = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 1200, 774) styleMask:style
                                                      backing:NSBackingStoreBuffered defer:NO];
        win.releasedWhenClosed = NO;
        NSString *frameName = @"ProxymityMainWindow";
#if PROXY_TEST_BUILD
        frameName = @"ProxymityTestWindow";
        win.title = @"Proxymity";
#else
        win.title = @"Proxymity";
#endif
        win.contentMinSize = NSMakeSize(960, 614);
        win.delegate = host;
        if (![win setFrameUsingName:frameName]) [win center];
        [win setFrameAutosaveName:frameName];
        host.window = win;

        WKWebViewConfiguration *config = [WKWebViewConfiguration new];
        config.websiteDataStore = [WKWebsiteDataStore nonPersistentDataStore];
        ProxyMediaSchemeHandler *mediaScheme = [ProxyMediaSchemeHandler new];
        mediaScheme.host = host;
        host.mediaScheme = mediaScheme;
        [config setURLSchemeHandler:mediaScheme forURLScheme:kMediaScheme];
        WKUserContentController *ucc = [WKUserContentController new];
        [ucc addScriptMessageHandler:host name:@"proxy"];
        config.userContentController = ucc;
        WKWebView *web = [[WKWebView alloc] initWithFrame:[win contentRectForFrameRect:win.frame] configuration:config];
        web.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
        web.navigationDelegate = host;
        web.UIDelegate = host;
        win.contentView = web;
        host.web = web;
        host.allowedURL = @"about:blank";
        [win makeFirstResponder:web];

        NSError *readError = nil;
        NSString *page = [NSString stringWithContentsOfFile:html encoding:NSUTF8StringEncoding error:&readError];
        if (!page) { fprintf(stderr, "page read failed\n"); return 2; }
        [web loadHTMLString:page baseURL:nil];

        [app setMainMenu:buildMainMenu()];
        installSigtermQuit();

#if PROXY_TEST_BUILD
        if (stepsPath) {
            NSData *stepData = [NSData dataWithContentsOfFile:stepsPath];
            gSteps = stepData ? [NSJSONSerialization JSONObjectWithData:stepData options:0 error:nil] : nil;
            if (![gSteps isKindOfClass:NSArray.class]) { fprintf(stderr, "bad steps file\n"); return 2; }
            gOut = gTestOut;
            gWin = win;
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(500 * NSEC_PER_MSEC)), dispatch_get_main_queue(), ^{ runNext(); });
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(900 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{ finishRun(@"host guard timeout 900 s"); });
        } else {
            gWin = win;
        }
#endif
        if (!hidden) {
            [NSApp activateIgnoringOtherApps:YES];
            [win makeKeyAndOrderFront:nil];
        }
        [app run];
        return gExitCode;
    }
}
