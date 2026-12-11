package com.extendx.display

import android.app.Activity
import android.app.Dialog
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.ColorDrawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.util.TypedValue
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.animation.CycleInterpolator
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView

/**
 * Pairing prompt: six digit boxes and a built-in number pad (no soft keyboard covering
 * the screen). Submits by itself after the sixth digit. A hardware keyboard works too.
 */
class PinDialog(
    private val activity: Activity,
    hostName: String,
    private val onPin: (String) -> Unit,
    private val onCancel: () -> Unit,
) : Dialog(activity) {

    private companion object {
        const val CARD = 0xFF151E32.toInt()
        const val CARD_BORDER = 0xFF24304A.toInt()
        const val BOX = 0xFF1C2742.toInt()
        const val TEXT = 0xFFF1F5F9.toInt()
        const val MUTED = 0xFF94A3B8.toInt()
        const val ACCENT = 0xFF60A5FA.toInt()
        const val ERROR = 0xFFF87171.toInt()
        const val LEN = 6
    }

    private val digits = StringBuilder()
    private val boxes = ArrayList<TextView>()
    private val boxRow: LinearLayout
    private val message: TextView
    private val checking: ProgressBar
    private val keypad: LinearLayout
    private var busy = false
    private var finished = false

    init {
        requestWindowFeature(android.view.Window.FEATURE_NO_TITLE)
        setCancelable(false)

        val card = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(dp(28), dp(26), dp(28), dp(18))
            background = rounded(CARD, dp(24).toFloat(), CARD_BORDER)
        }

        // header
        card.addView(ImageView(activity).apply { setImageResource(R.drawable.ic_launcher) },
            LinearLayout.LayoutParams(dp(56), dp(56)))
        card.addView(text("Pair with $hostName", 22f, TEXT, bold = true).apply {
            gravity = Gravity.CENTER
            setPadding(0, dp(14), 0, dp(4))
        })
        card.addView(text("Enter the 6-digit PIN shown in ExtendX on $hostName.\nIt pairs your devices and checks that " +
            "no one is listening in. You only need to do this once.",
            15f, MUTED).apply { gravity = Gravity.CENTER })

        // digit boxes
        boxRow = LinearLayout(activity).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            setPadding(0, dp(22), 0, dp(6))
        }
        for (i in 0 until LEN) {
            val b = text("", 30f, TEXT, bold = true).apply {
                gravity = Gravity.CENTER
                typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
            }
            boxes += b
            boxRow.addView(b, LinearLayout.LayoutParams(dp(50), dp(62)).apply {
                leftMargin = dp(if (i == 3) 18 else 5); rightMargin = dp(5)   // gap: 123 456
            })
        }
        card.addView(boxRow)

        // status line: error / checking
        val status = LinearLayout(activity).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            minimumHeight = dp(30)
        }
        checking = ProgressBar(activity, null, android.R.attr.progressBarStyleSmall).apply {
            indeterminateTintList = ColorStateList.valueOf(ACCENT)
            visibility = View.GONE
        }
        status.addView(checking, LinearLayout.LayoutParams(dp(18), dp(18)).apply { rightMargin = dp(8) })
        message = text("", 14f, ERROR, bold = true)
        status.addView(message)
        card.addView(status, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        // number pad
        keypad = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(8), 0, dp(4))
        }
        val rows = listOf(listOf("1", "2", "3"), listOf("4", "5", "6"), listOf("7", "8", "9"), listOf("", "0", "⌫"))
        for (r in rows) {
            val row = LinearLayout(activity).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_HORIZONTAL
            }
            for (k in r) {
                val key = text(k, if (k == "⌫") 22f else 26f, TEXT, bold = k != "⌫").apply {
                    gravity = Gravity.CENTER
                    if (k.isNotEmpty()) {
                        background = RippleDrawable(ColorStateList.valueOf(0x3360A5FA),
                            rounded(BOX, dp(16).toFloat()), null)
                        isClickable = true
                        contentDescription = if (k == "⌫") "Delete" else k
                        setOnClickListener { if (k == "⌫") backspace() else type(k[0]) }
                        if (k == "⌫") setOnLongClickListener { clearDigits(); true }
                    }
                }
                row.addView(key, LinearLayout.LayoutParams(dp(92), dp(58)).apply { setMargins(dp(5), dp(5), dp(5), dp(5)) })
            }
            keypad.addView(row)
        }
        // wrap_content so the card's centre gravity centres the pad under the PIN boxes
        card.addView(keypad, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT))

        card.addView(text("Cancel", 16f, ACCENT, bold = true).apply {
            gravity = Gravity.CENTER
            setPadding(dp(24), dp(12), dp(24), dp(4))
            isClickable = true
            setOnClickListener { cancel() }
        })

        setContentView(card)
        // Dialog windows wrap tightly by default, which squeezes the card: size it ourselves.
        val maxW = activity.resources.displayMetrics.widthPixels - dp(32)
        window?.setLayout(minOf(dp(460), maxW), WRAP_CONTENT)
        window?.setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
        window?.setDimAmount(0.7f)
        setOnKeyListener { _, code, ev -> onKey(code, ev) }
        render()
    }

    /** The PIN didn't match the computer's: shake, clear, show how many tries are left. */
    fun showWrong(triesLeft: Int) {
        busy = false
        checking.visibility = View.GONE
        message.setTextColor(ERROR)
        message.text = "Wrong PIN. $triesLeft ${if (triesLeft == 1) "try" else "tries"} left."
        digits.setLength(0)
        render()
        boxRow.animate().translationX(dp(10).toFloat()).setInterpolator(CycleInterpolator(3f))
            .setDuration(400).withEndAction { boxRow.translationX = 0f }.start()
    }

    /** Pairing finished (or the connection ended): close without calling onCancel. */
    fun finish() {
        finished = true
        if (isShowing) dismiss()
    }

    override fun cancel() {
        if (!finished) {
            finished = true
            onCancel()
        }
        super.cancel()
    }

    private fun type(c: Char) {
        if (busy || digits.length >= LEN) return
        digits.append(c)
        message.text = ""
        render()
        if (digits.length == LEN) submit()
    }

    private fun backspace() {
        if (busy || digits.isEmpty()) return
        digits.setLength(digits.length - 1)
        render()
    }

    private fun clearDigits() {
        if (busy) return
        digits.setLength(0)
        render()
    }

    private fun submit() {
        busy = true
        checking.visibility = View.VISIBLE
        message.setTextColor(MUTED)
        message.text = "Checking…"
        render()
        onPin(digits.toString())
    }

    private fun onKey(code: Int, ev: KeyEvent): Boolean {
        if (ev.action != KeyEvent.ACTION_DOWN) return false
        return when (code) {
            in KeyEvent.KEYCODE_0..KeyEvent.KEYCODE_9 -> { type('0' + (code - KeyEvent.KEYCODE_0)); true }
            in KeyEvent.KEYCODE_NUMPAD_0..KeyEvent.KEYCODE_NUMPAD_9 -> { type('0' + (code - KeyEvent.KEYCODE_NUMPAD_0)); true }
            KeyEvent.KEYCODE_DEL -> { backspace(); true }
            KeyEvent.KEYCODE_BACK, KeyEvent.KEYCODE_ESCAPE -> { cancel(); true }
            else -> false
        }
    }

    private fun render() {
        for ((i, b) in boxes.withIndex()) {
            b.text = if (i < digits.length) digits[i].toString() else ""
            val active = i == digits.length && !busy
            val filled = i < digits.length
            b.background = rounded(BOX, dp(14).toFloat(),
                when {
                    active -> ACCENT
                    filled -> 0xFF3B4A6B.toInt()
                    else -> CARD_BORDER
                }, strokeDp = if (active) 2 else 1)
        }
        keypad.alpha = if (busy) 0.4f else 1f
    }

    // --- helpers
    private fun text(s: String, sp: Float, color: Int, bold: Boolean = false) = TextView(activity).apply {
        text = s
        setTextColor(color)
        setTextSize(TypedValue.COMPLEX_UNIT_SP, sp)
        if (bold) setTypeface(typeface, Typeface.BOLD)
    }

    private fun rounded(fill: Int, radius: Float, stroke: Int? = null, strokeDp: Int = 1) = GradientDrawable().apply {
        setColor(fill)
        cornerRadius = radius
        if (stroke != null) setStroke(dp(strokeDp), stroke)
    }

    private fun dp(v: Int) = (v * activity.resources.displayMetrics.density).toInt()
}
