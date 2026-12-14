package com.extendx.display

import android.media.MediaCodec
import android.media.MediaCodecList
import android.media.MediaFormat
import android.os.Build
import android.util.Log
import android.view.Surface
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.DataInputStream
import java.io.IOException
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong
import kotlin.concurrent.thread

/**
 * Talks to extendx_host.py. Connection does the hello ({"name","width","height","codecs",...}),
 * the key exchange and pairing; from then on both directions are encrypted records:
 *   <- {"codec","width","height","mode","modes","pen"} + "\n"   (or {"error"})
 *   <- frames: u32 length, u8 flags (1 = keyframe, 2 = config JSON {codec,width,height}), u64 pts_us, payload
 *   -> input:  u8 type (1 touch, 2 keyframe request, 3 frame ack, 4 resize w=x h=y, 5 fps, 6 bye, 7 ping,
 *              8 mode x=0 extend / x=1 mirror / x=2 one window (y = its place in the list),
 *              9 pen (action, flags, x, y),
 *              10 pen axes (action = tilt x, slot = tilt y in degrees, x = pressure); 10 precedes 9,
 *              11 key (action 1 press / 0 release, x = X keysym)), 12 sound, 13 window list,
 *              21 files shared (x = 1 on / 0 off),
 *              u8 action, u8 slot, f32 x, f32 y
 *           or 20 a file answer: u8 type, u8 0, u8 0, u32 id, u32 length, then the answer
 *   <- frames with flag 128 are file requests (FileServer; only if our hello said "files")
 *      Every received frame is acked; the host keeps at most a few frames in flight,
 *      so a slow link drops frames instead of building up seconds of lag.
 */
