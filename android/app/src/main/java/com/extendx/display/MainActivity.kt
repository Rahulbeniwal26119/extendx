package com.extendx.display

import android.app.Activity
import android.content.Intent
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.InputType
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.inputmethod.EditorInfo
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import java.net.Inet4Address
import java.net.NetworkInterface

/** Start screen: finds computers running ExtendX and explains how to connect. */
class MainActivity : Activity() {

    private companion object {
        const val BG = 0xFF0B1220.toInt()
        const val CARD = 0xFF151E32.toInt()
        const val CARD_BORDER = 0xFF24304A.toInt()
        const val TEXT = 0xFFF1F5F9.toInt()
        const val MUTED = 0xFF94A3B8.toInt()
        const val ACCENT = 0xFF60A5FA.toInt()
        const val ACCENT_DEEP = 0xFF1E3A8A.toInt()
        const val GOOD = 0xFF34D399.toInt()
        const val WARN = 0xFFFBBF24.toInt()

        const val MODE_EXTEND = "extend"
        const val MODE_MIRROR = "mirror"
        const val MODE_SHARE = "share"
        private const val FOLD_OPEN = "fold_open"
        private const val FOLD_CLOSED = "fold_closed"

        const val HOST_TIMEOUT_MS = 8_000L   // forget a computer that stops announcing itself
        const val HELP_AFTER_MS = 6_000L     // show troubleshooting if nothing is found
    }

    private class Seen(val host: Discovery.Host, var lastSeen: Long, val view: View)

    private lateinit var discovery: Discovery
    private lateinit var hostList: LinearLayout
    private lateinit var searchRow: LinearLayout
    private lateinit var searchText: TextView
    private lateinit var helpCard: View
    private lateinit var wifiStatus: TextView
    private lateinit var usbStatus: TextView
    private lateinit var tetherButton: TextView
    private lateinit var devStatus: TextView
    private lateinit var devButton: TextView
    private lateinit var ipRow: LinearLayout
    private lateinit var ipField: EditText
    private val seen = LinkedHashMap<String, Seen>()
    private val prefs by lazy { getSharedPreferences("extendx", MODE_PRIVATE) }
    private val ui = Handler(Looper.getMainLooper())
    private var searchStarted = 0L

    // Auto-connect over USB: armed at start and after the USB computer has been gone a while,
    // so disconnecting by hand doesn't immediately reconnect.
    private var autoArmed = true
    private var lastUsbSeen = 0L
    private var pendingAuto: Runnable? = null
    private var returningFromDisplay = false
    private var usbCard: View? = null
    private lateinit var autoRow: LinearLayout
    private lateinit var autoText: TextView
    private class ModeTile(val mode: String, val view: LinearLayout, val badge: ImageView, val check: TextView)
    private val modeTiles = mutableListOf<ModeTile>()

