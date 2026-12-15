/*
 * gpio-virtio: a virtio GPIO driver for QNX 8.0 that serves the Raspberry Pi GPIO resource manager's message interface
 * at /dev/gpio/msg, so programs written for the Pi's rpi_gpio (QNX's samples, through their common/rpi_gpio library)
 * run unchanged in a guest whose GPIO lines are a virtio GPIO device (device 41).
 *
 *   gpio-virtio [-i index] [-t timeout_ms] [-v]
 *
 * Messages (<sys/rpi_gpio.h>: _IO_MSG with mgrid RPI_GPIO_IOMGR):
 *   SET_SELECT, GET_SELECT   SET_DIRECTION / GET_DIRECTION (input or output; the ALT functions have no virtio form)
 *   WRITE, READ              SET_VALUE / GET_VALUE
 *   PUD                      kept: virtio GPIO has no pull configuration; the line's idle level is the circuit's
 *   ADD_EVENT                SET_IRQ_TYPE, then one buffer on the event queue for that line; each interrupt the device
 *                            returns is delivered to the clients whose detect mask matches, with MsgDeliverEvent()
 *   PWM_SETUP, PWM_DUTY      refused with ENOTSUP: virtio GPIO carries levels, not PWM
 *
 * Threads: the resource manager's own (one), and one that takes interrupts from the event queue. The request queue is
 * used by both, under one mutex; the event queue under another.
 */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <sys/dispatch.h>
#include <sys/iofunc.h>
#include <sys/iomgr.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>
#include <sys/procmgr.h>

#include "pb_gpio.h"
#include "pb_vpci.h"

/* The message interface of <sys/rpi_gpio.h>, as QNX's samples send it. */
#define RPI_GPIO_IOMGR (_IOMGR_PRIVATE_BASE + 35)
enum { RPI_SET_SELECT, RPI_GET_SELECT, RPI_WRITE, RPI_READ, RPI_ADD_EVENT, RPI_PWM_SETUP, RPI_PWM_DUTY, RPI_PUD };
typedef struct {
    struct _io_msg hdr;
    unsigned gpio;
    unsigned value;
} rpi_gpio_msg_t;
typedef struct {
    struct _io_msg hdr;
    unsigned gpio;
    unsigned detect;
    struct sigevent event;
    unsigned match;
    unsigned reserved;
} rpi_gpio_event_t;

#define MAX_LINES   64u
#define MAX_CLIENTS 32u
#define ARENA_LEN   4096u
#define SLOT0       0u      /* request at 0, response at 16 */
#define SLOT_EVENTS 64u     /* line g: request at 64 + 8g, response at 64 + 8g + 4 */

struct client {
    int used;
    int rcvid;
    RESMGR_OCB_T *ocb;
    unsigned gpio;
    unsigned detect;
    struct sigevent event;
};

static struct pb_vpci g_v;
static unsigned g_ngpio;
static int g_has_irq;
static uint64_t g_timeout_ns = 1000000000ull;
static int g_verbose;
static pthread_mutex_t g_q0 = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t g_q1 = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t g_clients_lock = PTHREAD_MUTEX_INITIALIZER;
static struct client g_clients[MAX_CLIENTS];
static unsigned g_pud[MAX_LINES];
static int g_irq_type[MAX_LINES];       /* the type set on the device, PB_GPIO_IRQ_NONE when none */
static int g_posted[MAX_LINES];         /* a buffer for this line is with the device */
static uint16_t g_head[MAX_LINES];
static unsigned g_resets_seen;
static unsigned long g_delivered;

static void say(int level, const char *fmt, ...)
{
    if (level > g_verbose) {
        return;
    }
    va_list ap;
    va_start(ap, fmt);
    fprintf(stderr, "gpio-virtio: ");
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
}

/* One request on the request queue. 0 with *value set, EIO for a device error status, or the transport's errno. */
static int request(uint16_t type, uint16_t gpio, uint32_t value, uint8_t *out)
{
    pthread_mutex_lock(&g_q0);
    uint8_t *a = g_v.arena + SLOT0;
    pb_gpio_request(a, type, gpio, value);
    a[16] = PB_GPIO_STATUS_ERR;
    a[17] = 0;
    struct pb_buf o = { g_v.arena_addr + SLOT0, PB_GPIO_REQ_LEN };
    struct pb_buf i = { g_v.arena_addr + SLOT0 + 16u, PB_GPIO_RESP_LEN };
    uint16_t head;
    uint32_t used = 0;
    int rc = pb_vq_add(&g_v.vq, &o, 1, &i, 1, &head) == 0 ? pb_vpci_run(&g_v, &head, 1, &used, g_timeout_ns) : EIO;
    if (rc == EOK && (used < 1u || a[16] != PB_GPIO_STATUS_OK)) {
        rc = EIO;
    }
    if (rc == EOK && out != NULL) {
        *out = a[17];
    }
    pthread_mutex_unlock(&g_q0);
    if (rc != EOK) {
        say(1, "request %u for GPIO%u: %s", type, gpio, strerror(rc));
    }
    return rc;
}

