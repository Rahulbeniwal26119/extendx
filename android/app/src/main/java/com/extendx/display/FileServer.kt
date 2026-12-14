package com.extendx.display

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.StatFs
import android.os.SystemClock
import android.provider.Settings
import android.system.ErrnoException
import android.system.Os
import android.system.OsConstants
import android.system.StructStat
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.channels.FileChannel
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit

/**
 * This device's storage, opened in the computer's file manager while connected. The
 * computer sends requests over the session (frames with FLAG_FILE); answers go back as
 * MSG_FILE messages. Wire format and requests: host/extendx_files.py.
 *
 * Nothing is served unless the person turned on ⚙ › Files and gave ExtendX access to all
 * files; [enabled] is checked on every request, so turning it off takes effect at once.
 *
 * Speed: on Android 11+ shared storage goes through the media provider, so every open and
 * every lookup is slow (milliseconds). A copy is hundreds of requests for one file, so the
 * file stays open between them ([handles]), one stat() answers each "what is this", and a
 * few requests run at once to hide the rest.
 */
class FileServer(private val context: Context, private val write: (ByteArray) -> Unit) {
    private val root: File = Environment.getExternalStorageDirectory()
    private val pool = Executors.newFixedThreadPool(THREADS) { r ->
        Thread(r, "extendx-files").apply { isDaemon = true }
    }
    private val reaper: ScheduledExecutorService = Executors.newSingleThreadScheduledExecutor { r ->
        Thread(r, "extendx-files-idle").apply { isDaemon = true }
    }

    /** Files kept open between requests: path -> channel, opened for reading or writing. */
    private class Handle(val raf: RandomAccessFile, val writable: Boolean) {
        val channel: FileChannel = raf.channel
        @Volatile var used = SystemClock.elapsedRealtime()
        var users = 0
    }
    private val handles = HashMap<String, Handle>()

    @Volatile var enabled = false
    @Volatile private var accessCheckedAt = 0L
    @Volatile private var access = false

    init {
        reaper.scheduleWithFixedDelay({ closeIdle() }, IDLE_MS, IDLE_MS, TimeUnit.MILLISECONDS)
    }

    /** A request from the computer, still in the network thread's buffer: copied here. */
    fun handle(frame: ByteArray, len: Int) {
        if (len < 8) return
        val b = ByteBuffer.wrap(frame, 0, len)
        val id = b.int
        val jsonLen = b.int
        if (jsonLen < 0 || 8 + jsonLen > len) return
        val req = try { JSONObject(String(frame, 8, jsonLen, Charsets.UTF_8)) } catch (_: Exception) { return }
        val data = frame.copyOfRange(8 + jsonLen, len)
        try {
            pool.execute { answer(id, req, data) }
        } catch (_: RejectedExecutionException) { /* closing */ }
    }

    fun close() {
        enabled = false
        pool.shutdownNow()
        reaper.shutdownNow()
        closeHandles { true }
    }

    private class Failure(val code: String, message: String = code) : Exception(message)

