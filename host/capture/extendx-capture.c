/*
 * extendx-capture — native capture helper for the ExtendX host.
 *
 * Why this exists: GNOME screen-cast streams report cursor-only movement as buffers that
 * carry cursor *metadata* but no pixels. GStreamer's pipewiresrc drops those, so with the
 * cursor drawn into the video ("embedded" mode) the cursor froze over still windows.
 * This helper consumes the PipeWire stream itself, with GNOME in "metadata" cursor mode:
 *   - every cursor update (position, and the cursor image when it changes) is written out
 *     immediately, so the receiver can draw the cursor itself, smoothly;
 *   - frames are copied out of GNOME's buffer and the buffer is handed straight back
 *     (GNOME only repaints a virtual monitor when the consumer has a free buffer),
 *     then encoded with a GStreamer pipeline fragment supplied by the host.
 *
 * Usage:
 *   extendx-capture --node ID --width W --height H --fps F [--mirror] --encode "GST FRAGMENT"
 * The fragment takes raw video and must output H.264 byte-stream AUs (or VP8 frames).
 * Without --mirror, W x H is the size asked of GNOME (it becomes the virtual monitor's size).
 * With --mirror the stream is an existing monitor whose size GNOME decides; W x H is then a
 * box the picture is scaled down to fit (aspect kept, never enlarged), and cursor updates
 * are scaled to match.
 *
 * stdout: messages = u8 type, u32 payload length (little-endian), payload:
 *   1 VIDEO   u8 flags (1 = keyframe), u64 pts_us, encoded data
 *   2 CURSOR  i32 x, i32 y, u8 visible          (hotspot position, stream pixels)
 *   3 SPRITE  i32 hot_x, i32 hot_y, u32 w, u32 h, w*h*4 bytes RGBA
 *   4 FORMAT  u32 width, u32 height             (after negotiation)
 *   5 STATS   u32 frames from GNOME, u32 frames encoded, u32 cursor updates (last second)
 *   6 SOURCE  u32 width, u32 height             (--mirror: the monitor's own size; touches map to it)
 * stdin: 'K' = request a keyframe. EOF = exit.
 */
#include <errno.h>
#include <getopt.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <gst/app/gstappsink.h>
#include <gst/app/gstappsrc.h>
#include <gst/gst.h>
#include <gst/video/video.h>
#include <pipewire/pipewire.h>
#include <spa/buffer/meta.h>
#include <spa/param/video/format-utils.h>
#include <spa/pod/builder.h>

#define MSG_VIDEO 1
#define MSG_CURSOR 2
#define MSG_SPRITE 3
#define MSG_FORMAT 4
#define MSG_STATS 5
#define MSG_SOURCE 6

static uint32_t n_pw_frames, n_encoded, n_cursor; /* counters, reset every second */

#define CURSOR_META_SIZE(w, h) \
    (sizeof(struct spa_meta_cursor) + sizeof(struct spa_meta_bitmap) + (w) * (h) * 4)

struct app {
    struct pw_main_loop *loop;
    struct pw_stream *stream;
    struct spa_hook stream_listener;
    struct spa_video_info_raw info;
    int width, height, fps;
    int mirror, box_w, box_h, out_w, out_h; /* --mirror: fit box and scaled output size */
    GstElement *pipeline, *appsrc, *appsink, *fit;
    int cursor_x, cursor_y, cursor_visible;
    int have_cursor_state;
};

static pthread_mutex_t out_lock = PTHREAD_MUTEX_INITIALIZER;

static void write_all(const void *data, size_t len) {
    const uint8_t *p = data;
    while (len > 0) {
        ssize_t n = write(STDOUT_FILENO, p, len);
        if (n < 0) {
            if (errno == EINTR) continue;
            _exit(0); /* host went away */
        }
        p += n;
        len -= (size_t)n;
    }
}