/* Give the device this line's event buffer, if it has none. Caller holds g_q1. */
static int post_event_buffer(unsigned g)
{
    if (g_posted[g] || g_irq_type[g] == (int)PB_GPIO_IRQ_NONE) {
        return EOK;
    }
    uint8_t *slot = g_v.arena + SLOT_EVENTS + 8u * g;
    slot[0] = (uint8_t)g;
    slot[1] = (uint8_t)(g >> 8);
    slot[4] = PB_GPIO_IRQ_INVALID;
    struct pb_buf o = { g_v.arena_addr + SLOT_EVENTS + 8u * g, 2 };
    struct pb_buf i = { g_v.arena_addr + SLOT_EVENTS + 8u * g + 4u, 1 };
    if (pb_vpci_post(&g_v, 1, &o, 1, &i, 1, &g_head[g]) != 0) {
        return EIO;
    }
    g_posted[g] = 1;
    return EOK;
}

/* The union of the detect masks the clients still want on line g, then that line's interrupt type on the device. */
static int update_line(unsigned g)
{
    unsigned want = 0;
    pthread_mutex_lock(&g_clients_lock);
    for (unsigned c = 0; c < MAX_CLIENTS; c++) {
        if (g_clients[c].used && g_clients[c].gpio == g) {
            want |= g_clients[c].detect;
        }
    }
    pthread_mutex_unlock(&g_clients_lock);
    int type = want ? pb_gpio_irq_type(want) : (int)PB_GPIO_IRQ_NONE;
    if (type < 0) {
        return EINVAL;
    }
    pthread_mutex_lock(&g_q1);
    int rc = EOK;
    if (type != g_irq_type[g]) {
        rc = request(PB_GPIO_MSG_SET_IRQ_TYPE, (uint16_t)g, (uint32_t)type, NULL);
        if (rc == EOK) {
            g_irq_type[g] = type;
            if (type == (int)PB_GPIO_IRQ_NONE) {
                g_posted[g] = 0;  /* the device returns the buffer as INVALID; the event thread drops it */
            }
        }
    }
    if (rc == EOK) {
        rc = post_event_buffer(g);
    }
    pthread_mutex_unlock(&g_q1);
    return rc;
}

static void drop_clients(RESMGR_OCB_T *ocb, int rcvid_gone)
{
    unsigned lines[MAX_CLIENTS];
    unsigned n = 0;
    pthread_mutex_lock(&g_clients_lock);
    for (unsigned c = 0; c < MAX_CLIENTS; c++) {
        struct client *cl = &g_clients[c];
        if (cl->used && ((ocb != NULL && cl->ocb == ocb) || (rcvid_gone && cl->rcvid == rcvid_gone))) {
            cl->used = 0;
            lines[n++] = cl->gpio;
        }
    }
    pthread_mutex_unlock(&g_clients_lock);
    for (unsigned k = 0; k < n; k++) {
        (void)update_line(lines[k]);
    }
}

/* An interrupt on line g came back VALID: read the level once, then deliver to each client that wants this edge. */
static void deliver(unsigned g)
{
    uint8_t level = 0;
    int type = g_irq_type[g];
    if (type == (int)PB_GPIO_IRQ_EDGE_BOTH) {
        (void)request(PB_GPIO_MSG_GET_VALUE, (uint16_t)g, 0, &level);
    }
    int gone[MAX_CLIENTS];
    unsigned ngone = 0;
    pthread_mutex_lock(&g_clients_lock);
    for (unsigned c = 0; c < MAX_CLIENTS; c++) {
        struct client *cl = &g_clients[c];
        if (!cl->used || cl->gpio != g || !pb_gpio_client_wants(cl->detect, (unsigned)type, level)) {
            continue;
        }
        if (MsgDeliverEvent(cl->rcvid, &cl->event) == -1) {
            say(1, "GPIO%u: client gone (%s)", g, strerror(errno));
            gone[ngone++] = cl->rcvid;
        } else {
            g_delivered++;
        }
    }
    pthread_mutex_unlock(&g_clients_lock);
    for (unsigned k = 0; k < ngone; k++) {
        drop_clients(NULL, gone[k]);
    }
}

