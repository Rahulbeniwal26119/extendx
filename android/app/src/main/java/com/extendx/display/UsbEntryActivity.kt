package com.extendx.display

import android.app.Activity
import android.content.Intent
import android.hardware.usb.UsbAccessory
import android.hardware.usb.UsbManager
import android.os.Build
import android.os.Bundle

/**
 * Opened by Android when the cable is plugged in and the computer's ExtendX switches the
 * device into accessory mode ("Open ExtendX when this is connected?"). Starts the display
 * straight away: plugging in the cable is all it takes.
 */
class UsbEntryActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val acc: UsbAccessory? = if (Build.VERSION.SDK_INT >= 33)
            intent.getParcelableExtra(UsbManager.EXTRA_ACCESSORY, UsbAccessory::class.java)
        else @Suppress("DEPRECATION") intent.getParcelableExtra(UsbManager.EXTRA_ACCESSORY)
        val target = acc ?: UsbLink.find(this)
        val prefs = getSharedPreferences("extendx", MODE_PRIVATE)
        if (target != null && prefs.getBoolean("auto_usb", true)) {
            startActivity((if (prefs.getBoolean(ShareService.PREF_SHARE, false))
                Intent(this, ShareActivity::class.java).putExtra(ShareService.EXTRA_ACCESSORY, target)
            else Intent(this, DisplayActivity::class.java).putExtra(DisplayActivity.EXTRA_ACCESSORY, target))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP))
        } else {
            startActivity(Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
        finish()
    }
}