    private fun answer(id: Int, req: JSONObject, data: ByteArray) {
        var out = EMPTY
        val meta: JSONObject = try {
            if (!enabled || !allowed()) throw Failure("off", "file sharing is off on the device")
            val f = resolve(req.getString("path"))
            val ok = JSONObject().put("ok", true)
            when (req.getString("op")) {
                "stat" -> ok.put("entry", entry(f, stat(f) ?: throw Failure("notfound")))
                "list" -> {
                    val st = stat(f) ?: throw Failure("notfound")
                    if (!OsConstants.S_ISDIR(st.st_mode)) throw Failure("notdir")
                    val names = f.list() ?: throw Failure("denied")
                    val arr = JSONArray()
                    for (name in names) {
                        val child = File(f, name)
                        stat(child)?.let { arr.put(entry(child, it)) }
                    }
                    ok.put("entries", arr)
                }
                "read" -> {
                    val length = req.getInt("length").coerceIn(0, MAX_CHUNK)
                    val h = open(f, writable = false)
                    try {
                        val buf = ByteBuffer.allocate(length)
                        var pos = req.getLong("offset")
                        while (buf.hasRemaining()) {
                            val r = h.channel.read(buf, pos)   // positional: safe from several threads
                            if (r < 0) break
                            pos += r
                        }
                        out = if (buf.position() == length) buf.array() else buf.array().copyOf(buf.position())
                    } finally {
                        release(h)
                    }
                    ok
                }
                "write" -> {
                    val truncate = req.optBoolean("truncate")
                    if (truncate) closeHandles { it == f.path }    // start over with a fresh file
                    val h = open(f, writable = true)
                    try {
                        if (truncate) h.channel.truncate(0)
                        var pos = req.getLong("offset")
                        val buf = ByteBuffer.wrap(data)
                        while (buf.hasRemaining()) pos += h.channel.write(buf, pos)
                    } finally {
                        release(h)
                    }
                    ok
                }
                "mkdir" -> {
                    if (stat(f) != null) throw Failure("exists")
                    if (f.parentFile?.isDirectory != true) throw Failure("notfound")
                    if (!f.mkdir()) throw Failure("denied")
                    ok
                }
                "delete" -> {
                    if (stat(f) == null) throw Failure("notfound")
                    closeHandles { it == f.path || it.startsWith(f.path + "/") }
                    val gone = listing(f)
                    if (!f.deleteRecursively()) throw Failure("denied")
                    scan(gone)
                    ok
                }
                "move", "copy" -> {
                    val to = resolve(req.getString("to"))
                    if (stat(f) == null) throw Failure("notfound")
                    if (to.parentFile?.isDirectory != true) throw Failure("notfound")
                    // Finish anything still open below either path (an upload being moved
                    // into place), so the copy or rename sees every byte.
                    closeHandles { it == f.path || it.startsWith(f.path + "/") ||
                        it == to.path || it.startsWith(to.path + "/") }
                    if (stat(to) != null) {
                        if (!req.optBoolean("overwrite")) throw Failure("exists")
                        if (!to.deleteRecursively()) throw Failure("denied")
                    }
                    val move = req.getString("op") == "move"
                    val before = if (move) listing(f) else emptyList()
                    if (!move) {
                        if (!f.copyRecursively(to)) throw Failure("io")
                    } else if (!f.renameTo(to)) {
                        // Another volume: copy, then remove the original.
                        if (!f.copyRecursively(to)) throw Failure("io")
                        f.deleteRecursively()
                    }
                    scan(before + listing(to))   // gallery and other apps see the change
                    ok
                }
                "space" -> {
                    val st = StatFs(root.path)
                    ok.put("free", st.availableBytes).put("total", st.totalBytes)
                }
                else -> throw Failure("io", "unknown request")
            }
        } catch (e: Failure) {
            JSONObject().put("error", e.code).put("message", e.message)
        } catch (e: SecurityException) {
            JSONObject().put("error", "denied").put("message", e.message ?: "not allowed")
        } catch (e: ErrnoException) {
            JSONObject().put("error", errnoCode(e.errno)).put("message", e.message ?: "failed")
        } catch (e: IOException) {
            JSONObject().put("error", "io").put("message", e.message ?: "read or write failed")
        } catch (e: Exception) {
            Log.w(TAG, "file request failed", e)
            JSONObject().put("error", "io").put("message", e.message ?: e.javaClass.simpleName)
        }
        reply(id, meta, out)
    }

    private fun reply(id: Int, meta: JSONObject, data: ByteArray) {
        val json = meta.toString().toByteArray(Charsets.UTF_8)
        val body = 4 + json.size + data.size
        val msg = ByteBuffer.allocate(11 + body)
            .put(MSG_FILE.toByte()).put(0).put(0).putInt(id).putInt(body)
            .putInt(json.size).put(json).put(data)
            .array()
        try { write(msg) } catch (_: IOException) {}
    }

    /** Access is a system call away; once a second is often enough to notice it taken back. */
    private fun allowed(): Boolean {
        val now = SystemClock.elapsedRealtime()
        if (now - accessCheckedAt > 1000) {
            access = hasAccess(context)
            accessCheckedAt = now
        }
        return access
    }

    /**
     * A path from the computer, kept inside shared storage. Checked by its parts, without
     * asking the disk: shared storage has no symbolic links to lead out of it.
     */
    private fun resolve(path: String): File {
        val parts = path.split('/').filter { it.isNotEmpty() && it != "." }
        if (parts.any { it == ".." || it.contains('\u0000') }) throw Failure("denied", "outside shared storage")
        return if (parts.isEmpty()) root else File(root, parts.joinToString("/"))
    }

