// ExtendX: Put Windows Back
//
// GNOME gives every reconnected ExtendX display a new identity, so it never moves windows
// back by itself, and on Wayland only GNOME Shell may move other apps' windows. ExtendX
// tells this extension which monitor is the device's (Track); while it's there, we note
// which windows are on it and where. When the device comes back, ExtendX calls Track again
// with the new monitor and we put those windows back: same place and size relative to the
// screen (so a portrait/landscape change still fits), maximized ones maximized.
//
// Only windows still open are moved; nothing is kept across logins.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const PATH = '/io/github/extendx/Windows';
const IFACE = `
<node>
  <interface name="io.github.extendx.Windows">
    <method name="Track">
      <arg type="s" direction="in" name="connector"/>
    </method>
    <property name="Version" type="u" access="read"/>
  </interface>
</node>`;

// GNOME 49 replaced the maximize flags with plain calls.
const isMaximized = w => typeof w.get_maximized === 'function'
    ? w.get_maximized() === Meta.MaximizeFlags.BOTH : w.is_maximized();
const maximize = w => typeof w.get_maximized === 'function'
    ? w.maximize(Meta.MaximizeFlags.BOTH) : w.maximize();
const unmaximize = w => typeof w.get_maximized === 'function'
    ? w.unmaximize(Meta.MaximizeFlags.BOTH) : w.unmaximize();

export default class PutWindowsBack extends Extension {
    enable() {
        this._connector = null;      // the device's monitor (connector name), while known
        this._serial = null;         // ...and that monitor's serial: GNOME reuses connector
                                     // names, but each new virtual monitor gets a new serial
        this._saved = new Map();     // Meta.Window -> where it was on the device's screen
        this._closeIds = new Map();  // Meta.Window -> 'unmanaged' handler id
        this._retry = 0;
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._dbus.export(Gio.DBus.session, PATH);
        // A light poll: a handful of windows once a second. It stops updating the moment the
        // device's monitor is gone, so what we saved is the layout just before it left.
        this._timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 1, () => {
            this._snapshot();
            return GLib.SOURCE_CONTINUE;
        });
    }

    disable() {
        GLib.source_remove(this._timer);
        if (this._retry)
            GLib.source_remove(this._retry);
        this._dbus.unexport();
        this._dbus = null;
        for (const [w, id] of this._closeIds)
            w.disconnect(id);
        this._closeIds.clear();
        this._saved.clear();
    }

    get Version() {
        return 1;
    }

    /** D-Bus: the device's display is (now) this connector. Put its windows back. */
    Track(connector) {
        this._connector = connector;
        this._serial = null;
        // The new monitor can take a moment to show up in GNOME's layout.
        if (this._retry)
            GLib.source_remove(this._retry);
        let tries = 20;
        this._retry = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 250, () => {
            const found = this._find();
            if (found) {
                this._serial = found.serial;
                this._restore(found.index);
            }
            if (found || --tries <= 0) {
                this._retry = 0;
                return GLib.SOURCE_REMOVE;
            }
            return GLib.SOURCE_CONTINUE;
        });
    }

    /** The monitor at our connector right now: {index, serial}, or null. */
    _find() {
        if (!this._connector)
            return null;
        const mm = global.backend.get_monitor_manager();
        const monitor = (mm.get_monitors() ?? []).find(m => m.get_connector() === this._connector);
        const index = mm.get_monitor_for_connector(this._connector);
        return monitor && index >= 0 ? {index, serial: monitor.get_serial()} : null;
    }

    /** The device's monitor index, only if it's the very monitor we were told about. */
    _monitor() {
        const found = this._find();
        return found && this._serial !== null && found.serial === this._serial ? found.index : -1;
    }

    _snapshot() {
        const index = this._monitor();
        if (index < 0 || this._retry)   // gone, replaced, or not yet restored: keep what we have
            return;
        const area = Main.layoutManager.getWorkAreaForMonitor(index);
        const saved = new Map();
        for (const actor of global.get_window_actors()) {
            const w = actor.get_meta_window();
            if (!w || w.get_monitor() !== index || w.is_skip_taskbar() ||
                w.get_window_type() !== Meta.WindowType.NORMAL)
                continue;
            const r = w.get_frame_rect();
            saved.set(w, {
                x: (r.x - area.x) / area.width,
                y: (r.y - area.y) / area.height,
                w: r.width / area.width,
                h: r.height / area.height,
                maximized: isMaximized(w),
            });
            if (!this._closeIds.has(w)) {
                this._closeIds.set(w, w.connect('unmanaged', () => {
                    this._saved.delete(w);
                    this._closeIds.delete(w);
                }));
            }
        }
        this._saved = saved;
    }

    _restore(index) {
        const area = Main.layoutManager.getWorkAreaForMonitor(index);
        for (const [w, s] of this._saved) {
            if (w.get_monitor() === index)
                continue;
            if (w.is_fullscreen()) {
                w.move_to_monitor(index);
                continue;
            }
            if (isMaximized(w))
                unmaximize(w);
            w.move_to_monitor(index);
            if (s.maximized) {
                maximize(w);
                continue;
            }
            const width = Math.min(Math.round(s.w * area.width), area.width);
            const height = Math.min(Math.round(s.h * area.height), area.height);
            const x = Math.max(area.x, Math.min(area.x + Math.round(s.x * area.width), area.x + area.width - width));
            const y = Math.max(area.y, Math.min(area.y + Math.round(s.y * area.height), area.y + area.height - height));
            w.move_resize_frame(true, x, y, width, height);
        }
    }
}
