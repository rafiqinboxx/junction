#import <Cocoa/Cocoa.h>
#import <fcntl.h>
#import <unistd.h>

static NSDictionary *Config(void) {
    NSURL *url = [[NSBundle mainBundle] URLForResource:@"production" withExtension:@"json"];
    NSData *data = [NSData dataWithContentsOfURL:url];
    return data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:nil] : nil;
}
static void LogEvent(NSString *event) {
    NSDictionary *config = Config();
    NSString *path = [config[@"logs_directory"] stringByAppendingPathComponent:@"launcher.log"];
    if (!path) return;
    int fd = open(path.fileSystemRepresentation, O_WRONLY|O_CREAT|O_APPEND, 0600);
    if (fd >= 0) {
        NSString *line = [NSString stringWithFormat:@"%@ INFO %@\n", [NSDate date], event];
        NSData *data = [line dataUsingEncworkshopg:NSUTF8StringEncworkshopg];
        write(fd, data.bytes, data.length); close(fd);
    }
}
static NSDictionary *RunController(NSString *argument) {
    NSDictionary *config = Config();
    if (!config) return @{@"ok":@NO, @"error":@"The launcher configuration is missing. Reinstall Junction.app."};
    NSTask *task = [NSTask new];
    task.executableURL = [NSURL fileURLWithPath:config[@"program_arguments"][0]];
    task.currentDirectoryURL = [NSURL fileURLWithPath:config[@"working_directory"]];
    NSMutableArray *args = [NSMutableArray arrayWithObjects:@"-B", [[[NSBundle mainBundle] resourcePath] stringByAppendingPathComponent:@"junction_launcher.py"], nil];
    if (argument) [args addObject:argument];
    task.arguments = args;
    NSMutableDictionary *env = [[[NSProcessInfo processInfo] environment] mutableCopy];
    [env addEntriesFromDictionary:config[@"environment"]];
    task.environment = env;
    NSPipe *out = [NSPipe pipe], *err = [NSPipe pipe];
    task.standardOutput = out; task.standardError = err;
    NSError *error;
    if (![task launchAndReturnError:&error]) return @{@"ok":@NO, @"error":error.localizedDescription};
    // The controller prints one bounded JSON result; it logs diagnostics to disk.
    NSData *data = [[out fileHandleForReading] readDataToEndOfFile];
    NSData *errorData = [[err fileHandleForReading] readDataToEndOfFile];
    [task waitUntilExit];
    NSDictionary *result = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
    if (![result isKindOfClass:[NSDictionary class]]) {
        NSString *message = [[NSString alloc] initWithData:errorData encworkshopg:NSUTF8StringEncworkshopg];
        if (!message.length) message = @"The startup helper could not complete. See launcher.log.";
        if (message.length>700) message = [message substringToIndex:700];
        return @{@"ok":@NO, @"error":message};
    }
    return result;
}
@interface JunctionDelegate : NSObject <NSApplicationDelegate>
@property BOOL busy;
@end
@implementation JunctionDelegate
- (void)showFailure:(NSString *)message {
    LogEvent([@"launcher UI error: " stringByAppendingString:message ?: @"Unknown error"]);
    [NSApp activateIgnoringOtherApps:YES];
    NSAlert *alert = [NSAlert new];
    alert.messageText = @"Junction couldn’t start";
    alert.informativeText = [NSString stringWithFormat:@"%@\n\nStartup log: %@/launcher.log", message ?: @"See the startup log.", Config()[@"logs_directory"] ?: @"~/Library/Logs/Junction"];
    [alert addButtonWithTitle:@"OK"];
    [alert addButtonWithTitle:@"Show Logs"];
    if ([alert runModal] == NSAlertSecondButtonReturn) [[NSWorkspace sharedWorkspace] openURL:[NSURL fileURLWithPath:Config()[@"logs_directory"]]];
    [NSApp terminate:nil];
}
- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    if (self.busy) return;
    self.busy = YES;
    LogEvent(@"Junction.app launched");
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0), ^{
        NSDictionary *result = RunController(nil);
        dispatch_async(dispatch_get_main_queue(), ^{
            if (![result[@"ok"] boolValue]) { [self showFailure:result[@"error"]]; return; }
            NSString *edge = Config()[@"edge_path"];
            if (![[NSFileManager defaultManager] fileExistsAtPath:edge]) { [self showFailure:@"Microsoft Edge is missing from /Applications. The healthy Junction server is still running."]; return; }
            NSWorkspaceOpenConfiguration *options = [NSWorkspaceOpenConfiguration configuration];
            options.activates = YES;
            [[NSWorkspace sharedWorkspace] openURLs:@[[NSURL URLWithString:result[@"url"]]] withApplicationAtURL:[NSURL fileURLWithPath:edge] configuration:options completionHandler:^(NSRunningApplication *app, NSError *error) {
                dispatch_async(dispatch_get_main_queue(), ^{
                    if (error) { [self showFailure:[@"The server is ready, but Edge could not open: " stringByAppendingString:error.localizedDescription]]; return; }
                    LogEvent([NSString stringWithFormat:@"Edge accepted Junction URL after application health check; edge_pid=%d",app.processIdentifier]);
                    [NSApp terminate:nil];
                });
            }];
        });
    });
}
- (BOOL)applicationShouldHandleReopen:(NSApplication *)sender hasVisibleWindows:(BOOL)visible {
    // Finder/Dock coalesces repeated opens while startup is underway. Other app
    // instances are additionally serialized by the helper's cross-process lock.
    LogEvent(@"Repeated app open coalesced during startup");
    return NO;
}
@end