/* One message, written atomically with respect to other threads. */
static void emit(uint8_t type, const void *a, uint32_t alen, const void *b, uint32_t blen) {
    uint8_t hdr[5];
    uint32_t len = alen + blen;
    hdr[0] = type;
    memcpy(hdr + 1, &len, 4); /* x86/ARM little-endian host */
    pthread_mutex_lock(&out_lock);
    write_all(hdr, 5);
    if (alen) write_all(a, alen);
    if (blen) write_all(b, blen);
    pthread_mutex_unlock(&out_lock);
}

/* ---------------------------------------------------------------- cursor */
/* Source pixels -> output pixels (differs only when a mirrored monitor is scaled down). */
static int to_out_x(struct app *app, int v) {
    return app->mirror && app->width > 0 ? (int)((int64_t)v * app->out_w / app->width) : v;
}
static int to_out_y(struct app *app, int v) {
    return app->mirror && app->height > 0 ? (int)((int64_t)v * app->out_h / app->height) : v;
}

/* Box-filter downscale of an RGBA image (alpha-weighted, so edges don't darken). */
static uint8_t *shrink_rgba(const uint8_t *src, uint32_t w, uint32_t h, uint32_t dw, uint32_t dh) {
    uint8_t *dst = malloc((size_t)dw * dh * 4);
    for (uint32_t dy = 0; dy < dh; dy++) {
        uint32_t y0 = dy * h / dh, y1 = (dy + 1) * h / dh;
        if (y1 <= y0) y1 = y0 + 1;
        for (uint32_t dx = 0; dx < dw; dx++) {
            uint32_t x0 = dx * w / dw, x1 = (dx + 1) * w / dw;
            if (x1 <= x0) x1 = x0 + 1;
            uint64_t r = 0, g = 0, b = 0, a = 0, n = 0;
            for (uint32_t y = y0; y < y1; y++)
                for (uint32_t x = x0; x < x1; x++) {
                    const uint8_t *p = src + ((size_t)y * w + x) * 4;
                    r += (uint64_t)p[0] * p[3]; g += (uint64_t)p[1] * p[3]; b += (uint64_t)p[2] * p[3];
                    a += p[3]; n++;
                }
            uint8_t *d = dst + ((size_t)dy * dw + dx) * 4;
            d[0] = a ? (uint8_t)(r / a) : 0;
            d[1] = a ? (uint8_t)(g / a) : 0;
            d[2] = a ? (uint8_t)(b / a) : 0;
            d[3] = (uint8_t)(a / n);
        }
    }
    return dst;
}

static void emit_cursor(struct app *app, int x, int y, int visible) {
    x = to_out_x(app, x);
    y = to_out_y(app, y);
    if (app->have_cursor_state && x == app->cursor_x && y == app->cursor_y &&
        visible == app->cursor_visible)
        return;
    app->have_cursor_state = 1;
    app->cursor_x = x;
    app->cursor_y = y;
    app->cursor_visible = visible;
    __atomic_add_fetch(&n_cursor, 1, __ATOMIC_RELAXED);
    uint8_t p[9];
    int32_t xi = x, yi = y;
    memcpy(p, &xi, 4);
    memcpy(p + 4, &yi, 4);
    p[8] = (uint8_t)visible;
    emit(MSG_CURSOR, p, 9, NULL, 0);
}

