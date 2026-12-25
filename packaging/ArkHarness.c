/* Main program of ArkHarness.app: runs the desktop shell (ui/src-tauri) from the app/ folder next to it.
 *
 * macOS ties privacy permissions to the signature of the bundle. The shell stays outside as a library, so a new version
 * of it leaves the bundle, and with it the granted permissions, unchanged. */
#include <CoreFoundation/CoreFoundation.h>
#include <dlfcn.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int smoke;

static int fail(const char *text) {
    fprintf(stderr, "%s\n", text);
    if (!smoke) {
        CFStringRef body = CFStringCreateWithCString(NULL, text, kCFStringEncodingUTF8);
        CFUserNotificationDisplayAlert(0, kCFUserNotificationStopAlertLevel, NULL, NULL, NULL, CFSTR("ArkHarness"),
                                       body, NULL, NULL, NULL, NULL);
    }
    return 1;
}

int main(int argc, char **argv) {
    char executable[PATH_MAX], root[PATH_MAX], path[PATH_MAX + 64];
    uint32_t size = sizeof executable;
    smoke = argc > 1 && strcmp(argv[1], "--smoke") == 0;
    if (_NSGetExecutablePath(executable, &size) || !realpath(executable, root)) return fail("无法确定 ArkHarness 的位置。");
    for (int i = 0; i < 4; i++) *strrchr(root, '/') = 0; /* ArkHarness.app/Contents/MacOS/ArkHarness */
    strlcat(root, "/app", sizeof root);
    /* macOS runs a downloaded app from a random read-only path until its quarantine mark is removed. */
    if (chdir(root))
        return fail("找不到程序文件。请保持 ArkHarness.app 和 app 文件夹在一起，并按「使用说明.md」执行一次 xattr 命令。");
    mkdir("logs", 0755);
    if (!smoke && !isatty(STDERR_FILENO)) {
        freopen("logs/startup.log", "w", stderr);
        dup2(STDERR_FILENO, STDOUT_FILENO);
    }
    snprintf(path, sizeof path, "%s/libarkharness.dylib", root);
    void *library = dlopen(path, RTLD_NOW);
    int (*shell)(void) = library ? (int (*)(void))dlsym(library, "arkharness_main") : NULL;
    if (!shell) return fail("无法加载程序。请按「使用说明.md」执行一次 xattr 命令，或重新解压安装包。");
    return shell() ? fail("ArkHarness 启动失败，详情见 app/logs/startup.log。") : 0;
}
