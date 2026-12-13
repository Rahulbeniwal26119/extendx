package com.extendx.display

import android.util.Log
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.DataInputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * The connection to ExtendX on a computer, over the network or the USB cable: the hello,
 * the key exchange and pairing (see Secure for the cryptography).
 *   -> hello {"name", ..., "device_id", "auth": true, "enc": 2, "commit"} + "\n"
 *   <- {"auth":"hello","enc":2,"host_id","host","nonce","known","open","pub"}
 *   -> {"pub", "proof"} if paired, else {"pub","pair":true}
 *   <- {"auth":"ok"}  or  {"auth":"pin"} -> (PIN checked here) {"confirm"} or {"cancel":true}
 *                          <- {"auth":"paired"}  (both sides derive the pairing key)
 * After [open], [input] and [output] are encrypted records (u32 length + AES-GCM), and the
 * computer's first line, its header, has been read.
 */
class Connection(
    private val host: String,
    private val port: Int,
    /** Use the USB cable (accessory mode) instead of the network. */
    private val usb: UsbLink?,
    private val deviceId: String,
    private val pairing: StreamClient.PairingStore?,
    private val listener: Listener,
) {
    interface Listener {
        fun onStatus(text: String)
        /** First connection to this computer: ask for the PIN it shows, then submitPin(). */
        fun onPinRequired(hostName: String, triesLeft: Int, wrong: Boolean)
        fun onPaired(hostName: String)
    }

    private val pinQueue = LinkedBlockingQueue<String>()
    @Volatile private var closed = false
    @Volatile private var gotGreeting = false
    @Volatile private var socket: Socket? = null
    private var raw: OutputStream? = null
    private val writeLock = Any()
    /** This session's key-exchange key pair. */
    private val eph by lazy { Secure.Ephemeral() }

    /** Decrypted input from the computer (after [open]). */
    lateinit var input: InputStream
        private set
    /** Encrypted output to the computer (after [open]); each write() is one record. */
    @Volatile var output: OutputStream? = null
        private set
    /** The computer's name, as it gave it. */
    @Volatile var hostName: String = host.ifEmpty { "your computer" }
        private set

    /** Over the USB cable, or USB tethering: much faster than Wi-Fi. */
    val overUsb: Boolean
        get() {
            if (usb != null) return true
            val name = try {
                socket?.localAddress?.let { java.net.NetworkInterface.getByInetAddress(it)?.name }
            } catch (_: Exception) { null } ?: return false
            return name.startsWith("rndis") || name.startsWith("usb") || name.startsWith("ncm")
        }

    /** Answer to onPinRequired. */
    fun submitPin(pin: String) { pinQueue.offer(pin) }
    fun cancelPin() { pinQueue.offer(CANCEL) }

    /**
     * Connect, send [hello] (this adds the fields for the handshake) and authenticate.
     * Returns the computer's header. Blocks; throws IOException on failure.
     */
    fun open(hello: JSONObject): JSONObject {
        val inp: DataInputStream
        if (usb != null) {
            listener.onStatus("Connecting over the USB cable…")
            inp = DataInputStream(BufferedInputStream(usb.input, 1 shl 16))
            raw = usb.output
        } else {
            listener.onStatus("Connecting to $host…")
            val s = Socket()
            s.tcpNoDelay = true
            s.receiveBufferSize = 256 shl 10
            socket = s
            if (closed) throw IOException("closed")
            s.connect(InetSocketAddress(host, port), 5000)
            inp = DataInputStream(BufferedInputStream(s.getInputStream(), 1 shl 16))
            raw = s.getOutputStream()
        }
        hello.put("device_id", deviceId)
            .put("auth", true)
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
                    if (gotGreeting || closed) return@thread
                    Log.i(TAG, "no greeting over USB yet, saying hello again")
                    try { writeLine(hello) } catch (_: IOException) { return@thread }
                }
            }
        }
        return authenticate(inp)
    }

    fun close() {
        closed = true
        pinQueue.offer(CANCEL)   // unblock a pending PIN prompt
        try { socket?.close() } catch (_: IOException) {}
        usb?.close()
    }

    private fun writeLine(obj: JSONObject) {
        synchronized(writeLock) {
            raw!!.write((obj.toString() + "\n").toByteArray())
            raw!!.flush()
        }
    }

    /** Key exchange and pairing. Switches both directions to encrypted, then returns the
     *  computer's header. */
    private fun authenticate(input: DataInputStream): JSONObject {
        var hostId = ""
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
                    hostName = msg.optString("host", hostName)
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
                        if (pin == null || pin == CANCEL || closed) {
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

    /** Switch both directions to encrypted records; read the (encrypted) header. */
    private fun encrypted(input: DataInputStream, z: ByteArray, pairKey: ByteArray?, t: ByteArray): JSONObject {
        val (toUs, fromUs) = Secure.sessionKeys(z, pairKey, t)
        synchronized(writeLock) { output = Secure.Writer(raw!!, fromUs) }
        val reader = Secure.Reader(input, toUs)   // reads on from the same buffered stream
        this.input = reader
        return JSONObject(readLine(DataInputStream(reader)))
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

    companion object {
        private const val TAG = "ExtendX"
        private const val CANCEL = "\u0000cancel"
        const val UPDATE_COMPUTER =
            "Update ExtendX on the computer to connect: this app version needs an encrypted connection."
        private const val PIN_TIMEOUT_S = 115L   // the computer gives up after 120 s
    }
}
