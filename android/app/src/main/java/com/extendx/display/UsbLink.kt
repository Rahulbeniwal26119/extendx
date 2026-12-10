package com.extendx.display

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbAccessory
import android.hardware.usb.UsbManager
import android.os.Build
import android.os.ParcelFileDescriptor
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream

/**
 * The USB cable in accessory mode (Android Open Accessory). The computer's ExtendX switches
 * the device into this mode; no tethering, network or developer options are involved.
 */
class UsbLink private constructor(private val pfd: ParcelFileDescriptor) {
    val input: InputStream = TransferInput(FileInputStream(pfd.fileDescriptor))
    val output: OutputStream = FileOutputStream(pfd.fileDescriptor)

    fun close() {
        try { pfd.close() } catch (_: IOException) {}
    }

    /**
     * Reads what the computer's bridge sends. Each USB transfer carries one frame:
     *   'E' 'X', u8 type (0 data, 1 end of session), u8 0, u16 length, payload.
     *
     * - Every read from the driver is a full 16 KiB: the accessory driver works in 16 KiB
     *   requests and a smaller read can lose the rest of one.
     * - A read normally holds exactly one frame. If an earlier app was killed mid-frame, its
     *   leftover bytes can sit in front of the next frame in the same read, so the frame is
     *   found by its marker and an exact length that runs to the end of the read.
     * - The end frame is our "connection closed" (the driver drops zero-length packets, so the
     *   cable has no other way to say it). One that arrives before any data is from an earlier
     *   session and is skipped.
     */
    private class TransferInput(private val src: InputStream) : InputStream() {
        private val buf = ByteArray(16384)
        private var pos = 0
        private var end = 0
        private var seenData = false
        private var ended = false

        private fun fill(): Boolean {
            while (pos >= end) {
                if (ended) return false
                val n = src.read(buf, 0, buf.size)
                if (n < 0) throw IOException("USB cable closed")
                val start = frameStart(n)
                if (start < 0) continue                 // leftovers only: drop them
                val type = buf[start + 2].toInt()
                if (type == 1) {
                    if (seenData) ended = true
                    continue
                }
                pos = start + HDR
                end = n
                seenData = true
            }
            return true
        }

        /** Where the frame that ends exactly at [n] starts, or -1. */
        private fun frameStart(n: Int): Int {
            var i = 0
            while (i + HDR <= n) {
                if (buf[i] == 'E'.code.toByte() && buf[i + 1] == 'X'.code.toByte() &&
                    (buf[i + 2].toInt() == 0 || buf[i + 2].toInt() == 1) && buf[i + 3].toInt() == 0) {
                    val len = ((buf[i + 4].toInt() and 0xFF) shl 8) or (buf[i + 5].toInt() and 0xFF)
                    if (i + HDR + len == n) return i
                }
                i++
            }
            return -1
        }

        override fun read(): Int = if (fill()) buf[pos++].toInt() and 0xFF else -1

        override fun read(b: ByteArray, off: Int, len: Int): Int {
            if (len == 0) return 0
            if (!fill()) return -1
            val n = minOf(len, end - pos)
            System.arraycopy(buf, pos, b, off, n)
            pos += n
            return n
        }

        override fun available(): Int = end - pos

        companion object { const val HDR = 6 }
    }

    companion object {
        const val MANUFACTURER = "ExtendX"
        const val MODEL = "ExtendX Display"
        private const val ACTION_PERMISSION = "com.extendx.display.USB_PERMISSION"

        /** The computer on the cable, if one has switched us into accessory mode. */
        fun find(ctx: Context): UsbAccessory? {
            val um = ctx.getSystemService(Context.USB_SERVICE) as UsbManager
            return um.accessoryList?.firstOrNull { it.manufacturer == MANUFACTURER && it.model == MODEL }
        }

        fun hasPermission(ctx: Context, acc: UsbAccessory): Boolean =
            (ctx.getSystemService(Context.USB_SERVICE) as UsbManager).hasPermission(acc)

        fun open(ctx: Context, acc: UsbAccessory): UsbLink? {
            val um = ctx.getSystemService(Context.USB_SERVICE) as UsbManager
            return um.openAccessory(acc)?.let { UsbLink(it) }
        }

        /** Ask the user for access (only needed when the app wasn't opened by plugging in). */
        fun requestPermission(ctx: Context, acc: UsbAccessory, done: (Boolean) -> Unit) {
            val um = ctx.getSystemService(Context.USB_SERVICE) as UsbManager
            val receiver = object : BroadcastReceiver() {
                override fun onReceive(c: Context, i: Intent) {
                    try { ctx.unregisterReceiver(this) } catch (_: Exception) {}
                    done(i.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false) || um.hasPermission(acc))
                }
            }
            val filter = IntentFilter(ACTION_PERMISSION)
            if (Build.VERSION.SDK_INT >= 33) ctx.registerReceiver(receiver, filter, Context.RECEIVER_NOT_EXPORTED)
            else @Suppress("UnspecifiedRegisterReceiverFlag") ctx.registerReceiver(receiver, filter)
            val flags = if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
            val pi = PendingIntent.getBroadcast(ctx, 0, Intent(ACTION_PERMISSION).setPackage(ctx.packageName), flags)
            um.requestPermission(acc, pi)
        }
    }
}
