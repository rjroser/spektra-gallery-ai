/* Spektra Gallery AI launcher: starts the bundled Python inside this same process. */
#include <fcntl.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <libgen.h>
int main(int argc, char **argv) {
    char raw[4096], exe[4096], mac[4096], p[4600]; uint32_t n = sizeof raw;
    if (_NSGetExecutablePath(raw, &n) || !realpath(raw, exe)) return 70;
    strcpy(mac, exe); *strrchr(mac, '/') = 0;
    const char *home = getenv("HOME"); if (!home) home = "/tmp";
    snprintf(p, sizeof p, "%s/Library/Logs", home); mkdir(p, 0755);
    snprintf(p, sizeof p, "%s/Library/Logs/SpektraGalleryAI.log", home);
    int fd = open(p, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0) { dup2(fd, 1); dup2(fd, 2); if (fd > 2) close(fd); }
    snprintf(p, sizeof p, "%s/../Resources/python", mac); setenv("PYTHONHOME", p, 1);
    unsetenv("PYTHONPATH"); unsetenv("PYTHONSTARTUP");
    setenv("PYTHONNOUSERSITE", "1", 1); setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
    setenv("PYTHONUTF8", "1", 1);
    /* compiled-code cache lives in the user's caches: nothing is ever written into the app */
    snprintf(p, sizeof p, "%s/Library/Caches/SpektraGalleryAI/numba", home); setenv("NUMBA_CACHE_DIR", p, 1);
    snprintf(p, sizeof p, "%s/Library/Caches/SpektraGalleryAI/matplotlib", home); setenv("MPLCONFIGDIR", p, 1);
    char py[4600], boot[4600];
    snprintf(py, sizeof py, "%s/python3.13", mac);
    snprintf(boot, sizeof boot, "%s/../Resources/app/boot.py", mac);
    char **a = calloc(argc + 5, sizeof *a); int k = 0;
    a[k++] = py; a[k++] = boot; a[k++] = "--window";
    for (int i = 1; i < argc; i++) if (strncmp(argv[i], "-psn", 4)) a[k++] = argv[i];
    execv(py, a); perror("execv"); return 71;
}