    /** One lookup for "does it exist, is it a folder, how big, how old". Null: not there. */
    private fun stat(f: File): StructStat? = try {
        Os.stat(f.path)
    } catch (e: ErrnoException) {
        if (e.errno == OsConstants.ENOENT || e.errno == OsConstants.ENOTDIR) null else throw e
    }

    private fun entry(f: File, st: StructStat): JSONObject {
        val dir = OsConstants.S_ISDIR(st.st_mode)
        return JSONObject()
            .put("n", f.name)
            .put("d", dir)
            .put("s", if (dir) 0 else st.st_size)
            .put("m", st.st_mtime * 1000)
    }

    private fun open(f: File, writable: Boolean): Handle {
        synchronized(handles) {
            handles[f.path]?.let { h ->
                if (h.writable || !writable) {
                    h.users++
                    h.used = SystemClock.elapsedRealtime()
                    return h
                }
            }
        }
        // Opened outside the lock: opening is the slow part.
        val st = stat(f)
        if (st != null && OsConstants.S_ISDIR(st.st_mode)) throw Failure("isdir")
        if (!writable && st == null) throw Failure("notfound")
        if (writable && f.parentFile?.isDirectory != true) throw Failure("notfound")
        val fresh = Handle(RandomAccessFile(f, if (writable) "rw" else "r"), writable)
        synchronized(handles) {
            val old = handles[f.path]
            val h = if (old != null && (old.writable || !writable)) {
                fresh.raf.close()          // another request opened it meanwhile
                old
            } else {
                if (old != null && old.users == 0) old.raf.close()
                handles[f.path] = fresh
                fresh
            }
            h.users++
            h.used = SystemClock.elapsedRealtime()
            return h
        }
    }

    private fun release(h: Handle) {
        synchronized(handles) {
            h.users--
            h.used = SystemClock.elapsedRealtime()
            if (h.users <= 0 && handles.values.none { it === h }) h.raf.close()
        }
    }

    private fun closeHandles(which: (String) -> Boolean) {
        synchronized(handles) {
            val it = handles.entries.iterator()
            while (it.hasNext()) {
                val (path, h) = it.next()
                if (!which(path)) continue
                it.remove()
                if (h.users <= 0) try { h.raf.close() } catch (_: IOException) {}
            }
        }
    }

    private fun closeIdle() {
        val cutoff = SystemClock.elapsedRealtime() - IDLE_MS
        closeHandles { path -> handles[path]?.let { it.users <= 0 && it.used < cutoff } == true }
    }

    private fun errnoCode(errno: Int) = when (errno) {
        OsConstants.ENOENT -> "notfound"
        OsConstants.EACCES, OsConstants.EPERM -> "denied"
        OsConstants.EEXIST -> "exists"
        OsConstants.ENOTDIR -> "notdir"
        OsConstants.EISDIR -> "isdir"
        else -> "io"
    }

    /** The files under [f] (itself if it is one), for telling the media library. */
    private fun listing(f: File): List<String> =
        if (f.isDirectory) f.walkTopDown().filter { it.isFile }.map { it.path }.take(2000).toList()
        else listOf(f.path)

    private fun scan(paths: List<String>) {
        if (paths.isNotEmpty()) MediaScannerConnection.scanFile(context, paths.toTypedArray(), null, null)
    }

    companion object {
        private const val TAG = "ExtendX"
        const val MSG_FILE = 20
        const val MSG_FILES = 21
        const val FLAG_FILE = 128
        private const val MAX_CHUNK = 1 shl 20
        private const val THREADS = 4
        private const val IDLE_MS = 2000L
        private val EMPTY = ByteArray(0)

        /** ExtendX may read and write this device's shared storage. */
        fun hasAccess(ctx: Context): Boolean =
            if (Build.VERSION.SDK_INT >= 30) Environment.isExternalStorageManager()
            else ctx.checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) ==
                PackageManager.PERMISSION_GRANTED
        /** Android 11+: the "All files access" screen for ExtendX (the person turns it on). */
        fun accessSettings(ctx: Context): Intent =
            Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:${ctx.packageName}"))
    }
}