class StreamClient(
    private val host: String,
    private val port: Int,
    private val surface: Surface,
    private val screenW: Int,
    private val screenH: Int,
    private val deviceName: String,
    private val listener: Listener,
    private val fps: Int = 60,
    private val deviceId: String = "",
    private val pairing: PairingStore? = null,
    /** Stream over the USB cable (accessory mode) instead of the network. */
    private val usb: UsbLink? = null,
    /** Mirror the computer's screen instead of adding a display. */
    private val mirror: Boolean = false,
    /** Play the computer's sound here (it can be switched while connected). */
    private val sound: Boolean = false,
    /** Answers the computer's file requests (null: this device never offers its files). */
    private val files: FileServer? = null,
) {
    /** Keys from pairing, one per computer. */
    interface PairingStore {
        fun key(hostId: String): String?
        fun saveKey(hostId: String, key: String)
        fun forget(hostId: String)
    }

    private val conn = Connection(host, port, usb, deviceId, pairing, object : Connection.Listener {
        override fun onStatus(text: String) = listener.onStatus(text)
        override fun onPinRequired(hostName: String, triesLeft: Int, wrong: Boolean) =
            listener.onPinRequired(hostName, triesLeft, wrong)
        override fun onPaired(hostName: String) = listener.onPaired(hostName)
    })

    /** Answer to onPinRequired. */
    fun submitPin(pin: String) = conn.submitPin(pin)
    fun cancelPin() = conn.cancelPin()

    interface Listener {
        fun onStatus(text: String)
        fun onStarted(width: Int, height: Int)
        fun onFirstFrame()
        /** A resize / mode switch asked for earlier has taken effect (new stream arrived). */
        fun onChangeApplied() {}
        fun onClosed(error: String?)
        /** Cursor hotspot position in stream pixels (called on the network thread). */
        fun onCursor(x: Int, y: Int, visible: Boolean) {}
        /** New cursor image (RGBA) with its hotspot (called on the network thread). */
        fun onSprite(hotX: Int, hotY: Int, bitmap: android.graphics.Bitmap) {}
        /** First connection to this computer: ask for the PIN it shows, then submitPin(). */
        fun onPinRequired(hostName: String, triesLeft: Int, wrong: Boolean) {}
        fun onPaired(hostName: String) {}
        /** The computer's open windows (title, app), most recent first; [shown] is the one on
         *  this screen now, or -1. Null: the computer can't list them (GNOME Helper is off).
         *  Pictures of them follow in onWindowPicture with the same [gen]. */
        fun onWindows(windows: List<Pair<String, String>>?, shown: Int, gen: Int) {}
        /** A picture of window [index] of list [gen] (called on the network thread). */
        fun onWindowPicture(gen: Int, index: Int, bitmap: android.graphics.Bitmap) {}
        /** The window shown here closed; the computer is extending its desktop again. */
        fun onWindowClosed() {}
    }

    @Volatile private var running = true
    @Volatile private var out: OutputStream? = null
    private val sender = Executors.newSingleThreadExecutor()
    private var mime = MediaFormat.MIMETYPE_VIDEO_AVC
    @Volatile private var codec: MediaCodec? = null
    @Volatile private var decoderGen = 0
    @Volatile private var shownFirst = false
    /** When a resize or mode switch was asked for (0 = none pending). */
    @Volatile private var changeRequestedAt = 0L
    private var render: Thread? = null

    /** Counters for the on-screen FPS overlay (read and diffed once a second). */
    val renderedFrames = AtomicInteger()
    val receivedBytes = AtomicLong()
    /** Decoder delay: time from handing a frame to the decoder until it comes out (sum, count). */
    val decodeNanos = AtomicLong()
    val decodedFrames = AtomicInteger()
    val worstDecodeNanos = AtomicLong()
    private val queuedAt = java.util.concurrent.ConcurrentHashMap<Long, Long>()

    /** Mirroring the computer's screen (true) or extending it (false). */
    @Volatile var mirroring = false
        private set
    /** The computer can switch between extending and mirroring (newer hosts only). */
    @Volatile var canMirror = false
    /** Older hosts only extend and omit the list of modes. */
    @Volatile var canExtend = true
        private set
    @Volatile var touchEnabled = true
        private set
    /** The computer can show one of its windows here (newer hosts only). */
    @Volatile var canWindow = false
    /** Showing one of the computer's windows (then [mirroring] is true too). */
    @Volatile var windowShown = false
        private set
    /** The computer makes a portrait monitor when we ask for an upright size. */
    @Volatile var canRotate = false
    /** The computer can send its sound here. */
    @Volatile var canAudio = false
    /** Its sound is meant to play here (as last asked). */
    @Volatile var soundHere = sound
        private set
    private var player: AudioPlayer? = null
        private set
    /** The computer turns the pen into a pressure-sensitive tablet pen (else: a finger). */
    @Volatile var penEnabled = false
        private set
    /** The computer accepts keys from the shortcut bar. */
    @Volatile var keysEnabled = false
        private set
    /** The computer can open this device's files (newer hosts only). */
    @Volatile var canFiles = false
        private set
    /** This device's files are open on the computer (as last asked). */
    val filesShared: Boolean get() = files?.enabled == true

    /** Share this device's files with the computer, or stop. */
    fun setFilesShared(on: Boolean) {
        val f = files ?: return
        f.enabled = on
        if (canFiles) send(FileServer.MSG_FILES, 0, 0, if (on) 1f else 0f, 0f)
    }

    /** The computer knows about pens at all (it says whether pressure works). */
    @Volatile var penKnown = false
        private set

    /** Size of the display currently being streamed. */
    @Volatile var streamW = 0
        private set
    @Volatile var streamH = 0
        private set
    private var netThread: Thread? = null

    fun start() {
        netThread = thread(name = "extendx-net") { run() }
    }

    fun stop() {
        if (running) {
            // Tell the computer we're leaving. Over USB there is no "connection closed",
            // and this also lets the cable's reader finish so the next session can open it.
            send(6, 0, 0, 0f, 0f)
            sender.shutdown()
            try { sender.awaitTermination(300, TimeUnit.MILLISECONDS) } catch (_: InterruptedException) {}
        }
        running = false
        conn.close()             // also unblocks a pending PIN prompt
        sender.shutdownNow()
    }

    fun sendTouch(action: Int, slot: Int, x: Float, y: Float) = send(1, action, slot, x, y)

    /** Press or release a key on the computer (X keysym, e.g. 0xffe3 = left Ctrl). */
    fun sendKey(keysym: Int, pressed: Boolean) = send(11, if (pressed) 1 else 0, 0, keysym.toFloat(), 0f)

    /** Pen sample: axes first, then position and state (the computer pairs them up). */
    fun sendPen(action: Int, flags: Int, x: Float, y: Float, pressure: Float, tiltX: Int, tiltY: Int) {
        send(10, tiltX and 0xff, tiltY and 0xff, pressure, 0f)
        send(9, action, flags, x, y)
    }

    private fun requestKeyframe() = send(2, 0, 0, 0f, 0f)

    private fun ack() = send(3, 0, 0, 0f, 0f)

    /** Ask the computer to resize the virtual monitor; it answers with a config packet. */
    fun requestResize(w: Int, h: Int) {
        changeRequestedAt = android.os.SystemClock.elapsedRealtime()
        send(4, 0, 0, w.toFloat(), h.toFloat())
    }

    /** Ask the computer for a different frame rate (it restarts capture at that rate). */
    fun requestFps(fps: Int) = send(5, 0, 0, fps.toFloat(), 0f)

    /** Switch between mirroring the computer's screen and extending it (same connection). */
    /** Play the computer's sound here (true) or on the computer again (false). */
    fun requestSound(on: Boolean) {
        soundHere = on
        send(12, 0, 0, if (on) 1f else 0f, 0f)
    }

    fun requestMode(mirror: Boolean) {
        mirroring = mirror
        windowShown = false
        changeRequestedAt = android.os.SystemClock.elapsedRealtime()
        send(8, 0, 0, if (mirror) 1f else 0f, 0f)
    }

    /** Ask for the computer's open windows; the answer comes to Listener.onWindows. */
    fun requestWindows() = send(13, 0, 0, 0f, 0f)

    /** Show the window at this place in the list last given to Listener.onWindows. */
    fun requestWindow(index: Int) {
        mirroring = true
        windowShown = true
        changeRequestedAt = android.os.SystemClock.elapsedRealtime()
        send(8, 0, 0, 2f, index.toFloat())
    }

    /** A file answer, from FileServer's threads. Each write is one encrypted record, so it
     *  never splits another message; touches and acks slip in between answers. */
    internal fun writeFileAnswer(msg: ByteArray) {
        if (!running) throw IOException("closed")
        (out ?: throw IOException("not connected")).write(msg)
    }

    private fun send(type: Int, action: Int, slot: Int, x: Float, y: Float) {
        if (!running) return
        val msg = ByteBuffer.allocate(11).order(ByteOrder.BIG_ENDIAN)
            .put(type.toByte()).put(action.toByte()).put(slot.coerceIn(0, 255).toByte())
            .putFloat(x).putFloat(y).array()
        try {
            sender.execute {
                try { out?.write(msg) } catch (_: IOException) {}
            }
        } catch (_: Exception) { /* executor shut down */ }
    }

    private fun run() {
        var error: String? = null
        try {
            val hello = JSONObject()
                .put("v", 1)
                .put("name", deviceName)
                .put("width", screenW)
                .put("height", screenH)
                .put("codecs", JSONArray(supportedCodecs()))
                .put("acks", true)
                .put("fps", fps)
                .put("cursor", true) // we draw the cursor ourselves (smooth over still windows)
                .put("heartbeat", true) // ping every second, so the computer notices if we vanish
                .put("mode", if (mirror) "mirror" else "extend")
                .put("pen", true)   // we send pen pressure and tilt when the computer allows it
                .put("rotate", true) // an upright size means a portrait monitor
                .put("audio", if (sound) "on" else "off")   // we can play the computer's sound
            if (files != null) hello.put("files", true)     // we can answer file requests
            val header = conn.open(hello)
            out = conn.output
            val input = DataInputStream(BufferedInputStream(conn.input, 1 shl 16))
            if (header.has("error")) throw IOException(header.getString("error"))
            mirroring = header.optString("mode") == "mirror"
            listener.onStatus(if (mirroring) "Mirroring screen…" else "Adding display…")
            touchEnabled = header.optBoolean("touch", true)
            penKnown = header.has("pen")
            canRotate = header.optBoolean("rotate", false)
            canAudio = header.optBoolean("audio", false)
            keysEnabled = header.optBoolean("keys", false)
            penEnabled = header.optBoolean("pen", false)
            canFiles = files != null && header.optBoolean("files", false)
            if (canFiles && files!!.enabled) send(FileServer.MSG_FILES, 0, 0, 1f, 0f)
            val modes = header.optJSONArray("modes")?.let { m -> (0 until m.length()).map { m.optString(it) } }
                ?: emptyList()
            canMirror = "mirror" in modes
            canExtend = modes.isEmpty() || "extend" in modes
            canWindow = "window" in modes
            mime = if (header.getString("codec") == "vp8") MediaFormat.MIMETYPE_VIDEO_VP8
            else MediaFormat.MIMETYPE_VIDEO_AVC
            startDecoder(header.getInt("width"), header.getInt("height"))
            thread(name = "extendx-ping", isDaemon = true) {
                while (running) {
                    send(7, 0, 0, 0f, 0f)
                    try { Thread.sleep(1000) } catch (_: InterruptedException) { break }
                }
            }

            var frame = ByteArray(1 shl 20)
            var waitingForKey = false
            while (running) {
                val len = input.readInt()
                val flags = input.readUnsignedByte()
                val pts = input.readLong()
                if (len <= 0 || len > (64 shl 20)) throw IOException("corrupt stream")
                if (frame.size < len) frame = ByteArray(len + (len shr 1))
                input.readFully(frame, 0, len)
                receivedBytes.addAndGet(len + 13L)

                // A file request: answered from FileServer's own threads, never acked.
                if ((flags and FileServer.FLAG_FILE) != 0) {
                    files?.handle(frame, len)
                    continue
                }
                // The computer's sound: never acked, never waits behind video.
                if ((flags and FLAG_AUDIO) != 0) {
                    if (soundHere) (player ?: AudioPlayer().also { player = it }).write(frame, 0, len)
                    continue
                }
                // One-window mode: the window list, or news that the shown window closed.
                if ((flags and FLAG_WINDOWS) != 0) {
                    val msg = JSONObject(String(frame, 0, len, Charsets.UTF_8))
                    when {
                        msg.optBoolean("closed") -> {
                            windowShown = false
                            mirroring = false
                            listener.onWindowClosed()
                        }
                        msg.has("windows") -> {
                            val arr = msg.getJSONArray("windows")
                            listener.onWindows((0 until arr.length()).map {
                                val w = arr.getJSONObject(it)
                                w.optString("title") to w.optString("app")
                            }, msg.optInt("shown", -1), msg.optInt("gen", 0))
                        }
                        else -> listener.onWindows(null, -1, 0)
                    }
                    continue
                }
                if ((flags and FLAG_THUMB) != 0) {
                    if (len > 4) {
                        val b = ByteBuffer.wrap(frame, 0, len)
                        val gen = b.short.toInt() and 0xFFFF
                        val index = b.short.toInt() and 0xFFFF
                        android.graphics.BitmapFactory.decodeByteArray(frame, 4, len - 4)
                            ?.let { listener.onWindowPicture(gen, index, it) }
                    }
                    continue
                }
                // Cursor packets: tiny, never acked, never wait behind video.
                if ((flags and FLAG_CURSOR) != 0) {
                    val b = ByteBuffer.wrap(frame, 0, len)
                    listener.onCursor(b.int, b.int, b.get().toInt() != 0)
                    continue
                }
                if ((flags and FLAG_SPRITE) != 0) {
                    val b = ByteBuffer.wrap(frame, 0, len)
                    val hx = b.int
                    val hy = b.int
                    val w = b.int
                    val h = b.int
                    if (w in 1..512 && h in 1..512 && len >= 16 + w * h * 4) {
                        val bmp = android.graphics.Bitmap.createBitmap(w, h, android.graphics.Bitmap.Config.ARGB_8888)
                        bmp.copyPixelsFromBuffer(ByteBuffer.wrap(frame, 16, w * h * 4))
                        listener.onSprite(hx, hy, bmp)
                    }
                    continue
                }
                ack()

                if ((flags and FLAG_CONFIG) != 0) {
                    // The computer resized the display: rebuild the decoder for the new size.
                    val cfg = JSONObject(String(frame, 0, len, Charsets.UTF_8))
                    stopDecoder()
                    startDecoder(cfg.getInt("width"), cfg.getInt("height"))
                    waitingForKey = true
                    continue
                }

                val key = (flags and FLAG_KEYFRAME) != 0
                // The computer restarts its encoder for a resize or mode switch, and the new
                // stream opens with a keyframe. The size may not change (a mirrored picture is
                // never enlarged), so this, not a new decoder, says the change is done.
                // Keyframes in the first moment may still be from the old stream.
                val asked = changeRequestedAt
                if (key && asked != 0L && android.os.SystemClock.elapsedRealtime() - asked > 250) {
                    changeRequestedAt = 0L
                    listener.onChangeApplied()
                }
                if (waitingForKey && !key) continue
                waitingForKey = false

                val c = codec ?: continue
                val idx = c.dequeueInputBuffer(200_000)
                if (idx < 0) { // decoder is behind: drop and resync on next keyframe
                    waitingForKey = true
                    requestKeyframe()
                    continue
                }
                val buf = c.getInputBuffer(idx)!!
                buf.clear()
                if (len > buf.capacity()) {
                    c.queueInputBuffer(idx, 0, 0, pts, 0)
                    waitingForKey = true
                    requestKeyframe()
                    continue
                }
                buf.put(frame, 0, len)
                if (queuedAt.size > 256) queuedAt.clear()
                queuedAt[pts] = System.nanoTime()
                c.queueInputBuffer(idx, 0, len, pts, if (key) MediaCodec.BUFFER_FLAG_KEY_FRAME else 0)
            }
        } catch (e: Exception) {
            if (running) {
                Log.w(TAG, "stream ended", e)
                error = e.message ?: e.javaClass.simpleName
            }
        } finally {
            running = false
            conn.close()
            sender.shutdownNow()
            files?.close()
            stopDecoder()
            player?.close()
            player = null
            listener.onClosed(error)
        }
    }

    private fun startDecoder(w: Int, h: Int) {
        fun format(topSpeed: Boolean) = MediaFormat.createVideoFormat(mime, w, h).apply {
            setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, maxOf(w * h, 2 shl 20))
            if (Build.VERSION.SDK_INT >= 30) setInteger(MediaFormat.KEY_LOW_LATENCY, 1)
            setInteger(MediaFormat.KEY_PRIORITY, 0) // realtime
            // Vendor low-latency switches (ignored by decoders that don't know them):
            setInteger("vendor.qti-ext-dec-low-latency.enable", 1)          // Qualcomm
            setInteger("vendor.qti-ext-dec-picture-order.enable", 1)       // Qualcomm
            setInteger("vendor.rtc-ext-dec-low-latency.enable", 1)         // Samsung Exynos
            setInteger("vendor.low-latency.enable", 1)                     // MediaTek / Amlogic
            setInteger("vendor.hisi-ext-low-latency-video-dec.video-scene-for-low-latency-req", 1)
            setInteger("vendor.hisi-ext-low-latency-video-dec.video-scene-for-low-latency-rdy", -1)
            // Top speed: otherwise the decoder clocks down between sparse frames (typing sends
            // one frame per key) and each lone frame decodes slowly.
            if (topSpeed) setInteger(MediaFormat.KEY_OPERATING_RATE, Short.MAX_VALUE.toInt())
        }
        var c = pickDecoder(mime)
        try {
            c.configure(format(topSpeed = true), surface, null, 0)
            c.start()
        } catch (e: Exception) {
            // Some decoders refuse an operating rate they can't promise: use the defaults.
            Log.w(TAG, "decoder refused top speed, using defaults", e)
            try { c.release() } catch (_: Exception) {}
            c = pickDecoder(mime)
            c.configure(format(topSpeed = false), surface, null, 0)
            c.start()
        }
        codec = c
        shownFirst = false // report the first frame of every decoder (initial + after resize)
        streamW = w
        streamH = h
        val gen = ++decoderGen
        render = thread(name = "extendx-render") { renderLoop(c, gen) }
        listener.onStarted(w, h)
    }

    private fun stopDecoder() {
        decoderGen++ // tells the render thread to exit
        render?.join(500)
        render = null
        codec?.let {
            try { it.stop() } catch (_: Exception) {}
            try { it.release() } catch (_: Exception) {}
        }
        codec = null
    }

    private fun renderLoop(c: MediaCodec, gen: Int) {
        val info = MediaCodec.BufferInfo()
        while (running && gen == decoderGen) {
            val i = try {
                c.dequeueOutputBuffer(info, 20_000)
            } catch (e: IllegalStateException) {
                break
            }
            if (i >= 0) {
                queuedAt.remove(info.presentationTimeUs)?.let { t ->
                    val d = System.nanoTime() - t
                    decodeNanos.addAndGet(d)
                    decodedFrames.incrementAndGet()
                    worstDecodeNanos.accumulateAndGet(d) { a, b -> maxOf(a, b) }
                }
                try {
                    // If more decoded frames are already waiting, skip straight to the newest one.
                    var latest = i
                    while (true) {
                        val next = try { c.dequeueOutputBuffer(info, 0) } catch (e: IllegalStateException) { -1 }
                        if (next < 0) break
                        c.releaseOutputBuffer(latest, false)
                        latest = next
                    }
                    c.releaseOutputBuffer(latest, true) // show immediately
                } catch (e: IllegalStateException) {
                    // The surface went away (screen closed) or the decoder was stopped mid-frame:
                    // CodecException is an IllegalStateException. Just stop rendering.
                    break
                }
                renderedFrames.incrementAndGet()
                if (!shownFirst) {
                    shownFirst = true
                    listener.onFirstFrame()
                }
            }
        }
    }

    /** Name of the decoder in use, for the on-screen overlay. */
    @Volatile var decoderName = ""
        private set

    /**
     * Prefer a hardware decoder that advertises the low-latency feature. Many chips ship a
     * separate one (e.g. MediaTek "c2.mtk.avc.decoder.lowlatency"); createDecoderByType()
     * returns the regular decoder, which holds a few frames back and adds lag.
     */
    private fun pickDecoder(mime: String): MediaCodec {
        val candidates = MediaCodecList(MediaCodecList.REGULAR_CODECS).codecInfos.filter { info ->
            !info.isEncoder && !info.name.endsWith(".secure") &&
                info.supportedTypes.any { it.equals(mime, ignoreCase = true) }
        }
        fun lowLatency(info: android.media.MediaCodecInfo) = Build.VERSION.SDK_INT >= 30 &&
            info.getCapabilitiesForType(mime).isFeatureSupported(
                android.media.MediaCodecInfo.CodecCapabilities.FEATURE_LowLatency)
        fun hardware(info: android.media.MediaCodecInfo) =
            if (Build.VERSION.SDK_INT >= 29) info.isHardwareAccelerated else !info.name.startsWith("c2.android")
        val best = candidates.firstOrNull { lowLatency(it) && hardware(it) }
            ?: candidates.firstOrNull { hardware(it) }
            ?: candidates.firstOrNull()
        Log.i(TAG, "decoder: ${best?.name} (of ${candidates.map { it.name }})")
        val codec = best?.let { MediaCodec.createByCodecName(it.name) } ?: MediaCodec.createDecoderByType(mime)
        decoderName = codec.name
        return codec
    }

    private fun supportedCodecs(): List<String> {
        val types = MediaCodecList(MediaCodecList.REGULAR_CODECS).codecInfos
            .filter { !it.isEncoder }
            .flatMap { it.supportedTypes.map { t -> t.lowercase() } }
            .toSet()
        return buildList {
            if (MediaFormat.MIMETYPE_VIDEO_AVC in types) add("h264")
            if (MediaFormat.MIMETYPE_VIDEO_VP8 in types) add("vp8")
        }.ifEmpty { listOf("h264") }
    }

    companion object {
        private const val TAG = "ExtendX"
        private const val FLAG_KEYFRAME = 1
        private const val FLAG_CONFIG = 2
        private const val FLAG_CURSOR = 4
        private const val FLAG_SPRITE = 8
        private const val FLAG_AUDIO = 16
        private const val FLAG_WINDOWS = 32
        private const val FLAG_THUMB = 64
    }
}
