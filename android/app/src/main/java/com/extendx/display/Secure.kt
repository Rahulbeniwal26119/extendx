package com.extendx.display

import java.io.DataInputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.nio.ByteBuffer
import java.security.KeyFactory
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.MessageDigest
import java.security.spec.ECGenParameterSpec
import java.security.spec.X509EncodedKeySpec
import javax.crypto.Cipher
import javax.crypto.KeyAgreement
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * Encryption for the connection; mirrors the host's (extendx_protocol.py, "encryption").
 *
 * Each session: a fresh P-256 ECDH exchange. Our hello carries a hash of our key (a
 * commitment), the computer answers with its key, then we reveal ours. Everything after
 * the handshake is AES-256-GCM. Paired computers mix in the pairing key; when pairing, the
 * PIN shown on the computer is derived from the exchange and checked here, so a man in the
 * middle can't make the two PINs match. The pairing key is derived on both sides, never sent.
 */
object Secure {
    const val VERSION = 2

    class Ephemeral {
        private val pair: KeyPair = KeyPairGenerator.getInstance("EC").run {
            initialize(ECGenParameterSpec("secp256r1"))
            generateKeyPair()
        }
        /** Our public key, X.509 SubjectPublicKeyInfo DER (what the host expects). */
        val public: ByteArray = pair.public.encoded
        val commit: String = hex(sha256(public))

        fun agree(peerDer: ByteArray): ByteArray {
            val peer = KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(peerDer))
            return KeyAgreement.getInstance("ECDH").run {
                init(pair.private)
                doPhase(peer, true)
                generateSecret()
            }
        }
    }

    fun transcript(vararg parts: Any): ByteArray {
        val md = MessageDigest.getInstance("SHA-256")
        md.update("extendx-v2".toByteArray())
        for (p in parts) {
            val b = if (p is ByteArray) p else p.toString().toByteArray()
            md.update(ByteBuffer.allocate(4).putInt(b.size).array())
            md.update(b)
        }
        return md.digest()
    }

    fun pin(t: ByteArray): String {
        val h = sha256("extendx-v2 pin".toByteArray() + t)
        val v = ByteBuffer.wrap(h, 0, 8).long.toULong() % 1_000_000uL
        return v.toString().padStart(6, '0')
    }

    fun proof(pairKey: ByteArray, t: ByteArray) = hex(hmac(pairKey, "extendx-v2 proof".toByteArray() + t))

    fun confirm(z: ByteArray, t: ByteArray) =
        hex(hmac(hkdf(z, ByteArray(0), "extendx-v2 confirm".toByteArray() + t, 32), t))

    fun pairingKey(z: ByteArray, t: ByteArray) = hkdf(z, ByteArray(0), "extendx-v2 pairing".toByteArray() + t, 32)

    /** -> (computer-to-device key, device-to-computer key) */
    fun sessionKeys(z: ByteArray, pairKey: ByteArray?, t: ByteArray): Pair<ByteArray, ByteArray> {
        val k = hkdf(z, pairKey ?: ByteArray(0), "extendx-v2 session".toByteArray() + t, 64)
        return k.copyOfRange(0, 32) to k.copyOfRange(32, 64)
    }

    private fun hkdf(ikm: ByteArray, salt: ByteArray, info: ByteArray, n: Int): ByteArray {
        val prk = hmac(if (salt.isEmpty()) ByteArray(32) else salt, ikm)
        val out = java.io.ByteArrayOutputStream()
        var t = ByteArray(0)
        var i = 1
        while (out.size() < n) {
            t = hmac(prk, t + info + byteArrayOf(i.toByte()))
            out.write(t)
            i++
        }
        return out.toByteArray().copyOf(n)
    }

    private fun hmac(key: ByteArray, data: ByteArray): ByteArray =
        Mac.getInstance("HmacSHA256").run { init(SecretKeySpec(key, "HmacSHA256")); doFinal(data) }

    fun sha256(b: ByteArray): ByteArray = MessageDigest.getInstance("SHA-256").digest(b)

    fun hex(b: ByteArray) = b.joinToString("") { "%02x".format(it) }

    fun unhex(s: String) = ByteArray(s.length / 2) { s.substring(it * 2, it * 2 + 2).toInt(16).toByte() }

    private fun nonce(n: Long) = ByteBuffer.allocate(12).putInt(0).putLong(n).array()

    /** Each write() becomes one record: u32 length + AES-GCM ciphertext. */
    class Writer(private val out: OutputStream, key: ByteArray) : OutputStream() {
        private val key = SecretKeySpec(key, "AES")
        private val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        private var n = 0L

        override fun write(b: Int) = write(byteArrayOf(b.toByte()), 0, 1)

        @Synchronized
        override fun write(b: ByteArray, off: Int, len: Int) {
            cipher.init(Cipher.ENCRYPT_MODE, key, GCMParameterSpec(128, nonce(n++)))
            val rec = ByteArray(4 + len + 16)
            ByteBuffer.wrap(rec).putInt(len + 16)
            cipher.doFinal(b, off, len, rec, 4)
            out.write(rec)     // one write: one USB transfer / TCP segment where possible
        }

        override fun flush() = out.flush()
        override fun close() = out.close()
    }

    /** Reads records from [input] and serves the decrypted bytes. */
    class Reader(input: InputStream, key: ByteArray) : InputStream() {
        private val src = DataInputStream(input)
        private val key = SecretKeySpec(key, "AES")
        private val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        private var n = 0L
        private var ct = ByteArray(1 shl 16)
        private var buf = ByteArray(1 shl 16)
        private var pos = 0
        private var end = 0

        private fun next(): Boolean {
            val len = try { src.readInt() } catch (_: java.io.EOFException) { return false }
            if (len < 16 || len > (64 shl 20) + 16) throw IOException("corrupt encrypted record")
            if (ct.size < len) ct = ByteArray(len + (len shr 1))
            src.readFully(ct, 0, len)
            if (buf.size < len) buf = ByteArray(len + (len shr 1))
            cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, nonce(n++)))
            end = try {
                cipher.doFinal(ct, 0, len, buf, 0)
            } catch (e: javax.crypto.AEADBadTagException) {
                throw IOException("message failed its integrity check")
            }
            pos = 0
            return true
        }

        override fun read(): Int {
            while (pos >= end) if (!next()) return -1
            return buf[pos++].toInt() and 0xff
        }

        override fun read(b: ByteArray, off: Int, len: Int): Int {
            if (len == 0) return 0
            while (pos >= end) if (!next()) return -1
            val k = minOf(len, end - pos)
            System.arraycopy(buf, pos, b, off, k)
            pos += k
            return k
        }

        override fun available() = end - pos
        override fun close() = src.close()
    }
}
