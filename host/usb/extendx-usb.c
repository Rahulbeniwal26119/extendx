/*
 * extendx-usb: carry ExtendX over a plain USB cable using Android Open Accessory (AOA).
 *
 *   extendx-usb switch /dev/bus/usb/BBB/DDD
 *       Ask an Android device to re-enumerate in accessory mode. Android then offers to
 *       open the ExtendX app ("Always" makes it automatic). Exit 0 = switched.
 *   extendx-usb bridge /dev/bus/usb/BBB/DDD PORT
 *       Device already in accessory mode: relay its bulk endpoints to 127.0.0.1:PORT,
 *       where the ExtendX host speaks the normal protocol. Exits when either side closes.
 *
 * Uses the kernel's usbfs ioctls directly, so it needs no libusb. Access to the device
 * node comes from the usual Android udev rules (uaccess).
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/usb/ch9.h>
#include <linux/usbdevice_fs.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <arpa/inet.h>
#include <unistd.h>

#define AOA_GET_PROTOCOL 51
#define AOA_SEND_STRING 52
#define AOA_START 53
#define CHUNK 16384 /* Android's accessory driver reads in 16 KiB requests */

static const char *AOA_STRINGS[] = {
    "ExtendX",                      /* manufacturer: must match the app's accessory filter */
    "ExtendX Display",              /* model */
    "Use this device as a display", /* description */
    "1",                            /* version */
    "",                             /* URI (shown if the app isn't installed) */
    "extendx",                      /* serial */
};

static int usb_fd = -1, tcp_fd = -1;
static int ep_in = -1, ep_out = -1, max_packet = 512, iface = 0;

static void die(const char *what) {
    fprintf(stderr, "extendx-usb: %s: %s\n", what, strerror(errno));
    exit(3);
}

static int control(uint8_t type, uint8_t req, uint16_t val, uint16_t idx, void *data, uint16_t len) {
    struct usbdevfs_ctrltransfer ct = {
        .bRequestType = type, .bRequest = req, .wValue = val, .wIndex = idx,
        .wLength = len, .timeout = 1000, .data = data,
    };
    return ioctl(usb_fd, USBDEVFS_CONTROL, &ct);
}

static int do_switch(void) {
    uint8_t ver[2] = {0, 0};
    if (control(USB_DIR_IN | USB_TYPE_VENDOR, AOA_GET_PROTOCOL, 0, 0, ver, 2) < 2) {
        fprintf(stderr, "extendx-usb: device does not support Android accessory mode\n");
        return 1;
    }
    int proto = ver[0] | (ver[1] << 8);
    if (proto < 1) {
        fprintf(stderr, "extendx-usb: accessory protocol %d unsupported\n", proto);
        return 1;
    }
    for (unsigned i = 0; i < sizeof AOA_STRINGS / sizeof *AOA_STRINGS; i++) {
        const char *s = AOA_STRINGS[i];
        if (control(USB_DIR_OUT | USB_TYPE_VENDOR, AOA_SEND_STRING, 0, i, (void *)s, strlen(s) + 1) < 0)
            die("send accessory string");
    }
    if (control(USB_DIR_OUT | USB_TYPE_VENDOR, AOA_START, 0, 0, NULL, 0) < 0)
        die("start accessory mode");
    printf("switched (protocol %d)\n", proto);
    return 0;
}