static void handle_cursor(struct app *app, struct spa_meta_cursor *mc) {
    if (!spa_meta_cursor_is_valid(mc)) { /* id == 0: no cursor on this monitor */
        emit_cursor(app, app->cursor_x, app->cursor_y, 0);
        return;
    }
    if (mc->bitmap_offset >= sizeof(*mc)) {
        struct spa_meta_bitmap *bm = SPA_PTROFF(mc, mc->bitmap_offset, struct spa_meta_bitmap);
        uint32_t w = bm->size.width, h = bm->size.height;
        if (w > 0 && h > 0 && w <= 512 && h <= 512 && bm->offset >= sizeof(*bm)) {
            const uint8_t *px = SPA_PTROFF(bm, bm->offset, const uint8_t);
            int stride = bm->stride ? bm->stride : (int)w * 4;
            size_t n = (size_t)w * h * 4;
            uint8_t *rgba = malloc(n);
            for (uint32_t y = 0; y < h; y++) {
                const uint8_t *s = px + (size_t)y * stride;
                uint8_t *d = rgba + (size_t)y * w * 4;
                for (uint32_t x = 0; x < w; x++, s += 4, d += 4) {
                    switch (bm->format) {
                    case SPA_VIDEO_FORMAT_BGRA: d[0] = s[2]; d[1] = s[1]; d[2] = s[0]; d[3] = s[3]; break;
                    case SPA_VIDEO_FORMAT_ARGB: d[0] = s[1]; d[1] = s[2]; d[2] = s[3]; d[3] = s[0]; break;
                    case SPA_VIDEO_FORMAT_ABGR: d[0] = s[3]; d[1] = s[2]; d[2] = s[1]; d[3] = s[0]; break;
                    default: /* RGBA */         memcpy(d, s, 4); break;
                    }
                }
            }
            /* GNOME 50 sometimes sends a fully transparent image right after the pointer
             * crosses onto this monitor (it has lost track of the real cursor), and keeps it
             * until the cursor's shape next changes: the pointer would be invisible. Keep the
             * last real image instead. (An app hiding its pointer then shows the arrow, as
             * many remote desktops do; an invisible pointer is far worse.) */
            int any_visible = 0;
            for (size_t i = 3; i < n; i += 4)
                if (rgba[i] > 16) { any_visible = 1; break; }
            if (!any_visible) {
                free(rgba);
                emit_cursor(app, mc->position.x, mc->position.y, 1);
                return;
            }
            int32_t hx = mc->hotspot.x, hy = mc->hotspot.y;
            if (app->mirror && app->width > 0 && app->out_w < app->width) {
                /* The picture is scaled down: scale the cursor image the same way. */
                uint32_t dw = (uint32_t)((uint64_t)w * app->out_w / app->width);
                uint32_t dh = (uint32_t)((uint64_t)h * app->out_h / app->height);
                if (dw < 1) dw = 1;
                if (dh < 1) dh = 1;
                uint8_t *small = shrink_rgba(rgba, w, h, dw, dh);
                free(rgba);
                rgba = small;
                hx = to_out_x(app, hx);
                hy = to_out_y(app, hy);
                w = dw;
                h = dh;
                n = (size_t)w * h * 4;
            }
            uint8_t hdr[16];
            memcpy(hdr, &hx, 4);
            memcpy(hdr + 4, &hy, 4);
            memcpy(hdr + 8, &w, 4);
            memcpy(hdr + 12, &h, 4);
            emit(MSG_SPRITE, hdr, 16, rgba, (uint32_t)n);
            free(rgba);
        }
    }
    emit_cursor(app, mc->position.x, mc->position.y, 1);
}

/* ---------------------------------------------------------------- PipeWire */
static const char *gst_format_for(uint32_t f) {
    switch (f) {
    case SPA_VIDEO_FORMAT_BGRx: return "BGRx";
    case SPA_VIDEO_FORMAT_BGRA: return "BGRA";
    case SPA_VIDEO_FORMAT_RGBx: return "RGBx";
    case SPA_VIDEO_FORMAT_RGBA: return "RGBA";
    case SPA_VIDEO_FORMAT_xRGB: return "xRGB";
    case SPA_VIDEO_FORMAT_xBGR: return "xBGR";
    default: return NULL;
    }
}

