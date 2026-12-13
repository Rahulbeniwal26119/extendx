package com.extendx.display

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioPlaybackCaptureConfiguration
import android.media.AudioRecord
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.media.projection.MediaProjection
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.os.PowerManager
import android.os.SystemClock
import android.util.DisplayMetrics
import android.util.Log
import android.view.Display
import android.view.Surface
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.DataInputStream
import java.io.IOException
import java.io.OutputStream
import java.nio.ByteBuffer
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread
import kotlin.math.roundToInt

/**
 * Shows this device's screen on a computer (its ExtendX opens a window for it), and lets the
 * computer's mouse and keyboard control it through ControlService.
 *
 * After the handshake (Connection, with "share": true in the hello) the stream runs the
 * other way round from a display session:
 *   -> packets: u32 length, u8 flags, u64 pts_us, payload; flags: 1 keyframe, 2 config JSON
 *      {codec,width,height} (before the first frame, and when the device turns), 16 sound
 *      (PCM s16le 48 kHz stereo), 32 info JSON {control,typing,sound,screen,dim,paused},
 *      64 ping, 128 bye
 *   <- 11-byte messages: u8 type, u8 action, u8 slot, f32 x, f32 y; types: 1 touch, 2 keyframe
 *      request, 3 frame ack, 6 bye, 7 ping, 11 key (slot = modifiers, x = X keysym), 12 sound
 *      (x 1 on / 0 off), 14 scroll (action, slot: signed tenths of a step; x, y), 15 Back /
 *      Home / … (action), 16 type a character (x = code point), 17 dim this screen (x 1 on,
 *      0 off)
 * The computer acks every frame; at most a few are in flight, so a slow link drops frames
 * here instead of building up delay.
 *
 * Android takes the screen capture away when the device locks. The session then pauses
 * (the connection and the window on the computer stay) until [resume] gets a new capture.
 */
