package com.extendx.display

import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.content.pm.ActivityInfo
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.DisplayMetrics
import android.view.Gravity
import android.view.MotionEvent
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.View
import android.view.ViewConfiguration
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import kotlin.math.abs
import kotlin.math.roundToInt

/** Fullscreen surface that shows the virtual monitor (or the mirrored screen) and sends touches back. */
class DisplayActivity : Activity(), SurfaceHolder.Callback, StreamClient.Listener {

    private lateinit var root: FrameLayout
    private lateinit var surfaceView: SurfaceView
    private lateinit var status: TextView
    private lateinit var menuButton: TextView
    private lateinit var fpsView: TextView
    private lateinit var cursorView: android.widget.ImageView
    @Volatile private var hotX = 0
    @Volatile private var hotY = 0
    @Volatile private var cursorX = 0
    @Volatile private var cursorY = 0
    @Volatile private var cursorVisible = false
    private var spriteW = 0
    private var spriteH = 0
    private val cursorUpdate = Runnable { placeCursor() }
    private var client: StreamClient? = null
    private val prefs by lazy { getSharedPreferences("extendx", MODE_PRIVATE) }

    @SuppressLint("ClickableViewAccessibility")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        applyOrientation()
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (Build.VERSION.SDK_INT >= 28) {
            window.attributes = window.attributes.apply {
                layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
            }
        }