/* Find the accessory interface (interface 0) and its two bulk endpoints. */
static void find_endpoints(void) {
    uint8_t buf[4096];
    lseek(usb_fd, 0, SEEK_SET);
    ssize_t n = read(usb_fd, buf, sizeof buf);   /* device + configuration descriptors */
    if (n < 18) die("read descriptors");
    int cur_iface = -1;
    for (ssize_t i = 18; i + 2 <= n && buf[i] >= 2; i += buf[i]) {
        uint8_t len = buf[i], type = buf[i + 1];
        if (type == USB_DT_INTERFACE && len >= 9) {
            cur_iface = buf[i + 2];
        } else if (type == USB_DT_ENDPOINT && len >= 7 && cur_iface == 0) {
            uint8_t addr = buf[i + 2], attr = buf[i + 3];
            int mps = buf[i + 4] | ((buf[i + 5] & 0x07) << 8);
            if ((attr & 3) != USB_ENDPOINT_XFER_BULK) continue;
            if (addr & USB_DIR_IN) { if (ep_in < 0) ep_in = addr; }
            else if (ep_out < 0) { ep_out = addr; max_packet = mps ? mps : 512; }
        }
    }
    if (ep_in < 0 || ep_out < 0) {
        fprintf(stderr, "extendx-usb: no accessory bulk endpoints (is the device in accessory mode?)\n");
        exit(2);
    }
}

static int bulk(int ep, void *data, int len, int timeout_ms) {
    struct usbdevfs_bulktransfer bt = { .ep = ep, .len = len, .timeout = timeout_ms, .data = data };
    return ioctl(usb_fd, USBDEVFS_BULK, &bt);
}

static int write_all(int fd, const uint8_t *p, size_t n) {
    while (n) {
        ssize_t w = write(fd, p, n);
        if (w < 0) { if (errno == EINTR) continue; return -1; }
        p += w; n -= w;
    }
    return 0;
}

/* device -> computer: touches, acks, the hello */
/*
 * One process per accessory, many sessions. A session starts when the device sends its
 * hello (a JSON line, first byte '{'); bytes that arrive between sessions (late acks) are
 * dropped.
 *
 * Computer -> device data is framed, one frame per USB transfer:
 *   'E' 'X', u8 type (0 = data, 1 = end of session), u8 0, u16 length (big-endian), payload.
 * The marker and exact length let the app find a frame even when a transfer cut short
 * earlier (app killed mid-frame) left bytes in front of it in the same USB read.
 * The end frame is how the app learns the session is over: Android's accessory driver
 * silently drops zero-length packets, so there is no other "connection closed" on the cable.
 */
#define FRAME_DATA 0
#define FRAME_END 1
#define HDR 6

static int send_frame(uint8_t *frame, int payload, int type, int timeout_ms) {
    frame[0] = 'E';
    frame[1] = 'X';
    frame[2] = type;
    frame[3] = 0;
    frame[4] = payload >> 8;
    frame[5] = payload;
    int n = payload + HDR;
    if (bulk(ep_out, frame, n, timeout_ms) < 0) return -1;
    /* A transfer that ends exactly on a packet boundary needs a zero-length packet to
     * complete Android's 16 KiB read. A full 16 KiB already completes it. */
    if (n % max_packet == 0 && n != CHUNK) bulk(ep_out, frame, 0, 1000);
    return 0;
}
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t session_cv = PTHREAD_COND_INITIALIZER;
static int host_port;

static int connect_host(void) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(host_port) };
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (fd < 0 || connect(fd, (struct sockaddr *)&a, sizeof a) < 0) {
        fprintf(stderr, "extendx-usb: cannot reach the ExtendX host on port %d (%s)\n", host_port, strerror(errno));
        if (fd >= 0) close(fd);
        return -1;
    }
    int one = 1;
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    return fd;
}

