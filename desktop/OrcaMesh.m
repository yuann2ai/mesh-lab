// Native menu-bar companion. No global privileges, no command receiver.
#import <Cocoa/Cocoa.h>
#import <ServiceManagement/ServiceManagement.h>
#import <CommonCrypto/CommonDigest.h>

static NSString *digest(NSString *value) {
    NSData *data = [value dataUsingEncoding:NSUTF8StringEncoding];
    unsigned char bytes[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(data.bytes, (CC_LONG)data.length, bytes);
    NSMutableString *out = [NSMutableString string];
    for (int i=0; i<CC_SHA256_DIGEST_LENGTH; i++) [out appendFormat:@"%02x",bytes[i]];
    return out;
}

static NSDictionary *query(NSURL *binary, NSArray *args) {
    NSTask *task = [[NSTask alloc] init];
    task.executableURL = binary;
    task.arguments = [args arrayByAddingObject:@"--json"];
    NSMutableDictionary *env = [NSProcessInfo.processInfo.environment mutableCopy];
    for (NSString *key in env.allKeys) if ([key hasPrefix:@"ORCA_"]) [env removeObjectForKey:key];
    task.environment = env;
    NSPipe *pipe = [NSPipe pipe];
    task.standardOutput = pipe;
    task.standardError = [NSFileHandle fileHandleWithNullDevice];
    if (![task launchAndReturnError:NULL]) return nil;
    NSData *data = [pipe.fileHandleForReading readDataToEndOfFile];
    [task waitUntilExit];
    if (task.terminationStatus != 0 || !data.length) return nil;
    NSDictionary *doc = [NSJSONSerialization JSONObjectWithData:data options:0 error:NULL];
    return [doc[@"ok"] boolValue] ? doc[@"result"] : nil;
}

@interface Companion : NSObject <NSApplicationDelegate>
@property(strong) NSStatusItem *item;
@property(strong) NSMenuItem *status, *login;
@property(copy) NSString *folder, *summary;
@property(copy) NSDictionary *config;
@property(copy) NSArray *known;
@property BOOL busy, paused;
@property NSInteger registrationError, networkError;
@end

@implementation Companion
- (NSURL *)binary {
    NSMutableArray *candidates = [NSMutableArray array];
    for (NSRunningApplication *app in NSWorkspace.sharedWorkspace.runningApplications) {
        if ([app.bundleURL.lastPathComponent isEqual:@"Orca.app"])
            [candidates addObject:[app.bundleURL.path stringByAppendingPathComponent:@"Contents/Resources/bin/orca"]];
    }
    [candidates addObjectsFromArray:@[self.config[@"orca"],@"/Applications/Orca.app/Contents/Resources/bin/orca",
        [NSHomeDirectory() stringByAppendingPathComponent:@"Applications/Orca.app/Contents/Resources/bin/orca"],
        @"/usr/local/bin/orca", @"/opt/homebrew/bin/orca"]];
    for (NSString *path in candidates) {
        if ([NSFileManager.defaultManager isExecutableFileAtPath:path]) return [NSURL fileURLWithPath:path];
    }
    return nil;
}

- (void)report:(NSString *)message {
    dispatch_async(dispatch_get_main_queue(), ^{
        self.busy = NO;
        NSString *title = self.paused ? @"Paused" : message;
        self.status.title = title;
        self.item.button.toolTip = [@"Orca Mesh\n" stringByAppendingString:title];
        BOOL enabled = SMAppService.mainAppService.status == SMAppServiceStatusEnabled;
        self.login.state = enabled ? NSControlStateValueOn : NSControlStateValueOff;
        NSString *stamp = [NSString stringWithFormat:@"%@|%d", title, enabled];
        if (![self.summary isEqual:stamp]) {
            self.summary = stamp;
            NSDictionary *d = @{@"status":title, @"startup":@(enabled), @"loginState":@(SMAppService.mainAppService.status),
                                @"loginError":@(self.registrationError), @"netError":@(self.networkError)};
            NSData *data = [NSJSONSerialization dataWithJSONObject:d options:0 error:NULL];
            [data writeToFile:[self.folder stringByAppendingPathComponent:@"status.json"] atomically:YES];
        }
    });
}

- (void)refresh:(id)sender {
    if (self.busy || self.paused) return;
    self.busy = YES;
    NSURL *cli = [self binary];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY,0), ^{
        NSArray *rows = cli ? query(cli,@[@"environment",@"list"])[@"environments"] : nil;
        if (!rows) {[self report:@"Waiting for Orca"]; return;}
        NSMutableArray *ids = [NSMutableArray array];
        for (NSDictionary *row in rows) {
            NSString *v = row[@"installationId"];
            if ([v isKindOfClass:NSString.class] && v.length) [ids addObject:digest(v)];
        }
        [ids sortUsingSelector:@selector(compare:)];
        if (![self.known isEqual:ids]) {
            NSString *identity = query(cli,@[@"worktree",@"ps",@"--limit",@"1"])[@"installationId"];
            if (![identity isKindOfClass:NSString.class] || ![digest(identity) isEqual:self.config[@"fingerprint"]]) {
                [self report:@"Check Orca profile"]; return;
            }
            self.known = ids;
        }
        NSDictionary *payload = @{@"origin":self.config[@"fingerprint"],@"v":@1,@"ids":ids};
        NSMutableURLRequest *r = [NSMutableURLRequest requestWithURL:[NSURL URLWithString:self.config[@"controller"]]];
        r.HTTPMethod = @"POST"; r.timeoutInterval = 8;
        r.HTTPBody = [NSJSONSerialization dataWithJSONObject:payload options:0 error:NULL];
        [r setValue:@"application/json" forHTTPHeaderField:@"Content-Type"];
        NSURLSessionConfiguration *config = NSURLSessionConfiguration.ephemeralSessionConfiguration;
        config.connectionProxyDictionary = @{};
        NSURLSession *session = [NSURLSession sessionWithConfiguration:config];
        [[session dataTaskWithRequest:r completionHandler:^(NSData *data, NSURLResponse *resp, NSError *err) {
            self.networkError = err ? err.code : 0;
            [self report:(!err && [(NSHTTPURLResponse *)resp statusCode]==200) ? @"Connected to controller" : @"Waiting for controller"];
            [session finishTasksAndInvalidate];
        }] resume];
    });
}

