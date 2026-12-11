// ExtendX GNOME helper: puts windows back, and keeps the pointer visible on the device.
//
// 1. Put windows back.
// GNOME gives every reconnected ExtendX display a new identity, so it never moves windows
// back by itself, and on Wayland only GNOME Shell may move other apps' windows. ExtendX
// tells this extension which monitor is the device's (Track); while it's there, we note
// which windows are on it and where. When the device comes back, ExtendX calls Track again
// with the new monitor and we put those windows back: same place and size relative to the
// screen (so a portrait/landscape change still fits), maximized ones maximized.
//
// Only windows still open are moved; nothing is kept across logins.
//
// 3. One window. ExtendX can show a single window on the device; GNOME's screen-cast
// needs that window's id, and only GNOME Shell can list windows, so we do (ListWindows),
// with a small picture of each (Thumbnail) so the right one is easy to spot.
// While it is shown, WindowRect says where it is, so the pen lands in the right place.
//
// 2. Keep the pointer visible. ExtendX's picture comes from GNOME's screen-cast stream,
// which also says where the pointer is; GNOME 50 often stops sending that for a virtual
// monitor (after the pointer has left and come back, or over a still screen), so the device
// lost the pointer. While the pointer is on the device's monitor we report it ourselves
// (Pointer signal, ~125 a second), and once more as it leaves. The stream still supplies
// the pointer's picture.

import GdkPixbuf from 'gi://GdkPixbuf';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

Gio._promisify(Shell.Screenshot, 'composite_to_stream');

const PATH = '/io/github/extendx/Windows';
const IFACE = `
<node>
  <interface name="io.github.extendx.Windows">
    <method name="Track">
      <arg type="s" direction="in" name="connector"/>
    </method>
    <method name="ListWindows">
      <arg type="a(tss)" direction="out" name="windows"/>
    </method>
    <method name="Thumbnail">
      <arg type="t" direction="in" name="id"/>
      <arg type="u" direction="in" name="max_width"/>
      <arg type="ay" direction="out" name="png"/>
    </method>
    <method name="WindowRect">
      <arg type="t" direction="in" name="id"/>
      <arg type="(iiii)" direction="out" name="rect"/>
    </method>
    <signal name="Pointer">
      <arg type="i" name="x"/>
      <arg type="i" name="y"/>
      <arg type="i" name="width"/>
      <arg type="i" name="height"/>
      <arg type="b" name="visible"/>
    </signal>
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
        this._tracker = global.backend.get_cursor_tracker();
        this._pointerIds = ['position-invalidated', 'visibility-changed'].map(
            signal => this._tracker.connect(signal, () => this._pointerMoved()));
        this._pointerTimer = 0;
        this._pointerDirty = false;
        this._pointerInside = false;
    }

    disable() {
        GLib.source_remove(this._timer);
        for (const id of this._pointerIds)
            this._tracker.disconnect(id);
        this._tracker = null;
        if (this._pointerTimer)
            GLib.source_remove(this._pointerTimer);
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
        return 3;   // 2: Pointer signal; 3: ListWindows, Thumbnail, WindowRect
    }

    /** D-Bus: the device's display is (now) this connector. Put its windows back. */
    Track(connector) {
        this._connector = connector;
        this._serial = null;
        this._pointerInside = false;
        // The new monitor can take a moment to show up in GNOME's layout.
        if (this._retry)
            GLib.source_remove(this._retry);
        let tries = 20;
        this._retry = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 250, () => {
            const found = this._find();
            if (found) {
                this._serial = found.serial;
                this._restore(found.index);
                this._sendPointer();
            }
            if (found || --tries <= 0) {
                this._retry = 0;
                return GLib.SOURCE_REMOVE;
            }
            return GLib.SOURCE_CONTINUE;
        });
    }

    /** D-Bus: the windows someone could pick, most recently used first: (id, title, app). */
    ListWindows() {
        const tracker = Shell.WindowTracker.get_default();
        return global.display.get_tab_list(Meta.TabList.NORMAL_ALL, null)
            .filter(w => w.get_window_type() === Meta.WindowType.NORMAL && !w.is_skip_taskbar())
            .map(w => [w.get_id(), w.get_title() ?? '', tracker.get_window_app(w)?.get_name() ?? '']);
    }

    /** D-Bus: a small PNG of a window as it looks now (empty if it can't be drawn, e.g.
     *  minimized). Made the way GNOME's own screenshot tool captures a window. */
    async ThumbnailAsync([id, maxWidth], invocation) {
        let png = new Uint8Array(0);
        try {
            const w = global.display.list_all_windows().find(x => x.get_id() === id);
            const actor = w && !w.minimized ? w.get_compositor_private() : null;
            const texture = actor?.paint_to_content(null)?.get_texture();
            if (texture) {
                const stream = Gio.MemoryOutputStream.new_resizable();
                const full = await Shell.Screenshot.composite_to_stream(
                    texture, 0, 0, -1, -1, 1, null, 0, 0, 1, stream);
                stream.close(null);
                const s = Math.min(1, maxWidth / full.get_width(), (maxWidth * 0.75) / full.get_height());
                const small = full.scale_simple(Math.max(1, Math.round(full.get_width() * s)),
                    Math.max(1, Math.round(full.get_height() * s)), GdkPixbuf.InterpType.BILINEAR);
                const [ok, bytes] = small.save_to_bufferv('png', [], []);
                if (ok)
                    png = bytes;
            }
        } catch (e) {
            console.debug(`ExtendX: no picture of window ${id}: ${e}`);
        }
        invocation.return_value(new GLib.Variant('(ay)', [png]));
    }

    /** D-Bus: where a window's picture is on the desktop (what its stream shows), or zeros. */
    WindowRect(id) {
        const w = global.display.list_all_windows().find(x => x.get_id() === id);
        if (!w)
            return [0, 0, 0, 0];
        const r = w.get_buffer_rect();
        return [r.x, r.y, r.width, r.height];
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

    /** The pointer moved or was shown/hidden. Report at most every 8 ms; the last move
     *  of a burst is always sent, so the pointer ends up where it really is. */
    _pointerMoved() {
        if (this._pointerTimer) {
            this._pointerDirty = true;
            return;
        }
        this._sendPointer();
        this._pointerTimer = GLib.timeout_add(GLib.PRIORITY_HIGH, 8, () => {
            if (!this._pointerDirty) {
                this._pointerTimer = 0;
                return GLib.SOURCE_REMOVE;
            }
            this._pointerDirty = false;
            this._sendPointer();
            return GLib.SOURCE_CONTINUE;
        });
    }

    /** Tell ExtendX where the pointer is on the device's monitor (or that it left). */
    _sendPointer() {
        const index = this._monitor();
        if (index < 0 || !this._dbus)
            return;
        const g = global.display.get_monitor_geometry(index);
        const [x, y] = global.get_pointer();
        const inside = x >= g.x && y >= g.y && x < g.x + g.width && y < g.y + g.height &&
            this._tracker.get_pointer_visible();
        if (!inside && !this._pointerInside)
            return;   // elsewhere, and ExtendX already knows
        this._pointerInside = inside;
        this._dbus.emit_signal('Pointer',
            new GLib.Variant('(iiiib)', [x - g.x, y - g.y, g.width, g.height, inside]));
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