        requestHighRefreshMode()
        // The video is a SurfaceView under this window. Android then shows only the parts of the
        // window it saw something drawn on, and works those out again only on a layout pass.
        // The pointer moves without one, so it vanished or was cut in half away from its old
        // spot. Reporting no see-through parts makes Android always show the whole window (it is
        // clear over the video anyway), so the pointer shows wherever it is drawn.
        root = object : FrameLayout(this) {
            override fun gatherTransparentRegion(region: android.graphics.Region?): Boolean {
                region?.setEmpty()
                return false
            }
        }.apply { setBackgroundColor(Color.BLACK) }
        surfaceView = SurfaceView(this)
        surfaceView.holder.addCallback(this)
        surfaceView.setOnTouchListener { v, e -> onSurfaceTouch(v, e); true }
        surfaceView.setOnHoverListener { v, e -> onSurfaceHover(v, e) }
        root.addView(surfaceView, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT, Gravity.CENTER))
        status = TextView(this).apply {
            setTextColor(Color.WHITE)
            textSize = 18f
            gravity = Gravity.CENTER
            text = "Starting…"
        }
        root.addView(status, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
        // Cursor drawn locally from the computer's cursor updates; not clickable, so touches
        // fall through to the surface underneath.
        cursorView = android.widget.ImageView(this).apply {
            visibility = View.GONE
            scaleType = android.widget.ImageView.ScaleType.FIT_XY
            layoutParams = FrameLayout.LayoutParams(1, 1, Gravity.TOP or Gravity.START)
        }
        root.addView(cursorView)
        fpsView = createFpsView()
        root.addView(fpsView)
        shortcutBar = createShortcutBar()
        root.addView(shortcutBar)
        menuButton = createMenuButton()
        root.addView(menuButton)
        setContentView(root)
        root.post { placeMenuButton() }
        // Turned the device (or the window changed size): refit, and reshape the monitor.
        root.addOnLayoutChangeListener { _, l, t, r, b, ol, ot, or, ob ->
            if (r - l != or - ol || b - t != ob - ot) root.post { onRootResized() }
        }
        updateFpsVisibility()
        hideSystemBars()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) hideSystemBars()
    }

    // --- surface lifecycle drives the connection (like plugging the monitor in / out)
    override fun surfaceCreated(holder: SurfaceHolder) {
        if (client != null) return
        val (w, h) = wantedSize(prefs.getBoolean(PREF_MIRROR, false))
        val acc: android.hardware.usb.UsbAccessory? = if (Build.VERSION.SDK_INT >= 33)
            intent.getParcelableExtra(EXTRA_ACCESSORY, android.hardware.usb.UsbAccessory::class.java)
        else @Suppress("DEPRECATION") intent.getParcelableExtra(EXTRA_ACCESSORY)
        val usb = acc?.let { UsbLink.open(this, it) }
        if (acc != null && usb == null) {
            Toast.makeText(this, "Couldn't open the USB connection. Unplug the cable and plug it in again.",
                Toast.LENGTH_LONG).show()
            return finish()
        }
        // Files: answered only while ⚙ › Files is on and Android lets us read storage.
        var self: StreamClient? = null
        val files = FileServer(this) { msg -> self?.writeFileAnswer(msg) }
        files.enabled = prefs.getBoolean(PREF_FILES, false) && FileServer.hasAccess(this)
        client = StreamClient(
            host = if (usb != null) "" else intent.getStringExtra(EXTRA_HOST) ?: return finish(),
            port = intent.getIntExtra(EXTRA_PORT, 7860),
            surface = holder.surface,
            screenW = w,
            screenH = h,
            deviceName = "${Build.MANUFACTURER} ${Build.MODEL}",
            listener = this,
            fps = chosenFps(),
            deviceId = Pairing.deviceId(this),
            pairing = Pairing.store(this),
            usb = usb,
            mirror = prefs.getBoolean(PREF_MIRROR, false),
            sound = prefs.getBoolean(PREF_SOUND, false),
            files = files,
        ).also { self = it; it.start() }
        applyFrameRate(holder, chosenFps())
    }

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {}

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        client?.stop()
        client = null
    }

    override fun onStop() {
        super.onStop()
        ticker.removeCallbacks(tick)
        // Leaving the app = unplug the monitor, so windows move back to the laptop.
        client?.stop()
        client = null
        finish()
    }

    // --- StreamClient.Listener (called from background threads)
    override fun onStatus(text: String) = runOnUiThread { status.text = text }

    override fun onStarted(width: Int, height: Int) = runOnUiThread {
        fitSurface(width, height)
        syncOrientation()
    }

    override fun onFirstFrame() = runOnUiThread {
        status.visibility = View.GONE
        placeShortcutBar()
    }

    override fun onChangeApplied() = runOnUiThread {
        status.visibility = View.GONE
        syncOrientation()   // one window: fit it to how the device is held now
    }

    private val hideStatus = Runnable { status.visibility = View.GONE }

    /** "Switching…" until the new stream arrives; never left up for good. */
    private fun showSwitching(text: String) {
        status.text = text
        status.visibility = View.VISIBLE
        root.removeCallbacks(hideStatus)
        root.postDelayed(hideStatus, 10_000)
    }

    override fun onCursor(x: Int, y: Int, visible: Boolean) {
        cursorX = x
        cursorY = y
        cursorVisible = visible
        // Coalesce: one layout update per UI frame no matter how many packets arrive.
        root.removeCallbacks(cursorUpdate)
        root.postOnAnimation(cursorUpdate)
    }

    override fun onSprite(hotX: Int, hotY: Int, bitmap: android.graphics.Bitmap) = runOnUiThread {
        this.hotX = hotX
        this.hotY = hotY
        spriteW = bitmap.width
        spriteH = bitmap.height
        cursorView.setImageBitmap(bitmap)
        placeCursor()
    }

    /** Map the stream-pixel hotspot position onto the (letterboxed) surface. */
    private fun placeCursor() {
        val c = client
        if (c == null || !cursorVisible || spriteW == 0 || c.streamW == 0) {
            cursorView.visibility = View.GONE
            return
        }
        val scale = surfaceView.width.toFloat() / c.streamW
        val w = (spriteW * scale).roundToInt().coerceAtLeast(1)
        val h = (spriteH * scale).roundToInt().coerceAtLeast(1)
        val lp = cursorView.layoutParams
        if (lp.width != w || lp.height != h) {
            lp.width = w
            lp.height = h
            cursorView.layoutParams = lp
        }
        cursorView.translationX = surfaceView.left + (cursorX - hotX) * scale
        cursorView.translationY = surfaceView.top + (cursorY - hotY) * scale
        cursorView.visibility = View.VISIBLE
    }

    private var pinDialog: PinDialog? = null

    override fun onPinRequired(hostName: String, triesLeft: Int, wrong: Boolean) = runOnUiThread {
        if (isFinishing) return@runOnUiThread
        val existing = pinDialog
        if (wrong && existing != null && existing.isShowing) {
            existing.showWrong(triesLeft)
            return@runOnUiThread
        }
        existing?.finish()
        pinDialog = PinDialog(this, hostName,
            onPin = { pin -> client?.submitPin(pin) },
            onCancel = { client?.cancelPin() }).also { it.show() }
    }

    override fun onPaired(hostName: String) = runOnUiThread {
        pinDialog?.finish()
        pinDialog = null
        Toast.makeText(this, "Paired with $hostName. It won't ask again.", Toast.LENGTH_SHORT).show()
    }

    override fun onClosed(error: String?) = runOnUiThread {
        pinDialog?.finish()
        pinDialog = null
        if (isFinishing) return@runOnUiThread
        Toast.makeText(this, error?.let { "Disconnected: $it" } ?: "Disconnected", Toast.LENGTH_LONG).show()
        finish()
    }

    // --- resolution
    /** Native panel size, landscape (long side first). */
    private fun nativeSize(): Pair<Int, Int> {
        val (a, b) = screenSize()
        return maxOf(a, b) to minOf(a, b)
    }

    /** Same aspect ratio as the panel, from native down to ~800 px wide. */
    private fun resolutionChoices(): List<Pair<Int, Int>> {
        val (nw, nh) = nativeSize()
        val widths = (listOf(nw) + listOf(2560, 2048, 1920, 1680, 1600, 1440, 1366, 1280, 1024, 960, 800)
            .filter { it < nw }).distinct()
        return widths.map { w -> w to ((w.toLong() * nh / nw).toInt() and 1.inv()) }
    }

    /** Resolution remembered from last time (0 = native), landscape. */
    private fun chosenResolution(): Pair<Int, Int> {
        val saved = prefs.getInt(PREF_WIDTH, 0)
        return resolutionChoices().firstOrNull { it.first == saved } ?: nativeSize()
    }

    /** The screen is taller than wide right now. */
    private fun isUpright(): Boolean = screenSize().let { (w, h) -> h > w }

    /** Size to ask for: shaped like the screen when extending. Mirroring shows the computer's
     *  own (wide) screen, so it always asks for a landscape box. */
    private fun wantedSize(mirror: Boolean): Pair<Int, Int> {
        val (w, h) = chosenResolution()
        return if (!mirror && isUpright()) h to w else w to h
    }

    // --- sound: on the computer, or here
    private fun showSoundMenu() {
        val c = client ?: return
        val labels = arrayOf(
            (if (!c.soundHere) "✓  " else "     ") + "Computer   (its own speakers)",
            (if (c.soundHere) "✓  " else "     ") + "This device   (the computer goes quiet)",
        )
        AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
            .setTitle("Play the computer's sound on")
            .setItems(labels) { _, which ->
                val here = which == 1
                prefs.edit().putBoolean(PREF_SOUND, here).apply()
                if (here && !c.canAudio) {
                    // An older ExtendX on the computer: it would ignore the request.
                    AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                        .setTitle("Sound needs an update on the computer")
                        .setMessage("The ExtendX running on the computer can't send its sound yet. Update " +
                            "it, or quit and reopen it if you just updated, then connect again. Sound " +
                            "will play here from then on.")
                        .setPositiveButton("OK", null)
                        .show()
                } else if (here != c.soundHere) {
                    c.requestSound(here)
                    Toast.makeText(this, if (here) "Sound plays here now" else "Sound plays on the computer now",
                        Toast.LENGTH_SHORT).show()
                }
            }
            .show()
    }

    // --- this device's files, opened on the computer
    private fun showFilesMenu() {
        val c = client ?: return
        val labels = arrayOf(
            (if (!c.filesShared) "✓  " else "     ") + "Off",
            (if (c.filesShared) "✓  " else "     ") + "On   (the computer can open, add and delete files)",
        )
        AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
            .setTitle("Show this device's files on the computer")
            .setItems(labels) { _, which -> setFiles(which == 1) }
            .show()
    }

    private fun setFiles(on: Boolean) {
        val c = client ?: return
        prefs.edit().putBoolean(PREF_FILES, on).apply()
        if (!on) {
            c.setFilesShared(false)
            Toast.makeText(this, "Files closed on the computer", Toast.LENGTH_SHORT).show()
            return
        }
        if (!c.canFiles) {
            AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle("Files need an update on the computer")
                .setMessage("The ExtendX running on the computer can't open this device's files yet. " +
                    "Update it, then connect again.")
                .setPositiveButton("OK", null)
                .show()
            return
        }
        if (FileServer.hasAccess(this)) {
            c.setFilesShared(true)
            Toast.makeText(this, "Your files open in Files on the computer", Toast.LENGTH_SHORT).show()
            return
        }
        // Android asks the person first. On Android 11+ that is a settings screen: leaving
        // for it disconnects (like leaving the app always does). Files stay switched on, so
        // they open on the computer at the next connection.
        AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
            .setTitle("Allow access to files")
            .setMessage(if (Build.VERSION.SDK_INT >= 30)
                "Android needs you to allow ExtendX to manage all files. Turn on \"Allow access to manage " +
                    "all files\", then come back and connect again. Your files open on the computer " +
                    "once you're connected."
            else "Android asks whether ExtendX may use this device's storage.")
            .setPositiveButton("Continue") { _, _ ->
                if (Build.VERSION.SDK_INT >= 30) {
                    try {
                        startActivity(FileServer.accessSettings(this))
                    } catch (_: android.content.ActivityNotFoundException) {
                        startActivity(android.content.Intent(android.provider.Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION))
                    }
                } else {
                    requestPermissions(arrayOf(android.Manifest.permission.WRITE_EXTERNAL_STORAGE,
                        android.Manifest.permission.READ_EXTERNAL_STORAGE), REQ_FILES)
                }
            }
            .setNegativeButton("Cancel") { _, _ -> prefs.edit().putBoolean(PREF_FILES, false).apply() }
            .show()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQ_FILES) return
        if (FileServer.hasAccess(this)) {
            client?.setFilesShared(true)
        } else {
            prefs.edit().putBoolean(PREF_FILES, false).apply()
            Toast.makeText(this, "Files stay off: ExtendX wasn't allowed to use storage", Toast.LENGTH_LONG).show()
        }
    }

    // --- orientation
    /** Default: follow how the device is held (and the system's rotation lock). */
    private fun orientation(): String = prefs.getString(PREF_ORIENT, "auto") ?: "auto"

    private fun orientationLabel(o: String) = when (o) {
        "portrait" -> "Portrait"
        "auto" -> "Auto-rotate"
        else -> "Landscape"
    }

    private fun applyOrientation() {
        requestedOrientation = when (orientation()) {
            "portrait" -> ActivityInfo.SCREEN_ORIENTATION_SENSOR_PORTRAIT
            "auto" -> ActivityInfo.SCREEN_ORIENTATION_FULL_USER   // follows the rotation lock
            else -> ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
        }
    }

    private fun showOrientationMenu() {
        val c = client ?: return
        val keys = listOf("auto", "landscape", "portrait")
        val current = orientation()
        val labels = listOf(
            "Auto-rotate   (follows how you hold it)",
            "Landscape   (always wide)",
            "Portrait   (always tall)",
        ).mapIndexed { i, l -> (if (keys[i] == current) "✓  " else "     ") + l }
        AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
            .setTitle("Orientation")
            .setItems(labels.toTypedArray()) { _, which ->
                val o = keys[which]
                prefs.edit().putString(PREF_ORIENT, o).apply()
                applyOrientation()
                if (o == "portrait" && !c.canRotate && !c.mirroring) {
                    // An older ExtendX on the computer always makes a landscape display.
                    AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                        .setTitle("Portrait needs an update on the computer")
                        .setMessage("The ExtendX running on the computer always makes a wide display, so " +
                            "the picture will have black bars when this screen is upright. Update it, or " +
                            "quit and reopen it if you just updated, then connect again.")
                        .setPositiveButton("OK", null)
                        .show()
                }
            }
            .show()
    }

    /** Portrait/landscape last asked of the computer and not yet applied (no repeat asks). */
    private var askedUpright: Boolean? = null
    /** One window: the shape last asked for the box it is fitted into. */
    private var windowBoxUpright: Boolean? = null

    /** Extending: make the computer's monitor the same shape as this screen (after a turn).
     *  One window: fit the window into this screen's shape. */
    private fun syncOrientation() {
        val c = client ?: return
        if (c.windowShown) {
            val upright = isUpright()
            if (windowBoxUpright != upright) {
                windowBoxUpright = upright
                val (w, h) = wantedSize(false)
                c.requestResize(w, h)
            }
            return
        }
        windowBoxUpright = null
        if (!c.canRotate || c.mirroring || c.streamW <= 0) return
        val upright = isUpright()
        if ((c.streamH > c.streamW) == upright) {
            askedUpright = null
            return
        }
        if (askedUpright == upright) return
        askedUpright = upright
        val (w, h) = wantedSize(false)
        c.requestResize(w, h)
        showSwitching(if (upright) "Turning to portrait…" else "Turning to landscape…")
    }

    private fun onRootResized() {
        placeMenuButton()
        val c = client ?: return
        if (c.streamW > 0) fitSurface(c.streamW, c.streamH)
        placeCursor()
        syncOrientation()
    }

    private fun showMenu() {
        val c = client ?: return
        val fpsOn = prefs.getBoolean(PREF_SHOW_FPS, true)
        val actions = mutableListOf<Pair<String, () -> Unit>>()
        val modeName = when {
            c.windowShown -> "One window"
            c.mirroring -> "Mirror screen"
            else -> "Extend display"
        }
        if (c.canExtend) actions += "Mode:  $modeName  ›" to { showModeMenu() }
        actions += "Resolution:  ${c.streamW} × ${c.streamH}  ›" to { showResolutionMenu() }
        actions += "Orientation:  ${orientationLabel(orientation())}  ›" to { showOrientationMenu() }
        if (c.canAudio || c.canExtend) {
            actions += "Sound:  ${if (c.soundHere) "This device" else "Computer"}  ›" to { showSoundMenu() }
        }
        actions += "Frame rate:  ${chosenFps()} fps  ›" to { showFrameRateMenu() }
        actions += "Files on the computer:  ${if (c.filesShared) "On" else "Off"}  ›" to { showFilesMenu() }
        if (c.keysEnabled) {
            actions += "Shortcut bar:  ${barSideLabel(barSide())}  ›" to { showShortcutBarMenu() }
        }
        actions += (if (fpsOn) "Hide FPS counter" else "Show FPS counter") to {
            prefs.edit().putBoolean(PREF_SHOW_FPS, !fpsOn).apply()
            updateFpsVisibility()
        }
        actions += "Disconnect" to { finish() }
        AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
            .setTitle(when {
                !c.canExtend && !c.touchEnabled -> "Mirror screen · View only"
                !c.canExtend -> "Mirror screen"
                else -> "ExtendX settings"
            })
            .setItems(actions.map { it.first }.toTypedArray()) { _, which -> actions[which].second() }
            .show()
    }

    // --- mode: add a display, or show the computer's own screen
    private fun showModeMenu() {
        val c = client ?: return
        val labels = arrayOf(
            (if (!c.mirroring) "✓  " else "     ") + "Extend display   (a separate screen)",
            (if (c.mirroring && !c.windowShown) "✓  " else "     ") + "Mirror screen   (same picture as the computer)",
            (if (c.windowShown) "✓  " else "     ") + "One window   (pick a window to show here)",
        )
        AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
            .setTitle("Display mode")
            .setItems(labels) { _, which ->
                if (which == 2) {
                    if (!c.canWindow) {
                        AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                            .setTitle("One window isn't available yet")
                            .setMessage("The ExtendX running on the computer can't show a single window. " +
                                "Update it, or quit and reopen it if you just updated.")
                            .setPositiveButton("OK", null)
                            .show()
                    } else {
                        c.requestWindows()   // the list arrives in onWindows
                    }
                    return@setItems
                }
                val mirror = which == 1
                prefs.edit().putBoolean(PREF_MIRROR, mirror).apply()
                if (mirror && !c.canMirror) {
                    // An older ExtendX on the computer: it would ignore the request.
                    AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                        .setTitle("Mirroring isn't available yet")
                        .setMessage("The ExtendX running on the computer can't mirror. Update it, or quit " +
                            "and reopen it if you just updated, then connect again. This device will " +
                            "mirror from then on.")
                        .setPositiveButton("OK", null)
                        .show()
                } else if (!mirror && !c.canExtend) {
                    // Windows needs a virtual display driver before it can add a screen.
                    // Without this the request would go unanswered and we'd wait forever.
                    AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                        .setTitle("A separate screen isn't available")
                        .setMessage("The computer can only mirror its own screen. On Windows, extending " +
                            "needs a virtual display driver: see \"Extend on Windows\" in the ExtendX " +
                            "README. This device keeps mirroring for now.")
                        .setPositiveButton("OK", null)
                        .show()
                } else if (mirror != c.mirroring || c.windowShown) {
                    releaseAllModifiers()      // the computer lets go of held keys when switching
                    c.requestMode(mirror)
                    showSwitching(if (mirror) "Switching to mirroring…" else "Switching to extended display…")
                }
            }
            .show()
    }

    // --- one window: pick which of the computer's windows to show here
    /** The open picker: which list it shows, and the picture slot of each window. */
    private var pickerGen = -1
    private var pickerDialog: AlertDialog? = null
    private val pickerImages = mutableMapOf<Int, android.widget.ImageView>()

    override fun onWindows(windows: List<Pair<String, String>>?, shown: Int, gen: Int) = runOnUiThread {
        if (isFinishing) return@runOnUiThread
        val c = client ?: return@runOnUiThread
        pickerDialog?.dismiss()
        val dialog = AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
        if (windows == null) {
            dialog.setTitle("Turn on GNOME Helper first")
                .setMessage("To show one window here, the computer needs GNOME Helper. On the computer, " +
                    "open ExtendX and click Turn On next to \"GNOME Helper\", then log out and back in once.")
                .setPositiveButton("OK", null).show()
            return@runOnUiThread
        }
        if (windows.isEmpty()) {
            dialog.setTitle("No windows open")
                .setMessage("Open the window you want on the computer, then try again.")
                .setPositiveButton("OK", null).show()
            return@runOnUiThread
        }
        // A grid of window pictures with their names; pictures arrive a moment after the list.
        pickerGen = gen
        pickerImages.clear()
        val columns = if (resources.displayMetrics.widthPixels > resources.displayMetrics.heightPixels) 3 else 2
        val grid = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12), dp(4), dp(12), dp(8))
        }
        var row: LinearLayout? = null
        windows.forEachIndexed { i, (title, app) ->
            if (i % columns == 0) {
                row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
                grid.addView(row)
            }
            row!!.addView(windowTile(i, title, app, i == shown) {
                pickerDialog?.dismiss()
                releaseAllModifiers()      // the computer lets go of held keys when switching
                // The computer fits the window into the shape it last used: our screen's when
                // extending, wide when mirroring. Only ask again if we're held differently.
                windowBoxUpright = !c.mirroring && c.streamH > c.streamW
                c.requestWindow(i)
                showSwitching("Showing the window…")
            }, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        }
        val last = row
        if (last != null) repeat((columns - windows.size % columns) % columns) {   // keep tiles even
            last.addView(View(this), LinearLayout.LayoutParams(0, 1, 1f))
        }
        pickerDialog = dialog.setTitle("Show which window?")
            .setView(android.widget.ScrollView(this).apply { addView(grid) })
            .setNegativeButton("Cancel", null)
            .setOnDismissListener { pickerGen = -1; pickerImages.clear() }
            .show()
    }

    private fun windowTile(index: Int, title: String, app: String, shown: Boolean, onPick: () -> Unit) =
        LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(6), dp(6), dp(6), dp(6))
            isClickable = true
            isFocusable = true
            background = GradientDrawable().apply {
                cornerRadius = dp(10).toFloat()
                setColor(if (shown) 0x33FFFFFF else 0x00000000)
            }
            setOnClickListener { onPick() }
            val image = android.widget.ImageView(this@DisplayActivity).apply {
                scaleType = android.widget.ImageView.ScaleType.FIT_CENTER
                background = GradientDrawable().apply {
                    cornerRadius = dp(6).toFloat()
                    setColor(0xFF2A2A2A.toInt())
                }
            }
            pickerImages[index] = image
            addView(image, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, dp(120)))
            addView(TextView(this@DisplayActivity).apply {
                text = (if (shown) "✓ " else "") + title.ifBlank { app.ifBlank { "Untitled window" } }
                setTextColor(Color.WHITE)
                textSize = 14f
                maxLines = 2
                ellipsize = android.text.TextUtils.TruncateAt.END
                setPadding(0, dp(6), 0, 0)
            })
            if (app.isNotBlank() && !title.contains(app, ignoreCase = true)) addView(TextView(this@DisplayActivity).apply {
                text = app
                setTextColor(0xFFAAAAAA.toInt())
                textSize = 12f
                maxLines = 1
                ellipsize = android.text.TextUtils.TruncateAt.END
            })
        }

    override fun onWindowPicture(gen: Int, index: Int, bitmap: android.graphics.Bitmap) = runOnUiThread {
        if (gen == pickerGen) pickerImages[index]?.setImageBitmap(bitmap)
    }

    override fun onWindowClosed() = runOnUiThread {
        windowBoxUpright = null
        Toast.makeText(this, "The window closed. This is a separate screen again.", Toast.LENGTH_LONG).show()
    }

    // --- frame rate
    /** The user's "screen refresh rate" cap from system settings (0 = none). */
    private fun userPeakRefresh(): Float = try {
        android.provider.Settings.System.getFloat(contentResolver, "peak_refresh_rate", 0f)
    } catch (_: Exception) { 0f }

    /** Highest refresh rate we can actually get: the panel's max, limited by the
     *  user's refresh-rate setting. Asking for more than that setting allows makes
     *  Android ignore the request and fall back to 60 Hz. */
    private fun maxRefresh(): Int {
        @Suppress("DEPRECATION")
        val d = if (Build.VERSION.SDK_INT >= 30) display else windowManager.defaultDisplay
        val panel = d?.supportedModes?.maxOfOrNull { it.refreshRate } ?: 60f
        val cap = userPeakRefresh()
        return (if (cap >= 30f) minOf(panel, cap) else panel).roundToInt()
    }

    @Suppress("DEPRECATION")
    private fun currentRefresh(): Int =
        ((if (Build.VERSION.SDK_INT >= 30) display else windowManager.defaultDisplay)?.refreshRate ?: 60f).roundToInt()

    private fun frameRateChoices(): List<Int> {
        val max = maxRefresh()
        return (listOf(30, 60, 90, 120, 144, 165).filter { it < max } + max).distinct().sorted()
    }

    /** Saved choice, or the panel's maximum by default. */
    private fun chosenFps(): Int {
        val saved = prefs.getInt(PREF_FPS, 0)
        return if (saved in frameRateChoices()) saved else maxRefresh()
    }

    /** Apps get 60 Hz on many tablets unless they ask: pick the fastest mode at this size. */
    private fun requestHighRefreshMode() {
        @Suppress("DEPRECATION")
        val d = (if (Build.VERSION.SDK_INT >= 30) display else windowManager.defaultDisplay) ?: return
        val cur = d.mode
        val limit = maxRefresh() + 0.5f
        val best = d.supportedModes
            .filter { it.physicalWidth == cur.physicalWidth && it.physicalHeight == cur.physicalHeight }
            .filter { it.refreshRate <= limit }
            .maxByOrNull { it.refreshRate } ?: return
        window.attributes = window.attributes.apply { preferredDisplayModeId = best.modeId }
    }

    private fun applyFrameRate(holder: SurfaceHolder, fps: Int) {
        if (Build.VERSION.SDK_INT >= 30) {
            try {
                if (Build.VERSION.SDK_INT >= 31) {
                    holder.surface.setFrameRate(fps.toFloat(),
                        android.view.Surface.FRAME_RATE_COMPATIBILITY_FIXED_SOURCE,
                        android.view.Surface.CHANGE_FRAME_RATE_ALWAYS)
                } else {
                    holder.surface.setFrameRate(fps.toFloat(), android.view.Surface.FRAME_RATE_COMPATIBILITY_FIXED_SOURCE)
                }
            } catch (_: Exception) {
            }
        }
        // Android 15+: frame-rate categories default video surfaces to "normal" (60 Hz).
        if (Build.VERSION.SDK_INT >= 35) {
            try {
                surfaceView.requestedFrameRate = fps.toFloat()
                root.requestedFrameRate = View.REQUESTED_FRAME_RATE_CATEGORY_HIGH
            } catch (_: Exception) {
            }
        }
    }

    private fun showFrameRateMenu() {
        val c = client ?: return
        val choices = frameRateChoices()
        val current = chosenFps()
        val labels = choices.map { f -> (if (f == current) "✓  " else "     ") + "$f fps" +
            if (f == maxRefresh()) "   (screen max)" else "" }
        AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
            .setTitle("Frame rate")
            .setItems(labels.toTypedArray()) { _, which ->
                val f = choices[which]
                prefs.edit().putInt(PREF_FPS, f).apply()
                if (f != current) {
                    c.requestFps(f)
                    applyFrameRate(surfaceView.holder, f)
                    Toast.makeText(this, "Switching to $f fps…", Toast.LENGTH_SHORT).show()
                }
            }
            .show()
    }

    private fun showResolutionMenu() {
        val c = client ?: return
        val choices = resolutionChoices()
        val (nw, _) = nativeSize()
        // Mirroring keeps the computer's shape, so the picture rarely matches a choice exactly.
        val current = if (c.mirroring) chosenResolution().first else maxOf(c.streamW, c.streamH)
        val upright = !c.mirroring && c.canRotate && isUpright()   // portrait monitor: tall sizes
        val labels = choices.map { (w, h) ->
            val pct = (w * 100f / nw).roundToInt()
            val tag = if (w == nw) "native" else "$pct%"
            (if (w == current) "✓  " else "     ") + (if (upright) "$h × $w" else "$w × $h") + "   ($tag)"
        }
        AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
            .setTitle(if (c.mirroring) "Largest picture size" else "Display resolution")
            .setItems(labels.toTypedArray()) { _, which ->
                val (w, h) = choices[which]
                prefs.edit().putInt(PREF_WIDTH, if (w == nw) 0 else w).apply()
                if (w != current) {
                    if (upright) c.requestResize(h, w) else c.requestResize(w, h)
                    showSwitching(if (upright) "Switching to $h × $w…" else "Switching to $w × $h…")
                }
            }
            .show()
    }

    // --- FPS counter (top-left; top-right is where window close buttons live)
    private fun createFpsView() = TextView(this).apply {
        setTextColor(Color.WHITE)
        textSize = 12f
        typeface = android.graphics.Typeface.MONOSPACE
        setPadding(dp(8), dp(4), dp(8), dp(4))
        background = GradientDrawable().apply {
            cornerRadius = dp(6).toFloat()
            setColor(0x99000000.toInt())
        }
        layoutParams = FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT,
            Gravity.TOP or Gravity.START).apply { setMargins(dp(8), dp(8), 0, 0) }
        text = "— fps"
    }

    private fun updateFpsVisibility() {
        val on = prefs.getBoolean(PREF_SHOW_FPS, true)
        fpsView.visibility = if (on) View.VISIBLE else View.GONE
        ticker.removeCallbacks(tick)
        if (on) ticker.post(tick)
    }

    private val ticker = Handler(Looper.getMainLooper())
    private var lastFrames = 0
    private var lastBytes = 0L
    private var lastDecN = 0
    private var lastDecNanos = 0L
    private var lastTick = 0L
    private val tick = object : Runnable {
        override fun run() {
            val c = client
            val now = SystemClock.elapsedRealtime()
            if (c != null && lastTick != 0L) {
                val secs = ((now - lastTick) / 1000f).coerceAtLeast(0.001f)
                val frames = c.renderedFrames.get()
                val bytes = c.receivedBytes.get()
                val fps = ((frames - lastFrames) / secs).roundToInt()
                val mbit = (bytes - lastBytes) * 8 / secs / 1_000_000f
                val ll = if (c.decoderName.contains("lowlatency", ignoreCase = true) ||
                    c.decoderName.contains("low_latency", ignoreCase = true)) "  LL" else ""
                val decN = c.decodedFrames.get()
                val decNanos = c.decodeNanos.get()
                val worst = c.worstDecodeNanos.getAndSet(0) / 1_000_000f
                val dec = if (decN > lastDecN) (decNanos - lastDecNanos) / (decN - lastDecN) / 1_000_000f else 0f
                fpsView.text = String.format("%3d fps  %4.1f Mbit/s  %d×%d  %d Hz%s  decode %.0f ms",
                    fps, mbit, c.streamW, c.streamH, currentRefresh(), ll, dec)
                if (decN > lastDecN) android.util.Log.i("ExtendX", String.format(
                    "stats fps=%d decode_avg=%.1fms decode_max=%.1fms frames=%d", fps, dec, worst, decN - lastDecN))
                lastFrames = frames
                lastBytes = bytes
                lastDecN = decN
                lastDecNanos = decNanos
            } else if (c != null) {
                lastFrames = c.renderedFrames.get()
                lastBytes = c.receivedBytes.get()
            }
            lastTick = now
            ticker.postDelayed(this, 1000)
        }
    }

    // --- floating ⚙ button: tap = menu, drag = move it out of the way
    @SuppressLint("ClickableViewAccessibility")
    private fun createMenuButton(): TextView {
        val size = dp(44)
        val slop = ViewConfiguration.get(this).scaledTouchSlop
        return TextView(this).apply {
            text = "⚙"
            textSize = 22f
            gravity = Gravity.CENTER
            setTextColor(Color.WHITE)
            alpha = 0.45f
            background = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setColor(0xCC202020.toInt())
            }
            layoutParams = FrameLayout.LayoutParams(size, size, Gravity.TOP or Gravity.START)
            var downX = 0f
            var downY = 0f
            var startL = 0
            var startT = 0
            var dragging = false
            setOnTouchListener { v, e ->
                val lp = v.layoutParams as FrameLayout.LayoutParams
                when (e.actionMasked) {
                    MotionEvent.ACTION_DOWN -> {
                        downX = e.rawX; downY = e.rawY
                        startL = lp.leftMargin; startT = lp.topMargin
                        dragging = false
                        v.alpha = 0.9f
                    }
                    MotionEvent.ACTION_MOVE -> {
                        val dx = e.rawX - downX
                        val dy = e.rawY - downY
                        if (!dragging && (abs(dx) > slop || abs(dy) > slop)) dragging = true
                        if (dragging) {
                            lp.leftMargin = (startL + dx.toInt()).coerceIn(0, root.width - v.width)
                            lp.topMargin = (startT + dy.toInt()).coerceIn(0, root.height - v.height)
                            v.layoutParams = lp
                        }
                    }
                    MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                        v.alpha = 0.45f
                        if (dragging) {
                            prefs.edit()
                                .putFloat(PREF_BTN_X, lp.leftMargin / (root.width - v.width).coerceAtLeast(1).toFloat())
                                .putFloat(PREF_BTN_Y, lp.topMargin / (root.height - v.height).coerceAtLeast(1).toFloat())
                                .apply()
                        } else if (e.actionMasked == MotionEvent.ACTION_UP) {
                            showMenu()
                        }
                    }
                }
                true
            }
        }
    }

    private fun placeMenuButton() {
        val lp = menuButton.layoutParams as FrameLayout.LayoutParams
        val fx = prefs.getFloat(PREF_BTN_X, 1f)    // default: bottom-right corner
        val fy = prefs.getFloat(PREF_BTN_Y, 1f)
        val margin = dp(8)
        lp.leftMargin = (fx * (root.width - lp.width - margin)).toInt().coerceAtLeast(0)
        lp.topMargin = (fy * (root.height - lp.height - margin)).toInt().coerceAtLeast(0)
        menuButton.layoutParams = lp
    }

    /** Letterbox the surface to the stream's aspect ratio so touches map 1:1. */
    private fun fitSurface(w: Int, h: Int) {
        val rw = root.width.takeIf { it > 0 } ?: return
        val rh = root.height.takeIf { it > 0 } ?: return
        val scale = minOf(rw.toFloat() / w, rh.toFloat() / h)
        surfaceView.layoutParams = FrameLayout.LayoutParams((w * scale).toInt(), (h * scale).toInt(), Gravity.CENTER)
    }

    // --- touch and pen
    /** Fingers currently down (pointer ids), so a pen arriving can lift them. */
    private val fingersDown = HashSet<Int>()
    /** Palm rejection: fingers are ignored while the pen is near, and briefly after. */
    private var penNearUntil = 0L
    private var penToastShown = false
    private val penLeave = Runnable { client?.let { sendPenState(it, PEN_LEAVE) } }
    private var lastPen: FloatArray? = null   // x, y of the last pen sample (for leave)

    private fun isPen(e: MotionEvent, i: Int) = e.getToolType(i).let {
        it == MotionEvent.TOOL_TYPE_STYLUS || it == MotionEvent.TOOL_TYPE_ERASER
    }

    private fun onSurfaceTouch(v: View, e: MotionEvent) {
        val c = client ?: return
        if (!c.touchEnabled) return
        val vw = v.width.toFloat().coerceAtLeast(1f)
        val vh = v.height.toFloat().coerceAtLeast(1f)
        val pen = c.penEnabled
        if (!pen && !penToastShown && c.penKnown && (0 until e.pointerCount).any { isPen(e, it) }) {
            penToastShown = true
            Toast.makeText(this, "The pen works like a finger for now. For pressure, open ExtendX " +
                "on the computer and click Enable next to Pen Pressure.", Toast.LENGTH_LONG).show()
        }
        val now = SystemClock.uptimeMillis()
        fun finger(action: Int, i: Int) {
            val id = e.getPointerId(i)
            if (action == TOUCH_DOWN) {
                if (pen && now < penNearUntil) return    // palm on the screen while drawing
                fingersDown += id
            } else if (id !in fingersDown) return
            if (action == TOUCH_UP) fingersDown -= id
            c.sendTouch(action, id, e.getX(i) / vw, e.getY(i) / vh)
            if (action == TOUCH_UP && fingersDown.isEmpty()) releaseOnceModifiers()
        }
        fun penAt(i: Int, action: Int) {
            if (fingersDown.isNotEmpty()) {             // the pen wins: lift any fingers
                for (id in fingersDown) c.sendTouch(TOUCH_UP, id, 0f, 0f)
                fingersDown.clear()
            }
            if (action == PEN_MOVE) {                   // smooth strokes: replay batched samples
                for (h in 0 until e.historySize) {
                    sendPenSample(c, e, i, PEN_MOVE, e.getHistoricalX(i, h) / vw, e.getHistoricalY(i, h) / vh,
                        e.getHistoricalPressure(i, h),
                        e.getHistoricalAxisValue(MotionEvent.AXIS_TILT, i, h),
                        e.getHistoricalAxisValue(MotionEvent.AXIS_ORIENTATION, i, h))
                }
            }
            sendPenSample(c, e, i, action, e.getX(i) / vw, e.getY(i) / vh, e.getPressure(i),
                e.getAxisValue(MotionEvent.AXIS_TILT, i), e.getAxisValue(MotionEvent.AXIS_ORIENTATION, i))
        }
        val idx = e.actionIndex
        when (e.actionMasked) {
            MotionEvent.ACTION_DOWN, MotionEvent.ACTION_POINTER_DOWN ->
                if (pen && isPen(e, idx)) penAt(idx, PEN_DOWN) else finger(TOUCH_DOWN, idx)
            MotionEvent.ACTION_MOVE -> for (i in 0 until e.pointerCount) {
                if (pen && isPen(e, i)) penAt(i, PEN_MOVE) else finger(TOUCH_MOVE, i)
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_POINTER_UP -> if (pen && isPen(e, idx)) {
                penAt(idx, PEN_UP)
                releaseOnceModifiers()
                // Still hovering? Hover events follow. If none do, the pen has left.
                surfaceView.removeCallbacks(penLeave)
                surfaceView.postDelayed(penLeave, 300)
            } else finger(TOUCH_UP, idx)
            MotionEvent.ACTION_CANCEL -> for (i in 0 until e.pointerCount) {
                if (pen && isPen(e, i)) sendPenState(c, PEN_LEAVE) else finger(TOUCH_UP, i)
            }
        }
    }

    /** Pen hovering above the screen: moves the pointer without clicking. */
    private fun onSurfaceHover(v: View, e: MotionEvent): Boolean {
        val c = client ?: return false
        if (!c.penEnabled || !isPen(e, 0)) return false
        val vw = v.width.toFloat().coerceAtLeast(1f)
        val vh = v.height.toFloat().coerceAtLeast(1f)
        when (e.actionMasked) {
            MotionEvent.ACTION_HOVER_ENTER, MotionEvent.ACTION_HOVER_MOVE -> {
                surfaceView.removeCallbacks(penLeave)
                sendPenSample(c, e, 0, PEN_HOVER, e.getX(0) / vw, e.getY(0) / vh, 0f,
                    e.getAxisValue(MotionEvent.AXIS_TILT, 0), e.getAxisValue(MotionEvent.AXIS_ORIENTATION, 0))
            }
            // Android ends hovering just before the pen touches down: wait a moment so
            // touching doesn't look like leaving and coming back.
            MotionEvent.ACTION_HOVER_EXIT -> {
                surfaceView.removeCallbacks(penLeave)
                surfaceView.postDelayed(penLeave, 150)
            }
        }
        return true
    }

    private fun sendPenSample(c: StreamClient, e: MotionEvent, i: Int, action: Int, x: Float, y: Float,
                              pressure: Float, tilt: Float, orientation: Float) {
        surfaceView.removeCallbacks(penLeave)
        penNearUntil = SystemClock.uptimeMillis() + PALM_GRACE_MS
        var flags = 0
        if (e.getToolType(i) == MotionEvent.TOOL_TYPE_ERASER) flags = flags or PEN_FLAG_ERASER
        if (e.buttonState and MotionEvent.BUTTON_STYLUS_PRIMARY != 0) flags = flags or PEN_FLAG_BUTTON1
        if (e.buttonState and MotionEvent.BUTTON_STYLUS_SECONDARY != 0) flags = flags or PEN_FLAG_BUTTON2
        // Android: tilt away from upright plus the direction it leans. Linux: tilt along x and y.
        val t = kotlin.math.tan(tilt.coerceIn(0f, 1.4f))
        val tx = Math.toDegrees(kotlin.math.atan(t * kotlin.math.sin(orientation)).toDouble()).roundToInt()
        val ty = Math.toDegrees(kotlin.math.atan(-t * kotlin.math.cos(orientation)).toDouble()).roundToInt()
        lastPen = floatArrayOf(x, y)
        c.sendPen(action, flags, x.coerceIn(0f, 1f), y.coerceIn(0f, 1f), pressure.coerceIn(0f, 1f),
            tx.coerceIn(-64, 63), ty.coerceIn(-64, 63))
    }

    private fun sendPenState(c: StreamClient, action: Int) {
        val p = lastPen ?: return
        if (action == PEN_LEAVE) lastPen = null
        penNearUntil = SystemClock.uptimeMillis() + PALM_GRACE_MS
        c.sendPen(action, 0, p[0].coerceIn(0f, 1f), p[1].coerceIn(0f, 1f), 0f, 0, 0)
    }

    // --- shortcut bar: modifier keys and common shortcuts for touch and pen use
    private lateinit var shortcutBar: LinearLayout
    private lateinit var barKeys: LinearLayout
    private lateinit var barHandle: TextView
    /** Modifier keysym -> 0 off, 1 once (for the next tap or stroke), 2 locked. */
    private val modState = LinkedHashMap<Int, Int>()
    private val modViews = HashMap<Int, TextView>()

    private fun barSide(): String = prefs.getString(PREF_BAR, "left") ?: "left"

    private fun barSideLabel(side: String) = when (side) {
        "right" -> "Right"
        "off" -> "Off"
        else -> "Left"
    }

    private fun showShortcutBarMenu() {
        val sides = listOf("left", "right", "off")
        val cur = barSide()
        val labels = sides.map { (if (it == cur) "✓  " else "     ") + barSideLabel(it) }
        AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
            .setTitle("Shortcut bar")
            .setItems(labels.toTypedArray()) { _, which ->
                prefs.edit().putString(PREF_BAR, sides[which]).apply()
                if (sides[which] == "off") releaseAllModifiers()
                placeShortcutBar()
            }
            .show()
    }

    private fun barButton(label: String, desc: String, onTap: (TextView) -> Unit) = TextView(this).apply {
        text = label
        textSize = 13f
        gravity = Gravity.CENTER
        setTextColor(Color.WHITE)
        contentDescription = desc
        minWidth = dp(52)
        minHeight = dp(42)
        setPadding(dp(6), dp(4), dp(6), dp(4))
        background = GradientDrawable().apply { cornerRadius = dp(8).toFloat(); setColor(Color.TRANSPARENT) }
        setOnClickListener { onTap(this) }
    }

    private fun createShortcutBar(): LinearLayout {
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(dp(4), dp(6), dp(4), dp(6))
            background = GradientDrawable().apply {
                cornerRadius = dp(12).toFloat()
                setColor(0xCC202020.toInt())
            }
            visibility = View.GONE
            isClickable = true      // touches on the bar never reach the screen behind it
        }
        barKeys = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        for ((label, sym, desc) in listOf(
            Triple("Ctrl", XK_CONTROL, "Control key"), Triple("Shift", XK_SHIFT, "Shift key"),
            Triple("Alt", XK_ALT, "Alt key"), Triple("Super", XK_SUPER, "Super (Windows) key"))) {
            modState[sym] = 0
            modViews[sym] = barButton(label, desc) { tapModifier(sym) }.also {
                it.setOnLongClickListener { lockModifier(sym); true }
                barKeys.addView(it)
            }
        }
        barKeys.addView(View(this).apply { setBackgroundColor(0x44FFFFFF) },
            LinearLayout.LayoutParams(dp(36), dp(1)).apply { setMargins(0, dp(4), 0, dp(4)); gravity = Gravity.CENTER_HORIZONTAL })
        barKeys.addView(barButton("Undo", "Undo (Ctrl+Z)") { combo(XK_CONTROL, XK_Z) })
        barKeys.addView(barButton("Redo", "Redo (Ctrl+Shift+Z)") { combo(XK_CONTROL, XK_SHIFT, XK_Z) })
        barKeys.addView(barButton("Esc", "Escape key") { combo(XK_ESCAPE) })
        bar.addView(barKeys)
        barHandle = barButton("‹", "Hide or show the shortcut bar") {
            val show = barKeys.visibility != View.VISIBLE
            barKeys.visibility = if (show) View.VISIBLE else View.GONE
            prefs.edit().putBoolean(PREF_BAR_OPEN, show).apply()
            updateBarHandle()
        }.apply { minHeight = dp(32) }
        bar.addView(barHandle)
        barKeys.visibility = if (prefs.getBoolean(PREF_BAR_OPEN, true)) View.VISIBLE else View.GONE
        return bar
    }

    private fun updateBarHandle() {
        val open = barKeys.visibility == View.VISIBLE
        val right = barSide() == "right"
        barHandle.text = if (open == right) "›" else "‹"
    }

    private fun placeShortcutBar() {
        val c = client
        val side = barSide()
        if (c == null || !c.keysEnabled || side == "off") {
            shortcutBar.visibility = View.GONE
            return
        }
        shortcutBar.layoutParams = FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT,
            Gravity.CENTER_VERTICAL or (if (side == "right") Gravity.END else Gravity.START)
        ).apply { setMargins(dp(6), 0, dp(6), 0) }
        shortcutBar.visibility = View.VISIBLE
        updateBarHandle()
    }

    /** Tap: on for the next tap or stroke (then off by itself); tap again: off.
     *  Super on its own is a key press (opens Activities), like on a keyboard. */
    private fun tapModifier(sym: Int) {
        val c = client ?: return
        val st = modState[sym] ?: 0
        if (st != 0) {
            c.sendKey(sym, false)
            modState[sym] = 0
        } else if (sym == XK_SUPER) {
            combo(XK_SUPER)
            return
        } else {
            c.sendKey(sym, true)
            modState[sym] = 1
        }
        paintModifier(sym)
    }

    /** Press and hold: keep the key on until it's tapped again. */
    private fun lockModifier(sym: Int) {
        val c = client ?: return
        if ((modState[sym] ?: 0) == 0) c.sendKey(sym, true)
        modState[sym] = 2
        paintModifier(sym)
        Toast.makeText(this, "Locked on. Tap to release.", Toast.LENGTH_SHORT).show()
    }

    private fun paintModifier(sym: Int) {
        val v = modViews[sym] ?: return
        val st = modState[sym] ?: 0
        (v.background as GradientDrawable).setColor(when (st) {
            1 -> 0xFF1E3A8A.toInt()       // on for the next action
            2 -> 0xFF2563EB.toInt()       // locked
            else -> Color.TRANSPARENT
        })
        v.paintFlags = if (st == 2) v.paintFlags or android.graphics.Paint.UNDERLINE_TEXT_FLAG
        else v.paintFlags and android.graphics.Paint.UNDERLINE_TEXT_FLAG.inv()
    }

    /** Press keys in order, release in reverse. Modifiers the user holds stay held. */
    private fun combo(vararg syms: Int) {
        val c = client ?: return
        val held = modState.filterValues { it != 0 }.keys
        val extra = syms.filter { it !in held }
        for (s in extra) c.sendKey(s, true)
        for (s in extra.reversed()) c.sendKey(s, false)
        releaseOnceModifiers()
    }

    private fun releaseOnceModifiers() {
        val c = client ?: return
        for ((sym, st) in modState) if (st == 1) {
            c.sendKey(sym, false)
            modState[sym] = 0
            runOnUiThread { paintModifier(sym) }
        }
    }

    private fun releaseAllModifiers() {
        val c = client
        for ((sym, st) in modState) if (st != 0) {
            c?.sendKey(sym, false)
            modState[sym] = 0
            paintModifier(sym)
        }
    }

    private fun screenSize(): Pair<Int, Int> {
        if (Build.VERSION.SDK_INT >= 30) {
            val b = windowManager.maximumWindowMetrics.bounds
            return b.width() to b.height()
        }
        val m = DisplayMetrics()
        @Suppress("DEPRECATION")
        windowManager.defaultDisplay.getRealMetrics(m)
        return m.widthPixels to m.heightPixels
    }

    private fun hideSystemBars() {
        if (Build.VERSION.SDK_INT >= 30) {
            @Suppress("DEPRECATION") // edge-to-edge is already forced on Android 15+
            if (Build.VERSION.SDK_INT < 35) window.setDecorFitsSystemWindows(false)
            window.insetsController?.let {
                it.hide(WindowInsets.Type.systemBars())
                it.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = (View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                or View.SYSTEM_UI_FLAG_FULLSCREEN or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                or View.SYSTEM_UI_FLAG_LAYOUT_STABLE)
        }
    }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    companion object {
        const val EXTRA_HOST = "host"
        const val EXTRA_PORT = "port"
        const val EXTRA_ACCESSORY = "accessory"
        private const val PREF_WIDTH = "res_width"
        private const val PREF_ORIENT = "orientation"
        private const val PREF_SOUND = "sound_here"
        private const val PREF_FILES = "share_files"
        private const val REQ_FILES = 41
        private const val PREF_BTN_X = "btn_x"
        private const val PREF_BTN_Y = "btn_y"
        private const val PREF_SHOW_FPS = "show_fps"
        private const val PREF_FPS = "fps"
        const val PREF_MIRROR = "mirror"
        private const val TOUCH_DOWN = 0
        private const val TOUCH_MOVE = 1
        private const val TOUCH_UP = 2
        private const val PEN_HOVER = 0
        private const val PEN_DOWN = 1
        private const val PEN_MOVE = 2
        private const val PEN_UP = 3
        private const val PEN_LEAVE = 4
        private const val PEN_FLAG_ERASER = 1
        private const val PEN_FLAG_BUTTON1 = 2
        private const val PEN_FLAG_BUTTON2 = 4
        private const val PALM_GRACE_MS = 500L
        private const val PREF_BAR = "shortcut_bar"          // left / right / off
        private const val PREF_BAR_OPEN = "shortcut_bar_open"
        private const val XK_CONTROL = 0xffe3
        private const val XK_SHIFT = 0xffe1
        private const val XK_ALT = 0xffe9
        private const val XK_SUPER = 0xffeb
        private const val XK_ESCAPE = 0xff1b
        private const val XK_Z = 0x7a
    }
}
