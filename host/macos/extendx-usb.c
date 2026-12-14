/*
 * extendx-usb (macOS): carry ExtendX over a plain USB cable using Android Open Accessory.
 * The twin of host/usb/extendx-usb.c, through IOKit instead of usbfs. Devices are named by
 * their locationID (hex, as ioreg shows it), which stays put for a port.
 *
 *   extendx-usb switch LOCATION
 *       Ask an Android device to re-enumerate in accessory mode. Exit 0 = switched.
 *   extendx-usb bridge LOCATION PORT
 *       Device already in accessory mode: relay its bulk endpoints to 127.0.0.1:PORT.
 *
 * The framing and session rules are the Linux helper's; see the comments there. The control
 * requests of the switch need no exclusive access, so they work while macOS's own agents
 * have the phone open for photos.
 */
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOCFPlugIn.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/usb/IOUSBLib.h>
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define AOA_GET_PROTOCOL 51
#define AOA_SEND_STRING 52
#define AOA_START 53
#define CHUNK 16384 /* Android's accessory driver reads in 16 KiB requests */
#define FRAME_DATA 0
#define FRAME_END 1
#define HDR 6

static const char *AOA_STRINGS[] = {
    "ExtendX",                      /* manufacturer: must match the app's accessory filter */
    "ExtendX Display",              /* model */
    "Use this device as a display", /* description */
    "1",                            /* version */
    "",                             /* URI (shown if the app isn't installed) */
    "extendx",                      /* serial */
};

typedef IOUSBDeviceInterface942 **Device;
typedef IOUSBInterfaceInterface942 **Interface;

static Interface intf;
static UInt8 pipe_in, pipe_out;
static int max_packet = 512, host_port, tcp_fd = -1;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t write_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t session_cv = PTHREAD_COND_INITIALIZER;

static void die(const char *what, kern_return_t kr) {
    fprintf(stderr, "extendx-usb: %s (0x%08x)\n", what, kr);
    exit(3);
}

static void *plugin(io_service_t service, CFUUIDRef type, CFUUIDRef iface) {
    IOCFPlugInInterface **plug = NULL;
    SInt32 score;
    void *out = NULL;
    if (IOCreatePlugInInterfaceForService(service, type, kIOCFPlugInInterfaceID, &plug, &score) != KERN_SUCCESS || !plug)
        return NULL;
    (*plug)->QueryInterface(plug, CFUUIDGetUUIDBytes(iface), &out);
    IODestroyPlugInInterface(plug);
    return out;
}

static Device find_device(UInt32 location) {
    io_iterator_t it;
    if (IOServiceGetMatchingServices(kIOMainPortDefault, IOServiceMatching(kIOUSBHostDeviceClassName), &it) != KERN_SUCCESS)
        return NULL;
    Device dev = NULL;
    io_service_t s;
    while (!dev && (s = IOIteratorNext(it))) {
        CFNumberRef loc = IORegistryEntryCreateCFProperty(s, CFSTR("locationID"), kCFAllocatorDefault, 0);
        UInt32 v = 0;
        if (loc) {
            CFNumberGetValue(loc, kCFNumberSInt32Type, &v);
            CFRelease(loc);
        }
        if (v == location) dev = plugin(s, kIOUSBDeviceUserClientTypeID, kIOUSBDeviceInterfaceID942);
        IOObjectRelease(s);
    }
    IOObjectRelease(it);
    if (!dev) {
        fprintf(stderr, "extendx-usb: no USB device at location 0x%08x\n", location);
        exit(2);
    }
    return dev;
}

static kern_return_t control(Device dev, UInt8 dir, UInt8 req, UInt16 idx, void *data, UInt16 len, UInt32 *done) {
    IOUSBDevRequestTO r = {
        .bmRequestType = USBmakebmRequestType(dir, kUSBVendor, kUSBDevice), .bRequest = req,
        .wValue = 0, .wIndex = idx, .wLength = len, .pData = data,
        .noDataTimeout = 1000, .completionTimeout = 1000,
    };
    kern_return_t kr = (*dev)->DeviceRequestTO(dev, &r);
    if (done) *done = r.wLenDone;
    return kr;
}