static void on_param_changed(void *data, uint32_t id, const struct spa_pod *param) {
    struct app *app = data;
    uint32_t media_type, media_subtype;
    if (param == NULL || id != SPA_PARAM_Format) return;
    if (spa_format_parse(param, &media_type, &media_subtype) < 0 ||
        media_type != SPA_MEDIA_TYPE_video || media_subtype != SPA_MEDIA_SUBTYPE_raw)
        return;
    spa_format_video_raw_parse(param, &app->info);
    const char *fmt = gst_format_for(app->info.format);
    if (!fmt) {
        fprintf(stderr, "extendx-capture: unsupported pixel format %u\n", app->info.format);
        _exit(5);
    }
    app->width = app->info.size.width;
    app->height = app->info.size.height;

    uint32_t wh[2] = {(uint32_t)app->width, (uint32_t)app->height};
    if (app->mirror) {
        /* Fit the monitor into the box, keeping its shape; never enlarge. Even sizes
         * keep 4:2:0 encoders happy. */
        double s = 1.0;
        if (app->width > app->box_w) s = (double)app->box_w / app->width;
        if (app->height * s > app->box_h) s = (double)app->box_h / app->height;
        app->out_w = ((int)(app->width * s + 0.5)) & ~1;
        app->out_h = ((int)(app->height * s + 0.5)) & ~1;
        if (app->out_w < 2) app->out_w = 2;
        if (app->out_h < 2) app->out_h = 2;
        GstCaps *fit = gst_caps_new_simple("video/x-raw", "width", G_TYPE_INT, app->out_w,
                                           "height", G_TYPE_INT, app->out_h,
                                           "pixel-aspect-ratio", GST_TYPE_FRACTION, 1, 1, NULL);
        g_object_set(app->fit, "caps", fit, NULL);
        gst_caps_unref(fit);
        emit(MSG_SOURCE, wh, 8, NULL, 0);
        wh[0] = (uint32_t)app->out_w;
        wh[1] = (uint32_t)app->out_h;
        fprintf(stderr, "mirroring %dx%d, sent as %dx%d\n", app->width, app->height,
                app->out_w, app->out_h);
    }

    GstCaps *caps = gst_caps_new_simple("video/x-raw", "format", G_TYPE_STRING, fmt,
                                        "width", G_TYPE_INT, app->width,
                                        "height", G_TYPE_INT, app->height,
                                        "framerate", GST_TYPE_FRACTION, 0, 1, NULL);
    gst_app_src_set_caps(GST_APP_SRC(app->appsrc), caps);
    gst_caps_unref(caps);
    emit(MSG_FORMAT, wh, 8, NULL, 0);

    uint8_t buffer[1024];
    struct spa_pod_builder b = SPA_POD_BUILDER_INIT(buffer, sizeof(buffer));
    const struct spa_pod *params[3];
    params[0] = spa_pod_builder_add_object(&b,
        SPA_TYPE_OBJECT_ParamBuffers, SPA_PARAM_Buffers,
        SPA_PARAM_BUFFERS_buffers, SPA_POD_CHOICE_RANGE_Int(4, 2, 8),
        SPA_PARAM_BUFFERS_dataType, SPA_POD_CHOICE_FLAGS_Int((1 << SPA_DATA_MemFd) | (1 << SPA_DATA_MemPtr)));
    params[1] = spa_pod_builder_add_object(&b,
        SPA_TYPE_OBJECT_ParamMeta, SPA_PARAM_Meta,
        SPA_PARAM_META_type, SPA_POD_Id(SPA_META_Header),
        SPA_PARAM_META_size, SPA_POD_Int(sizeof(struct spa_meta_header)));
    params[2] = spa_pod_builder_add_object(&b,
        SPA_TYPE_OBJECT_ParamMeta, SPA_PARAM_Meta,
        SPA_PARAM_META_type, SPA_POD_Id(SPA_META_Cursor),
        SPA_PARAM_META_size, SPA_POD_CHOICE_RANGE_Int(CURSOR_META_SIZE(64, 64),
                                                      CURSOR_META_SIZE(1, 1),
                                                      CURSOR_META_SIZE(512, 512)));
    pw_stream_update_params(app->stream, params, 3);
}

