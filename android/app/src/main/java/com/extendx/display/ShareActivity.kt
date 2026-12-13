package com.extendx.display

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.hardware.usb.UsbAccessory
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/**
 * Shows this device's screen on a computer: asks Android for the screen capture, starts
 * ShareService, and shows how it's going (PIN, control, sound) with a button to stop.
 * The person can leave it and use the device; the computer keeps showing the screen.
 */
class ShareActivity : Activity(), ShareService.Ui {

    private companion object {
        const val BG = 0xFF0B1220.toInt()
        const val CARD = 0xFF151E32.toInt()
        const val CARD_BORDER = 0xFF24304A.toInt()
        const val TEXT = 0xFFF1F5F9.toInt()
        const val MUTED = 0xFF94A3B8.toInt()
        const val ACCENT = 0xFF60A5FA.toInt()
        const val GOOD = 0xFF34D399.toInt()
        const val WARN = 0xFFFBBF24.toInt()
        const val STOP = 0xFFDC2626.toInt()

        const val REQ_PERMISSIONS = 1
        const val REQ_CAPTURE = 2
        const val STATE_ASKED = "asked"
    }

    private val prefs by lazy { getSharedPreferences("extendx", MODE_PRIVATE) }
    private val ui = Handler(Looper.getMainLooper())
    private lateinit var title: TextView
    private lateinit var status: TextView
    private lateinit var controlState: TextView
    private lateinit var controlBody: TextView
    private lateinit var controlButtons: LinearLayout
    private lateinit var soundState: TextView
    private lateinit var soundButton: TextView
    private lateinit var cards: LinearLayout
    private lateinit var mainButton: TextView
    private var pinDialog: PinDialog? = null
    private var pinShown: ShareService.PinRequest? = null
    private var asked = false          // the capture was asked for (survives turning the device)

