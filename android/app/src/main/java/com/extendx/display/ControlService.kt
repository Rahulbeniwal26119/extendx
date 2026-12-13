package com.extendx.display

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.accessibilityservice.InputMethod
import android.content.Context
import android.graphics.PixelFormat
import android.graphics.Path
import android.graphics.PointF
import android.hardware.display.DisplayManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.util.DisplayMetrics
import android.util.Log
import android.view.Display
import android.view.KeyEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import kotlin.math.abs

/**
 * Lets the computer this screen is shown on control it: its mouse becomes a finger (tap,
 * drag, long press), the wheel scrolls, and its keyboard types into the text field in focus.
 * Android only lets an app touch other apps through an accessibility service, which the
 * person turns on once in Settings › Accessibility.
 *
 * It does nothing on its own: it only acts on what ShareSession passes it while this screen
 * is shown on a computer, and it reads nothing on the screen except the focused text field
 * (to type into it when Android is older than 13).
 */
class ControlService : AccessibilityService() {

    private lateinit var worker: HandlerThread
    private lateinit var handler: Handler

    // --- the finger (one at a time), worked on the handler's thread
    private var stroke: GestureDescription.StrokeDescription? = null
    private var last = PointF()
    private val pending = ArrayList<PointF>()
    private var inFlight = false
    private var lifting = false
    private var ending = false
    private var lost = false            // Android cancelled this touch: ignore the rest of it
    private var lastDispatch = 0L
    private var downAt = 0L
    private var touchId = 0             // callbacks of an earlier touch are ignored
    private val path24 = ArrayList<PointF>()   // Android 7.x: the whole touch, sent at the end

    // --- scrolling
    private var scrollAcc = PointF()
    private var scrollAt = PointF()
    private var scrolling = false

    override fun onServiceConnected() {
        super.onServiceConnected()
        worker = HandlerThread("extendx-control").also { it.start() }
        handler = Handler(worker.looper)
        instance = this
        Log.i(TAG, "control is on")
    }

    override fun onDestroy() {
        if (instance === this) instance = null
        removeDimmer()
        if (::worker.isInitialized) worker.quitSafely()
        super.onDestroy()
    }

