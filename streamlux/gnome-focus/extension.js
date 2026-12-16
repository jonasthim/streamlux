// SPDX-License-Identifier: MIT
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const OBJECT_PATH = '/dev/streamlux/GnomeFocus';
const NO_WINDOW = 'no-application-window';
const FOCUS_INTERFACE = `
<node>
  <interface name="dev.streamlux.GnomeFocus">
    <method name="GetFocus">
      <arg type="s" name="wayland_display" direction="out"/>
      <arg type="s" name="desktop_id" direction="out"/>
      <arg type="s" name="window_class" direction="out"/>
    </method>
    <method name="GetTextTarget">
      <arg type="s" name="wayland_display" direction="out"/>
      <arg type="s" name="window_id" direction="out"/>
    </method>
    <signal name="TextTargetChanged">
      <arg type="s" name="wayland_display"/>
      <arg type="s" name="window_id"/>
      <arg type="b" name="available"/>
    </signal>
    <method name="PlaceWindow">
      <arg type="s" name="wayland_display" direction="in"/>
      <arg type="s" name="operation" direction="in"/>
      <arg type="s" name="error" direction="out"/>
    </method>
    <method name="CloseWindows">
      <arg type="s" name="wayland_display" direction="in"/>
      <arg type="s" name="desktop_id" direction="in"/>
      <arg type="s" name="token" direction="in"/>
      <arg type="s" name="error" direction="out"/>
    </method>
    <method name="FocusApplication">
      <arg type="s" name="wayland_display" direction="in"/>
      <arg type="s" name="desktop_id" direction="in"/>
      <arg type="s" name="token" direction="in"/>
      <arg type="s" name="error" direction="out"/>
    </method>
    <method name="FocusClaudeSession">
      <arg type="s" name="wayland_display" direction="in"/>
      <arg type="s" name="token" direction="in"/>
      <arg type="s" name="session_id" direction="in"/>
      <arg type="s" name="session_title" direction="in"/>
      <arg type="au" name="process_ids" direction="in"/>
      <arg type="s" name="error" direction="out"/>
    </method>
  </interface>
</node>`;

export default class StreamluxAppProfiles extends Extension {
    enable() {
        this._tracker = Shell.WindowTracker.get_default();
        this._windowToken = null;
        this._windowFile = null;
        const display = GLib.getenv('WAYLAND_DISPLAY');
        if (display && display === GLib.path_get_basename(display)) {
            const file = Gio.File.new_for_path(GLib.build_filenamev([GLib.get_user_runtime_dir(),
                `streamlux-window-${display}.token`]));
            try {
                const token = GLib.uuid_string_random();
                file.replace_contents(new TextEncoder().encode(token), null, false,
                    Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION, null);
                this._windowToken = token;
                this._windowFile = file;
            } catch (error) {
                console.warn(`Streamlux could not initialize GNOME window requests. ${error}`);
            }
        }
        this._focus = Gio.DBusExportedObject.wrapJSObject(FOCUS_INTERFACE, this);
        this._focus.export(Gio.DBus.session, OBJECT_PATH);
        this._textFocusSignals = [
            [global.display, 'notify::focus-window'],
            [Main.overview, 'showing'],
            [Main.overview, 'hidden'],
            [Main.sessionMode, 'updated'],
        ].map(([object, signal]) => [object, object.connect(signal, () => this._emitTextTarget(true))]);
        this._emitTextTarget(true);
    }

    disable() {
        for (const [object, signalId] of this._textFocusSignals ?? [])
            object.disconnect(signalId);
        this._textFocusSignals = [];
        this._emitTextTarget(false);
        this._focus?.unexport();
        this._focus = null;
        this._tracker = null;
        this._windowToken = null;
        try {
            this._windowFile?.delete(null);
        } catch (_error) {
            // A new token will replace any stale file when the extension starts again.
        }
        this._windowFile = null;
    }

    GetFocus() {
        const display = GLib.getenv('WAYLAND_DISPLAY') ?? '';
        const window = this._focusedWindow();
        if (!window)
            return [display, '', ''];

        const app = this._tracker.get_window_app(window);
        const desktop = app && !app.is_window_backed() ? app.get_id() : window.get_gtk_application_id();
        return [display, desktop ?? '', window.get_wm_class() ?? ''];
    }