    private val tick = object : Runnable {
        override fun run() {
            render()
            ui.postDelayed(this, 1000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.statusBarColor = BG
        window.navigationBarColor = BG
        asked = savedInstanceState?.getBoolean(STATE_ASKED) ?: false
        buildUi()
        val starting = intent.hasExtra(ShareService.EXTRA_HOST) || intent.hasExtra(ShareService.EXTRA_ACCESSORY)
        if (wantsResume(intent) && savedInstanceState == null) askCapture()
        else if (starting && !asked && !ShareService.State.active) {
            asked = true
            ShareService.State.ended = false
            ShareService.State.error = null
            ShareService.State.status = "Waiting for your permission…"
            askPermissions()
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        // Already open (it's single-task): a computer was tapped again on the start screen,
        // or the device was unlocked and the session waits to carry on.
        val starting = intent.hasExtra(ShareService.EXTRA_HOST) || intent.hasExtra(ShareService.EXTRA_ACCESSORY)
        if (wantsResume(intent)) askCapture()
        else if (starting && !ShareService.State.active) {
            setIntent(intent)
            asked = true
            ShareService.State.ended = false
            ShareService.State.error = null
            ShareService.State.status = "Waiting for your permission…"
            askPermissions()
        }
        render()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putBoolean(STATE_ASKED, asked)
    }

    override fun onResume() {
        super.onResume()
        ShareService.ui = this
        ui.post(tick)
    }

    override fun onPause() {
        super.onPause()
        if (ShareService.ui === this) ShareService.ui = null
        ui.removeCallbacks(tick)
    }

    override fun onDestroy() {
        pinDialog?.finish()
        pinDialog = null
        super.onDestroy()
    }

    override fun onShareUpdate() = render()

    // --- starting: permissions, then Android's "Start recording or casting?" prompt

    private fun askPermissions() {
        val want = buildList {
            if (Build.VERSION.SDK_INT >= 33 &&
                checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
                add(Manifest.permission.POST_NOTIFICATIONS)
            if (Build.VERSION.SDK_INT >= 29 && !prefs.getBoolean("sound_asked", false) &&
                checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED)
                add(Manifest.permission.RECORD_AUDIO)
        }
        if (want.isEmpty()) askCapture()
        else {
            if (Manifest.permission.RECORD_AUDIO in want) prefs.edit().putBoolean("sound_asked", true).apply()
            requestPermissions(want.toTypedArray(), REQ_PERMISSIONS)
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_PERMISSIONS) askCapture()
        render()
    }

    private fun wantsResume(i: Intent) =
        i.getBooleanExtra(ShareService.EXTRA_RESUME, false) && ShareService.State.paused

    private fun askCapture() {
        val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        try {
            @Suppress("DEPRECATION") startActivityForResult(mpm.createScreenCaptureIntent(), REQ_CAPTURE)
        } catch (e: Exception) {
            ShareService.State.ended = true
            ShareService.State.error = "This device can't share its screen."
            render()
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        @Suppress("DEPRECATION") super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQ_CAPTURE) return
        if (ShareService.State.paused) {
            // Carrying on after a lock: same session, same window on the computer.
            if (resultCode == RESULT_OK && data != null) {
                val again = Intent(this, ShareService::class.java)
                    .putExtra(ShareService.EXTRA_RESUME, true)
                    .putExtra(ShareService.EXTRA_RESULT_CODE, resultCode)
                    .putExtra(ShareService.EXTRA_RESULT_DATA, data)
                if (Build.VERSION.SDK_INT >= 26) startForegroundService(again) else startService(again)
                ShareService.State.status = "Carrying on…"
                moveTaskToBack(true)        // back to what was on the screen
            }
            render()
            return
        }
        if (resultCode != RESULT_OK || data == null) {
            ShareService.State.ended = true
            ShareService.State.error = "Showing this screen wasn't allowed."
            render()
            return
        }
        val acc: UsbAccessory? = if (Build.VERSION.SDK_INT >= 33)
            intent.getParcelableExtra(ShareService.EXTRA_ACCESSORY, UsbAccessory::class.java)
        else @Suppress("DEPRECATION") intent.getParcelableExtra(ShareService.EXTRA_ACCESSORY)
        val start = Intent(this, ShareService::class.java)
            .putExtra(ShareService.EXTRA_RESULT_CODE, resultCode)
            .putExtra(ShareService.EXTRA_RESULT_DATA, data)
            .putExtra(ShareService.EXTRA_HOST, intent.getStringExtra(ShareService.EXTRA_HOST))
            .putExtra(ShareService.EXTRA_PORT, intent.getIntExtra(ShareService.EXTRA_PORT, 7860))
        if (acc != null) start.putExtra(ShareService.EXTRA_ACCESSORY, acc)
        ShareService.State.active = true
        ShareService.State.status = "Connecting…"
        if (Build.VERSION.SDK_INT >= 26) startForegroundService(start) else startService(start)
        render()
    }

    // --- what's shown

    private fun render() {
        val st = ShareService.State
        when {
            st.paused -> {
                title.text = "Paused"
                status.text = "The device locked, so Android stopped the screen capture. The window on " +
                    "${st.hostName.ifEmpty { "the computer" }} stays open: tap Continue to carry on there."
                status.setTextColor(WARN)
            }
            st.sharing -> {
                title.text = "Showing this screen"
                status.text = "On ${st.hostName.ifEmpty { "your computer" }}'s screen, in a window. You can " +
                    "leave this app and use your device as usual."
                status.setTextColor(GOOD)
            }
            st.active -> {
                title.text = "Showing this screen"
                status.text = st.status
                status.setTextColor(MUTED)
            }
            st.ended -> {
                title.text = "Stopped"
                status.text = st.error?.replaceFirstChar { it.uppercase() }
                    ?: "This screen isn't shown on the computer any more."
                status.setTextColor(if (st.error == null || st.error == ShareSession.CLOSED_ON_COMPUTER) MUTED else WARN)
            }
            else -> {
                title.text = "Show this screen"
                status.text = "Choose your computer on ExtendX's start screen."
                status.setTextColor(MUTED)
            }
        }
        val live = st.active
        mainButton.text = when {
            st.paused -> "Continue"
            live -> "Stop showing this screen"
            else -> "Done"
        }
        mainButton.background = ripple(rounded(if (live && !st.paused) STOP else 0xFF2563EB.toInt(), dp(24).toFloat()))

        // Control from the computer
        val control = ControlService.isEnabled(this)
        controlState.text = if (control) "✓  Your mouse and keyboard on the computer work here"
        else "•  View only: the computer can't control this device yet"
        controlState.setTextColor(if (control) GOOD else WARN)
        controlBody.visibility = if (control) View.GONE else View.VISIBLE
        controlButtons.visibility = if (control) View.GONE else View.VISIBLE

        // Sound
        val soundOk = Build.VERSION.SDK_INT >= 29 &&
            checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        soundState.text = when {
            Build.VERSION.SDK_INT < 29 -> "•  Sound stays on this device (sharing it needs Android 10 or newer)"
            soundOk -> "✓  Sound from apps plays on the computer too"
            else -> "•  Sound stays on this device"
        }
        soundState.setTextColor(if (soundOk) GOOD else MUTED)
        soundButton.visibility = if (Build.VERSION.SDK_INT >= 29 && !soundOk) View.VISIBLE else View.GONE

        // PIN for a new computer
        val pin = st.pin
        if (pin == null) {
            pinDialog?.finish()
            pinDialog = null
            pinShown = null
        } else if (!isFinishing && pin !== pinShown) {
            val d = pinDialog
            if (pin.wrong && d != null && d.isShowing) {
                d.showWrong(pin.triesLeft)
            } else {
                d?.finish()
                pinDialog = PinDialog(this, pin.hostName,
                    onPin = { ShareService.current?.submitPin(it) },
                    onCancel = { ShareService.current?.cancelPin() }).also { it.show() }
            }
            pinShown = pin
        }
    }

    private fun openAccessibility() {
        try {
            startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
        } catch (_: Exception) {
            startActivity(Intent(Settings.ACTION_SETTINGS))
        }
    }

    private fun openAppInfo() {
        startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
    }

    private fun askSound() {
        if (Build.VERSION.SDK_INT < 29) return
        if (prefs.getBoolean("sound_asked", false) && !shouldShowRequestPermissionRationale(Manifest.permission.RECORD_AUDIO)) {
            openAppInfo()     // asked before and refused for good: only Settings can allow it now
        } else {
            prefs.edit().putBoolean("sound_asked", true).apply()
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), REQ_PERMISSIONS + 10)
        }
    }

    private fun onMainButton() {
        if (ShareService.State.paused) {
            askCapture()
        } else if (ShareService.State.active) {
            startService(Intent(this, ShareService::class.java).setAction(ShareService.ACTION_STOP))
        } else {
            finish()
        }
    }

    private fun buildUi() {
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(28), 0, dp(32))
        }
        val hero = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        hero.addView(ImageView(this).apply { setImageResource(R.drawable.ic_launcher) },
            LinearLayout.LayoutParams(dp(56), dp(56)).apply { rightMargin = dp(16) })
        val heroText = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        title = text("Show this screen", 26f, TEXT, bold = true)
        heroText.addView(title)
        status = text("", 16f, MUTED)
        heroText.addView(status)
        hero.addView(heroText, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        col.addView(hero)

        cards = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        cards.addView(sectionTitle("Control from the computer"))
        cards.addView(card().apply {
            controlState = text("", 16f, TEXT, bold = true)
            addView(controlState)
            controlBody = text("Turn on \"ExtendX: control from the computer\" in Accessibility settings. " +
                "Then click on the window on the computer to tap here, drag to swipe, use the wheel to " +
                "scroll, and type into text fields.\n\nAndroid may say the setting is restricted, because " +
                "ExtendX didn't come from an app store. Then open App info, open the menu at the top " +
                "right, choose \"Allow restricted settings\", and try again.", 15f, MUTED).apply { setPadding(0, dp(8), 0, 0) }
            addView(controlBody)
            controlButtons = LinearLayout(this@ShareActivity).apply {
                orientation = LinearLayout.HORIZONTAL
                setPadding(0, dp(12), 0, 0)
                addView(pillButton("Accessibility settings", filled = true) { openAccessibility() })
                addView(pillButton("App info", filled = false) { openAppInfo() },
                    LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = dp(10) })
            }
            addView(controlButtons)
        })
        cards.addView(sectionTitle("Sound"))
        cards.addView(card().apply {
            soundState = text("", 16f, TEXT, bold = true)
            addView(soundState)
            soundButton = pillButton("Play sound on the computer", filled = false) { askSound() }
            addView(soundButton, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { topMargin = dp(12) })
            addView(text("Android asks to let ExtendX \"record audio\": it hears only what apps play, " +
                "never the microphone. Turn the sound off on the computer with the speaker button " +
                "in the window.", 13f, MUTED).apply { setPadding(0, dp(10), 0, 0) })
        })
        cards.addView(sectionTitle("On the computer"))
        cards.addView(card().apply {
            addView(bullets(
                "Click to tap, drag to swipe, press and hold for a long press.",
                "Right-click is Back, middle-click is Home. The buttons at the top of the window do " +
                    "Back, Home and recent apps. Its menu has notifications, quick settings and more.",
                "Type into the text field that's in focus. Escape is Back.",
                "Press F11 on the computer for full screen: only this screen, nothing else.",
                "Save battery: choose Darken the Device's Screen in the window's menu.",
                "Turn the device and the window turns with it. Locked it? Unlock and tap Start: " +
                    "it carries on in the same window.",
                "Close the window on the computer to stop, or use the button below.",
            ))
        })
        col.addView(cards)

        mainButton = text("", 17f, Color.WHITE, bold = true).apply {
            gravity = Gravity.CENTER
            setPadding(dp(20), dp(14), dp(20), dp(14))
            isClickable = true
            setOnClickListener { onMainButton() }
        }
        col.addView(mainButton, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(28) })