static void on_process(void *data) {
    struct app *app = data;
    struct pw_buffer *b = pw_stream_dequeue_buffer(app->stream);
    if (b == NULL) return;
    struct spa_buffer *buf = b->buffer;

    struct spa_meta_cursor *mc = spa_buffer_find_meta_data(buf, SPA_META_Cursor, sizeof(*mc));
    if (mc) handle_cursor(app, mc);

    struct spa_meta_header *mh = spa_buffer_find_meta_data(buf, SPA_META_Header, sizeof(*mh));
    struct spa_data *d = &buf->datas[0];
    int corrupted = (mh && (mh->flags & SPA_META_HEADER_FLAG_CORRUPTED)) ||
                    (d->chunk->flags & SPA_CHUNK_FLAG_CORRUPTED);
    if (d->data && d->chunk->size > 0 && !corrupted && app->width > 0) {
        size_t row = (size_t)app->width * 4;
        size_t stride = d->chunk->stride > 0 ? (size_t)d->chunk->stride : row;
        if ((size_t)d->chunk->offset + stride * (app->height - 1) + row <= d->maxsize) {
            GstBuffer *gb = gst_buffer_new_allocate(NULL, row * app->height, NULL);
            GstMapInfo map;
            gst_buffer_map(gb, &map, GST_MAP_WRITE);
            const uint8_t *src = SPA_PTROFF(d->data, d->chunk->offset, const uint8_t);
            if (stride == row) {
                memcpy(map.data, src, row * app->height);
            } else {
                for (int y = 0; y < app->height; y++)
                    memcpy(map.data + y * row, src + y * stride, row);
            }
            gst_buffer_unmap(gb, &map);
            gst_app_src_push_buffer(GST_APP_SRC(app->appsrc), gb); /* takes ownership */
            __atomic_add_fetch(&n_pw_frames, 1, __ATOMIC_RELAXED);
        }
    }
    /* Hand the buffer straight back to GNOME. */
    pw_stream_queue_buffer(app->stream, b);
}

static void on_state_changed(void *data, enum pw_stream_state old, enum pw_stream_state state,
                             const char *error) {
    struct app *app = data;
    fprintf(stderr, "extendx-capture: stream %s\n", pw_stream_state_as_string(state));
    if (state == PW_STREAM_STATE_ERROR ||
        (state == PW_STREAM_STATE_UNCONNECTED && old != PW_STREAM_STATE_CONNECTING)) {
        if (error) fprintf(stderr, "extendx-capture: %s\n", error);
        pw_main_loop_quit(app->loop);
    }
}

static const struct pw_stream_events stream_events = {
    PW_VERSION_STREAM_EVENTS,
    .state_changed = on_state_changed,
    .param_changed = on_param_changed,
    .process = on_process,
};

/* ---------------------------------------------------------------- GStreamer */
static GstFlowReturn on_new_sample(GstAppSink *sink, gpointer user_data) {
    (void)user_data;
    GstSample *sample = gst_app_sink_pull_sample(sink);
    if (!sample) return GST_FLOW_ERROR;
    GstBuffer *buf = gst_sample_get_buffer(sample);
    GstMapInfo map;
    if (gst_buffer_map(buf, &map, GST_MAP_READ)) {
        uint8_t hdr[9];
        hdr[0] = GST_BUFFER_FLAG_IS_SET(buf, GST_BUFFER_FLAG_DELTA_UNIT) ? 0 : 1;
        uint64_t pts = GST_BUFFER_PTS_IS_VALID(buf) ? GST_BUFFER_PTS(buf) / 1000 : 0;
        memcpy(hdr + 1, &pts, 8);
        emit(MSG_VIDEO, hdr, 9, map.data, (uint32_t)map.size);
        __atomic_add_fetch(&n_encoded, 1, __ATOMIC_RELAXED);
        gst_buffer_unmap(buf, &map);
    }
    gst_sample_unref(sample);
    return GST_FLOW_OK;
}

