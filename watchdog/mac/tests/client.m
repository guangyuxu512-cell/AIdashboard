#import <AppKit/AppKit.h>
int main(void) {
    @autoreleasepool {
        NSApplication *a = NSApplication.sharedApplication;
        [a setActivationPolicy:NSApplicationActivationPolicyProhibited];
        [a run];
    }
    return 0;
}
