package com.extendx.display

import android.content.Context
import java.util.UUID

/** This device's id and the keys it got from pairing with computers. */
object Pairing {
    private const val PREFS = "extendx_pairing"

    fun deviceId(ctx: Context): String {
        val p = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        return p.getString("device_id", null) ?: UUID.randomUUID().toString().also {
            p.edit().putString("device_id", it).apply()
        }
    }

    fun store(ctx: Context): StreamClient.PairingStore {
        val p = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        return object : StreamClient.PairingStore {
            override fun key(hostId: String) = p.getString("key_$hostId", null)
            override fun saveKey(hostId: String, key: String) { p.edit().putString("key_$hostId", key).apply() }
            override fun forget(hostId: String) { p.edit().remove("key_$hostId").apply() }
        }
    }
}
