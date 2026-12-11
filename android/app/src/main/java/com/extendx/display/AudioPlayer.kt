package com.extendx.display

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.os.Build
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * Plays the computer's sound: raw PCM, 48 kHz stereo 16-bit, about 10 ms per packet.
 * Keeps the delay short: if packets pile up (a stall on the cable or Wi-Fi), the oldest are
 * dropped so the sound catches up with the picture instead of lagging behind it.
 */
class AudioPlayer {
    private val queue = LinkedBlockingQueue<ByteArray>()
    @Volatile private var running = true
    private val track: AudioTrack
    private val worker: Thread

    init {
        val format = AudioFormat.Builder()
            .setSampleRate(RATE)
            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
            .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO)
            .build()
        val min = AudioTrack.getMinBufferSize(RATE, AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_16BIT)
        val builder = AudioTrack.Builder()
            .setAudioAttributes(AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_UNKNOWN)
                .build())
            .setAudioFormat(format)
            .setBufferSizeInBytes(maxOf(min, BYTES_PER_MS * 40))
            .setTransferMode(AudioTrack.MODE_STREAM)
        if (Build.VERSION.SDK_INT >= 26) builder.setPerformanceMode(AudioTrack.PERFORMANCE_MODE_LOW_LATENCY)
        track = builder.build()
        worker = thread(name = "extendx-audio", isDaemon = true) { play() }
    }

    fun write(b: ByteArray, off: Int, len: Int) {
        if (!running || len <= 0) return
        queue.offer(b.copyOfRange(off, off + len))
        // More than ~120 ms waiting: drop down to ~30 ms.
        if (queue.size > 12) while (queue.size > 3) queue.poll()
    }

    private fun play() {
        var started = false
        try {
            while (running) {
                val b = queue.poll(500, TimeUnit.MILLISECONDS) ?: continue
                if (!started) {
                    track.play()
                    started = true
                }
                track.write(b, 0, b.size)
            }
        } catch (_: Exception) {
            // closing (interrupted, or the track was paused under us)
        }
    }

    fun close() {
        running = false
        worker.interrupt()
        try { track.pause() } catch (_: Exception) {}   // unblocks a write in progress
        try { worker.join(300) } catch (_: InterruptedException) {}
        try { track.flush(); track.release() } catch (_: Exception) {}
    }

    private companion object {
        const val RATE = 48000
        const val BYTES_PER_MS = RATE * 4 / 1000   // stereo, 16-bit
    }
}
