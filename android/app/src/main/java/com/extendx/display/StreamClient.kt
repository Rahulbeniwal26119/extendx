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
import java.io.ByteArrayOutputStream
import java.io.DataInputStream
import java.io.IOException
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.Executors
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong
import kotlin.concurrent.thread

/**
 * Talks to extendx_host.py (see Secure for the cryptography):
 *   -> {"name","width","height","codecs","device_id","auth":true,"enc":2,"commit"} + "\n"
 *   <- {"auth":"hello","enc":2,"host_id","host","nonce","known","open","pub"}
 *   -> {"pub", "proof"} if paired, else {"pub","pair":true}
 *   <- {"auth":"ok"}  or  {"auth":"pin"} -> (PIN checked here) {"confirm"} or {"cancel":true}
 *                          <- {"auth":"paired"}  (both sides derive the pairing key)
 *   From here on both directions are encrypted records (u32 length + AES-GCM):
 *   <- {"codec","width","height","mode","modes","pen"} + "\n"   (or {"error"})
 *   <- frames: u32 length, u8 flags (1 = keyframe, 2 = config JSON {codec,width,height}), u64 pts_us, payload
 *   -> input:  u8 type (1 touch, 2 keyframe request, 3 frame ack, 4 resize w=x h=y, 5 fps, 6 bye, 7 ping,
 *              8 mode x=0 extend / x=1 mirror / x=2 one window (y = its place in the list),
 *              9 pen (action, flags, x, y),
 *              10 pen axes (action = tilt x, slot = tilt y in degrees, x = pressure); 10 precedes 9,
 *              11 key (action 1 press / 0 release, x = X keysym)), 12 sound, 13 window list,
 *              u8 action, u8 slot, f32 x, f32 y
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
) {
    /** Keys from pairing, one per computer. */
    interface PairingStore {
        fun key(hostId: String): String?
        fun saveKey(hostId: String, key: String)
        fun forget(hostId: String)
    }

    private val pinQueue = LinkedBlockingQueue<String>()

    /** Answer to onPinRequired. */
    fun submitPin(pin: String) { pinQueue.offer(pin) }
    fun cancelPin() { pinQueue.offer(CANCEL) }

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
    @Volatile private var gotGreeting = false
    @Volatile private var socket: Socket? = null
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
    /** The computer knows about pens at all (it says whether pressure works). */
    @Volatile var penKnown = false
        private set

    /** Size of the display currently being streamed. */
    @Volatile var streamW = 0
        private set
    @Volatile var streamH = 0
        private set
    private var netThread: Thread? = null
    /** This session's key-exchange key pair. */
    private val eph by lazy { Secure.Ephemeral() }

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
        pinQueue.offer(CANCEL)   // unblock a pending PIN prompt
        try { socket?.close() } catch (_: IOException) {}
        usb?.close()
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
            var input: DataInputStream
            if (usb != null) {
                listener.onStatus("Connecting over the USB cable…")
                input = DataInputStream(BufferedInputStream(usb.input, 1 shl 16))
                out = usb.output
            } else {
                listener.onStatus("Connecting to $host…")
                val s = Socket()
                s.tcpNoDelay = true
                s.receiveBufferSize = 256 shl 10
                s.connect(InetSocketAddress(host, port), 5000)
                socket = s
                input = DataInputStream(BufferedInputStream(s.getInputStream(), 1 shl 16))
                out = s.getOutputStream()
            }

            val hello = JSONObject()
                .put("v", 1)
                .put("name", deviceName)
                .put("width", screenW)
                .put("height", screenH)
                .put("codecs", JSONArray(supportedCodecs()))
                .put("acks", true)
                .put("fps", fps)
                .put("cursor", true) // we draw the cursor ourselves (smooth over still windows)
                .put("device_id", deviceId)
                .put("auth", true)
                .put("heartbeat", true) // ping every second, so the computer notices if we vanish
                .put("mode", if (mirror) "mirror" else "extend")
                .put("pen", true)   // we send pen pressure and tilt when the computer allows it
                .put("rotate", true) // an upright size means a portrait monitor
                .put("audio", if (sound) "on" else "off")   // we can play the computer's sound
                .put("enc", Secure.VERSION)
                .put("commit", eph.commit)   // our key's hash: we can't swap keys mid-handshake
            if (usb != null) hello.put("link", "usb")
            writeLine(hello)
            if (usb != null) {
                // Over the cable a greeting can be lost behind leftovers of a killed session.
                // Saying hello again starts a fresh session on the computer's side.
                thread(name = "extendx-hello", isDaemon = true) {
                    repeat(4) {
                        try { Thread.sleep(2500) } catch (_: InterruptedException) { return@thread }
                        if (gotGreeting || !running) return@thread
                        Log.i(TAG, "no greeting over USB yet, saying hello again")
                        try { sender.execute { try { writeLine(hello) } catch (_: IOException) {} } }
                        catch (_: Exception) { return@thread }
                    }
                }
            }

            val (header, secureInput) = authenticate(input)
            input = DataInputStream(BufferedInputStream(secureInput, 1 shl 16))
            if (header.has("error")) throw IOException(header.getString("error"))
            mirroring = header.optString("mode") == "mirror"
            listener.onStatus(if (mirroring) "Mirroring screen…" else "Adding display…")
            touchEnabled = header.optBoolean("touch", true)
            penKnown = header.has("pen")
            canRotate = header.optBoolean("rotate", false)
            canAudio = header.optBoolean("audio", false)
            keysEnabled = header.optBoolean("keys", false)
            penEnabled = header.optBoolean("pen", false)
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
            try { socket?.close() } catch (_: IOException) {}
            usb?.close()
            sender.shutdownNow()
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

    private fun writeLine(obj: JSONObject) {
        out!!.write((obj.toString() + "\n").toByteArray())
        out!!.flush()
    }

    /** Key exchange and pairing. Switches both directions to encrypted, then returns the
     *  stream header and the decrypting input stream. */
    private fun authenticate(input: DataInputStream): Pair<JSONObject, java.io.InputStream> {
        var hostId = ""
        var hostName = host.ifEmpty { "your computer" }
        var greeted = false
        var z: ByteArray? = null
        var t: ByteArray? = null
        var pairKey: ByteArray? = null
        while (true) {
            var line = readLine(input)
            if (!greeted && usb != null) {
                // The cable may still hold an earlier session's messages (a greeting and PIN
                // request nobody read). Acting on those checks the PIN against the wrong key
                // exchange, so skip everything until the greeting that answers our hello.
                var skipped = 0
                var found: String? = greeting(line)
                while (found == null) {
                    if (++skipped > 2000) throw IOException("no answer from the computer")
                    line = readLine(input)
                    found = greeting(line)
                }
                if (skipped > 0) Log.i(TAG, "skipped $skipped stale line(s) on the cable")
                line = found
            }
            greeted = true
            val msg = JSONObject(line)
            when (msg.optString("auth")) {
                "" -> {
                    if (msg.has("error")) throw IOException(msg.getString("error"))
                    // An unencrypted stream: only a computer with an old ExtendX sends this.
                    throw IOException(UPDATE_COMPUTER)
                }
                "hello" -> {
                    gotGreeting = true
                    if (msg.optInt("enc") != Secure.VERSION) throw IOException(UPDATE_COMPUTER)
                    hostId = msg.optString("host_id")
                    hostName = msg.optString("host", host)
                    val hostPub = android.util.Base64.decode(msg.getString("pub"), android.util.Base64.DEFAULT)
                    val secret = eph.agree(hostPub)
                    val tr = Secure.transcript(deviceId, hostId, msg.getString("nonce"), eph.commit, hostPub, eph.public)
                    z = secret
                    t = tr
                    val reply = JSONObject().put("pub",
                        android.util.Base64.encodeToString(eph.public, android.util.Base64.NO_WRAP))
                    val key = pairing?.key(hostId)
                    if (msg.optBoolean("open")) {
                        // The computer runs without pairing (trusted networks only): encrypted, not paired.
                    } else if (msg.optBoolean("known") && key != null) {
                        val k = Secure.unhex(key)
                        pairKey = k
                        reply.put("proof", Secure.proof(k, tr))
                    } else {
                        if (key != null) pairing?.forget(hostId)   // the computer forgot us, or an old pairing
                        reply.put("pair", true)
                    }
                    writeLine(reply)
                }
                "pin" -> {
                    val tr = t ?: throw IOException("unexpected PIN request")
                    listener.onStatus("Pairing with $hostName…")
                    val expected = Secure.pin(tr)
                    var tries = msg.optInt("tries", 3)
                    var wrong = false
                    while (true) {
                        pinQueue.clear()
                        listener.onPinRequired(hostName, tries, wrong)
                        val pin = pinQueue.poll(PIN_TIMEOUT_S, TimeUnit.SECONDS)
                        if (pin == null || pin == CANCEL || !running) {
                            try { writeLine(JSONObject().put("cancel", true)) } catch (_: IOException) {}
                            throw IOException("pairing cancelled")
                        }
                        // The computer's PIN comes from this key exchange: a match means no one sits
                        // in between. It's checked here, so the PIN never crosses the network.
                        if (pin == expected) break
                        if (--tries <= 0) {
                            try { writeLine(JSONObject().put("cancel", true)) } catch (_: IOException) {}
                            throw IOException("wrong PIN, pairing failed")
                        }
                        wrong = true
                    }
                    writeLine(JSONObject().put("confirm", Secure.confirm(z!!, tr)))
                }
                "paired" -> {
                    val secret = z ?: throw IOException("unexpected pairing")
                    val key = Secure.pairingKey(secret, t!!)
                    pairing?.saveKey(hostId, Secure.hex(key))
                    listener.onPaired(hostName)
                    return encrypted(input, secret, key, t!!)
                }
                "ok" -> return encrypted(input, z ?: throw IOException("unexpected answer"), pairKey, t!!)
            }
        }
    }

    /** Switch both directions to encrypted records; read the (encrypted) stream header. */
    private fun encrypted(input: DataInputStream, z: ByteArray, pairKey: ByteArray?, t: ByteArray):
        Pair<JSONObject, java.io.InputStream> {
        val (toUs, fromUs) = Secure.sessionKeys(z, pairKey, t)
        out = Secure.Writer(out!!, fromUs)
        val reader = Secure.Reader(input, toUs)   // reads on from the same buffered stream
        return JSONObject(readLine(DataInputStream(reader))) to reader
    }

    /**
     * The computer's greeting to our hello, found in [line], or null. A greeting that echoes
     * another key's commit answered an earlier session's hello: it's stale. (Computers before
     * 0.2.1 don't echo it; their greeting is taken as it comes.)
     */
    private fun greeting(line: String): String? {
        if (!line.contains("\"auth\"")) return null
        var i = line.indexOf('{')
        while (i >= 0) {
            try {
                val msg = JSONObject(line.substring(i))
                if (msg.optString("auth") == "hello") {
                    val echoed = msg.optString("commit")
                    return if (echoed.isEmpty() || echoed == eph.commit) line.substring(i) else null
                }
            } catch (_: Exception) {}
            i = line.indexOf('{', i + 1)
        }
        return null
    }

    private fun readLine(input: DataInputStream): String {
        val bytes = ByteArrayOutputStream()
        while (true) {
            val b = input.read()
            if (b < 0) throw IOException("computer closed the connection")
            if (b == '\n'.code) break
            bytes.write(b)
            if (bytes.size() > 65536) throw IOException("bad header")
        }
        return bytes.toString("UTF-8")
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
        private const val CANCEL = "\u0000cancel"
        private const val UPDATE_COMPUTER =
            "Update ExtendX on the computer to connect: this app version needs an encrypted connection."
        private const val PIN_TIMEOUT_S = 115L   // the computer gives up after 120 s
        private const val FLAG_KEYFRAME = 1
        private const val FLAG_CONFIG = 2
        private const val FLAG_CURSOR = 4
        private const val FLAG_SPRITE = 8
        private const val FLAG_AUDIO = 16
        private const val FLAG_WINDOWS = 32
        private const val FLAG_THUMB = 64
    }
}
