// SPDX-License-Identifier: MIT
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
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
}