        val maxW = dp(760)
        val frame = FrameLayout(this).apply { setPadding(dp(20), 0, dp(20), 0) }
        frame.addView(col, FrameLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT, Gravity.CENTER_HORIZONTAL))
        frame.addOnLayoutChangeListener { v, l, _, r, _, _, _, _, _ ->
            val want = minOf((r - l) - v.paddingLeft - v.paddingRight, maxW)
            if (col.layoutParams.width != want) {
                col.layoutParams = (col.layoutParams as FrameLayout.LayoutParams).apply { width = want }
            }
        }
        setContentView(ScrollView(this).apply {
            fitsSystemWindows = true
            setBackgroundColor(BG)
            isFillViewport = true
            addView(frame, MATCH_PARENT, WRAP_CONTENT)
        })
        render()
    }

    // --- small view helpers (as on the start screen)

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
            setPadding(dp(18), dp(10), dp(18), dp(10))
            background = ripple(
                if (filled) rounded(0xFF2563EB.toInt(), dp(22).toFloat())
                else rounded(Color.TRANSPARENT, dp(22).toFloat(), ACCENT))
            isClickable = true
            setOnClickListener { onClick() }
        }

    private fun bullets(vararg lines: String) = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        for (l in lines) addView(text("•   $l", 15f, MUTED).apply { setPadding(0, dp(6), 0, dp(2)) })
    }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()
}
