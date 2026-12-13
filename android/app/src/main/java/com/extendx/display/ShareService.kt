package com.extendx.display

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.KeyguardManager
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.hardware.usb.UsbAccessory
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.util.Log

/**
 * Keeps this screen showing on the computer while the person uses the device (Android only
 * lets an app capture the screen from a foreground service). Holds the screen-capture
 * permission the person gave in ShareActivity, and the ShareSession.
 *
 * Its state is in [State], for ShareActivity to show; [ui] hears about every change.
 *
 * When the device locks, Android takes the capture away. The session pauses instead of
 * ending; once the device is unlocked, ShareActivity asks for the capture again (Android
 * wants a new "Start" each time) and the session carries on, in the same window.
 */
class ShareService : Service() {

    /** What ShareActivity shows. Changed on the main thread only. */
    object State {
        @Volatile var active = false        // a session is starting or running
        var status = ""
        var hostName = ""
        var sharing = false                 // the computer shows this screen now
        var paused = false                  // ...but the device locked: waiting to carry on
        var ended = false                   // the last session is over...
        var error: String? = null           // ...and why, if it didn't end normally
        var pin: PinRequest? = null         // the computer asks for its PIN
    }

    class PinRequest(val hostName: String, val triesLeft: Int, val wrong: Boolean)

    interface Ui {
        fun onShareUpdate()
    }