    _focusedWindow() {
        return Main.overview.visible || Main.sessionMode.isLocked ? null : global.display.focus_window;
    }

    GetTextTarget() {
        const window = this._focusedWindow();
        return [GLib.getenv('WAYLAND_DISPLAY') ?? '', window ? String(window.get_stable_sequence()) : ''];
    }

    _emitTextTarget(available) {
        const [display, windowId] = this.GetTextTarget();
        this._focus?.emit_signal('TextTargetChanged', new GLib.Variant('(ssb)',
            [display, available ? windowId : '', available]));
    }

    CloseWindows(display, desktopId, token) {
        if (!display || display !== GLib.getenv('WAYLAND_DISPLAY')) {
            return 'GNOME window control belongs to a different display';
        }
        if (token !== this._windowToken || Main.sessionMode.isLocked)
            return 'GNOME did not allow the window close request';
        const app = Shell.AppSystem.get_default().lookup_app(desktopId);
        const windows = app?.get_windows().filter(w => w.get_window_type() === Meta.WindowType.NORMAL &&
            w.can_close()) ?? [];
        if (!windows.length)
            return 'No closable windows were found for the selected application';
        for (const window of windows)
            window.delete(global.get_current_time());
        return '';
    }

    FocusApplicationAsync([display, desktopId, token], invocation) {
        const reply = (error = '') => invocation.return_value(new GLib.Variant('(s)', [error]));
        if (!display || display !== GLib.getenv('WAYLAND_DISPLAY')) {
            reply('GNOME window control belongs to a different display');
            return;
        }
        if (token !== this._windowToken || Main.sessionMode.isLocked) {
            reply('GNOME did not allow the application focus request');
            return;
        }
        const app = Shell.AppSystem.get_default().lookup_app(desktopId);
        const windows = app?.get_windows() ?? [];
        if (windows.includes(global.display.focus_window)) {
            reply();
            return;
        }
        const window = windows.find(w => w.get_window_type() === Meta.WindowType.NORMAL);
        if (!window) {
            reply(NO_WINDOW);
            return;
        }
        this._activateWindow(window, focus => app.get_windows().includes(focus), reply);
    }

    FocusClaudeSessionAsync([display, token, identity, title, processIds], invocation) {
        const reply = (error = '') => invocation.return_value(new GLib.Variant('(s)', [error]));
        if (!display || display !== GLib.getenv('WAYLAND_DISPLAY')) {
            reply('GNOME window control belongs to a different display');
            return;
        }
        if (token !== this._windowToken || Main.sessionMode.isLocked) {
            reply('GNOME did not allow the Claude Code focus request');
            return;
        }
        if (!/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(identity)) {
            reply('Invalid Claude Code session ID');
            return;
        }
        const owners = new Set(processIds.filter(pid => pid > 0));
        const owned = global.get_window_actors().map(actor => actor.meta_window).filter(window =>
            window?.get_window_type() === Meta.WindowType.NORMAL && owners.has(window.get_pid()));
        const caption = window => (window.get_title() ?? '').toLowerCase();
        const exact = owned.filter(window => caption(window).includes(identity.toLowerCase()));
        const expected = title.toLowerCase();
        const named = expected.length >= 4 ? owned.filter(window => caption(window).includes(expected)) : [];
        const matches = exact.length ? exact : named.length ? named : owned;
        if (matches.length !== 1) {
            reply(NO_WINDOW);
            return;
        }
        const [target] = matches;
        if (global.display.focus_window === target) {
            reply();
            return;
        }
        this._activateWindow(target, focus => focus === target, reply);
    }

    _activateWindow(window, isTarget, reply) {
        Main.activateWindow(window, global.get_current_time());
        const service = this._focus;
        const deadline = GLib.get_monotonic_time() + 1200000;
        GLib.timeout_add(GLib.PRIORITY_DEFAULT, 16, () => {
            if (service !== this._focus || Main.sessionMode.isLocked) {
                reply('GNOME canceled the window focus request');
            } else if (isTarget(global.display.focus_window)) {
                reply();
            } else if (GLib.get_monotonic_time() < deadline) {
                return GLib.SOURCE_CONTINUE;
            } else {
                reply('GNOME did not activate the selected window');
            }
            return GLib.SOURCE_REMOVE;
        });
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
