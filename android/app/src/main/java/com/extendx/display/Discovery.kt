package com.extendx.display

import android.content.Context
import android.net.wifi.WifiManager
import android.os.SystemClock
import android.util.Log
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.SocketTimeoutException
import kotlin.concurrent.thread

/**
 * Finds ExtendX hosts on every local network (Wi-Fi, Ethernet, USB tethering).
 * The host broadcasts "EXTENDX1 <port> <name>" on UDP 7861; we also broadcast
 * "EXTENDX1?" probes on each interface so hosts answer even if their beacon is missed.
 */
class Discovery(private val ctx: Context, private val onHost: (Host) -> Unit) {

    data class Host(val name: String, val address: String, val port: Int)

    @Volatile private var running = false
    @Volatile private var socket: DatagramSocket? = null
    private var lock: WifiManager.MulticastLock? = null

    fun start() {
        if (running) return
        running = true
        val wifi = ctx.applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
        lock = wifi.createMulticastLock("extendx").apply {
            setReferenceCounted(false)
            acquire()
        }
        thread(name = "extendx-discovery", isDaemon = true) { loop() }
    }

    fun stop() {
        running = false
        socket?.close()
        lock?.release()
        lock = null
    }

    private fun loop() {
        try {
            val s = DatagramSocket(null).apply {
                reuseAddress = true
                broadcast = true
                soTimeout = 1000
                bind(InetSocketAddress(PORT))
            }
            socket = s
            val buf = ByteArray(512)
            var lastProbe = 0L
            while (running) {
                val now = SystemClock.elapsedRealtime()
                if (now - lastProbe > 1500) {
                    lastProbe = now
                    probe(s)
                }
                val pkt = DatagramPacket(buf, buf.size)
                try {
                    s.receive(pkt)
                } catch (e: SocketTimeoutException) {
                    continue
                }
                val parts = String(pkt.data, 0, pkt.length).split(" ", limit = 3)
                if (parts.size < 2 || parts[0] != MAGIC) continue
                val port = parts[1].toIntOrNull() ?: continue
                val addr = pkt.address?.hostAddress ?: continue
                onHost(Host(parts.getOrElse(2) { "computer" }.trim(), addr, port))
            }
        } catch (e: Exception) {
            if (running) Log.w(TAG, "discovery stopped", e)
        } finally {
            socket?.close()
        }
    }

    private fun probe(s: DatagramSocket) {
        val msg = "$MAGIC?".toByteArray()
        val targets = mutableSetOf<InetAddress>(InetAddress.getByName("255.255.255.255"))
        try {
            NetworkInterface.getNetworkInterfaces()?.toList()?.forEach { ni ->
                if (ni.isUp && !ni.isLoopback) {
                    ni.interfaceAddresses.forEach { ia -> ia.broadcast?.let { targets += it } }
                }
            }
        } catch (_: Exception) {
        }
        for (t in targets) {
            try {
                s.send(DatagramPacket(msg, msg.size, t, PORT))
            } catch (_: Exception) {
            }
        }
    }

    companion object {
        const val MAGIC = "EXTENDX1"
        const val PORT = 7861
        private const val TAG = "ExtendX"
    }
}