static int do_switch(Device dev) {
    UInt8 ver[2] = {0, 0};
    UInt32 got = 0;
    if (control(dev, kUSBIn, AOA_GET_PROTOCOL, 0, ver, 2, &got) != KERN_SUCCESS || got < 2) {
        fprintf(stderr, "extendx-usb: device does not support Android accessory mode\n");
        return 1;
    }
    int proto = ver[0] | (ver[1] << 8);
    if (proto < 1) {
        fprintf(stderr, "extendx-usb: accessory protocol %d unsupported\n", proto);
        return 1;
    }
    for (unsigned i = 0; i < sizeof AOA_STRINGS / sizeof *AOA_STRINGS; i++) {
        kern_return_t kr = control(dev, kUSBOut, AOA_SEND_STRING, i, (void *)AOA_STRINGS[i],
                                   strlen(AOA_STRINGS[i]) + 1, NULL);
        if (kr != KERN_SUCCESS) die("send accessory string", kr);
    }
    kern_return_t kr = control(dev, kUSBOut, AOA_START, 0, NULL, 0, NULL);
    if (kr != KERN_SUCCESS) die("start accessory mode", kr);
    printf("switched (protocol %d)\n", proto);
    return 0;
}

/* Interface 0 (the accessory's) and its two bulk pipes. */
static void open_accessory(Device dev) {
    for (int attempt = 0; attempt < 2 && !intf; attempt++) {
        IOUSBFindInterfaceRequest req = {kIOUSBFindInterfaceDontCare, kIOUSBFindInterfaceDontCare,
                                         kIOUSBFindInterfaceDontCare, kIOUSBFindInterfaceDontCare};
        io_iterator_t it;
        if ((*dev)->CreateInterfaceIterator(dev, &req, &it) == KERN_SUCCESS) {
            io_service_t s;
            while (!intf && (s = IOIteratorNext(it))) {
                Interface candidate = plugin(s, kIOUSBInterfaceUserClientTypeID, kIOUSBInterfaceInterfaceID942);
                UInt8 number = 0xff;
                if (candidate && (*candidate)->GetInterfaceNumber(candidate, &number) == KERN_SUCCESS && number == 0)
                    intf = candidate;
                else if (candidate)
                    (*candidate)->Release(candidate);
                IOObjectRelease(s);
            }
            IOObjectRelease(it);
        }
        if (!intf && attempt == 0) {
            /* Nothing configured it (no driver matched): choose its first configuration. */
            IOUSBConfigurationDescriptorPtr config;
            if ((*dev)->USBDeviceOpen(dev) == KERN_SUCCESS &&
                (*dev)->GetConfigurationDescriptorPtr(dev, 0, &config) == KERN_SUCCESS)
                (*dev)->SetConfiguration(dev, config->bConfigurationValue);
        }
    }
    if (!intf) {
        fprintf(stderr, "extendx-usb: no accessory interface (is the device in accessory mode?)\n");
        exit(2);
    }
    kern_return_t kr = (*intf)->USBInterfaceOpen(intf);
    if (kr == kIOReturnExclusiveAccess) die("another app holds the accessory", kr);
    if (kr != KERN_SUCCESS) die("open the accessory interface", kr);
    UInt8 n = 0;
    (*intf)->GetNumEndpoints(intf, &n);
    for (UInt8 pipe = 1; pipe <= n; pipe++) {
        UInt8 dir, number, type, interval;
        UInt16 mps;
        if ((*intf)->GetPipeProperties(intf, pipe, &dir, &number, &type, &mps, &interval) != KERN_SUCCESS ||
            type != kUSBBulk)
            continue;
        if (dir == kUSBIn && !pipe_in) pipe_in = pipe;
        if (dir == kUSBOut && !pipe_out) {
            pipe_out = pipe;
            max_packet = mps ? mps : 512;
        }
    }
    if (!pipe_in || !pipe_out) {
        fprintf(stderr, "extendx-usb: no accessory bulk endpoints\n");
        exit(2);
    }
}

static int bulk_out(void *data, UInt32 len, UInt32 timeout_ms) {
    kern_return_t kr = (*intf)->WritePipeTO(intf, pipe_out, data, len, timeout_ms, timeout_ms);
    if (kr == kIOReturnNoDevice || kr == kIOReturnNotResponding) {
        fprintf(stderr, "extendx-usb: device gone\n");
        exit(0);
    }
    if (kr != KERN_SUCCESS) {
        (*intf)->ClearPipeStallBothEnds(intf, pipe_out);   /* a timed-out pipe stays halted */
        return -1;
    }
    return 0;
}