static void *event_loop(void *arg)
{
    (void)arg;
    for (;;) {
        unsigned seen = pb_vpci_irq_seen(&g_v);
        unsigned fired[MAX_LINES];
        unsigned nfired = 0;
        pthread_mutex_lock(&g_q1);
        if (g_v.resets != g_resets_seen) {
            /* the device was reset after a request timed out: its interrupt types and our buffers are gone */
            g_resets_seen = g_v.resets;
            for (unsigned g = 0; g < g_ngpio; g++) {
                g_posted[g] = 0;
                if (g_irq_type[g] != (int)PB_GPIO_IRQ_NONE) {
                    int t = g_irq_type[g];
                    g_irq_type[g] = (int)PB_GPIO_IRQ_NONE;
                    if (request(PB_GPIO_MSG_SET_IRQ_TYPE, (uint16_t)g, (uint32_t)t, NULL) == EOK) {
                        g_irq_type[g] = t;
                        (void)post_event_buffer(g);
                    }
                }
            }
        }
        uint16_t head;
        uint32_t len;
        int r;
        while ((r = pb_vpci_take(&g_v, 1, &head, &len)) > 0) {
            for (unsigned g = 0; g < g_ngpio; g++) {
                if (g_posted[g] && g_head[g] == head) {
                    g_posted[g] = 0;
                    if (len >= 1u && g_v.arena[SLOT_EVENTS + 8u * g + 4u] == PB_GPIO_IRQ_VALID) {
                        fired[nfired++] = g;
                    }
                    break;
                }
            }
        }
        pthread_mutex_unlock(&g_q1);
        for (unsigned k = 0; k < nfired; k++) {
            deliver(fired[k]);
            pthread_mutex_lock(&g_q1);
            (void)post_event_buffer(fired[k]);  /* unmask: the next interrupt on this line may come */
            pthread_mutex_unlock(&g_q1);
        }
        if (r < 0) {
            say(0, "event queue: the device returned a buffer that was not in flight");
        }
        pb_vpci_wait(&g_v, seen, 50000000ull);
    }
    return NULL;
}

static int io_msg(resmgr_context_t *ctp, io_msg_t *msg, RESMGR_OCB_T *ocb)
{
    (void)msg;
    union {
        struct _io_msg hdr;
        rpi_gpio_msg_t m;
        rpi_gpio_event_t e;
    } u;
    memset(&u, 0, sizeof(u));
    ssize_t got = MsgRead(ctp->rcvid, &u, sizeof(u), 0);
    if (got < (ssize_t)sizeof(struct _io_msg) || u.hdr.mgrid != RPI_GPIO_IOMGR) {
        return ENOSYS;
    }
    unsigned sub = u.hdr.subtype;
    if (sub == RPI_PWM_SETUP || sub == RPI_PWM_DUTY) {
        return ENOTSUP;
    }
    if (got < (ssize_t)sizeof(rpi_gpio_msg_t) || u.m.gpio >= g_ngpio) {
        return EINVAL;
    }
    unsigned g = u.m.gpio;
    uint8_t v = 0;
    int rc;
    switch (sub) {
    case RPI_SET_SELECT: {
        int dir = pb_gpio_direction(u.m.value);
        if (dir < 0) {
            return ENOTSUP;
        }
        return request(PB_GPIO_MSG_SET_DIRECTION, (uint16_t)g, (uint32_t)dir, NULL);
    }
    case RPI_GET_SELECT:
        rc = request(PB_GPIO_MSG_GET_DIRECTION, (uint16_t)g, 0, &v);
        if (rc != EOK) {
            return rc;
        }
        u.m.value = pb_gpio_function(v);
        MsgReply(ctp->rcvid, EOK, &u.m, sizeof(u.m));
        return _RESMGR_NOREPLY;
    case RPI_WRITE:
        return request(PB_GPIO_MSG_SET_VALUE, (uint16_t)g, u.m.value ? 1u : 0u, NULL);
    case RPI_READ:
        rc = request(PB_GPIO_MSG_GET_VALUE, (uint16_t)g, 0, &v);
        if (rc != EOK) {
            return rc;
        }
        u.m.value = v ? 1u : 0u;
        MsgReply(ctp->rcvid, EOK, &u.m, sizeof(u.m));
        return _RESMGR_NOREPLY;
    case RPI_PUD:
        g_pud[g] = u.m.value;
        return EOK;
    case RPI_ADD_EVENT: {
        if (got < (ssize_t)sizeof(rpi_gpio_event_t)) {
            return EINVAL;
        }
        if (!g_has_irq) {
            return ENOTSUP;
        }
        if (pb_gpio_irq_type(u.e.detect) < 0) {
            return EINVAL;
        }
        pthread_mutex_lock(&g_clients_lock);
        struct client *slot = NULL;
        for (unsigned c = 0; c < MAX_CLIENTS && slot == NULL; c++) {
            if (!g_clients[c].used) {
                slot = &g_clients[c];
            }
        }
        if (slot != NULL) {
            *slot = (struct client){ .used = 1, .rcvid = ctp->rcvid, .ocb = ocb, .gpio = g, .detect = u.e.detect,
                                     .event = u.e.event };
        }
        pthread_mutex_unlock(&g_clients_lock);
        if (slot == NULL) {
            return EAGAIN;
        }
        rc = update_line(g);
        if (rc != EOK) {
            slot->used = 0;
        }
        say(2, "GPIO%u: event for detect %#x: %s", g, u.e.detect, strerror(rc));
        return rc;
    }
    default:
        return ENOSYS;
    }
}

