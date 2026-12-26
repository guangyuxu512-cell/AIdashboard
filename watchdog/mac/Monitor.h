#include <sys/event.h>
#include <sys/wait.h>
#include <unistd.h>

// NSWorkspace tells us that an app is gone. Darwin also tells us *how* it exited,
// including for an existing same-user instance first opened in Finder.
static inline int observe_exit(pid_t pid) {
    int fd = kqueue();
    if (fd == -1) return -1;
    struct kevent e;
    EV_SET(&e, pid, EVFILT_PROC, EV_ADD | EV_ONESHOT, NOTE_EXIT | NOTE_EXITSTATUS, 0, NULL);
    if (kevent(fd, &e, 1, NULL, 0, NULL) == 0) return fd;
    close(fd);
    return -1;
}

static inline int exit_reason(int fd) {
    struct kevent e;
    struct timespec now = {0, 0};
    if (kevent(fd, NULL, 0, &e, 1, &now) != 1 || (e.flags & EV_ERROR)
            || !(e.fflags & NOTE_EXITSTATUS)) return -999;
    int status = e.data & 0xffff;
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return -WTERMSIG(status);
    return -999;
}
