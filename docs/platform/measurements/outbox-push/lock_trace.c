/* Every take, drop and wait of CPython 3.12's interpreter lock, with its thread and time (`push_parts.py`).

The interpreter signals one condition whenever it dropped the lock (`gil->cond`) and another whenever it took it
(`gil->switch_cond`), both while it holds the lock's mutex, so the order of the events is the order of the lock. This
library stands before the C library (LD_PRELOAD), notes those calls and passes every call on. It changes no waiting time
and no order; it costs two clock reads per event.

    gcc -O2 -shared -fPIC -I/usr/include/python3.12 -o lock_trace.so lock_trace.c -ldl -lpthread
*/
#define _GNU_SOURCE
#define Py_BUILD_CORE 1
#include <Python.h>
#include <internal/pycore_interp.h>
#include <dlfcn.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

enum { TOOK = 1, DROPPED = 2, WAITS = 3, LEAVES = 4, LEFT = 5 };
/* WAITS: the thread begins to wait for the lock. LEAVES to LEFT: it was asked to drop the lock, did, and waits until
   another thread took it. */

struct event {
    int64_t ns, cpu_ns; /* CLOCK_MONOTONIC (Python's perf_counter); the thread's CPU time, for TOOK and DROPPED */
    int32_t thread, kind;
};

#define MOST 12000000L
static struct event *events;
static atomic_long count;
static atomic_int on;
static pthread_cond_t *dropped, *taken;
static __thread int32_t me;
static __thread int waiting;

static int (*real_signal)(pthread_cond_t *);
static int (*real_wait)(pthread_cond_t *, pthread_mutex_t *);
static int (*real_timedwait)(pthread_cond_t *, pthread_mutex_t *, const struct timespec *);

static void *real(const char *name) {
    void *found = dlvsym(RTLD_NEXT, name, "GLIBC_2.3.2"); /* x86-64 keeps an older form under the plain name */
    return found ? found : dlsym(RTLD_NEXT, name);
}

__attribute__((constructor)) static void find(void) {
    real_signal = real("pthread_cond_signal");
    real_wait = real("pthread_cond_wait");
    real_timedwait = real("pthread_cond_timedwait");
}

static int64_t now(clockid_t clock) {
    struct timespec at;
    clock_gettime(clock, &at);
    return at.tv_sec * 1000000000LL + at.tv_nsec;
}

static void note(int kind) {
    long at = atomic_fetch_add_explicit(&count, 1, memory_order_relaxed);
    if (at >= MOST) return;
    if (!me) me = (int32_t)syscall(SYS_gettid);
    events[at].cpu_ns = kind <= DROPPED ? now(CLOCK_THREAD_CPUTIME_ID) : 0;
    events[at].thread = me;
    events[at].kind = kind;
    events[at].ns = now(CLOCK_MONOTONIC);
}

int pthread_cond_signal(pthread_cond_t *cond) {
    if (!real_signal) find();
    if (atomic_load_explicit(&on, memory_order_relaxed)) {
        if (cond == dropped) note(DROPPED);
        else if (cond == taken) {
            waiting = 0;
            note(TOOK);
        }
    }
    return real_signal(cond);
}

int pthread_cond_timedwait(pthread_cond_t *cond, pthread_mutex_t *mutex, const struct timespec *until) {
    if (!real_timedwait) find();
    if (cond == dropped && !waiting && atomic_load_explicit(&on, memory_order_relaxed)) {
        waiting = 1;
        note(WAITS);
    }
    return real_timedwait(cond, mutex, until);
}

int pthread_cond_wait(pthread_cond_t *cond, pthread_mutex_t *mutex) {
    if (!real_wait) find();
    int noted = cond == taken && atomic_load_explicit(&on, memory_order_relaxed);
    if (noted) note(LEAVES);
    int found = real_wait(cond, mutex);
    if (noted) note(LEFT);
    return found;
}

/* Called through `ctypes.PyDLL`, so with the lock held: 0, or -1 without memory. */
int lock_trace_start(void) {
    struct _gil_runtime_state *lock = PyInterpreterState_Main()->ceval.gil;
    if (!events) {
        events = mmap(NULL, MOST * sizeof *events, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE,
                      -1, 0);
        if (events == MAP_FAILED) {
            events = NULL;
            return -1;
        }
    }
    atomic_store(&count, 0);
    dropped = &lock->cond;
    taken = &lock->switch_cond;
    atomic_store(&on, 1);
    return 0;
}

void lock_trace_stop(void) { atomic_store(&on, 0); }

/* The events so far, or -1 when the file cannot be written; more than MOST were not kept. */
long lock_trace_write(const char *path) {
    long found = atomic_load(&count), kept = found < MOST ? found : MOST;
    FILE *file = fopen(path, "wb");
    if (!file) return -1;
    size_t written = fwrite(events, sizeof *events, kept, file);
    return fclose(file) || written != (size_t)kept ? -1 : found;
}
