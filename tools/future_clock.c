/* The wall clock moved ahead by SIZEUP_CLOCK_SHIFT seconds, for tools/future_clock.py: preloaded into a test run
 * (LD_PRELOAD on Linux, DYLD_INSERT_LIBRARIES on macOS), so Python, SQLite and child processes all read the same
 * future clock. Without the variable the shift is 0. Monotonic and CPU clocks are never touched. File times move
 * with it (a file just written is "now"), and times set on a file are moved back before they are stored. */
#define _GNU_SOURCE
#include <fcntl.h>
#include <stddef.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

static time_t shift(void) {
    static time_t value;
    static int known;
    if (!known) {
        const char *s = getenv("SIZEUP_CLOCK_SHIFT");
        value = s ? (time_t)strtoll(s, NULL, 10) : 0;
        known = 1;
    }
    return value;
}

static struct timespec stored(struct timespec t) {       /* a time a program sets on a file */
    if (t.tv_nsec != UTIME_NOW && t.tv_nsec != UTIME_OMIT) t.tv_sec -= shift();
    return t;
}

#ifdef __APPLE__
#define ATIME st_atimespec
#define MTIME st_mtimespec
#define CTIME st_ctimespec
#define NAME(f) my_##f
#define INTERPOSE(f) __attribute__((used)) static struct { const void *a, *b; } interpose_##f \
    __attribute__((section("__DATA,__interpose"))) = { (const void *)my_##f, (const void *)f };
#else
#include <sys/syscall.h>
#define ATIME st_atim
#define MTIME st_mtim
#define CTIME st_ctim
#define NAME(f) f
#endif

static int moved(int rc, struct stat *st) {
    if (rc == 0) {
        st->ATIME.tv_sec += shift();
        st->MTIME.tv_sec += shift();
        st->CTIME.tv_sec += shift();
    }
    return rc;
}

#ifdef __APPLE__
/* inside the interposing library a call by the real name reaches the real function */
#define REAL_CLOCK(id, ts) clock_gettime(id, ts)
#else
#define REAL_CLOCK(id, ts) ((int)syscall(SYS_clock_gettime, id, ts))
#endif

int NAME(clock_gettime)(clockid_t id, struct timespec *ts) {
    int rc = REAL_CLOCK(id, ts);
    if (rc == 0 && (id == CLOCK_REALTIME
#ifdef CLOCK_REALTIME_COARSE
                    || id == CLOCK_REALTIME_COARSE
#endif
                    ))
        ts->tv_sec += shift();
    return rc;
}

time_t NAME(time)(time_t *out) {
    struct timespec ts;
    REAL_CLOCK(CLOCK_REALTIME, &ts);
    time_t now = ts.tv_sec + shift();
    if (out) *out = now;
    return now;
}

int NAME(gettimeofday)(struct timeval *tv, void *tz) {
    struct timespec ts;
    (void)tz;
    REAL_CLOCK(CLOCK_REALTIME, &ts);
    if (tv) {
        tv->tv_sec = ts.tv_sec + shift();
        tv->tv_usec = (int)(ts.tv_nsec / 1000);
    }
    return 0;
}

int NAME(timespec_get)(struct timespec *ts, int base) {
    if (base != TIME_UTC) return 0;
    REAL_CLOCK(CLOCK_REALTIME, ts);
    ts->tv_sec += shift();
    return base;
}

#ifdef __APPLE__
uint64_t my_clock_gettime_nsec_np(clockid_t id) {
    uint64_t ns = clock_gettime_nsec_np(id);
    return id == CLOCK_REALTIME && ns ? ns + (uint64_t)shift() * 1000000000ull : ns;
}

int my_stat(const char *p, struct stat *st) { return moved(stat(p, st), st); }
int my_lstat(const char *p, struct stat *st) { return moved(lstat(p, st), st); }
int my_fstat(int fd, struct stat *st) { return moved(fstat(fd, st), st); }
int my_fstatat(int fd, const char *p, struct stat *st, int flags) { return moved(fstatat(fd, p, st, flags), st); }

int my_utimensat(int fd, const char *p, const struct timespec t[2], int flags) {
    if (!t) return utimensat(fd, p, t, flags);
    struct timespec s[2] = { stored(t[0]), stored(t[1]) };
    return utimensat(fd, p, s, flags);
}

int my_futimens(int fd, const struct timespec t[2]) {
    if (!t) return futimens(fd, t);
    struct timespec s[2] = { stored(t[0]), stored(t[1]) };
    return futimens(fd, s);
}

int my_utimes(const char *p, const struct timeval t[2]) {
    if (!t) return utimes(p, t);
    struct timeval s[2] = { t[0], t[1] };
    s[0].tv_sec -= shift();
    s[1].tv_sec -= shift();
    return utimes(p, s);
}

INTERPOSE(clock_gettime)
INTERPOSE(clock_gettime_nsec_np)
INTERPOSE(time)
INTERPOSE(gettimeofday)
INTERPOSE(timespec_get)
INTERPOSE(stat)
INTERPOSE(lstat)
INTERPOSE(fstat)
INTERPOSE(fstatat)
INTERPOSE(utimensat)
INTERPOSE(futimens)
INTERPOSE(utimes)
#else
/* 64-bit Linux: struct stat and struct stat64 are the same, and the kernel's newfstatat fills either */
static int stat_at(int fd, const char *p, void *st, int flags) {
    return moved((int)syscall(SYS_newfstatat, fd, p, st, flags), (struct stat *)st);
}

int stat(const char *p, struct stat *st) { return stat_at(AT_FDCWD, p, st, 0); }
int lstat(const char *p, struct stat *st) { return stat_at(AT_FDCWD, p, st, AT_SYMLINK_NOFOLLOW); }
int fstat(int fd, struct stat *st) { return stat_at(fd, "", st, AT_EMPTY_PATH); }
int fstatat(int fd, const char *p, struct stat *st, int flags) { return stat_at(fd, p, st, flags); }
int stat64(const char *p, struct stat64 *st) { return stat_at(AT_FDCWD, p, st, 0); }
int lstat64(const char *p, struct stat64 *st) { return stat_at(AT_FDCWD, p, st, AT_SYMLINK_NOFOLLOW); }
int fstat64(int fd, struct stat64 *st) { return stat_at(fd, "", st, AT_EMPTY_PATH); }
int fstatat64(int fd, const char *p, struct stat64 *st, int flags) { return stat_at(fd, p, st, flags); }

int statx(int fd, const char *p, int flags, unsigned int mask, struct statx *st) {
    int rc = (int)syscall(SYS_statx, fd, p, flags, mask, st);
    if (rc == 0) {
        st->stx_atime.tv_sec += shift();
        st->stx_btime.tv_sec += shift();
        st->stx_ctime.tv_sec += shift();
        st->stx_mtime.tv_sec += shift();
    }
    return rc;
}

/* (futimens is utimensat with no path, which glibc's own declaration forbids: so both come here) */
static int set_times(int fd, const char *p, const struct timespec t[2], int flags) {
    if (!t) return (int)syscall(SYS_utimensat, fd, p, t, flags);
    struct timespec s[2] = { stored(t[0]), stored(t[1]) };
    return (int)syscall(SYS_utimensat, fd, p, s, flags);
}

int utimensat(int fd, const char *p, const struct timespec t[2], int flags) { return set_times(fd, p, t, flags); }
int futimens(int fd, const struct timespec t[2]) { return set_times(fd, NULL, t, 0); }

static int utime_at(const char *p, const struct timeval t[2], int flags) {
    if (!t) return utimensat(AT_FDCWD, p, NULL, flags);
    struct timespec s[2] = { { t[0].tv_sec, t[0].tv_usec * 1000 }, { t[1].tv_sec, t[1].tv_usec * 1000 } };
    return utimensat(AT_FDCWD, p, s, flags);
}

int utimes(const char *p, const struct timeval t[2]) { return utime_at(p, t, 0); }
int lutimes(const char *p, const struct timeval t[2]) { return utime_at(p, t, AT_SYMLINK_NOFOLLOW); }
#endif