/* device -> computer: hello, touches, acks */
static void *usb_to_tcp(void *arg) {
    (void)arg;
    static uint8_t buf[CHUNK];
    for (;;) {
        int r = bulk(ep_in, buf, sizeof buf, 1000);
        if (r < 0) {
            if (errno == ETIMEDOUT || errno == EINTR) continue;
            fprintf(stderr, "extendx-usb: device gone (%s)\n", strerror(errno));
            exit(0);
        }
        if (r == 0) continue;
        pthread_mutex_lock(&lock);
        /* Only the app's greeting starts a session: {"v":1,... (the pairing PIN and proof
         * are JSON too, but they belong to the session in progress). */
        if (r >= 5 && !memcmp(buf, "{\"v\":", 5)) {
            if (getenv("EXTENDX_USB_DEBUG")) fprintf(stderr, "extendx-usb: hello %d bytes: %.*s\n", r, r > 300 ? 300 : r, buf);
            /* A hello. If a session is still open, the app that owned it is gone (crashed or
             * killed without saying bye): drop it, or the new hello would land in the old one. */
            if (tcp_fd >= 0) {
                fprintf(stderr, "extendx-usb: new session replaces a stale one\n");
                shutdown(tcp_fd, SHUT_RDWR);
            }
            tcp_fd = connect_host();
            if (tcp_fd >= 0) {
                fprintf(stderr, "extendx-usb: session started\n");
                pthread_cond_signal(&session_cv);
            }
        }
        if (tcp_fd >= 0 && write_all(tcp_fd, buf, r) < 0)
            shutdown(tcp_fd, SHUT_RDWR);   /* main loop notices and ends the session */
        pthread_mutex_unlock(&lock);
    }
    return NULL;
}

/* ExtendX on the computer is stopping: tell the app, so it doesn't wait for frames forever. */
static void on_term(int sig) {
    (void)sig;
    static uint8_t end[HDR] = { 'E', 'X', FRAME_END, 0, 0, 0 };
    if (ep_out >= 0) bulk(ep_out, end, HDR, 500);
    _exit(0);
}

static int do_bridge(int port) {
    host_port = port;
    signal(SIGTERM, on_term);
    signal(SIGINT, on_term);
    find_endpoints();
    unsigned int ifno = iface;
    if (ioctl(usb_fd, USBDEVFS_CLAIMINTERFACE, &ifno) < 0) {
        struct usbdevfs_ioctl dis = { .ifno = iface, .ioctl_code = USBDEVFS_DISCONNECT, .data = NULL };
        ioctl(usb_fd, USBDEVFS_IOCTL, &dis);
        if (ioctl(usb_fd, USBDEVFS_CLAIMINTERFACE, &ifno) < 0) die("claim accessory interface");
    }
    fprintf(stderr, "extendx-usb: ready (endpoints in 0x%02x out 0x%02x, packet %d)\n", ep_in, ep_out, max_packet);

    pthread_t t;
    pthread_create(&t, NULL, usb_to_tcp, NULL);

    /* computer -> device: the video stream, one session at a time */
    static uint8_t buf[CHUNK];
    for (;;) {
        pthread_mutex_lock(&lock);
        while (tcp_fd < 0) pthread_cond_wait(&session_cv, &lock);
        int fd = tcp_fd;
        pthread_mutex_unlock(&lock);

        for (;;) {
            ssize_t n = read(fd, buf + HDR, sizeof buf - HDR);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) break;
            if (send_frame(buf, n, FRAME_DATA, 5000) < 0) {
                if (errno == ENODEV || errno == ESHUTDOWN) { fprintf(stderr, "extendx-usb: device gone\n"); exit(0); }
                fprintf(stderr, "extendx-usb: device stopped reading (%s)\n", strerror(errno));
                break;
            }
        }
        pthread_mutex_lock(&lock);
        int replaced = tcp_fd != fd;   /* a new hello already started the next session */
        if (!replaced) tcp_fd = -1;
        close(fd);
        pthread_mutex_unlock(&lock);
        if (!replaced) send_frame(buf, 0, FRAME_END, 2000);   /* end-of-stream for the app */
        fprintf(stderr, "extendx-usb: session ended\n");
    }
    return 0;
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    if (argc < 3 || (strcmp(argv[1], "switch") && strcmp(argv[1], "bridge")) ||
        (!strcmp(argv[1], "bridge") && argc < 4)) {
        fprintf(stderr, "usage: extendx-usb switch DEVNODE | bridge DEVNODE PORT\n");
        return 64;
    }
    usb_fd = open(argv[2], O_RDWR);
    if (usb_fd < 0) die(argv[2]);
    return !strcmp(argv[1], "switch") ? do_switch() : do_bridge(atoi(argv[3]));
}