class ShareSession(
    private val ctx: Context,
    @Volatile private var projection: MediaProjection,
    host: String,
    port: Int,
    usb: UsbLink?,
    private val listener: Listener,
) {
    interface Listener : Connection.Listener {
        /** The computer shows this screen now. */
        fun onSharing(hostName: String)
        /** The session is over ([error] null: ended normally). Called once. */
        fun onClosed(error: String?)
    }

    private val conn = Connection(host, port, usb, Pairing.deviceId(ctx), Pairing.store(ctx), listener)
    @Volatile private var running = true
    @Volatile private var out: OutputStream? = null
    private val control = Executors.newSingleThreadExecutor()   // small packets (ping, info, bye)
    private val captureThread = HandlerThread("extendx-capture").also { it.start() }
    private val captureHandler = Handler(captureThread.looper)

    // --- video
    @Volatile private var hostPlaysHigh = false     // the computer decodes the High profile
    private val encLock = Any()
    private var display: VirtualDisplay? = null
    private var encoder: MediaCodec? = null
    private var encoderSurface: Surface? = null
    private var drain: Thread? = null
    @Volatile private var encoderGen = 0
    private var size = 0 to 0
    private var csd: ByteArray? = null          // SPS/PPS, put in front of every keyframe
    private val inflight = AtomicInteger()
    @Volatile private var needKey = true
    @Volatile private var lastSyncRequest = 0L

    // --- sound
    @Volatile private var soundWanted = true
    private var recorder: AudioRecord? = null
    private var recordThread: Thread? = null
    private val soundLock = Any()

    // Keeps the screen from timing out while it's shown on the computer: when it goes off,
    // Android stops drawing it, and the window there would only show the lock screen.
    private var awake: PowerManager.WakeLock? = null
    // Keeps the connection up while the screen is off (paused), so it can carry on.
    private var cpu: PowerManager.WakeLock? = null

    /** No capture: the device locked. The connection stays; [resume] carries on. */
    @Volatile var paused = false
        private set
    @Volatile private var pausedAt = 0L

    @Volatile private var lastRx = SystemClock.elapsedRealtime()
    @Volatile private var closedCalled = false

    fun start() {
        thread(name = "extendx-share") { run() }
    }

    fun submitPin(pin: String) = conn.submitPin(pin)
    fun cancelPin() = conn.cancelPin()

    /** Android took the screen capture away (the device locked): stop capturing, but keep
     *  the connection, so the window on the computer stays and waits. */
    fun pause() {
        if (!running || paused) return
        paused = true
        pausedAt = SystemClock.elapsedRealtime()
        Log.i(TAG, "paused: the device locked")
        synchronized(soundLock) { stopRecording() }
        captureHandler.post {
            unregisterRotation()
            display?.release()
            display = null
            stopEncoder()
        }
        sendInfo()
    }

    /** Carry on with a new screen capture, in the same window on the computer. */
    fun resume(p: MediaProjection) {
        if (!running) return
        projection = p
        captureHandler.post {
            if (!running) return@post
            paused = false
            Log.i(TAG, "resumed")
            startCapture()
            if (soundWanted) setSound(true)
            sendInfo()
        }
    }

    /** End the session (from this device); [why] is shown here, null for "ended normally". */
    fun stop(why: String? = null) {
        if (!running) return
        sendControl(FLAG_BYE, byteArrayOf(0))
        control.shutdown()
        try { control.awaitTermination(300, TimeUnit.MILLISECONDS) } catch (_: InterruptedException) {}
        finish(why)
    }

    private fun run() {
        var error: String? = null
        try {
            val hello = JSONObject()
                .put("v", 1)
                .put("name", "${Build.MANUFACTURER} ${Build.MODEL}")
                .put("share", true)
                .put("heartbeat", true)
                .put("audio", if (canRecordSound()) "on" else "none")
            val header = conn.open(hello)
            if (header.has("error")) throw IOException(header.getString("error"))
            if (!header.optBoolean("share")) {
                throw IOException("Update ExtendX on the computer to show this screen there.")
            }
            out = conn.output
            hostPlaysHigh = header.optBoolean("high", false)
            val input = DataInputStream(BufferedInputStream(conn.input, 1 shl 14))
            lastRx = SystemClock.elapsedRealtime()
            listener.onSharing(conn.hostName)
            stayAwake(true)
            captureHandler.post { startCapture() }
            if (soundWanted) setSound(true)
            thread(name = "extendx-share-ping", isDaemon = true) { keepalive() }

            val msg = ByteArray(11)
            val b = ByteBuffer.wrap(msg)
            while (running) {
                input.readFully(msg)
                lastRx = SystemClock.elapsedRealtime()
                val type = msg[0].toInt() and 0xff
                val action = msg[1].toInt()          // signed where it's a scroll
                val slot = msg[2].toInt()
                val x = b.getFloat(3)
                val y = b.getFloat(7)
                when (type) {
                    MSG_ACK -> inflight.updateAndGet { maxOf(0, it - 1) }
                    MSG_KEYFRAME -> requestSync(force = true)
                    MSG_PING -> {}
                    MSG_BYE -> { running = false; error = CLOSED_ON_COMPUTER; break }
                    MSG_AUDIO -> if (paused) soundWanted = x >= 0.5f else setSound(x >= 0.5f)
                    MSG_TOUCH -> ControlService.instance?.touch(action and 0xff, x, y)
                    MSG_SCROLL -> ControlService.instance?.scroll(x, y, action / 10f, slot / 10f)
                    MSG_NAV -> ControlService.instance?.nav(action and 0xff)
                    MSG_TEXT -> ControlService.instance?.text(x.roundToInt())
                    MSG_KEY -> if (action and 0xff == 1) ControlService.instance?.key(x.roundToInt(), slot and 0xff)
                    MSG_DIM -> ControlService.instance?.setDim(x >= 0.5f)
                }
            }
        } catch (e: Exception) {
            if (running) {
                Log.w(TAG, "share ended", e)
                error = e.message ?: e.javaClass.simpleName
            }
        }
        finish(error)
    }

    private fun finish(error: String?) {
        synchronized(this) {
            if (closedCalled) return
            closedCalled = true
        }
        running = false
        control.shutdownNow()
        conn.close()
        setSound(false)
        stayAwake(false)
        ControlService.instance?.setDim(false)
        captureHandler.post {
            stopEncoder()
            display?.release()
            display = null
            unregisterRotation()
            captureThread.quitSafely()
        }
        listener.onClosed(error)
    }

    /** Ping the computer every second with how control and sound stand; give up on a
     *  computer that has been silent too long (over the cable nothing else says it's gone). */
    private fun keepalive() {
        while (running) {
            sendInfo()
            sendControl(FLAG_PING, byteArrayOf(0))
            try { Thread.sleep(1000) } catch (_: InterruptedException) { return }
            if (SystemClock.elapsedRealtime() - lastRx > SILENCE_MS) {
                Log.w(TAG, "the computer stopped responding")
                finish("The computer stopped responding.")
                return
            }
            if (paused && SystemClock.elapsedRealtime() - pausedAt > PAUSE_LIMIT_MS) {
                finish(STOPPED_ON_LOCK)       // nobody came back: don't keep the device awake
                return
            }
        }
    }

    private var lastInfo = ""

    /** How control, sound and the screen stand, when that changed. */
    private fun sendInfo() = synchronized(this) {
        val service = ControlService.instance
        val power = ctx.getSystemService(Context.POWER_SERVICE) as PowerManager
        val info = JSONObject()
            .put("control", service != null)
            .put("typing", service != null && Build.VERSION.SDK_INT >= 33)
            .put("sound", canRecordSound())
            .put("screen", power.isInteractive)
            .put("dim", service?.dimmed == true)
            .put("paused", paused)
            .toString()
        if (info != lastInfo) {
            sendControl(FLAG_INFO, info.toByteArray())
            lastInfo = info
        }
    }

    @SuppressLint("WakelockTimeout")    // held exactly while sharing; released in finish()
    private fun stayAwake(on: Boolean) = synchronized(this) {
        if (on && awake == null) {
            val power = ctx.getSystemService(Context.POWER_SERVICE) as PowerManager
            // Deprecated, but still the only way for a service to keep the screen on; "dim"
            // lets it go down to the dim level when untouched, as it would before turning off.
            @Suppress("DEPRECATION")
            awake = power.newWakeLock(PowerManager.SCREEN_DIM_WAKE_LOCK, "ExtendX:share").apply {
                setReferenceCounted(false)
                acquire()
            }
            cpu = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "ExtendX:link").apply {
                setReferenceCounted(false)
                acquire()
            }
        } else if (!on) {
            awake?.let { if (it.isHeld) it.release() }
            awake = null
            cpu?.let { if (it.isHeld) it.release() }
            cpu = null
        }
    }

    // --- packets

    private fun packet(flags: Int, data: ByteArray, off: Int, len: Int, pts: Long) {
        val o = out ?: return
        val b = ByteArray(13 + len)
        ByteBuffer.wrap(b).putInt(len).put(flags.toByte()).putLong(pts).put(data, off, len)
        o.write(b)      // one encrypted record
    }

    private fun sendControl(flags: Int, data: ByteArray) {
        if (!running) return
        try {
            control.execute {
                try { packet(flags, data, 0, data.size, 0) } catch (_: IOException) {}
            }
        } catch (_: Exception) { /* shut down */ }
    }

    // --- video: the screen, through the hardware encoder

    private fun screenMetrics(): DisplayMetrics {
        val dm = ctx.getSystemService(Context.DISPLAY_SERVICE) as DisplayManager
        val m = DisplayMetrics()
        @Suppress("DEPRECATION") dm.getDisplay(Display.DEFAULT_DISPLAY).getRealMetrics(m)
        return m
    }

    /** The picture's size: the screen's own (a scaled-down copy blurs text), smaller only if
     *  the encoder can't keep up with it at 60 fps. */
    private fun chooseSize(caps: MediaCodecInfo.VideoCapabilities?): Pair<Int, Int> {
        val m = screenMetrics()
        val wa = caps?.widthAlignment?.coerceAtLeast(2) ?: 16
        val ha = caps?.heightAlignment?.coerceAtLeast(2) ?: 16
        fun sized(scale: Float) =
            (m.widthPixels * scale / wa).roundToInt() * wa to (m.heightPixels * scale / ha).roundToInt() * ha
        for (needRate in listOf(true, false)) {
            var scale = minOf(1f, MAX_LONG.toFloat() / maxOf(m.widthPixels, m.heightPixels))
            repeat(12) {
                val (w, h) = sized(scale)
                if (caps == null) return w to h
                val ok = if (needRate) caps.areSizeAndRateSupported(w, h, 60.0) else caps.isSizeSupported(w, h)
                if (ok) return w to h
                scale *= 0.9f
            }
        }
        return sized(minOf(1f, 1920f / maxOf(m.widthPixels, m.heightPixels)))
    }

    /** Bits per second: enough that text stays sharp. Still screens cost far less (VBR). */
    private fun bitrateFor(w: Int, h: Int): Int {
        val full = (w.toLong() * h * 60 * BITS_PER_PIXEL).toLong().coerceIn(MIN_BITRATE.toLong(), MAX_BITRATE.toLong()).toInt()
        return if (conn.overUsb) full else minOf(full, WIFI_BITRATE)
    }

    /** The best H.264 profile the encoder offers that the computer can play: High compresses
     *  screens much better than Baseline. -> (profile, level), or null for the defaults. */
    private fun chooseProfile(caps: MediaCodecInfo.CodecCapabilities?): Pair<Int, Int>? {
        val levels = caps?.profileLevels ?: return null
        val wanted = buildList {
            if (hostPlaysHigh) {
                add(MediaCodecInfo.CodecProfileLevel.AVCProfileHigh)
                add(MediaCodecInfo.CodecProfileLevel.AVCProfileMain)
            }
            add(MediaCodecInfo.CodecProfileLevel.AVCProfileBaseline)
        }
        for (p in wanted) {
            val best = levels.filter { it.profile == p }.maxOfOrNull { it.level } ?: continue
            return p to best
        }
        return null
    }

    private fun startCapture() {
        if (!running) return
        try {
            synchronized(encLock) {
                val (enc, surface) = newEncoder()
                val m = screenMetrics()
                display = projection.createVirtualDisplay("ExtendX", size.first, size.second, m.densityDpi,
                    DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, surface, null, captureHandler)
                startDrain(enc)
            }
            registerRotation()
        } catch (e: Exception) {
            Log.w(TAG, "capture failed", e)
            finish("Couldn't capture the screen: ${e.message ?: e.javaClass.simpleName}")
        }
    }

    /** A new encoder for the screen's current shape; sends the computer the new size. */
    private fun newEncoder(): Pair<MediaCodec, Surface> {
        val enc = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
        val codecCaps = try {
            enc.codecInfo.getCapabilitiesForType(MediaFormat.MIMETYPE_VIDEO_AVC)
        } catch (_: Exception) { null }
        val (w, h) = chooseSize(codecCaps?.videoCapabilities)
        val bitrate = bitrateFor(w, h)
        val vbr = try {
            codecCaps?.encoderCapabilities?.isBitrateModeSupported(
                MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_VBR) == true
        } catch (_: Exception) { false }
        fun format(profile: Pair<Int, Int>?) = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, w, h).apply {
            setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface)
            setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
            if (vbr) setInteger(MediaFormat.KEY_BITRATE_MODE, MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_VBR)
            setInteger(MediaFormat.KEY_FRAME_RATE, 60)
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 10)        // and on request
            // A still screen sends no new frames; repeating the last one now and then makes
            // sure the encoder doesn't hold it back, and lets it sharpen the picture.
            setLong(MediaFormat.KEY_REPEAT_PREVIOUS_FRAME_AFTER, 100_000)
            setInteger(MediaFormat.KEY_PRIORITY, 0)                 // realtime
            // No B-frames: no reordering delay, whatever the profile.
            if (Build.VERSION.SDK_INT >= 29) setInteger(MediaFormat.KEY_MAX_B_FRAMES, 0)
            if (profile != null) {
                setInteger(MediaFormat.KEY_PROFILE, profile.first)
                setInteger(MediaFormat.KEY_LEVEL, profile.second)
            }
        }
        val chosen = chooseProfile(codecCaps)
        val attempts = if (chosen != null) listOf(chosen, null) else listOf(null)   // then its defaults
        var profile: Pair<Int, Int>? = null
        for ((i, attempt) in attempts.withIndex()) {
            try {
                enc.configure(format(attempt), null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
                profile = attempt
                break
            } catch (e: Exception) {
                if (i == attempts.lastIndex) throw e
                Log.w(TAG, "encoder refused profile $attempt, trying the next", e)
                enc.reset()
            }
        }
        val surface = enc.createInputSurface()
        enc.start()
        encoder = enc
        encoderSurface = surface
        size = w to h
        csd = null
        needKey = true
        inflight.set(0)
        val profileName = when (profile?.first) {
            MediaCodecInfo.CodecProfileLevel.AVCProfileHigh -> "High"
            MediaCodecInfo.CodecProfileLevel.AVCProfileMain -> "Main"
            MediaCodecInfo.CodecProfileLevel.AVCProfileBaseline -> "Baseline"
            else -> "default"
        }
        Log.i(TAG, "sharing the screen at ${w}x$h, $profileName profile, ${bitrate / 1_000_000} Mbit/s" +
            (if (vbr) " VBR" else "") + (if (conn.overUsb) " over USB" else " over the network") + ", with ${enc.name}")
        val cfg = JSONObject().put("codec", "h264").put("width", w).put("height", h)
            .put("profile", profileName).put("bitrate", bitrate).toString().toByteArray()
        try { packet(FLAG_CONFIG, cfg, 0, cfg.size, 0) } catch (e: IOException) { finish(e.message) }
        return enc to surface
    }

    private fun startDrain(enc: MediaCodec) {
        val gen = ++encoderGen
        drain = thread(name = "extendx-encode") { drainLoop(enc, gen) }
    }

    private fun stopEncoder() {
        synchronized(encLock) {
            encoderGen++
            drain?.join(500)
            drain = null
            encoder?.let {
                try { it.stop() } catch (_: Exception) {}
                try { it.release() } catch (_: Exception) {}
            }
            encoder = null
            encoderSurface?.release()
            encoderSurface = null
        }
    }

    private fun drainLoop(enc: MediaCodec, gen: Int) {
        val info = MediaCodec.BufferInfo()
        var bytes = ByteArray(1 shl 18)
        try {
            while (running && gen == encoderGen) {
                val i = enc.dequeueOutputBuffer(info, 100_000)
                if (i < 0) continue
                val buf = enc.getOutputBuffer(i)
                if (buf != null && info.size > 0) {
                    if (bytes.size < info.size) bytes = ByteArray(info.size + (info.size shr 1))
                    buf.position(info.offset)
                    buf.get(bytes, 0, info.size)
                    if (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0) {
                        csd = bytes.copyOf(info.size)
                    } else {
                        sendFrame(info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0, bytes, info.size,
                            info.presentationTimeUs)
                    }
                }
                enc.releaseOutputBuffer(i, false)
            }
        } catch (e: IllegalStateException) {
            // stopped while waiting (turned, or the session ended)
        } catch (e: IOException) {
            if (running) finish(e.message ?: "Lost the connection to the computer.")
        }
    }

    private fun sendFrame(key: Boolean, data: ByteArray, len: Int, pts: Long) {
        if (needKey && !key) return
        if (inflight.get() >= MAX_INFLIGHT) {
            // The link or the computer is behind: drop this frame, start again from a keyframe.
            needKey = true
            requestSync(force = false)
            return
        }
        needKey = false
        inflight.incrementAndGet()
        val c = csd
        if (key && c != null) {
            val both = ByteArray(c.size + len)
            System.arraycopy(c, 0, both, 0, c.size)
            System.arraycopy(data, 0, both, c.size, len)
            packet(FLAG_KEYFRAME, both, 0, both.size, pts)
        } else {
            packet(if (key) FLAG_KEYFRAME else 0, data, 0, len, pts)
        }
    }

    private fun requestSync(force: Boolean) {
        val now = SystemClock.elapsedRealtime()
        if (!force && now - lastSyncRequest < 250) return
        lastSyncRequest = now
        needKey = true
        try {
            encoder?.setParameters(Bundle().apply { putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0) })
        } catch (_: IllegalStateException) {}
    }

    // --- turning the device: a new encoder for the new shape, on the same virtual display

    private var rotationListener: DisplayManager.DisplayListener? = null

    private fun registerRotation() {
        val dm = ctx.getSystemService(Context.DISPLAY_SERVICE) as DisplayManager
        val l = object : DisplayManager.DisplayListener {
            override fun onDisplayAdded(displayId: Int) {}
            override fun onDisplayRemoved(displayId: Int) {}
            override fun onDisplayChanged(displayId: Int) {
                if (displayId != Display.DEFAULT_DISPLAY || !running) return
                val m = screenMetrics()
                val (w, h) = size
                if ((m.widthPixels > m.heightPixels) != (w > h)) reshape()
            }
        }
        rotationListener = l
        dm.registerDisplayListener(l, captureHandler)
    }

    private fun unregisterRotation() {
        rotationListener?.let {
            (ctx.getSystemService(Context.DISPLAY_SERVICE) as DisplayManager).unregisterDisplayListener(it)
        }
        rotationListener = null
    }

    private fun reshape() {
        val vd = display ?: return
        try {
            vd.surface = null
            stopEncoder()
            synchronized(encLock) {
                val (enc, surface) = newEncoder()
                vd.resize(size.first, size.second, screenMetrics().densityDpi)
                vd.surface = surface
                startDrain(enc)
            }
        } catch (e: Exception) {
            Log.w(TAG, "couldn't follow the rotation", e)
            finish("Couldn't follow the screen turning: ${e.message ?: e.javaClass.simpleName}")
        }
    }

    // --- sound: what apps play (Android 10+), sent as raw PCM

    private fun canRecordSound() = Build.VERSION.SDK_INT >= 29 &&
        ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    private fun setSound(on: Boolean) {
        soundWanted = on && running
        synchronized(soundLock) {
            if (on && running && !paused && recorder == null && canRecordSound()) startRecording()
            else if (!on || !running) stopRecording()
        }
    }

    @SuppressLint("MissingPermission")   // canRecordSound() checked it
    private fun startRecording() {
        if (Build.VERSION.SDK_INT < 29) return
        try {
            val cfg = AudioPlaybackCaptureConfiguration.Builder(projection)
                .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
                .addMatchingUsage(AudioAttributes.USAGE_GAME)
                .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
                .build()
            val format = AudioFormat.Builder()
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setSampleRate(RATE)
                .setChannelMask(AudioFormat.CHANNEL_IN_STEREO)
                .build()
            val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_STEREO, AudioFormat.ENCODING_PCM_16BIT)
            val rec = AudioRecord.Builder()
                .setAudioFormat(format)
                .setBufferSizeInBytes(maxOf(min, CHUNK * 8))
                .setAudioPlaybackCaptureConfig(cfg)
                .build()
            rec.startRecording()
            recorder = rec
            recordThread = thread(name = "extendx-sound", isDaemon = true) {
                val buf = ByteArray(CHUNK)
                try {
                    while (running && recorder === rec) {
                        val n = rec.read(buf, 0, buf.size)
                        if (n < 0) break
                        if (n > 0) packet(FLAG_AUDIO, buf, 0, n, 0)
                    }
                } catch (_: Exception) {}
            }
            Log.i(TAG, "sharing the sound")
        } catch (e: Exception) {
            Log.w(TAG, "couldn't capture the sound", e)
        }
    }

    private fun stopRecording() {
        val rec = recorder ?: return
        recorder = null
        try { rec.stop() } catch (_: Exception) {}
        recordThread?.join(300)
        recordThread = null
        rec.release()
    }

    companion object {
        private const val TAG = "ExtendX"
        /** Why a session ended when the window on the computer was closed. */
        const val CLOSED_ON_COMPUTER = "The window on the computer was closed."
        const val STOPPED_ON_LOCK = "The device stayed locked for a long time, so showing it on " +
            "the computer ended. Share again to carry on."
        private const val PAUSE_LIMIT_MS = 10 * 60_000L   // locked this long: end the session
        private const val MAX_LONG = 3840          // the picture's long side, at most
        private const val BITS_PER_PIXEL = 0.1      // per frame, at 60 fps
        private const val MIN_BITRATE = 10_000_000
        private const val MAX_BITRATE = 40_000_000  // over the USB cable or USB tethering
        private const val WIFI_BITRATE = 20_000_000
        private const val MAX_INFLIGHT = 4
        private const val SILENCE_MS = 6_000L
        private const val RATE = 48000
        private const val CHUNK = 1920             // 10 ms of 48 kHz stereo 16-bit

        private const val FLAG_KEYFRAME = 1
        private const val FLAG_CONFIG = 2
        private const val FLAG_AUDIO = 16
        private const val FLAG_INFO = 32
        private const val FLAG_PING = 64
        private const val FLAG_BYE = 128

        private const val MSG_TOUCH = 1
        private const val MSG_KEYFRAME = 2
        private const val MSG_ACK = 3
        private const val MSG_BYE = 6
        private const val MSG_PING = 7
        private const val MSG_KEY = 11
        private const val MSG_AUDIO = 12
        private const val MSG_SCROLL = 14
        private const val MSG_NAV = 15
        private const val MSG_TEXT = 16
        private const val MSG_DIM = 17
    }
}