static int send_frame(uint8_t *frame, int payload, int type, UInt32 timeout_ms) {
    frame[0] = 'E';
    frame[1] = 'X';
    frame[2] = type;
    frame[3] = 0;
    frame[4] = payload >> 8;
    frame[5] = payload;
    int n = payload + HDR;
    pthread_mutex_lock(&write_lock);
    int r = bulk_out(frame, n, timeout_ms);
    /* A transfer that ends on a packet boundary needs a zero-length packet to complete
     * Android's 16 KiB read. A full 16 KiB already completes it. */
    if (r == 0 && n % max_packet == 0 && n != CHUNK) bulk_out(frame, 0, 1000);
    pthread_mutex_unlock(&write_lock);
    return r;
}

static int connect_host(void) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in a = {.sin_family = AF_INET, .sin_port = htons(host_port)};
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (fd < 0 || connect(fd, (struct sockaddr *)&a, sizeof a) < 0) {
        fprintf(stderr, "extendx-usb: cannot reach the ExtendX host on port %d (%s)\n", host_port, strerror(errno));
        if (fd >= 0) close(fd);
        return -1;
    }
    int one = 1;
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one);
    return fd;
}

static int write_all(int fd, const uint8_t *p, size_t n) {
    while (n) {
        ssize_t w = write(fd, p, n);
        if (w < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        p += w;
        n -= (size_t)w;
    }
    return 0;
}

/* device -> computer: the hello, touches, acks. A hello starts a session. */
static void *usb_to_tcp(void *arg) {
    (void)arg;
    static uint8_t buf[CHUNK];
    for (;;) {
        UInt32 r = sizeof buf;
        kern_return_t kr = (*intf)->ReadPipe(intf, pipe_in, buf, &r);
        if (kr != KERN_SUCCESS) {
            fprintf(stderr, "extendx-usb: device gone (0x%08x)\n", kr);
            exit(0);
        }
        if (r == 0) continue;
        pthread_mutex_lock(&lock);
        if (r >= 5 && !memcmp(buf, "{\"v\":", 5)) {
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
        if (tcp_fd >= 0 && write_all(tcp_fd, buf, r) < 0) shutdown(tcp_fd, SHUT_RDWR);
        pthread_mutex_unlock(&lock);
    }
    return NULL;
}

/* ExtendX on the computer is stopping: tell the app, so it doesn't wait for frames forever.
 * On a thread of its own (sigwait), since IOKit calls aren't safe in a signal handler. */
static void *on_term(void *arg) {
    sigset_t *set = arg;
    int sig;
    sigwait(set, &sig);
    uint8_t end[HDR];
    send_frame(end, 0, FRAME_END, 500);
    _exit(0);
}

static int do_bridge(Device dev, int port) {
    host_port = port;
    open_accessory(dev);
    fprintf(stderr, "extendx-usb: ready (pipes in %d out %d, packet %d)\n", pipe_in, pipe_out, max_packet);
    static sigset_t set;
    sigemptyset(&set);
    sigaddset(&set, SIGTERM);
    sigaddset(&set, SIGINT);
    pthread_sigmask(SIG_BLOCK, &set, NULL);   /* inherited by every thread below */
    pthread_t t;
    pthread_create(&t, NULL, on_term, &set);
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
            if (send_frame(buf, (int)n, FRAME_DATA, 5000) < 0) {
                fprintf(stderr, "extendx-usb: device stopped reading\n");
                break;
            }
        }
        pthread_mutex_lock(&lock);
        int replaced = tcp_fd != fd; /* a new hello already started the next session */
        if (!replaced) tcp_fd = -1;
        close(fd);
        pthread_mutex_unlock(&lock);
        if (!replaced) send_frame(buf, 0, FRAME_END, 2000); /* end-of-stream for the app */
        fprintf(stderr, "extendx-usb: session ended\n");
    }
    return 0;
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    if (argc < 3 || (strcmp(argv[1], "switch") && strcmp(argv[1], "bridge")) ||
        (!strcmp(argv[1], "bridge") && argc < 4)) {
        fprintf(stderr, "usage: extendx-usb switch LOCATION | bridge LOCATION PORT\n");
        return 64;
    }
    Device dev = find_device((UInt32)strtoul(argv[2], NULL, 16));
    return !strcmp(argv[1], "switch") ? do_switch(dev) : do_bridge(dev, atoi(argv[3]));
}