- (void)loginClick:(id)sender {
    SMAppService *service = SMAppService.mainAppService;
    NSError *error = nil;
    if (service.status == SMAppServiceStatusEnabled) [service unregisterAndReturnError:&error];
    else [service registerAndReturnError:&error];
    self.registrationError = error ? error.code : 0;
    if (error) self.status.title = @"Check Login Items";
    self.login.state = service.status == SMAppServiceStatusEnabled ? NSControlStateValueOn : NSControlStateValueOff;
}
- (void)toggle:(NSMenuItem *)sender {
    self.paused = !self.paused;
    sender.title = self.paused ? @"Resume / 다시 시작" : @"Pause / 일시 중지";
    self.status.title = self.paused ? @"Paused" : @"Connecting";
    [self refresh:nil];
}
- (void)applicationDidFinishLaunching:(NSNotification *)note {
    self.item = [NSStatusBar.systemStatusBar statusItemWithLength:NSVariableStatusItemLength];
    self.item.button.title = @"Mesh";
    NSMenu *menu = [NSMenu new];
    self.status = [menu addItemWithTitle:@"Starting" action:nil keyEquivalent:@""];
    [menu addItem:[NSMenuItem separatorItem]];
    [menu addItemWithTitle:@"Pause / 일시 중지" action:@selector(toggle:) keyEquivalent:@""].target = self;
    self.login = [menu addItemWithTitle:@"Start at login" action:@selector(loginClick:) keyEquivalent:@""];
    self.login.target = self;
    [menu addItemWithTitle:@"Quit Orca Mesh" action:@selector(terminate:) keyEquivalent:@"q"];
    self.item.menu = menu;
    if ([NSProcessInfo.processInfo.arguments containsObject:@"--first-launch"]
        && (SMAppService.mainAppService.status == SMAppServiceStatusNotRegistered ||
            SMAppService.mainAppService.status == SMAppServiceStatusNotFound)) [self loginClick:nil];
    [NSTimer scheduledTimerWithTimeInterval:30 target:self selector:@selector(refresh:) userInfo:nil repeats:YES];
    [self refresh:nil];
}
@end

int main(int argc, const char **argv) {
    @autoreleasepool {
        if (argc==2 && strcmp(argv[1],"--check")==0) return digest(@"abc").length==64 ? 0 : 1;
        Companion *app = [Companion new];
        app.folder = [NSHomeDirectory() stringByAppendingPathComponent:@"Library/Application Support/OrcaMesh"];
        NSString *path = [app.folder stringByAppendingPathComponent:@"desktop.conf"];
        if (![NSFileManager.defaultManager fileExistsAtPath:path])
            path = [app.folder stringByAppendingPathComponent:@"desktop.json"];
        NSData *data = [NSData dataWithContentsOfFile:path];
        if (!data) return 2;
        app.config = [NSJSONSerialization JSONObjectWithData:data options:0 error:NULL];
        if (!app.config) return 2;
        NSApplication *application = NSApplication.sharedApplication;
        [application setActivationPolicy:NSApplicationActivationPolicyAccessory];
        application.delegate = app;
        [application run];
        return 0;
    }
}