    override fun onUnbind(intent: android.content.Intent?): Boolean {
        if (instance === this) instance = null
        return super.onUnbind(intent)
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {}
    override fun onInterrupt() {}

    // --- what ShareSession calls (any thread)

    /** A touch on the screen: action 0 down, 1 move, 2 up; x, y in 0..1. */
    fun touch(action: Int, x: Float, y: Float) = handler.post {
        val p = toScreen(x, y)
        when (action) {
            0 -> down(p)
            1 -> move(p)
            2 -> up(p)
        }
    }

    /** The wheel: [dx], [dy] in wheel steps (positive: right, down), at x, y in 0..1. */
    fun scroll(x: Float, y: Float, dx: Float, dy: Float) = handler.post {
        if (stroke != null || inFlight) return@post      // a finger is down
        scrollAt = toScreen(x, y)
        scrollAcc.x += dx
        scrollAcc.y += dy
        if (!scrolling) nextScroll()
    }

    /** Back, Home, Recents and the like (see the host's NAV_* numbers). */
    fun nav(code: Int) {
        val action = when (code) {
            1 -> GLOBAL_ACTION_BACK
            2 -> GLOBAL_ACTION_HOME
            3 -> GLOBAL_ACTION_RECENTS
            4 -> GLOBAL_ACTION_NOTIFICATIONS
            5 -> GLOBAL_ACTION_QUICK_SETTINGS
            6 -> GLOBAL_ACTION_POWER_DIALOG
            7 -> if (Build.VERSION.SDK_INT >= 28) GLOBAL_ACTION_LOCK_SCREEN else return
            else -> return
        }
        performGlobalAction(action)
    }

    // --- dimming this screen while it's shown on the computer

    private val main = Handler(Looper.getMainLooper())
    private var dimmer: View? = null
    @Volatile var dimmed = false
        private set

    /** Turn this screen down to its dimmest (on), or back. The picture sent to the computer
     *  stays bright: brightness is the backlight, not what's drawn. Android doesn't let an
     *  app turn the screen right off and still capture it. */
    fun setDim(on: Boolean) = main.post {
        if (on == (dimmer != null)) return@post
        if (!on) { removeDimmer(); return@post }
        // A one-pixel, see-through, untouchable window that asks for the lowest brightness
        // and keeps the screen on.
        val lp = WindowManager.LayoutParams(
            1, 1, WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = android.view.Gravity.TOP or android.view.Gravity.START
            screenBrightness = 0f
        }
        val v = View(this)
        try {
            (getSystemService(WINDOW_SERVICE) as WindowManager).addView(v, lp)
            dimmer = v
            dimmed = true
            Log.i(TAG, "screen dimmed")
        } catch (e: Exception) {
            Log.w(TAG, "couldn't dim the screen", e)
        }
    }

    private fun removeDimmer() {
        val v = dimmer ?: return
        dimmer = null
        dimmed = false
        try { (getSystemService(WINDOW_SERVICE) as WindowManager).removeView(v) } catch (_: Exception) {}
        Log.i(TAG, "screen brightness back")
    }

    /** Type one character into the text field in focus. */
    fun text(codePoint: Int) = handler.post {
        if (codePoint < 0x20 || codePoint > 0x10FFFF) return@post
        val s = String(Character.toChars(codePoint))
        if (Build.VERSION.SDK_INT >= 33) {
            val ic = inputConnection()
            if (ic != null) {
                ic.commitText(s, 1, null)
                return@post
            }
        }
        editFocused { text, start, end -> Edit(text.substring(0, start) + s + text.substring(end), start + s.length) }
    }

    /** A key from the computer's keyboard ([keysym] is an X keysym; [mods] SHIFT 1, CTRL 2, ALT 4, META 8). */
    fun key(keysym: Int, mods: Int) = handler.post {
        if (keysym == XK_ESCAPE) {
            performGlobalAction(GLOBAL_ACTION_BACK)
            return@post
        }
        val code = keycode(keysym) ?: return@post
        val ic = if (Build.VERSION.SDK_INT >= 33) inputConnection() else null
        if (Build.VERSION.SDK_INT >= 33 && ic != null) {
            var meta = 0
            if (mods and 1 != 0) meta = meta or KeyEvent.META_SHIFT_ON or KeyEvent.META_SHIFT_LEFT_ON
            if (mods and 2 != 0) meta = meta or KeyEvent.META_CTRL_ON or KeyEvent.META_CTRL_LEFT_ON
            if (mods and 4 != 0) meta = meta or KeyEvent.META_ALT_ON or KeyEvent.META_ALT_LEFT_ON
            if (mods and 8 != 0) meta = meta or KeyEvent.META_META_ON or KeyEvent.META_META_LEFT_ON
            val now = SystemClock.uptimeMillis()
            ic.sendKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_DOWN, code, 0, meta))
            ic.sendKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_UP, code, 0, meta))
            return@post
        }
        keyByNode(code, mods)
    }

    // --- touches

    private fun down(p: PointF) {
        if (stroke != null || inFlight) {
            // A touch is still going (its end was lost): this one starts once it's done.
            pending.clear()
        }
        resetTouch()
        touchId++
        last = p
        downAt = SystemClock.uptimeMillis()
        if (Build.VERSION.SDK_INT < 26) {
            path24.add(p)
            return
        }
        val path = Path().apply { moveTo(p.x, p.y); lineTo(p.x, p.y) }
        val s = GestureDescription.StrokeDescription(path, 0, 1, true)
        stroke = s
        dispatch(s)
    }

    private fun move(p: PointF) {
        if (lost) return
        if (Build.VERSION.SDK_INT < 26) {
            if (path24.isNotEmpty()) path24.add(p)
            return
        }
        if (stroke == null) return
        pending.add(p)
        if (!inFlight) flush()
    }

    private fun up(p: PointF) {
        if (lost) { resetTouch(); return }
        if (Build.VERSION.SDK_INT < 26) {
            if (path24.isEmpty()) return
            path24.add(p)
            val path = Path().apply {
                moveTo(path24[0].x, path24[0].y)
                for (q in path24) lineTo(q.x, q.y)
            }
            val ms = (SystemClock.uptimeMillis() - downAt).coerceIn(1, 5_000)
            path24.clear()
            dispatchGesture(GestureDescription.Builder()
                .addStroke(GestureDescription.StrokeDescription(path, 0, ms)).build(), null, handler)
            return
        }
        if (stroke == null) return
        pending.add(p)
        lifting = true
        if (!inFlight) flush()
    }

    /** Send what the finger did since the last part, as the next part of the same stroke. */
    private fun flush() {
        if (Build.VERSION.SDK_INT < 26) return
        val s = stroke ?: return
        if (pending.isEmpty()) return
        val path = Path().apply {
            moveTo(last.x, last.y)
            for (q in pending) lineTo(q.x, q.y)
        }
        last = pending.last()
        pending.clear()
        // As long as it took: how fast the finger moved at the end decides whether a list flings.
        val ms = (SystemClock.uptimeMillis() - lastDispatch).coerceIn(8, 100)
        ending = lifting
        val next = s.continueStroke(path, 0, ms, !lifting)
        stroke = next
        dispatch(next)
    }

    private fun dispatch(s: GestureDescription.StrokeDescription) {
        inFlight = true
        lastDispatch = SystemClock.uptimeMillis()
        val ok = try {
            dispatchGesture(GestureDescription.Builder().addStroke(s).build(), TouchDone(touchId), handler)
        } catch (e: RuntimeException) {   // e.g. a path that doesn't start where the last ended
            Log.w(TAG, "gesture refused", e)
            false
        }
        if (!ok) {
            inFlight = false
            resetTouch()
            lost = true
        }
    }

    private inner class TouchDone(private val id: Int) : GestureResultCallback() {
        override fun onCompleted(gestureDescription: GestureDescription?) {
            if (id != touchId) return
            inFlight = false
            if (ending) resetTouch() else flush()
        }

        override fun onCancelled(gestureDescription: GestureDescription?) {
            if (id != touchId) return
            // Something else touched the screen, or Android dropped it: this touch is over.
            inFlight = false
            val wasLifting = lifting
            resetTouch()
            lost = !wasLifting
        }
    }

    private fun resetTouch() {
        stroke = null
        pending.clear()
        path24.clear()
        lifting = false
        ending = false
        lost = false
    }

    // --- scrolling: a short, slow swipe that stops before lifting, so lists don't fling

    private fun nextScroll() {
        val metrics = screenMetrics()
        val step = metrics.heightPixels.coerceAtLeast(metrics.widthPixels) / 14f
        val slop = ViewConfiguration.get(this).scaledTouchSlop * 3f
        val dx = -scrollAcc.x * step
        val dy = -scrollAcc.y * step
        if (abs(dx) < slop && abs(dy) < slop) {
            scrolling = false
            return    // too little to be a scroll yet: a swipe this short could be a tap
        }
        scrollAcc.set(0f, 0f)
        val w = metrics.widthPixels - 1f
        val h = metrics.heightPixels - 1f
        val from = PointF(scrollAt.x.coerceIn(0f, w), scrollAt.y.coerceIn(0f, h))
        // Start far enough from the edge that the swipe has room (and isn't a system edge swipe).
        val margin = 48f * resources.displayMetrics.density
        if (dy > 0) from.y = from.y.coerceIn(margin, (h - dy - margin).coerceAtLeast(margin))
        if (dy < 0) from.y = from.y.coerceIn((-dy + margin).coerceAtMost(h - margin), h - margin)
        if (dx > 0) from.x = from.x.coerceIn(margin, (w - dx - margin).coerceAtLeast(margin))
        if (dx < 0) from.x = from.x.coerceIn((-dx + margin).coerceAtMost(w - margin), w - margin)
        val to = PointF((from.x + dx).coerceIn(0f, w), (from.y + dy).coerceIn(0f, h))
        val path = Path().apply { moveTo(from.x, from.y); lineTo(to.x, to.y) }
        scrolling = true
        val done = object : GestureResultCallback() {
            override fun onCompleted(gestureDescription: GestureDescription?) {
                scrolling = false
                nextScroll()
            }
            override fun onCancelled(gestureDescription: GestureDescription?) {
                scrolling = false
            }
        }
        val ok = if (Build.VERSION.SDK_INT >= 26) {
            val move = GestureDescription.StrokeDescription(path, 0, 120, true)
            dispatchGesture(GestureDescription.Builder().addStroke(move).build(), object : GestureResultCallback() {
                override fun onCompleted(gestureDescription: GestureDescription?) {
                    val hold = Path().apply { moveTo(to.x, to.y); lineTo(to.x, to.y) }
                    val ok = dispatchGesture(GestureDescription.Builder()
                        .addStroke(move.continueStroke(hold, 0, 80, false)).build(), done, handler)
                    if (!ok) scrolling = false
                }
                override fun onCancelled(gestureDescription: GestureDescription?) {
                    scrolling = false
                }
            }, handler)
        } else {
            dispatchGesture(GestureDescription.Builder()
                .addStroke(GestureDescription.StrokeDescription(path, 0, 250)).build(), done, handler)
        }
        if (!ok) scrolling = false
    }

    // --- typing

    /** Android 13+: type straight into the focused field, like a keyboard does. */
    @android.annotation.TargetApi(33)
    private fun inputConnection(): InputMethod.AccessibilityInputConnection? {
        return try { inputMethod?.currentInputConnection } catch (_: RuntimeException) { null }
    }

    private class Edit(val text: String, val cursor: Int, val selectionEnd: Int = cursor)

    /** Older Android: change the focused field's text through accessibility. */
    private fun editFocused(change: (text: String, start: Int, end: Int) -> Edit?) {
        val node = findFocus(AccessibilityNodeInfo.FOCUS_INPUT) ?: return
        try {
            if (!node.isEditable) return
            val hint = Build.VERSION.SDK_INT >= 26 && node.isShowingHintText
            val text = if (hint) "" else node.text?.toString() ?: ""
            var start = node.textSelectionStart
            var end = node.textSelectionEnd
            if (start < 0 || start > text.length) start = text.length
            if (end < 0 || end > text.length) end = start
            val e = change(text, minOf(start, end), maxOf(start, end)) ?: return
            if (e.text != text) {
                node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, Bundle().apply {
                    putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, e.text)
                })
            }
            node.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, Bundle().apply {
                putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, e.cursor.coerceIn(0, e.text.length))
                putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, e.selectionEnd.coerceIn(0, e.text.length))
            })
        } finally {
            @Suppress("DEPRECATION") if (Build.VERSION.SDK_INT < 33) node.recycle()
        }
    }

    private fun keyByNode(code: Int, mods: Int) {
        val ctrl = mods and 2 != 0
        if (ctrl) {
            val action = when (code) {
                KeyEvent.KEYCODE_C -> AccessibilityNodeInfo.ACTION_COPY
                KeyEvent.KEYCODE_V -> AccessibilityNodeInfo.ACTION_PASTE
                KeyEvent.KEYCODE_X -> AccessibilityNodeInfo.ACTION_CUT
                KeyEvent.KEYCODE_A -> { editFocused { t, _, _ -> Edit(t, 0, t.length) }; return }
                else -> return
            }
            findFocus(AccessibilityNodeInfo.FOCUS_INPUT)?.performAction(action)
            return
        }
        when (code) {
            KeyEvent.KEYCODE_ENTER -> {
                if (Build.VERSION.SDK_INT >= 30) {
                    findFocus(AccessibilityNodeInfo.FOCUS_INPUT)?.performAction(
                        AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)
                }
            }
            KeyEvent.KEYCODE_DEL -> editFocused { t, s, e ->
                if (s != e) Edit(t.substring(0, s) + t.substring(e), s)
                else if (s > 0) { val b = t.offsetByCodePoints(s, -1); Edit(t.substring(0, b) + t.substring(s), b) }
                else null
            }
            KeyEvent.KEYCODE_FORWARD_DEL -> editFocused { t, s, e ->
                if (s != e) Edit(t.substring(0, s) + t.substring(e), s)
                else if (e < t.length) { val a = t.offsetByCodePoints(e, 1); Edit(t.substring(0, s) + t.substring(a), s) }
                else null
            }
            KeyEvent.KEYCODE_DPAD_LEFT -> editFocused { t, s, _ -> Edit(t, if (s > 0) t.offsetByCodePoints(s, -1) else 0) }
            KeyEvent.KEYCODE_DPAD_RIGHT -> editFocused { t, _, e -> Edit(t, if (e < t.length) t.offsetByCodePoints(e, 1) else t.length) }
            KeyEvent.KEYCODE_MOVE_HOME -> editFocused { t, _, _ -> Edit(t, 0) }
            KeyEvent.KEYCODE_MOVE_END -> editFocused { t, _, _ -> Edit(t, t.length) }
        }
    }

    private fun keycode(keysym: Int): Int? = when (keysym) {
        0xff0d, 0xff8d -> KeyEvent.KEYCODE_ENTER
        0xff08 -> KeyEvent.KEYCODE_DEL
        0xffff, 0xff9f -> KeyEvent.KEYCODE_FORWARD_DEL
        0xff09, 0xfe20 -> KeyEvent.KEYCODE_TAB
        0xff51, 0xff96 -> KeyEvent.KEYCODE_DPAD_LEFT
        0xff52, 0xff97 -> KeyEvent.KEYCODE_DPAD_UP
        0xff53, 0xff98 -> KeyEvent.KEYCODE_DPAD_RIGHT
        0xff54, 0xff99 -> KeyEvent.KEYCODE_DPAD_DOWN
        0xff50 -> KeyEvent.KEYCODE_MOVE_HOME
        0xff57 -> KeyEvent.KEYCODE_MOVE_END
        0xff55 -> KeyEvent.KEYCODE_PAGE_UP
        0xff56 -> KeyEvent.KEYCODE_PAGE_DOWN
        0x20 -> KeyEvent.KEYCODE_SPACE
        in 0x61..0x7a -> KeyEvent.KEYCODE_A + (keysym - 0x61)
        in 0x30..0x39 -> KeyEvent.KEYCODE_0 + (keysym - 0x30)
        else -> null
    }

    // --- where things are

    private fun screenMetrics(): DisplayMetrics {
        val dm = getSystemService(Context.DISPLAY_SERVICE) as DisplayManager
        val m = DisplayMetrics()
        @Suppress("DEPRECATION") dm.getDisplay(Display.DEFAULT_DISPLAY).getRealMetrics(m)
        return m
    }

    private fun toScreen(x: Float, y: Float): PointF {
        val m = screenMetrics()
        return PointF(x.coerceIn(0f, 1f) * (m.widthPixels - 1), y.coerceIn(0f, 1f) * (m.heightPixels - 1))
    }

    companion object {
        private const val TAG = "ExtendX"
        private const val XK_ESCAPE = 0xff1b

        /** The running service, while the person has it turned on. */
        @Volatile var instance: ControlService? = null
            private set

        /** Whether it's turned on in Settings › Accessibility (it may not have started yet). */
        fun isEnabled(ctx: Context): Boolean {
            if (instance != null) return true
            val list = Settings.Secure.getString(ctx.contentResolver,
                Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES) ?: return false
            val me = android.content.ComponentName(ctx, ControlService::class.java)
            return list.split(':').any { android.content.ComponentName.unflattenFromString(it) == me }
        }
    }
}