static int MakeIcon(NSString *directory) {
    [[NSFileManager defaultManager] createDirectoryAtPath:directory withIntermediateDirectories:YES attributes:nil error:nil];
    NSArray *entries = @[@[@16,@"icon_16x16.png"],@[@32,@"icon_16x16@2x.png"],@[@32,@"icon_32x32.png"],@[@64,@"icon_32x32@2x.png"],@[@128,@"icon_128x128.png"],@[@256,@"icon_128x128@2x.png"],@[@256,@"icon_256x256.png"],@[@512,@"icon_256x256@2x.png"],@[@512,@"icon_512x512.png"],@[@1024,@"icon_512x512@2x.png"]];
    for (NSArray *entry in entries) {
        NSInteger size = [entry[0] integerValue];
        NSBitmapImageRep *bitmap = [[NSBitmapImageRep alloc] initWithBitmapDataPlanes:NULL pixelsWide:size pixelsHigh:size bitsPerSample:8 samplesPerPixel:4 hasAlpha:YES isPlanar:NO colorSpaceName:NSDeviceRGBColorSpace bytesPerRow:0 bitsPerPixel:0];
        memset(bitmap.bitmapData, 0, bitmap.bytesPerRow*size);
        [NSGraphicsContext saveGraphicsState];
        [NSGraphicsContext setCurrentContext:[NSGraphicsContext graphicsContextWithBitmapImageRep:bitmap]];
        NSAffineTransform *transform = [NSAffineTransform transform];
        [transform scaleXBy:size/64.0 yBy:size/64.0]; [transform translateXBy:0 yBy:64]; [transform scaleXBy:1 yBy:-1]; [transform concat];
        // Exact geometry/colours from the existing favicon.svg; no new icon design.
        [[NSColor colorWithCalibratedRed:35/255.0 green:37/255.0 blue:38/255.0 alpha:1] setFill];
        [[NSBezierPath bezierPathWithRoundedRect:NSMakeRect(0,0,64,64) xRadius:17 yRadius:17] fill];
        [[NSColor colorWithCalibratedRed:189/255.0 green:205/255.0 blue:184/255.0 alpha:1] setFill];
        NSBezierPath *path = [NSBezierPath bezierPath];
        [path moveToPoint:NSMakePoint(36,23)]; [path lineToPoint:NSMakePoint(36,43)];
        [path curveToPoint:NSMakePoint(24,52) controlPoint1:NSMakePoint(36,51) controlPoint2:NSMakePoint(32,54)];
        [path lineToPoint:NSMakePoint(24,45)];
        [path curveToPoint:NSMakePoint(29,41) controlPoint1:NSMakePoint(28,46) controlPoint2:NSMakePoint(29,44)];
        [path lineToPoint:NSMakePoint(29,23)]; [path closePath]; [path fill];
        [[NSBezierPath bezierPathWithOvalInRect:NSMakeRect(29,10,8,8)] fill];
        [NSGraphicsContext restoreGraphicsState];
        NSData *png = [bitmap representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
        if (![png writeToFile:[directory stringByAppendingPathComponent:entry[1]] atomically:YES]) return 1;
    }
    return 0;
}
int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc==3 && strcmp(argv[1],"--make-icon")==0) return MakeIcon(@(argv[2]));
        if (argc==2 && strcmp(argv[1],"--stop")==0) {
            NSDictionary *result = RunController(@"--stop");
            NSData *data = [NSJSONSerialization dataWithJSONObject:result options:0 error:nil];
            fwrite(data.bytes,1,data.length,stdout); fputc('\n',stdout);
            return [result[@"ok"] boolValue] ? 0 : 1;
        }
        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        JunctionDelegate *delegate = [JunctionDelegate new];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
