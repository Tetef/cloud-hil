/* Cloudhil: system-call stubs for a firmware built on the bench host.
 * newlib (libc, libm) expects an operating system for files, the heap and exit; a bare
 * board has none. These weak defaults let libc and libm link. Define your own to override.
 * There is no heap: _sbrk fails, so malloc returns NULL. Output goes nowhere: use the UART. */
#include <errno.h>
#include <stddef.h>
#include <sys/stat.h>

#undef errno
extern int errno;

__attribute__((weak)) void *_sbrk(ptrdiff_t incr) { (void)incr; errno = ENOMEM; return (void *)-1; }
__attribute__((weak)) int _write(int fd, const char *buf, int len) { (void)fd; (void)buf; return len; }
__attribute__((weak)) int _read(int fd, char *buf, int len) { (void)fd; (void)buf; (void)len; return 0; }
__attribute__((weak)) int _close(int fd) { (void)fd; return -1; }
__attribute__((weak)) int _lseek(int fd, int offset, int whence) { (void)fd; (void)offset; (void)whence; return 0; }
__attribute__((weak)) int _fstat(int fd, struct stat *st) { (void)fd; st->st_mode = S_IFCHR; return 0; }
__attribute__((weak)) int _isatty(int fd) { (void)fd; return 1; }
__attribute__((weak)) int _kill(int pid, int sig) { (void)pid; (void)sig; errno = EINVAL; return -1; }
__attribute__((weak)) int _getpid(void) { return 1; }
__attribute__((weak)) void _exit(int code) { (void)code; for (;;) { } }