static void *bus_thread(void *data) {
    struct app *app = data;
    GstBus *bus = gst_element_get_bus(app->pipeline);
    GstMessage *msg = gst_bus_timed_pop_filtered(bus, GST_CLOCK_TIME_NONE,
                                                 GST_MESSAGE_ERROR | GST_MESSAGE_EOS);
    if (msg && GST_MESSAGE_TYPE(msg) == GST_MESSAGE_ERROR) {
        GError *err = NULL;
        gst_message_parse_error(msg, &err, NULL);
        fprintf(stderr, "extendx-capture: gstreamer error: %s\n", err ? err->message : "?");
    }
    _exit(3);
    return NULL;
}

static void *stats_thread(void *data) {
    (void)data;
    for (;;) {
        sleep(1);
        uint32_t s[3] = {__atomic_exchange_n(&n_pw_frames, 0, __ATOMIC_RELAXED),
                         __atomic_exchange_n(&n_encoded, 0, __ATOMIC_RELAXED),
                         __atomic_exchange_n(&n_cursor, 0, __ATOMIC_RELAXED)};
        emit(MSG_STATS, s, 12, NULL, 0);
    }
    return NULL;
}

static void *stdin_thread(void *data) {
    struct app *app = data;
    char c;
    for (;;) {
        ssize_t n = read(STDIN_FILENO, &c, 1);
        if (n == 0 || (n < 0 && errno != EINTR)) _exit(0); /* host closed us */
        if (n == 1 && c == 'K')
            gst_element_send_event(app->appsink,
                gst_video_event_new_upstream_force_key_unit(GST_CLOCK_TIME_NONE, TRUE, 0));
    }
    return NULL;
}

