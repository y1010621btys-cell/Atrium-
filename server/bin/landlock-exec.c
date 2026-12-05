/*
 * landlock-exec — run a command inside a Linux Landlock filesystem sandbox.
 *
 *   landlock-exec (--ro PATH | --rw PATH)... -- COMMAND [ARG...]
 *
 * Everything not listed is unreachable for the command and all its children:
 *   --ro PATH   read files, list directories, execute (beneath PATH)
 *   --rw PATH   everything the kernel's Landlock ABI lets us restrict (beneath PATH)
 * The restriction cannot be lifted afterwards (PR_SET_NO_NEW_PRIVS + landlock_restrict_self).
 * Paths that don't exist are an error (the caller is expected to only pass existing paths).
 * Uses the newest Landlock ABI the running kernel supports (1..5); refuses to run without Landlock.
 *
 * Build:  cc -O2 -Wall -Wextra -o landlock-exec landlock-exec.c
 * License: see the repository's LICENSE.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/landlock.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#ifndef LANDLOCK_ACCESS_FS_REFER
#define LANDLOCK_ACCESS_FS_REFER (1ULL << 13)
#endif
#ifndef LANDLOCK_ACCESS_FS_TRUNCATE
#define LANDLOCK_ACCESS_FS_TRUNCATE (1ULL << 14)
#endif
#ifndef LANDLOCK_ACCESS_FS_IOCTL_DEV
#define LANDLOCK_ACCESS_FS_IOCTL_DEV (1ULL << 15)
#endif

static void die(const char *what, const char *detail) {
    fprintf(stderr, "landlock-exec: %s: %s\n", what, detail);
    exit(126);
}

static int ll_create(const struct landlock_ruleset_attr *a, size_t s, uint32_t f) {
    return (int)syscall(__NR_landlock_create_ruleset, a, s, f);
}
static int ll_add(int fd, enum landlock_rule_type t, const void *attr, uint32_t f) {
    return (int)syscall(__NR_landlock_add_rule, fd, t, attr, f);
}
static int ll_restrict(int fd, uint32_t f) {
    return (int)syscall(__NR_landlock_restrict_self, fd, f);
}

/* Rights that only make sense on directories (the kernel rejects them on a file rule). */
#define DIR_ONLY (LANDLOCK_ACCESS_FS_READ_DIR | LANDLOCK_ACCESS_FS_REMOVE_DIR | LANDLOCK_ACCESS_FS_REMOVE_FILE | \
                  LANDLOCK_ACCESS_FS_MAKE_CHAR | LANDLOCK_ACCESS_FS_MAKE_DIR | LANDLOCK_ACCESS_FS_MAKE_REG | \
                  LANDLOCK_ACCESS_FS_MAKE_SOCK | LANDLOCK_ACCESS_FS_MAKE_FIFO | LANDLOCK_ACCESS_FS_MAKE_BLOCK | \
                  LANDLOCK_ACCESS_FS_MAKE_SYM | LANDLOCK_ACCESS_FS_REFER)

static void usage(void) {
    fprintf(stderr, "usage: landlock-exec (--ro PATH|--rw PATH)... -- COMMAND [ARG...]\n");
    exit(2);
}

int main(int argc, char **argv) {
    int abi = ll_create(NULL, 0, LANDLOCK_CREATE_RULESET_VERSION);
    if (abi < 1) die("Landlock unavailable", strerror(errno));

    uint64_t handled = LANDLOCK_ACCESS_FS_EXECUTE | LANDLOCK_ACCESS_FS_WRITE_FILE | LANDLOCK_ACCESS_FS_READ_FILE |
                       LANDLOCK_ACCESS_FS_READ_DIR | LANDLOCK_ACCESS_FS_REMOVE_DIR | LANDLOCK_ACCESS_FS_REMOVE_FILE |
                       LANDLOCK_ACCESS_FS_MAKE_CHAR | LANDLOCK_ACCESS_FS_MAKE_DIR | LANDLOCK_ACCESS_FS_MAKE_REG |
                       LANDLOCK_ACCESS_FS_MAKE_SOCK | LANDLOCK_ACCESS_FS_MAKE_FIFO | LANDLOCK_ACCESS_FS_MAKE_BLOCK |
                       LANDLOCK_ACCESS_FS_MAKE_SYM;
    if (abi >= 2) handled |= LANDLOCK_ACCESS_FS_REFER;
    if (abi >= 3) handled |= LANDLOCK_ACCESS_FS_TRUNCATE;
    if (abi >= 5) handled |= LANDLOCK_ACCESS_FS_IOCTL_DEV;
    const uint64_t ro = LANDLOCK_ACCESS_FS_EXECUTE | LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_READ_DIR;

    struct landlock_ruleset_attr attr = { .handled_access_fs = handled };
    int rs = ll_create(&attr, sizeof(attr), 0);
    if (rs < 0) die("create ruleset", strerror(errno));

    int i = 1;
    for (; i < argc; i++) {
        if (strcmp(argv[i], "--") == 0) { i++; break; }
        int rw;
        if (strcmp(argv[i], "--ro") == 0) rw = 0;
        else if (strcmp(argv[i], "--rw") == 0) rw = 1;
        else usage();
        if (++i >= argc) usage();
        const char *path = argv[i];
        int fd = open(path, O_PATH | O_CLOEXEC);
        if (fd < 0) die(path, strerror(errno));
        struct stat st;
        if (fstat(fd, &st) < 0) die(path, strerror(errno));
        uint64_t allowed = (rw ? handled : ro) & handled;
        if (!S_ISDIR(st.st_mode)) allowed &= ~(uint64_t)DIR_ONLY;
        struct landlock_path_beneath_attr pb = { .allowed_access = allowed, .parent_fd = fd };
        if (ll_add(rs, LANDLOCK_RULE_PATH_BENEATH, &pb, 0) < 0) die(path, strerror(errno));
        close(fd);
    }
    if (i >= argc) usage();

    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) < 0) die("PR_SET_NO_NEW_PRIVS", strerror(errno));
    if (ll_restrict(rs, 0) < 0) die("restrict self", strerror(errno));
    close(rs);
    execvp(argv[i], &argv[i]);
    die("exec", strerror(errno));
    return 126;
}