static int io_close_ocb(resmgr_context_t *ctp, void *reserved, RESMGR_OCB_T *ocb)
{
    drop_clients(ocb, 0);
    return iofunc_close_ocb_default(ctp, reserved, ocb);
}

int main(int argc, char **argv)
{
    unsigned index = 0;
    int opt;
    while ((opt = getopt(argc, argv, "i:t:v")) != -1) {
        switch (opt) {
        case 'i':
            index = (unsigned)strtoul(optarg, NULL, 0);
            break;
        case 't':
            g_timeout_ns = strtoull(optarg, NULL, 0) * 1000000ull;
            break;
        case 'v':
            g_verbose++;
            break;
        default:
            fprintf(stderr, "usage: gpio-virtio [-i index] [-t timeout_ms] [-v]\n");
            return EXIT_FAILURE;
        }
    }
    char err[160];
    int rc = pb_vpci_open_n(&g_v, PB_GPIO_VIRTIO_ID, index, PB_GPIO_F_IRQ, 64, 2, ARENA_LEN, err, sizeof(err));
    if (rc != EOK && rc != ENODEV) {
        fprintf(stderr, "gpio-virtio: %s\n", err);
        return EXIT_FAILURE;
    }
    if (rc == ENODEV) {
        /* a device without the event queue: open with the request queue only */
        rc = pb_vpci_open(&g_v, PB_GPIO_VIRTIO_ID, index, 0, 64, ARENA_LEN, err, sizeof(err));
        if (rc != EOK) {
            fprintf(stderr, "gpio-virtio: %s\n", err);
            return EXIT_FAILURE;
        }
    }
    g_has_irq = g_v.nq > 1u && (g_v.features & PB_GPIO_F_IRQ) != 0u;
    uint8_t cfg[8];
    if (pb_vpci_read_config(&g_v, 0, cfg, sizeof(cfg)) != EOK) {
        fprintf(stderr, "gpio-virtio: cannot read the device configuration\n");
        return EXIT_FAILURE;
    }
    g_ngpio = (unsigned)cfg[0] | (unsigned)cfg[1] << 8;
    if (g_ngpio > MAX_LINES) {
        g_ngpio = MAX_LINES;
    }
    g_resets_seen = g_v.resets;
    fprintf(stderr, "gpio-virtio: %u lines, interrupts %s\n", g_ngpio, g_has_irq ? "on" : "off");

    dispatch_t *dpp = dispatch_create();
    if (dpp == NULL) {
        perror("gpio-virtio: dispatch_create");
        return EXIT_FAILURE;
    }
    static resmgr_connect_funcs_t connect_funcs;
    static resmgr_io_funcs_t io_funcs;
    static iofunc_attr_t attr;
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect_funcs, _RESMGR_IO_NFUNCS, &io_funcs);
    io_funcs.msg = io_msg;
    io_funcs.close_ocb = io_close_ocb;
    iofunc_attr_init(&attr, S_IFCHR | 0666, NULL, NULL);
    resmgr_attr_t rattr;
    memset(&rattr, 0, sizeof(rattr));
    rattr.nparts_max = 1;
    rattr.msg_max_size = 2048;
    if (resmgr_attach(dpp, &rattr, "/dev/gpio/msg", _FTYPE_ANY, 0, &connect_funcs, &io_funcs, &attr) == -1) {
        perror("gpio-virtio: resmgr_attach /dev/gpio/msg");
        return EXIT_FAILURE;
    }
    if (procmgr_daemon(EXIT_SUCCESS, PROCMGR_DAEMON_NOCHDIR | PROCMGR_DAEMON_NOCLOSE | PROCMGR_DAEMON_KEEPUMASK) ==
        -1) {
        perror("gpio-virtio: procmgr_daemon");
        return EXIT_FAILURE;
    }
    if (g_has_irq) {
        pthread_t t;
        if (pthread_create(&t, NULL, event_loop, NULL) != EOK) {
            fprintf(stderr, "gpio-virtio: no event thread: interrupts off\n");
            g_has_irq = 0;
        } else {
            pthread_setname_np(t, "gpio-events");
        }
    }
    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    for (;;) {
        if (dispatch_block(ctp) == NULL) {
            continue;
        }
        dispatch_handler(ctp);
    }
}
