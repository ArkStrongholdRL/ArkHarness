/* Main program of ArkHarness.app: runs the launcher from the app/ folder next to it.
 *
 * Python runs inside this process, so the Dock, the window and the privacy settings all say ArkHarness. The program
 * stays outside the bundle because it writes settings and logs next to its own files, which would break the signature. */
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
    char executable[PATH_MAX], root[PATH_MAX], path[PATH_MAX + 64], python[PATH_MAX + 64];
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
    unsetenv("ARK_HARNESS_CONFIG");
    unsetenv("PYTHONHOME");
    unsetenv("PYTHONPATH");
    snprintf(path, sizeof path, "%s/runtime/bin:/usr/bin:/bin:/usr/sbin:/sbin", root);
    setenv("PATH", path, 1);

    snprintf(path, sizeof path, "%s/runtime/lib/libpython3.12.dylib", root);
    void *library = dlopen(path, RTLD_NOW | RTLD_GLOBAL);
    int (*python_main)(int, char **) = library ? (int (*)(int, char **))dlsym(library, "Py_BytesMain") : NULL;
    if (!python_main) return fail("无法加载 Python。请按「使用说明.md」执行一次 xattr 命令，或重新解压安装包。");
    /* Workers start through sys.executable, which Python derives from this path. */
    snprintf(python, sizeof python, "%s/runtime/bin/python3.12", root);
    char *args[] = {python, "-B", "-X", "utf8", "-m", "tools.launcher_app", smoke ? "--smoke" : NULL, NULL};
    return python_main(smoke ? 7 : 6, args) ? fail("ArkHarness 启动失败，详情见 app/logs/startup.log。") : 0;
}