    private val tick = object : Runnable {
        override fun run() {
            checkUsbAccessory()
            pruneHosts()
            updateNetworkStatus()
            updateSearchState()
            ui.postDelayed(this, 1000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.statusBarColor = BG
        window.navigationBarColor = BG

        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(28), 0, dp(32))
        }

        // --- welcome
        val hero = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        hero.addView(ImageView(this).apply { setImageResource(R.drawable.ic_launcher) },
            LinearLayout.LayoutParams(dp(64), dp(64)).apply { rightMargin = dp(16) })
        val heroText = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        heroText.addView(text("ExtendX", 30f, TEXT, bold = true))
        heroText.addView(text("A second monitor for your computer, or this screen in a window on it.",
            16f, MUTED))
        hero.addView(heroText, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        col.addView(hero)

        // --- extend or mirror (remembered; also in the ⚙ menu while connected)
        col.addView(sectionTitle("Display mode"))
        val modes = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        modes.addView(modeTile(MODE_EXTEND, R.drawable.ic_mode_extend, "Extend",
            "A separate screen. Drag windows onto it."),
            LinearLayout.LayoutParams(0, MATCH_PARENT, 1f).apply { rightMargin = dp(6) })
        modes.addView(modeTile(MODE_MIRROR, R.drawable.ic_mode_mirror, "Mirror",
            "The same picture as the computer's screen."),
            LinearLayout.LayoutParams(0, MATCH_PARENT, 1f).apply { leftMargin = dp(6) })
        col.addView(modes)
        col.addView(modeTile(MODE_SHARE, R.drawable.ic_mode_share, "Show this device on the computer",
            "This screen in a window there, used with the computer's mouse and keyboard."),
            LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(12) })
        paintModeTiles()

        // --- computers found
        col.addView(sectionTitle("Your computers"))
        val hostsCard = card()
        searchRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(4), dp(6), dp(4), dp(6))
        }
        searchRow.addView(ProgressBar(this, null, android.R.attr.progressBarStyleSmall).apply {
            indeterminateTintList = ColorStateList.valueOf(ACCENT)
        }, LinearLayout.LayoutParams(dp(20), dp(20)).apply { rightMargin = dp(12) })
        searchText = text("Looking for computers on Wi-Fi and USB…", 15f, MUTED)
        searchRow.addView(searchText)
        hostsCard.addView(searchRow)
        hostList = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        hostsCard.addView(hostList)
        autoRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(4), dp(14), 0, 0)
            visibility = View.GONE
        }
        autoText = text("", 15f, ACCENT, bold = true)
        autoRow.addView(autoText, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        autoRow.addView(pillButton("Cancel", filled = false) { cancelAuto() })
        hostsCard.addView(autoRow)
        hostsCard.addView(android.widget.Switch(this).apply {
            text = "Connect automatically when plugged in by USB"
            setTextColor(MUTED)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
            isChecked = prefs.getBoolean("auto_usb", true)
            thumbTintList = ColorStateList(
                arrayOf(intArrayOf(android.R.attr.state_checked), intArrayOf()), intArrayOf(ACCENT, MUTED))
            setPadding(dp(4), dp(16), 0, 0)
            setOnCheckedChangeListener { _, on ->
                prefs.edit().putBoolean("auto_usb", on).apply()
                if (!on) cancelAuto()
            }
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        hostsCard.addView(text("Works with just the cable once you've allowed this device on the computer " +
            "(see \"Plug in and go\" below). USB tethering works too.", 13f, MUTED).apply { setPadding(dp(4), dp(4), dp(56), 0) })
        col.addView(hostsCard)

        helpCard = card().apply {
            addView(text("Can't find your computer?", 16f, WARN, bold = true))
            addView(bullets(
                "Is ExtendX open on the computer? Open it from the app menu.",
                "Are both on the same Wi-Fi network?",
                "Using a USB cable? Check the ExtendX window on the computer: allow this device there.",
                "Still nothing over the cable? Unplug it and plug it in again, or turn on USB tethering.",
                "Firewall on the computer? Allow ports 7860 (TCP) and 7861 (UDP).",
                "Still nothing? Connect by IP address at the bottom of this page.",
            ))
            visibility = View.GONE
        }
        col.addView(helpCard)

        // --- help, folded away (open "How to connect" until this device has paired once)
        col.addView(sectionTitle("Help and tips"))
        col.addView(foldTitle("How to connect", "Open ExtendX on the computer, then plug in or use Wi-Fi",
            open = !pairedBefore()))
        val steps = card()
        steps.addView(step(1, "Open ExtendX on your computer",
            "Open ExtendX from the app menu on GNOME, or run the Windows host to mirror your primary screen."))
        val step2 = step(2, "Connect both devices",
            "Use the same Wi-Fi or turn on USB tethering. On GNOME you can also connect " +
                "directly with a USB data cable.")
        val step2Body = step2.getChildAt(1) as LinearLayout
        wifiStatus = text("", 14f, MUTED).apply { setPadding(0, dp(8), 0, 0) }
        usbStatus = text("", 14f, MUTED).apply { setPadding(0, dp(2), 0, dp(10)) }
        step2Body.addView(wifiStatus)
        step2Body.addView(usbStatus)
        tetherButton = pillButton("Turn on USB tethering", filled = false) { openTetherSettings() }
        step2Body.addView(tetherButton, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT))
        steps.addView(step2)
        steps.addView(step(3, "Tap your computer above",
            "Extend: a new display appears on the computer. Drag windows onto it, just like a " +
                "plugged-in monitor. Mirror: this screen shows the same picture as the computer. " +
                "Choose under \"Display mode\" at the top, or change it any time with ⚙."))
        col.addView(steps)

        // --- one-time setup so plugging in the cable is all it takes
        col.addView(foldTitle("Plug in and go (GNOME)", "One-time setup: then the cable is all it takes"))
        val plug = card()
        plug.addView(text("After this, plugging in the cable is all it takes: the display starts by itself. " +
            "No tethering, no Developer options, no USB debugging.", 15f, MUTED).apply { setPadding(0, 0, 0, dp(6)) })
        plug.addView(step(1, "Plug in the cable and allow it on the computer",
            "ExtendX on the computer asks \"Use this device as a display?\" Click Allow."))
        plug.addView(step(2, "Tick \"Always\" on this device",
            "Android asks \"Open ExtendX when this accessory is connected?\" Tick \"Always\" and tap OK."))
        plug.addView(step(3, "Start ExtendX with the computer",
            "In the ExtendX app on the computer, turn on \"Start When I Log In\"."))
        plug.addView(text("Using USB tethering instead? Make it switch on by itself: Developer options › " +
            "Default USB configuration › USB tethering.", 13f, MUTED).apply { setPadding(0, dp(12), 0, 0) })
        devStatus = text("", 13f, MUTED).apply { setPadding(0, dp(4), 0, 0) }
        plug.addView(devStatus)
        devButton = pillButton("Open Developer options", filled = false) { openDeveloperOptions() }
        plug.addView(devButton, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { topMargin = dp(8) })
        col.addView(plug)

        // --- tips
        col.addView(foldTitle("While connected", "The ⚙ menu, holding it upright, shortcuts, sound"))
        col.addView(card().apply {
            addView(bullets(
                "Tap the faint ⚙ button to switch between extend and mirror, or change resolution, " +
                    "orientation, frame rate and the FPS counter. Drag it anywhere.",
                "Hold the device upright for a tall screen, good for documents, code and chat. The " +
                    "display on the computer turns with it. To keep one shape, choose ⚙ › Orientation. " +
                    "When mirroring, the picture stays wide.",
                "Show just one window here, like slides notes, a video call or a document: " +
                    "⚙ › Mode › One window, then pick it. Touch and the pen work inside it. " +
                    "Needs GNOME Helper on the computer.",
                "Touch works like a touchscreen: tap to click, drag to move or scroll.",
                "The bar on the screen's edge has Ctrl, Shift, Alt and Super, plus Undo, Redo and Esc. " +
                    "Tap Ctrl, Shift or Alt once and it applies to your next tap or pen stroke. " +
                    "Press and hold a key to keep it on; tap it to release. Super opens Activities. " +
                    "Move or hide the bar with ⚙ › Shortcut bar.",
                "Hear the computer's sound here: ⚙ › Sound › This device. The computer's speakers " +
                    "go quiet until you switch back or disconnect.",
                "Pointer disappears or gets stuck? Or want your windows back on this screen when you " +
                    "reconnect? On the computer, open ExtendX and click Turn On next to " +
                    "\"GNOME Helper\", then log out and back in once.",
                "Small text? On the computer, open Settings › Displays and set this screen's scale to 200%.",
                "For the smoothest picture, set this device's screen refresh rate to its highest.",
            ))
        })

        // --- this screen on the computer
        col.addView(foldTitle("Show this device on the computer", "Allow sharing, control and sound"))
        col.addView(card().apply {
            addView(text("Choose \"Show this device on the computer\" at the top, then tap your computer. " +
                "This screen opens in a window there. Keep using the device as usual: the window " +
                "follows along, and turns when you turn the device.", 15f, MUTED).apply { setPadding(0, 0, 0, dp(6)) })
            addView(step(1, "Allow sharing the screen",
                "Android asks to start recording or casting. Choose the entire screen, or one app."))
            addView(step(2, "Use it with the mouse and keyboard",
                "Turn on \"ExtendX: control from the computer\" in Accessibility settings once. Then " +
                    "click to tap, drag to swipe, right-click for Back, and type into text fields."))
            addView(step(3, "Hear it on the computer",
                "Sound from apps plays in the window too (Android 10 or newer). Stop any time from " +
                    "the notification, or close the window on the computer."))
        })

        // --- pen
        col.addView(foldTitle("Write and draw with a pen", "Pressure, palm rejection and the eraser"))
        col.addView(card().apply {
            addView(text("Got a stylus? Handwriting and drawing follow how hard you press, like on " +
                "a real drawing tablet.", 15f, MUTED).apply { setPadding(0, 0, 0, dp(6)) })
            addView(step(1, "Open a drawing or note app on the computer",
                "Xournal++ works great for handwriting (we test with it). Krita, GIMP and Inkscape " +
                    "use pressure too. Drag the app's window onto this screen."))
            addView(step(2, "Pen acting like a finger?",
                "On the computer, open ExtendX and click \"Enable…\" next to Pen Pressure in its " +
                    "settings. It asks for the computer's password once. Then reconnect."))
            addView(step(3, "Rest your hand on the screen",
                "While the pen is near the screen, touches from your palm are ignored. The " +
                    "eraser end of the pen erases in apps that support it."))
        })

        // --- manual IP (folded away)
        val ipToggle = text("Connect by IP address  ›", 15f, ACCENT, bold = true).apply {
            setPadding(dp(4), dp(24), dp(4), dp(8))
            setOnClickListener {
                val show = ipRow.visibility != View.VISIBLE
                ipRow.visibility = if (show) View.VISIBLE else View.GONE
                (it as TextView).text = if (show) "Connect by IP address  ⌄" else "Connect by IP address  ›"
            }
        }
        col.addView(ipToggle)
        ipRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            visibility = View.GONE
        }
        ipField = EditText(this).apply {
            hint = "e.g. 192.168.1.20"
            setHintTextColor(MUTED)
            setTextColor(TEXT)
            backgroundTintList = ColorStateList.valueOf(ACCENT)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            imeOptions = EditorInfo.IME_ACTION_GO
            setSingleLine()
            setText(prefs.getString("last_ip", ""))
            setOnEditorActionListener { _, _, _ -> connectTyped(); true }
        }
        ipRow.addView(ipField, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { rightMargin = dp(12) })
        ipRow.addView(pillButton("Connect", filled = true) { connectTyped() })
        col.addView(ipRow)

        // --- footer
        val version = try { packageManager.getPackageInfo(packageName, 0).versionName } catch (_: Exception) { "" }
        col.addView(text("ExtendX $version  ·  Works offline. Encrypted. Nothing leaves your own network.",
            13f, MUTED).apply {
            gravity = Gravity.CENTER
            setPadding(0, dp(28), 0, 0)
        })

        // Centre the column, at most ~760dp wide on tablets.
        val maxW = dp(760)
        val frame = FrameLayout(this).apply { setPadding(dp(20), 0, dp(20), 0) }
        frame.addView(col, FrameLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT, Gravity.CENTER_HORIZONTAL))
        frame.addOnLayoutChangeListener { v, l, _, r, _, _, _, _, _ ->
            val avail = (r - l) - v.paddingLeft - v.paddingRight
            val want = minOf(avail, maxW)
            if (col.layoutParams.width != want) {
                col.layoutParams = (col.layoutParams as FrameLayout.LayoutParams).apply { width = want }
            }
        }
        wireFolds(col)
        setContentView(ScrollView(this).apply {
            fitsSystemWindows = true
            setBackgroundColor(BG)
            isFillViewport = true
            addView(frame, MATCH_PARENT, WRAP_CONTENT)
        })

        discovery = Discovery(this) { h -> runOnUiThread { onHost(h) } }
    }

    override fun onResume() {
        super.onResume()
        seen.clear()
        hostList.removeAllViews()
        usbCard = null
        searchStarted = SystemClock.elapsedRealtime()
        if (returningFromDisplay) {
            // Back from a session (e.g. disconnected by hand): don't reconnect straight away.
            returningFromDisplay = false
            lastUsbSeen = searchStarted
        } else if (searchStarted - lastUsbSeen > 4_000) {
            autoArmed = true    // the app was opened fresh, or the cable was plugged in since
        }
        discovery.start()
        ui.post(tick)
    }

    override fun onPause() {
        super.onPause()
        pendingAuto?.let { ui.removeCallbacks(it) }
        pendingAuto = null
        autoRow.visibility = View.GONE
        ui.removeCallbacks(tick)
        discovery.stop()
    }

    // --- computers

    private fun onHost(h: Discovery.Host) {
        val key = "${h.address}:${h.port}"
        val now = SystemClock.elapsedRealtime()
        val usb = isUsbAddress(h.address)
        if (usb) lastUsbSeen = now
        seen[key]?.let { it.lastSeen = now; return }
        val v = hostCard(h)
        seen[key] = Seen(h, now, v)
        hostList.addView(v)
        updateSearchState()
        if (usb && autoArmed && pendingAuto == null && prefs.getBoolean("auto_usb", true)) scheduleAuto(h)
    }

    // --- USB cable in accessory mode (the computer switched us; no tethering needed)

    private fun checkUsbAccessory() {
        val acc = UsbLink.find(this)
        if (acc == null) {
            usbCard?.let { hostList.removeView(it) }
            usbCard = null
            return
        }
        lastUsbSeen = SystemClock.elapsedRealtime()
        if (usbCard == null) {
            val v = cardRow(R.drawable.ic_link_usb, "Computer on the USB cable", "Direct cable link · fastest, no tethering needed") {
                connectUsb(acc)
            }
            usbCard = v
            hostList.addView(v, 0)
            updateSearchState()
        }
        if (autoArmed && pendingAuto == null && prefs.getBoolean("auto_usb", true)) {
            autoText.text = "Connecting over the USB cable…"
            autoRow.visibility = View.VISIBLE
            val r = Runnable {
                pendingAuto = null
                autoRow.visibility = View.GONE
                connectUsb(acc)
            }
            pendingAuto = r
            ui.postDelayed(r, 1500)
        }
    }

    private fun connectUsb(acc: android.hardware.usb.UsbAccessory) {
        autoArmed = false
        pendingAuto?.let { ui.removeCallbacks(it) }
        pendingAuto = null
        val go = {
            returningFromDisplay = true
            startActivity(if (mode() == MODE_SHARE)
                Intent(this, ShareActivity::class.java).putExtra(ShareService.EXTRA_ACCESSORY, acc)
            else Intent(this, DisplayActivity::class.java).putExtra(DisplayActivity.EXTRA_ACCESSORY, acc))
        }
        if (UsbLink.hasPermission(this, acc)) go()
        else UsbLink.requestPermission(this, acc) { ok -> runOnUiThread { if (ok) go() } }
    }

    private fun scheduleAuto(h: Discovery.Host) {
        autoText.text = "Connecting to ${h.name} over USB…"
        autoRow.visibility = View.VISIBLE
        val r = Runnable {
            pendingAuto = null
            autoRow.visibility = View.GONE
            connect(h.address, h.port)
        }
        pendingAuto = r
        ui.postDelayed(r, 1500)
    }

    private fun cancelAuto() {
        pendingAuto?.let { ui.removeCallbacks(it) }
        pendingAuto = null
        autoRow.visibility = View.GONE
        autoArmed = false
    }

    private fun pruneHosts() {
        val now = SystemClock.elapsedRealtime()
        // Re-arm once no computer has been seen over USB for a few seconds (cable unplugged).
        if (now - maxOf(lastUsbSeen, searchStarted) > 4_000) autoArmed = true
        val gone = seen.filterValues { now - it.lastSeen > HOST_TIMEOUT_MS }
        for ((k, s) in gone) {
            hostList.removeView(s.view)
            seen.remove(k)
        }
    }

    private fun updateSearchState() {
        val none = seen.isEmpty() && usbCard == null
        searchText.text = if (none) "Looking for computers on Wi-Fi and USB…"
        else if (mode() == MODE_SHARE) "Tap a computer to show this screen on it."
        else "Tap a computer to use this screen as its monitor."
        searchRow.getChildAt(0).visibility = if (none) View.VISIBLE else View.GONE
        val waited = SystemClock.elapsedRealtime() - searchStarted
        helpCard.visibility = if (none && waited > HELP_AFTER_MS) View.VISIBLE else View.GONE
    }

    private fun hostCard(h: Discovery.Host): View {
        val usb = isUsbAddress(h.address)
        return cardRow(if (usb) R.drawable.ic_link_usb else R.drawable.ic_link_wifi, h.name,
            (if (usb) "USB tethering" else "Wi-Fi / network") + "  ·  ${h.address}") { connect(h.address, h.port) }
    }

    private fun cardRow(icon: Int, title: String, subtitle: String, onClick: () -> Unit): View {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(16), dp(14), dp(16), dp(14))
            background = ripple(rounded(0xFF1C2742.toInt(), dp(14).toFloat(), CARD_BORDER))
            isClickable = true
            setOnClickListener { onClick() }
        }
        row.addView(iconBadge(icon, ACCENT, 0xFF22305A.toInt(), 44, 24),
            LinearLayout.LayoutParams(dp(44), dp(44)).apply { rightMargin = dp(16) })
        val info = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        info.addView(text(title, 18f, TEXT, bold = true))
        info.addView(text(subtitle, 14f, MUTED))
        row.addView(info, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        row.addView(pillButton("Connect", filled = true) { onClick() })
        return row.also {
            it.layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(10) }
        }
    }

    // --- display mode

    private fun modeTile(mode: String, icon: Int, title: String, body: String) = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(16), dp(14), dp(16), dp(16))
        isClickable = true
        val top = LinearLayout(this@MainActivity).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val badge = iconBadge(icon, ACCENT, 0xFF22305A.toInt(), 44, 30)
        top.addView(badge, LinearLayout.LayoutParams(dp(44), dp(44)).apply { rightMargin = dp(12) })
        top.addView(text(title, 17f, TEXT, bold = true), LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        val check = text("✓", 14f, Color.WHITE, bold = true).apply {
            gravity = Gravity.CENTER
            background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(0xFF2563EB.toInt()) }
        }
        top.addView(check, LinearLayout.LayoutParams(dp(24), dp(24)).apply { leftMargin = dp(8) })
        addView(top)
        addView(text(body, 14f, MUTED).apply { setPadding(0, dp(10), 0, 0) })
        setOnClickListener {
            val e = prefs.edit().putBoolean(ShareService.PREF_SHARE, mode == MODE_SHARE)
            if (mode != MODE_SHARE) e.putBoolean(DisplayActivity.PREF_MIRROR, mode == MODE_MIRROR)
            e.apply()
            paintModeTiles()
            updateSearchState()
        }
        modeTiles += ModeTile(mode, this, badge, check)
    }

    /** What tapping a computer does: extend or mirror its screen here, or show this one there. */
    private fun mode(): String = when {
        prefs.getBoolean(ShareService.PREF_SHARE, false) -> MODE_SHARE
        prefs.getBoolean(DisplayActivity.PREF_MIRROR, false) -> MODE_MIRROR
        else -> MODE_EXTEND
    }

    private fun paintModeTiles() {
        val current = mode()
        for (t in modeTiles) {
            val on = t.mode == current
            t.view.background = ripple(rounded(if (on) 0xFF172A57.toInt() else CARD, dp(16).toFloat(),
                if (on) ACCENT else CARD_BORDER))
            t.badge.background = rounded(if (on) 0xFF2563EB.toInt() else 0xFF22305A.toInt(), dp(12).toFloat())
            t.badge.imageTintList = ColorStateList.valueOf(if (on) Color.WHITE else ACCENT)
            t.check.visibility = if (on) View.VISIBLE else View.INVISIBLE
        }
    }

    // --- network status for step 2

    private fun ipv4Interfaces(): List<String> = try {
        NetworkInterface.getNetworkInterfaces().toList()
            .filter { it.isUp && it.inetAddresses.toList().any { a -> a is Inet4Address && !a.isLoopbackAddress } }
            .map { it.name }
    } catch (_: Exception) {
        emptyList()
    }

    private fun updateNetworkStatus() {
        val names = ipv4Interfaces()
        val wifi = names.any { it.startsWith("wlan") || it.startsWith("wifi") }
        val usb = names.any { it.startsWith("rndis") || it.startsWith("usb") || it.startsWith("ncm") }
        wifiStatus.text = if (wifi) "✓  Wi-Fi is connected" else "•  Wi-Fi is not connected"
        wifiStatus.setTextColor(if (wifi) GOOD else MUTED)
        usbStatus.text = if (usb) "✓  USB tethering is on" else "•  USB tethering is off"
        usbStatus.setTextColor(if (usb) GOOD else MUTED)
        tetherButton.text = if (usb) "USB tethering settings" else "Turn on USB tethering"
        val devOn = developerOptionsOn()
        devStatus.text = if (devOn) "✓  Developer options are on" else "•  Developer options are off"
        devStatus.setTextColor(if (devOn) GOOD else MUTED)
        devButton.alpha = if (devOn) 1f else 0.5f
    }

    /** True if the computer is reached through this device's USB tethering interface. */
    private fun isUsbAddress(address: String): Boolean = try {
        val target = java.net.InetAddress.getByName(address).address
        NetworkInterface.getNetworkInterfaces().toList().any { ni ->
            val usb = ni.name.startsWith("rndis") || ni.name.startsWith("usb") || ni.name.startsWith("ncm")
            usb && ni.interfaceAddresses.any { ia ->
                val local = ia.address.address
                local.size == target.size && samePrefix(local, target, ia.networkPrefixLength.toInt())
            }
        }
    } catch (_: Exception) {
        false
    }

    private fun samePrefix(a: ByteArray, b: ByteArray, bits: Int): Boolean {
        for (i in 0 until bits) {
            val mask = 0x80 ushr (i % 8)
            if ((a[i / 8].toInt() and mask) != (b[i / 8].toInt() and mask)) return false
        }
        return true
    }

    private fun developerOptionsOn(): Boolean = try {
        android.provider.Settings.Global.getInt(contentResolver,
            android.provider.Settings.Global.DEVELOPMENT_SETTINGS_ENABLED, 0) == 1
    } catch (_: Exception) {
        false
    }

    private fun openDeveloperOptions() {
        if (!developerOptionsOn()) {
            android.widget.Toast.makeText(this,
                "Turn on Developer options first: tap \"Build number\" 7 times in About tablet.",
                android.widget.Toast.LENGTH_LONG).show()
            try {
                startActivity(Intent(android.provider.Settings.ACTION_DEVICE_INFO_SETTINGS))
            } catch (_: Exception) {
            }
            return
        }
        try {
            startActivity(Intent(android.provider.Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS))
        } catch (_: Exception) {
            android.widget.Toast.makeText(this, "Open Settings › System › Developer options",
                android.widget.Toast.LENGTH_LONG).show()
        }
    }

    private fun openTetherSettings() {
        val intents = listOf(
            Intent().setClassName("com.android.settings", "com.android.settings.TetherSettings"),
            Intent("android.settings.TETHER_SETTINGS"),
            Intent(android.provider.Settings.ACTION_WIRELESS_SETTINGS),
        )
        for (i in intents) {
            try {
                startActivity(i)
                return
            } catch (_: Exception) {
            }
        }
    }

    private fun connectTyped() {
        val raw = ipField.text.toString().trim()
        if (raw.isEmpty()) return
        val host = raw.substringBefore(":")
        val port = raw.substringAfter(":", "").toIntOrNull() ?: 7860
        connect(host, port)
    }

    private fun connect(host: String, port: Int) {
        autoArmed = false
        returningFromDisplay = true
        pendingAuto?.let { ui.removeCallbacks(it) }
        pendingAuto = null
        prefs.edit().putString("last_ip", host).apply()
        if (mode() == MODE_SHARE) {
            startActivity(Intent(this, ShareActivity::class.java)
                .putExtra(ShareService.EXTRA_HOST, host)
                .putExtra(ShareService.EXTRA_PORT, port))
            return
        }
        startActivity(Intent(this, DisplayActivity::class.java)
            .putExtra(DisplayActivity.EXTRA_HOST, host)
            .putExtra(DisplayActivity.EXTRA_PORT, port))
    }

    // --- small view helpers

    private fun text(s: String, sp: Float, color: Int, bold: Boolean = false) = TextView(this).apply {
        text = s
        setTextColor(color)
        setTextSize(TypedValue.COMPLEX_UNIT_SP, sp)
        setLineSpacing(0f, 1.15f)
        if (bold) setTypeface(typeface, Typeface.BOLD)
    }

    private fun sectionTitle(s: String) = text(s.uppercase(), 13f, MUTED, bold = true).apply {
        letterSpacing = 0.08f
        setPadding(dp(4), dp(28), dp(4), dp(10))
    }

    private fun rounded(fill: Int, radius: Float, stroke: Int? = null) = GradientDrawable().apply {
        setColor(fill)
        cornerRadius = radius
        if (stroke != null) setStroke(dp(1), stroke)
    }

    private fun ripple(content: GradientDrawable) =
        RippleDrawable(ColorStateList.valueOf(0x3360A5FA), content, null)

    private fun card() = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(20), dp(18), dp(20), dp(18))
        background = rounded(CARD, dp(18).toFloat(), CARD_BORDER)
        layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(4) }
    }

    private fun pillButton(label: String, filled: Boolean, onClick: () -> Unit) =
        text(label, 15f, if (filled) Color.WHITE else ACCENT, bold = true).apply {
            gravity = Gravity.CENTER
            setPadding(dp(20), dp(10), dp(20), dp(10))
            background = ripple(
                if (filled) rounded(0xFF2563EB.toInt(), dp(22).toFloat())
                else rounded(Color.TRANSPARENT, dp(22).toFloat(), ACCENT))
            isClickable = true
            setOnClickListener { onClick() }
        }

    private fun step(n: Int, title: String, body: String): LinearLayout {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(8), 0, dp(8))
        }
        row.addView(text("$n", 15f, Color.WHITE, bold = true).apply {
            gravity = Gravity.CENTER
            background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(ACCENT_DEEP) }
        }, LinearLayout.LayoutParams(dp(32), dp(32)).apply { rightMargin = dp(16) })
        val texts = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        texts.addView(text(title, 17f, TEXT, bold = true))
        texts.addView(text(body, 15f, MUTED).apply { setPadding(0, dp(2), 0, 0) })
        row.addView(texts, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        return row
    }

    /** A rounded square with an icon in it. */
    private fun iconBadge(icon: Int, tint: Int, fill: Int, sizeDp: Int, iconDp: Int) = ImageView(this).apply {
        setImageResource(icon)
        imageTintList = ColorStateList.valueOf(tint)
        background = rounded(fill, dp(12).toFloat())
        val pad = dp((sizeDp - iconDp) / 2)
        setPadding(pad, pad, pad, pad)
    }

    /** A help section's header: tap to show or hide the card under it (see [wireFolds]). */
    private fun foldTitle(title: String, summary: String, open: Boolean = false) = LinearLayout(this).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        setPadding(dp(18), dp(14), dp(14), dp(14))
        background = ripple(rounded(CARD, dp(16).toFloat(), CARD_BORDER))
        isClickable = true
        tag = if (open) FOLD_OPEN else FOLD_CLOSED
        val texts = LinearLayout(this@MainActivity).apply { orientation = LinearLayout.VERTICAL }
        texts.addView(text(title, 17f, TEXT, bold = true))
        texts.addView(text(summary, 14f, MUTED))
        addView(texts, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        addView(ImageView(this@MainActivity).apply {
            setImageResource(R.drawable.ic_chevron)
            imageTintList = ColorStateList.valueOf(MUTED)
            rotation = if (open) 180f else 0f
        }, LinearLayout.LayoutParams(dp(24), dp(24)))
        layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(10) }
    }

    /** Each fold header shows or hides the view after it in [col]. */
    private fun wireFolds(col: LinearLayout) {
        for (i in 0 until col.childCount - 1) {
            val header = col.getChildAt(i)
            if (header.tag != FOLD_OPEN && header.tag != FOLD_CLOSED) continue
            val body = col.getChildAt(i + 1)
            val chevron = (header as LinearLayout).getChildAt(1)
            body.visibility = if (header.tag == FOLD_OPEN) View.VISIBLE else View.GONE
            header.setOnClickListener {
                val show = body.visibility != View.VISIBLE
                body.visibility = if (show) View.VISIBLE else View.GONE
                chevron.animate().rotation(if (show) 180f else 0f).setDuration(150).start()
            }
        }
    }

    /** Whether this device has paired with a computer before (then it knows how to connect). */
    private fun pairedBefore() = getSharedPreferences("extendx_pairing", MODE_PRIVATE).all.keys.any { it.startsWith("key_") }

    private fun bullets(vararg lines: String) = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        for (l in lines) {
            addView(text("•   $l", 15f, MUTED).apply { setPadding(0, dp(6), 0, dp(2)) })
        }
    }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()
}