    private val main = Handler(Looper.getMainLooper())
    private var projection: MediaProjection? = null
    private var session: ShareSession? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            session?.stop() ?: stopSelf()
            return START_NOT_STICKY
        }
        if (intent?.getBooleanExtra(EXTRA_RESUME, false) == true) {
            resume(intent)
            return START_NOT_STICKY
        }
        if (session != null || intent == null) return START_NOT_STICKY
        // Foreground first: Android hands out the capture only to a foreground service.
        val notification = notification("Connecting…")
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
        val acc: UsbAccessory? = if (Build.VERSION.SDK_INT >= 33)
            intent.getParcelableExtra(EXTRA_ACCESSORY, UsbAccessory::class.java)
        else @Suppress("DEPRECATION") intent.getParcelableExtra(EXTRA_ACCESSORY)

        val p = capture(intent)
        if (p == null) {
            end("Android didn't allow capturing the screen.")
            return START_NOT_STICKY
        }

        val usb = acc?.let { UsbLink.open(this, it) }
        if (acc != null && usb == null) {
            end("Couldn't open the USB connection. Unplug the cable and plug it in again.")
            return START_NOT_STICKY
        }
        val host = if (usb != null) "" else intent.getStringExtra(EXTRA_HOST) ?: ""
        update {
            State.active = true
            State.sharing = false
            State.ended = false
            State.error = null
            State.pin = null
            State.hostName = host
            State.status = "Connecting…"
        }
        session = ShareSession(this, p, host, intent.getIntExtra(EXTRA_PORT, 7860), usb, listener).also { it.start() }
        return START_NOT_STICKY
    }

    /** The screen capture the person allowed in ShareActivity (its result is in [intent]). */
    private fun capture(intent: Intent): MediaProjection? {
        val code = intent.getIntExtra(EXTRA_RESULT_CODE, 0)
        val data: Intent? = if (Build.VERSION.SDK_INT >= 33)
            intent.getParcelableExtra(EXTRA_RESULT_DATA, Intent::class.java)
        else @Suppress("DEPRECATION") intent.getParcelableExtra(EXTRA_RESULT_DATA)
        val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val p = try { data?.let { mpm.getMediaProjection(code, it) } } catch (e: Exception) {
            Log.w(TAG, "no screen capture", e)
            null
        } ?: return null
        projection = p
        // Android 14+ wants this before any capture starts. It's called when the person stops
        // sharing from the status bar, and when Android takes the capture away because the
        // device locked (pressing the power button does that): then the session waits.
        p.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                if (projection !== p) return          // an earlier capture, already replaced
                val km = getSystemService(KEYGUARD_SERVICE) as KeyguardManager
                val pm = getSystemService(POWER_SERVICE) as PowerManager
                val s = session
                if (s != null && State.sharing && (km.isKeyguardLocked || !pm.isInteractive)) pause(s)
                else s?.stop()
            }
        }, main)
        return p
    }

    private fun pause(s: ShareSession) {
        s.pause()
        update {
            State.paused = true
            State.status = "Paused: unlock this device to carry on"
        }
        notify(notification("Unlock to keep showing this screen on ${State.hostName.ifEmpty { "the computer" }}"))
        if (!watchingUnlock) {
            watchingUnlock = true
            val filter = IntentFilter(Intent.ACTION_USER_PRESENT)
            if (Build.VERSION.SDK_INT >= 33) registerReceiver(unlocked, filter, RECEIVER_NOT_EXPORTED)
            else registerReceiver(unlocked, filter)
        }
    }

    private var watchingUnlock = false
    private val unlocked = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (State.paused) askToContinue()
        }
    }

    private fun stopWatchingUnlock() {
        if (watchingUnlock) {
            watchingUnlock = false
            try { unregisterReceiver(unlocked) } catch (_: Exception) {}
        }
    }

    /** Unlocked: bring up "Start recording?" again (Android asks every time), in ShareActivity. */
    private fun askToContinue() {
        val open = Intent(this, ShareActivity::class.java)
            .putExtra(EXTRA_RESUME, true)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        try {
            startActivity(open)
        } catch (e: Exception) {
            Log.w(TAG, "couldn't open ExtendX to carry on", e)
        }
        // Android may not let a background service open it: the notification can.
        notify(notification("Tap to keep showing this screen on ${State.hostName.ifEmpty { "the computer" }}",
            resume = true))
    }

    /** ShareActivity got the capture again: carry on in the same session. */
    private fun resume(intent: Intent) {
        val s = session ?: return
        // Foreground again, for this new capture (Android 14+ checks it each time).
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(NOTIFICATION_ID, notification("Showing this screen on ${State.hostName}"),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
        }
        val old = projection
        val p = capture(intent)
        if (p == null) {
            update { State.status = "Android didn't allow capturing the screen. Tap Continue to try again." }
            return
        }
        if (old !== p) try { old?.stop() } catch (_: Exception) {}
        stopWatchingUnlock()
        s.resume(p)
        update {
            State.paused = false
            State.status = "On ${State.hostName}'s screen"
        }
        notify(notification("Showing this screen on ${State.hostName}"))
    }

    private val listener = object : ShareSession.Listener {
        override fun onStatus(text: String) = update { State.status = text }

        override fun onPinRequired(hostName: String, triesLeft: Int, wrong: Boolean) = update {
            State.pin = PinRequest(hostName, triesLeft, wrong)
            State.hostName = hostName
        }

        override fun onPaired(hostName: String) = update { State.pin = null }

        override fun onSharing(hostName: String) = update {
            State.pin = null
            State.sharing = true
            State.hostName = hostName
            State.status = "On $hostName's screen"
            notify(notification("Showing this screen on $hostName"))
        }

        override fun onClosed(error: String?) {
            main.post { end(error) }
        }
    }

    /** Answer to a PIN request. */
    fun submitPin(pin: String) = session?.submitPin(pin)
    fun cancelPin() = session?.cancelPin()

    private fun end(error: String?) {
        stopWatchingUnlock()
        update {
            State.active = false
            State.sharing = false
            State.paused = false
            State.ended = true
            State.error = error
            State.pin = null
        }
        session = null
        try { projection?.stop() } catch (_: Exception) {}
        projection = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onCreate() {
        super.onCreate()
        current = this
    }

    override fun onDestroy() {
        stopWatchingUnlock()
        session?.stop()
        session = null
        try { projection?.stop() } catch (_: Exception) {}
        projection = null
        if (current === this) current = null
        if (State.active) update { State.active = false; State.sharing = false; State.paused = false; State.ended = true }
        super.onDestroy()
    }

    private fun update(change: () -> Unit) {
        main.post {
            change()
            ui?.onShareUpdate()
        }
    }

    private fun notify(n: Notification) {
        (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).notify(NOTIFICATION_ID, n)
    }

    /** The notification; [resume]: it pops up, and tapping it carries on after a lock. */
    private fun notification(text: String, resume: Boolean = false): Notification {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, "Showing this screen",
                NotificationManager.IMPORTANCE_LOW).apply {
                description = "While this screen is shown on a computer"
            })
        }
        if (Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel(CHANNEL_RESUME) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL_RESUME, "Carry on after unlocking",
                NotificationManager.IMPORTANCE_HIGH).apply {
                description = "Asks to keep showing this screen on the computer after the device locked"
                setSound(null, null)
            })
        }
        val target = Intent(this, ShareActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
        if (resume) target.putExtra(EXTRA_RESUME, true)
        val open = PendingIntent.getActivity(this, if (resume) 2 else 0, target,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val stop = PendingIntent.getService(this, 1, Intent(this, ShareService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE)
        val b = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, if (resume) CHANNEL_RESUME else CHANNEL)
        else @Suppress("DEPRECATION") Notification.Builder(this)
        return b.setSmallIcon(R.drawable.ic_stat_share)
            .setContentTitle("ExtendX")
            .setContentText(text)
            .setContentIntent(open)
            .setOngoing(true)
            .addAction(Notification.Action.Builder(null as android.graphics.drawable.Icon?, "Stop", stop).build())
            .build()
    }

    companion object {
        private const val TAG = "ExtendX"
        private const val CHANNEL = "share"
        private const val CHANNEL_RESUME = "share_resume"
        private const val NOTIFICATION_ID = 7
        const val ACTION_STOP = "com.extendx.display.STOP_SHARING"
        const val EXTRA_RESULT_CODE = "result_code"
        const val EXTRA_RESULT_DATA = "result_data"
        const val EXTRA_HOST = "host"
        const val EXTRA_PORT = "port"
        const val EXTRA_ACCESSORY = "accessory"
        /** ShareActivity: ask for the capture again and carry on (after the device locked). */
        const val EXTRA_RESUME = "resume"
        /** Start-screen choice: tapping a computer shows this screen on it. */
        const val PREF_SHARE = "share_screen"

        @Volatile var current: ShareService? = null
            private set
        /** ShareActivity while it's on screen (main thread). */
        var ui: Ui? = null
    }
}
