// SPDX-License-Identifier: MIT
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const OBJECT_PATH = '/dev/streamlux/GnomeFocus';
const FOCUS_INTERFACE = `
<node>
  <interface name="dev.streamlux.GnomeFocus">
    <method name="GetFocus">
      <arg type="s" name="wayland_display" direction="out"/>
      <arg type="s" name="desktop_id" direction="out"/>
      <arg type="s" name="window_class" direction="out"/>
    </method>
    <method name="PlaceWindow">
      <arg type="s" name="wayland_display" direction="in"/>
      <arg type="s" name="operation" direction="in"/>
      <arg type="s" name="error" direction="out"/>
    </method>
  </interface>
</node>`;

export default class StreamluxAppProfiles extends Extension {
    enable() {
        this._tracker = Shell.WindowTracker.get_default();
        this._focus = Gio.DBusExportedObject.wrapJSObject(FOCUS_INTERFACE, this);
        this._focus.export(Gio.DBus.session, OBJECT_PATH);
    }

    disable() {
        this._focus?.unexport();
        this._focus = null;
        this._tracker = null;
    }

    GetFocus() {
        const display = GLib.getenv('WAYLAND_DISPLAY') ?? '';
        const window = global.display.focus_window;
        if (!window || Main.overview.visible || Main.sessionMode.isLocked)
            return [display, '', ''];

        const app = this._tracker.get_window_app(window);
        const desktop = app && !app.is_window_backed() ? app.get_id() : window.get_gtk_application_id();
        return [display, desktop ?? '', window.get_wm_class() ?? ''];
    }

    PlaceWindowAsync([display, operation], invocation) {
        const reply = (error = '') => invocation.return_value(new GLib.Variant('(s)', [error]));
        if (!display || display !== GLib.getenv('WAYLAND_DISPLAY')) {
            reply('GNOME window placement belongs to a different display');
            return;
        }
        const window = global.display.focus_window;
        if (!window || Main.overview.visible || Main.sessionMode.isLocked ||
            window.get_window_type() !== Meta.WindowType.NORMAL || window.is_fullscreen()) {
            reply('Focus a normal window before placing it');
            return;
        }
        const both = Meta.MaximizeFlags.BOTH;
        if (operation === 'maximize') {
            if (!window.can_maximize()) {
                reply('The focused window cannot be maximized');
                return;
            }
            if (window.set_maximize_flags)
                window.set_maximize_flags(both);
            else
                window.maximize(both);
            reply();
            return;
        }
        if (operation !== 'left' && operation !== 'right') {
            reply('Choose a placement for the focused window');
            return;
        }
        const place = () => {
            if (!window.allows_move() || !window.allows_resize()) {
                reply('The focused window cannot be moved and resized');
                return;
            }
            const area = window.get_work_area_current_monitor();
            const half = Math.floor(area.width / 2);
            const right = operation === 'right';
            window.move_resize_frame(true, area.x + (right ? half : 0), area.y,
                right ? area.width - half : half, area.height);
            reply();
        };
        const flags = window.get_maximize_flags?.() ?? window.get_maximized();
        if (!flags) {
            place();
            return;
        }

        const service = this._focus;
        const maximized = window.get_frame_rect();
        if (window.set_unmaximize_flags)
            window.set_unmaximize_flags(both);
        else
            window.unmaximize(both);
        // Give the Wayland client time to acknowledge the restored size before placing it.
        const deadline = GLib.get_monotonic_time() + 500000;
        GLib.timeout_add(GLib.PRIORITY_DEFAULT, 16, () => {
            if (this._focus !== service || global.display.focus_window !== window ||
                Main.overview.visible || Main.sessionMode.isLocked) {
                reply('The focused window changed before placement');
                return GLib.SOURCE_REMOVE;
            }
            const current = window.get_frame_rect();
            if (current.width === maximized.width && current.height === maximized.height &&
                GLib.get_monotonic_time() < deadline)
                return GLib.SOURCE_CONTINUE;
            place();
            return GLib.SOURCE_REMOVE;
        });
    }
}