int main(int argc, char *argv[]) {
    struct app app = {0};
    uint32_t node = 0;
    const char *encode = NULL;
    app.fps = 60;

    static struct option opts[] = {
        {"node", required_argument, 0, 'n'}, {"width", required_argument, 0, 'w'},
        {"height", required_argument, 0, 'h'}, {"fps", required_argument, 0, 'f'},
        {"encode", required_argument, 0, 'e'}, {"mirror", no_argument, 0, 'm'},
        {0, 0, 0, 0}};
    int c;
    while ((c = getopt_long(argc, argv, "", opts, NULL)) != -1) {
        switch (c) {
        case 'n': node = (uint32_t)strtoul(optarg, NULL, 10); break;
        case 'w': app.width = atoi(optarg); break;
        case 'h': app.height = atoi(optarg); break;
        case 'f': app.fps = atoi(optarg); break;
        case 'e': encode = optarg; break;
        case 'm': app.mirror = 1; break;
        default: return 2;
        }
    }
    if (!node || app.width <= 0 || app.height <= 0 || !encode) {
        fprintf(stderr, "usage: extendx-capture --node ID --width W --height H [--fps F] [--mirror] "
                        "--encode FRAGMENT\n");
        return 2;
    }
    int want_w = app.width, want_h = app.height;
    app.box_w = want_w;
    app.box_h = want_h;

    gst_init(&argc, &argv);
    pw_init(&argc, &argv);

    /* Mirroring: scale to the box (the caps are set once GNOME says the monitor's size;
     * if it already fits, videoscale passes frames through untouched). */
    const char *scale = app.mirror
        ? "videoscale method=bilinear add-borders=false n-threads=4 ! capsfilter name=fit ! " : "";
    gchar *desc = g_strdup_printf(
        "appsrc name=src is-live=true do-timestamp=true format=time block=false max-buffers=2 "
        "leaky-type=downstream ! queue max-size-buffers=1 leaky=downstream ! %s%s ! "
        "appsink name=sink sync=false max-buffers=4", scale, encode);
    GError *err = NULL;
    app.pipeline = gst_parse_launch(desc, &err);
    g_free(desc);
    if (!app.pipeline || err) {
        fprintf(stderr, "extendx-capture: bad pipeline: %s\n", err ? err->message : "?");
        return 2;
    }
    app.appsrc = gst_bin_get_by_name(GST_BIN(app.pipeline), "src");
    app.appsink = gst_bin_get_by_name(GST_BIN(app.pipeline), "sink");
    if (app.mirror) app.fit = gst_bin_get_by_name(GST_BIN(app.pipeline), "fit");
    GstAppSinkCallbacks cbs = {0};
    cbs.new_sample = on_new_sample;
    gst_app_sink_set_callbacks(GST_APP_SINK(app.appsink), &cbs, &app, NULL);
    gst_element_set_state(app.pipeline, GST_STATE_PLAYING);

    pthread_t t1, t2, t3;
    pthread_create(&t1, NULL, bus_thread, &app);
    pthread_create(&t2, NULL, stdin_thread, &app);
    pthread_create(&t3, NULL, stats_thread, &app);

    app.loop = pw_main_loop_new(NULL);
    app.stream = pw_stream_new_simple(
        pw_main_loop_get_loop(app.loop), "extendx-capture",
        pw_properties_new(PW_KEY_MEDIA_TYPE, "Video", PW_KEY_MEDIA_CATEGORY, "Capture",
                          PW_KEY_MEDIA_ROLE, "Screen", NULL),
        &stream_events, &app);

    uint8_t buffer[1024];
    struct spa_pod_builder b = SPA_POD_BUILDER_INIT(buffer, sizeof(buffer));
    const struct spa_pod *params[1];
    /* No modifier => GNOME picks shared-memory buffers (DMA-BUF tears on NVIDIA). The
     * size we ask for becomes the virtual monitor's size. A mirrored monitor has its own
     * size, so then any size is accepted. */
    struct spa_pod_frame f;
    spa_pod_builder_push_object(&b, &f, SPA_TYPE_OBJECT_Format, SPA_PARAM_EnumFormat);
    spa_pod_builder_add(&b,
        SPA_FORMAT_mediaType, SPA_POD_Id(SPA_MEDIA_TYPE_video),
        SPA_FORMAT_mediaSubtype, SPA_POD_Id(SPA_MEDIA_SUBTYPE_raw),
        SPA_FORMAT_VIDEO_format, SPA_POD_CHOICE_ENUM_Id(5, SPA_VIDEO_FORMAT_BGRx,
            SPA_VIDEO_FORMAT_BGRx, SPA_VIDEO_FORMAT_BGRA, SPA_VIDEO_FORMAT_RGBx, SPA_VIDEO_FORMAT_RGBA),
        SPA_FORMAT_VIDEO_framerate, SPA_POD_Fraction(&SPA_FRACTION(0, 1)),
        SPA_FORMAT_VIDEO_maxFramerate, SPA_POD_CHOICE_RANGE_Fraction(
            &SPA_FRACTION(app.fps, 1), &SPA_FRACTION(0, 1), &SPA_FRACTION(app.fps, 1)), 0);
    if (app.mirror)
        spa_pod_builder_add(&b, SPA_FORMAT_VIDEO_size, SPA_POD_CHOICE_RANGE_Rectangle(
            &SPA_RECTANGLE(want_w, want_h), &SPA_RECTANGLE(1, 1), &SPA_RECTANGLE(16384, 16384)), 0);
    else
        spa_pod_builder_add(&b, SPA_FORMAT_VIDEO_size, SPA_POD_Rectangle(&SPA_RECTANGLE(want_w, want_h)), 0);
    params[0] = spa_pod_builder_pop(&b, &f);
    app.width = 0; /* set again when the format is negotiated */

    if (pw_stream_connect(app.stream, PW_DIRECTION_INPUT, node,
                          PW_STREAM_FLAG_AUTOCONNECT | PW_STREAM_FLAG_MAP_BUFFERS,
                          params, 1) < 0) {
        fprintf(stderr, "extendx-capture: could not connect to node %u\n", node);
        return 4;
    }
    pw_main_loop_run(app.loop);

    pw_stream_destroy(app.stream);
    pw_main_loop_destroy(app.loop);
    gst_element_set_state(app.pipeline, GST_STATE_NULL);
    return 0;
}
