"""Mouse and touch controls for the active deck page."""

import ctypes
from io import BytesIO

import gi
from PIL import Image

# The optional Wayland shim needs to load before GTK opens a display.
try:
    ctypes.CDLL("libgtk4-layer-shell.so.0", mode=ctypes.RTLD_GLOBAL)
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell as LayerShell
except (ImportError, OSError, ValueError):
    LayerShell = None

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk

from . import clocks
from .action_status import paint_status, status_badge
from .actions import (
    ACTIONS,
    SYSTEM_HOLD_ACTIONS,
    SWITCH_FACE_KINDS,
    dial_artwork_face,
    hold_to_close,
    is_elgato_brightness_turn,
    switch_face_title,
    switch_next,
)
from .animated_image import AnimatedImage, artwork_image
from .audio_devices import AUDIO_KINDS
from .audio_mixer import ApplicationMixer, mixer_step_key
from .audio_monitor import audio_key_title, audio_reading, audio_target, audio_title, dial_audio_binding
from .dial_presentation import dial_trigger_label, independent_dial_actions
from .folder_exit import can_exit_folder
from .gestures import HOLD_MS, KeyGestures, has_native_dial_hold
from .hardware import DIAL_LAYOUT_SIZE, paint_infobar, paint_key
from .home_assistant import ENTITY_STATE_ACTIONS
from .image_animation import AnimationSample, elapsed_ms
from .infobar import INFOBAR_SIZE, sibling_pages
from .model import DIAL_MODES, PANEL_KEY_SIZES
from .panel_appearance import PanelAppearance
from .panel_dock import MARGIN, PanelDock
from .panel_finder import PanelFinder, assigned_controls
from .plugins import format_trigger_descriptions
from .x11 import X11Session

POINTER_LEAVE_MS = 250


def wheel_turn_kind(binding, *, encoder):
    if binding is None or binding.kind == "empty":
        return "encoder" if encoder else None
    if binding.kind == "brightness":
        return "brightness"
    if binding.kind == "volume" or (
        binding.kind in AUDIO_KINDS and binding.settings.get("audio_operation") == "adjust"
        and binding.settings.get("audio_reassign") is not True and audio_target(binding) is not None):
        return "volume"
    return None


class InfobarPicture(Gtk.Picture):
    def __init__(self):
        super().__init__(width_request=INFOBAR_SIZE[0], height_request=INFOBAR_SIZE[1], can_shrink=False)
        self.reading = None

    def sync(self, reading):
        if self.reading == reading:
            return
        self.reading = reading
        buffer = BytesIO()
        paint_infobar(INFOBAR_SIZE, reading).save(buffer, format="PNG")
        self.set_paintable(Gdk.Texture.new_from_bytes(GLib.Bytes.new(buffer.getvalue())))
        self.update_property([Gtk.AccessibleProperty.LABEL], [reading.description])


class DialFeedbackPicture(Gtk.Picture):
    preview_size = (144, 72)

    def __init__(self):
        super().__init__(width_request=104, height_request=52, can_shrink=True)
        self.frame = None

    def sync(self, frame):
        if self.frame == frame:
            return
        self.frame = frame
        texture = None
        if frame is not None:
            width, height = self.preview_size
            image = Image.frombytes("RGB", DIAL_LAYOUT_SIZE, frame).resize(self.preview_size, Image.Resampling.LANCZOS)
            texture = Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8,
                                            GLib.Bytes.new(image.tobytes()), width * 3)
        self.set_paintable(texture)

    def position(self, x, y):
        width, height = DIAL_LAYOUT_SIZE
        scale = min(self.get_width() / width, self.get_height() / height)
        if scale <= 0:
            return None
        left, top = (self.get_width() - width * scale) / 2, (self.get_height() - height * scale) / 2
        x, y = (x - left) / scale, (y - top) / scale
        return (int(x), int(y)) if 0 <= x < width and 0 <= y < height else None


class DialStripPreview(Gtk.Overlay):
    def __init__(self):
        super().__init__()
        self.picture = DialFeedbackPicture()
        self.set_child(self.picture)
        self.placeholder = Gtk.Label(label="Tap strip", can_target=False)
        self.add_overlay(self.placeholder)

    @property
    def frame(self):
        return self.picture.frame

    def sync(self, frame):
        self.picture.sync(frame)
        self.placeholder.set_visible(frame is None)

    def position(self, x, y):
        return self.picture.position(x, y)


class DialButtonContent(Gtk.Box):
    def __init__(self):
        super().__init__(spacing=5, halign=Gtk.Align.CENTER)
        self.caption = Gtk.Label(ellipsize=3, max_width_chars=13)
        self.append(self.caption)
        self.path = None
        self.artwork = None

    def set_artwork(self, path, *, playing):
        if self.path != path:
            if self.artwork is not None:
                self.remove(self.artwork)
            self.path = path
            self.artwork = artwork_image(path, 26) if path else None
            if self.artwork is not None:
                self.artwork.set_can_target(False)
                self.prepend(self.artwork)
        self.set_playing(playing)

    def set_playing(self, playing):
        if isinstance(self.artwork, AnimatedImage):
            self.artwork.set_playing(playing)


class StatusOverlay(Gtk.Overlay):
    def __init__(self, content, *, size=20):
        super().__init__(child=content)
        self.size = size
        self.status = None
        self.badge = Gtk.Picture(halign=Gtk.Align.END, valign=Gtk.Align.START,
                                 margin_end=2, margin_top=2, can_target=False, visible=False)
        self.add_overlay(self.badge)

    def sync(self, status):
        if self.status is status:
            return
        self.status = status
        texture = None
        if status is not None:
            size = self.size
            image = status_badge(status, size)
            texture = Gdk.MemoryTexture.new(size, size, Gdk.MemoryFormat.R8G8B8A8,
                                            GLib.Bytes.new(image.tobytes()), size * 4)
        self.badge.set_paintable(texture)
        self.badge.set_visible(texture is not None)


class ControlPanel(Gtk.ApplicationWindow):
    controls_width = 920
    controls_height = 430

    def __init__(self, owner, runtime=None):
        super().__init__(application=owner.app, title="Streamlux Controls")
        self.add_css_class("streamlux")
        self.add_css_class("control-panel")
        self.owner = owner
        self.runtime = runtime
        self.context = None
        self.layout = None
        self.update_source = None
        self.artwork_source = None
        self.dismiss_source = None
        self.pointer_leave_source = None
        self.pointer_visited = False
        self.finder = None
        self.highlighted_control = None
        self.reveal_tick = None
        self.presentation = object()
        self.automatically_hidden = False
        self.x11 = None
        self.layered = False
        self.dock = None
        self.output_limit = None
        self.window_limit = None
        self.size_before_limit = None
        self.output_watch = None
        self.surface_watches = []
        self.buttons = {}
        self.infobar = None
        self.dial_feedback = {}
        self.dial_status = {}
        self.dial_routes = {}
        self.dial_turn_levels = {}
        self.feedback_presses = {}
        self.rendered = {}
        self.animated_keys = {}
        self.held = set()
        self.held_dials = set()
        self.countdown_presses = {}
        self.gestures = KeyGestures(
            lambda *args: owner.trigger(*args, deck=True, panel=self, device=self.view),
            plugin_event=lambda *args, **kwargs: owner.gesture_plugin(*args, panel=self, device=self.view, **kwargs),
            power_changed=owner.refresh_power_holds)
        self.connect("close-request", self.close_panel)
        self.pointer_motion = Gtk.EventControllerMotion()
        self.pointer_motion.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.pointer_motion.connect("notify::contains-pointer", self.pointer_crossed)
        self.add_controller(self.pointer_motion)

        header = self.panel_header = Gtk.HeaderBar()
        header.add_css_class("topbar")
        self.title_text = Gtk.Label(ellipsize=3, max_width_chars=32)
        header.set_title_widget(self.title_text)
        header.pack_start(self.button("Open editor", lambda: owner.edit_panel_profile(self), "document-edit-symbolic"))
        self.find_button = self.button("Find a key or dial", self.find_control, "system-search-symbolic")
        header.pack_start(self.find_button)
        self.options_button = Gtk.ToggleButton(icon_name="preferences-system-symbolic", tooltip_text="Display options")
        self.options_button.add_css_class("quiet")
        self.options_button.update_property([Gtk.AccessibleProperty.LABEL], ["Display options"])
        header.pack_end(self.options_button)
        self.set_titlebar(header)

        body = self.panel_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["panel-body"])
        self.set_child(body)
        options = self.panel_options = self.build_options()
        content = self.panel_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content.append(options)
        self.controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content.append(self.controls)
        self.scroller = Gtk.ScrolledWindow(child=content, propagate_natural_width=True, propagate_natural_height=True,
                                          max_content_width=self.controls_width, max_content_height=self.controls_height,
                                          vexpand=True)
        body.append(self.scroller)
        self.options_button.connect("toggled", self.toggle_display_options)
        footer = self.panel_footer = Gtk.Box(spacing=5)
        body.append(footer)
        self.pages = {}
        for action, text, icon in (("previous", "Previous page", "go-previous-symbolic"),
                                   ("back", "Parent page", "go-up-symbolic"),
                                   ("next", "Next page", "go-next-symbolic")):
            control = self.button(text, lambda action=action: owner.navigate(action, deck=True, device=self.view), icon)
            self.pages[action] = control
            footer.append(control)
        self.status = Gtk.Label(xalign=0, ellipsize=3, hexpand=True, max_width_chars=32, css_classes=["subtle"])
        footer.append(self.status)
        # A layer surface is not a normal decorated window.
        self.configure_focus()
        if self.x11 is not None or self.layered:
            self.dock = PanelDock(self, LayerShell if self.layered else None)
            options.append(self.dock.options)
        else:
            self.connect("realize", self.watch_standard_surface)
            self.connect("map", self.fit_standard_window)
            if self.get_surface() is not None:
                self.watch_standard_surface(self)
        if self.layered:
            header.set_show_title_buttons(False)
            header.remove(self.options_button)
            header.pack_end(self.button("Close controls", self.close, "window-close-symbolic"))
            header.pack_end(self.options_button)
            # Layer Shell hides the window decorations. Keep the toolbar in the content.
            self.set_titlebar(None)
            self.set_child(None)
            frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            frame.append(header)
            frame.append(body)
            self.set_child(frame)

    def watch_standard_surface(self, _window):
        for surface, handler in self.surface_watches:
            surface.disconnect(handler)
        surface = self.get_surface()
        self.surface_watches = [(surface, surface.connect(signal, self.fit_standard_window))
                                for signal in ("enter-monitor", "leave-monitor", "layout")]
        self.fit_standard_window()

    def fit_standard_window(self, *_):
        display, surface = self.get_display(), self.get_surface()
        if surface is None:
            return
        monitor = display.get_monitor_at_surface(surface) or display.get_monitors().get_item(0)
        watched = self.output_watch[0] if self.output_watch is not None else None
        if monitor != watched:
            if self.output_watch is not None:
                watched.disconnect(self.output_watch[1])
            self.output_watch = ((monitor, monitor.connect("notify::geometry", self.fit_standard_window))
                                 if monitor is not None else None)
        if monitor is not None:
            area = monitor.get_geometry()
            self.fit_output(area.width - MARGIN * 2, area.height - MARGIN * 2)

    def toggle_display_options(self, toggle):
        opened = toggle.get_active()
        self.panel_options.set_visible(opened)
        self.update_scroll_limits()
        if opened:
            toggle.grab_focus()
            for adjustment in (self.scroller.get_hadjustment(), self.scroller.get_vadjustment()):
                adjustment.set_value(adjustment.get_lower())

    def update_scroll_limits(self):
        horizontal, vertical = Gtk.Orientation.HORIZONTAL, Gtk.Orientation.VERTICAL
        width, height = self.output_limit or (self.controls_width, None)
        if self.output_limit is not None:
            padding = self.panel_body.get_style_context().get_padding()
            width = max(1, width - padding.left - padding.right)
            height -= padding.top + padding.bottom + self.panel_body.get_spacing()
            for widget in (self.panel_header, self.panel_footer):
                minimum = widget.measure(horizontal, -1)[0]
                height -= widget.measure(vertical, max(width, minimum))[1]
        options = self.panel_options
        max_width = self.controls_width
        max_height = self.controls_height
        if options.get_visible():
            minimum, natural, *_ = options.measure(horizontal, -1)
            max_width = max(max_width, natural)
            options_height = options.measure(vertical, max(minimum, min(width, max_width)))[1]
            max_height += options_height + self.panel_content.get_spacing()
        viewport_width = min(width, max_width)
        viewport_height = max_height if height is None else max(1, min(height, max_height))
        if viewport_width != self.scroller.get_max_content_width():
            self.scroller.set_max_content_width(viewport_width)
        if viewport_height != self.scroller.get_max_content_height():
            self.scroller.set_max_content_height(viewport_height)

    def fit_output(self, width, height):
        if width <= 0 or height <= 0:
            return
        limit = (width, height)
        changed = limit != self.output_limit
        self.output_limit = limit
        if changed:
            self.update_scroll_limits()
        if not self.get_mapped() or self.is_maximized():
            return
        new_window_limit = self.window_limit != limit
        self.window_limit = limit
        size = (self.get_width(), self.get_height())
        oversized = any(current > maximum for current, maximum in zip(size, limit, strict=True))
        if oversized and self.size_before_limit is None:
            self.size_before_limit = size
        if self.size_before_limit is not None and (oversized or new_window_limit):
            requested = tuple(min(normal, maximum) for normal, maximum in zip(self.size_before_limit, limit, strict=True))
            if self.get_default_size() != requested:
                self.set_default_size(*requested)
            if requested == self.size_before_limit:
                self.size_before_limit = None

    @property
    def view(self):
        return self.runtime or self.owner.deck_view

    @property
    def settings(self):
        if self.runtime is not None:
            return self.owner.workspace.virtual_panels[self.runtime.panel_id].settings
        return self.owner.workspace

    @property
    def current_context(self):
        return self.owner.panel_view_context(self)

    @staticmethod
    def button(text, activate, icon=None):
        control = Gtk.Button(icon_name=icon) if icon else Gtk.Button(label=text)
        control.add_css_class("quiet")
        control.set_tooltip_text(text)
        control.update_property([Gtk.AccessibleProperty.LABEL], [text])
        control.connect("clicked", lambda _: activate())
        return control

    def build_options(self):
        options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, visible=False)
        self.hide_empty = Gtk.CheckButton(label="Hide unassigned keys")
        self.hide_empty.connect("toggled", lambda control: self.change_display("panel_hide_empty_keys", control.get_active()))
        options.append(self.hide_empty)
        self.hide_after_action = Gtk.CheckButton(label="Hide after running an action")
        self.hide_after_action.connect("toggled", self.change_hide_after_action)
        options.append(self.hide_after_action)
        self.hide_on_leave = Gtk.CheckButton(label="Hide when the pointer leaves")
        self.hide_on_leave.connect("toggled", self.change_hide_on_leave)
        options.append(self.hide_on_leave)
        sizes = Gtk.Box(spacing=8)
        sizes.append(Gtk.Label(label="Key size"))
        self.key_sizes = {}
        for size in PANEL_KEY_SIZES:
            control = Gtk.CheckButton(label=size.capitalize())
            if self.key_sizes:
                control.set_group(self.key_sizes[PANEL_KEY_SIZES[0]])
            control.connect("toggled", self.change_key_size, size)
            self.key_sizes[size] = control
            sizes.append(control)
        options.append(sizes)
        self.appearance = PanelAppearance(self)
        options.append(self.appearance)
        return options

    def change_key_size(self, control, size):
        if control.get_active():
            self.change_display("panel_key_size", size)

    def change_hide_after_action(self, control):
        enabled = control.get_active()
        if not enabled:
            self.cancel_action_dismissal()
        self.change_display("panel_hide_after_action", enabled)

    def change_hide_on_leave(self, control):
        enabled = control.get_active()
        if not enabled:
            self.cancel_pointer_leave()
        elif self.get_mapped() and self.pointer_motion.contains_pointer():
            self.pointer_visited = True
        self.change_display("panel_hide_on_leave", enabled)

    def change_display(self, setting, value):
        settings = self.settings
        if getattr(settings, setting) == value:
            return
        setattr(settings, setting, value)
        self.owner.save()
        self.queue_sync()

    def configure_focus(self):
        backend = type(self.get_display()).__name__.casefold()
        if "x11" in backend:
            try:
                gi.require_version("GdkX11", "4.0")
                from gi.repository import GdkX11

                self.realize()
                self.get_display().sync()
                GdkX11.X11Surface.set_user_time(self.get_surface(), 0)
                self.xid = GdkX11.X11Surface.get_xid(self.get_surface())
                if not self.xid:
                    return
                session = X11Session(self.get_display().get_name())
                try:
                    session.prevent_input_focus(self.xid)
                except (OSError, AttributeError):
                    session.close()
                    raise
                self.x11 = session
                self.connect_after("map", self.apply_focus_hints)
            except (OSError, ImportError, ValueError, AttributeError):
                pass
        elif "wayland" in backend and LayerShell is not None and LayerShell.is_supported():
            LayerShell.init_for_window(self)
            LayerShell.set_layer(self, LayerShell.Layer.TOP)
            LayerShell.set_keyboard_mode(self, LayerShell.KeyboardMode.NONE)
            self.layered = True

    def apply_focus_hints(self, _window):
        # GTK writes its own WM hints while mapping a toplevel.
        if self.x11 is not None:
            try:
                self.get_display().sync()
                self.x11.prevent_input_focus(self.xid)
                self.x11.send(self.xid, "_NET_WM_STATE", 1, self.x11.atom("_NET_WM_STATE_ABOVE"), 0, 1, 0)
                self.x11.flush()
            except OSError:
                self.x11.close()
                self.x11 = None

    def show_controls(self):
        if not self.get_visible():
            self.automatically_hidden = False
            if self.update_source is not None:
                GLib.source_remove(self.update_source)
            self.sync()
            if self.dock is not None and self.dock.prepare_show(self.present_controls):
                return
        self.present_controls()

    @property
    def opening(self):
        return self.dock is not None and self.dock.pending_show is not None

    def present_controls(self):
        if self.x11 is not None and not self.get_visible():
            # A prior click can leave a nonzero timestamp on the reusable surface.
            self.get_surface().set_user_time(0)
            self.get_display().sync()
        if self.x11 is not None or self.layered:
            self.set_visible(True)
        else:
            self.present()
        self.schedule_artwork()
        self.owner.sync_deck_controls()

    def hide_controls(self, *, automatic=False):
        self.close_finder()
        self.clear_control_highlight()
        self.cancel_dismissal()
        if self.dock is not None:
            self.dock.reset_pointer()
        self.automatically_hidden = automatic
        self.cancel_inputs()
        self.stop_artwork()
        if self.update_source is not None:
            GLib.source_remove(self.update_source)
            self.update_source = None
        self.set_visible(False)

    def after_action(self, binding):
        workspace = self.owner.workspace
        if (not self.settings.panel_hide_after_action or not can_exit_folder(binding.kind)
                or binding.kind in {"audio_mixer", "switch_profile", "toggle_panel", "tutorial"}):
            return None
        presentation = self.presentation

        def dismiss():
            if (self.presentation is presentation and self.owner.workspace is workspace and self.get_visible()
                    and self.settings.panel_hide_after_action and self.dismiss_source is None):
                self.dismiss_source = GLib.timeout_add(75, self.dismiss_when_ready)

        return dismiss

    def pointer_crossed(self, motion, _property):
        if not self.get_mapped():
            return
        if motion.contains_pointer():
            self.pointer_visited = True
            self.cancel_pointer_leave()
        elif (self.pointer_visited and self.pointer_leave_source is None
                and self.finder is None and self.settings.panel_hide_on_leave and not self.options_button.get_active()):
            self.pointer_leave_source = GLib.timeout_add(POINTER_LEAVE_MS, self.dismiss_when_ready, True)

    def dismiss_when_ready(self, pointer_left=False):
        owner = self.owner
        enabled = (self.settings.panel_hide_on_leave and not self.pointer_motion.contains_pointer()
                   and self.finder is None and not self.options_button.get_active()
                   if pointer_left else self.settings.panel_hide_after_action)
        allowed = (enabled and owner.has_control_panel(self) and self.get_visible()
                   and not (owner.input_paused or owner.app.exiting))
        if allowed and (self.held or self.held_dials or self.feedback_presses or self.gestures.pending
                        or owner.panel_input_pending(self)):
            return GLib.SOURCE_CONTINUE
        if pointer_left:
            self.pointer_leave_source = None
        else:
            self.dismiss_source = None
        if allowed:
            owner.hide_control_panel(self, automatic=True)
        return GLib.SOURCE_REMOVE

    def cancel_action_dismissal(self):
        self.presentation = object()
        if self.dismiss_source is not None:
            GLib.source_remove(self.dismiss_source)
            self.dismiss_source = None

    def cancel_pointer_leave(self):
        if self.pointer_leave_source is not None:
            GLib.source_remove(self.pointer_leave_source)
            self.pointer_leave_source = None

    def cancel_dismissal(self):
        self.cancel_action_dismissal()
        self.reset_pointer_leave()

    def reset_pointer_leave(self):
        self.cancel_pointer_leave()
        self.pointer_visited = False

    def target_focused(self):
        if not self.get_visible() or any(window.is_active() for window in Gtk.Window.list_toplevels()):
            return False
        return self.layered or (self.x11 is not None and self.x11.input_focus() not in {0, 1, self.x11.root})

    def require_target(self):
        if self.x11 is None and not self.layered:
            raise ValueError("This desktop cannot keep another app focused while you use the control window")
        if not self.target_focused():
            raise ValueError("Focus the destination app before using this control")

    def report(self, message, error):
        self.status.set_text(message)
        self.status.set_tooltip_text(message)
        if error:
            self.status.add_css_class("error")
        else:
            self.status.remove_css_class("error")

    def find_control(self):
        if self.finder is not None:
            self.finder.present()
            return
        profile, page = self.owner.deck_position(self.view)
        controls = assigned_controls(profile, page, self.current_context[2], self.owner.plugins, self.view.sdk_id)
        dialog = self.finder = PanelFinder(self, controls, LayerShell if self.layered else None)
        self.reset_pointer_leave()

        def choose(index):
            if self.finder is dialog and index < len(dialog.matches):
                result = dialog.matches[index]
                self.close_finder()
                self.reveal_found_control(profile, result)

        dialog.results.connect("activate", lambda _, index: choose(index))
        dialog.search.connect("activate", lambda _: choose(dialog.selection.get_selected()))
        dialog.connect("close-request", lambda *_: self.close_finder())
        dialog.present()
        dialog.search.grab_focus()

    def close_finder(self):
        if self.finder is not None:
            dialog, self.finder = self.finder, None
            dialog.destroy()
        return True

    def reveal_found_control(self, profile, location):
        current, page = self.owner.deck_position(self.view)
        if current is not profile or all(candidate.id != location.page_id for candidate in profile.pages):
            self.report("The profile changed. Open the finder again.", True)
            return
        if location.page_id != page.id:
            self.owner.navigate("page", location.page_id, deck=True, device=self.view)
        self.options_button.set_active(False)
        if self.update_source is not None:
            GLib.source_remove(self.update_source)
        self.sync()
        control = self.buttons.get(location.button)
        if control is None or not control.get_visible():
            self.report("This control is unavailable on the panel.", True)
            return
        self.find_button.grab_focus()
        self.clear_control_highlight()
        self.highlighted_control = control
        control.add_css_class("located-control")
        after_layout = False

        def reveal_after_layout(*_):
            nonlocal after_layout
            if not after_layout:
                # GTK runs tick callbacks before the frame's layout.
                after_layout = True
                return GLib.SOURCE_CONTINUE
            return self.scroll_to_control()

        self.reveal_tick = self.add_tick_callback(reveal_after_layout)

    def scroll_to_control(self):
        control = self.highlighted_control
        valid, bounds = control.compute_bounds(self.panel_content)
        if not valid or not control.get_mapped() or control.get_width() <= 0 or control.get_height() <= 0:
            return GLib.SOURCE_CONTINUE
        for adjustment, start, span in (
                (self.scroller.get_hadjustment(), bounds.get_x(), bounds.get_width()),
                (self.scroller.get_vadjustment(), bounds.get_y(), bounds.get_height())):
            current, viewport = adjustment.get_value(), adjustment.get_page_size()
            if viewport <= 0:
                return GLib.SOURCE_CONTINUE
            if start < current or start + span > current + viewport:
                adjustment.set_value(start + (span - viewport) / 2)
        self.reveal_tick = None
        return GLib.SOURCE_REMOVE

    def clear_control_highlight(self):
        if self.reveal_tick is not None:
            self.remove_tick_callback(self.reveal_tick)
            self.reveal_tick = None
        if self.highlighted_control is not None:
            self.highlighted_control.remove_css_class("located-control")
            self.highlighted_control = None

    def tap(self, group, index, mode="press", value=1):
        self.owner.on_panel_input(self, group, index, mode, value)
        if mode == "press":
            self.owner.on_panel_input(self, group, index, mode, False)

    def scroll_dial(self, _controller, _dx, dy, index):
        ticks = -int(dy)
        if not ticks:
            return False
        mode = "cw" if ticks > 0 else "ccw"
        profile, page = self.owner.deck_position(self.view)
        source = self.owner.deck_controls(self.view, profile, page)
        stack = source.dial_stacks.get(str(index))
        if stack and stack.wheel:
            scrolls = len(stack.layers) > 1
        else:
            encoder = self.owner.plugins.is_active_encoder(
                f"{index}:press", source.dial_binding(index, "press"), view=self.view.sdk_id)
            scrolls = wheel_turn_kind(source.dial_binding(index, mode), encoder=encoder) is not None
        return scrolls and self.owner.on_panel_input(self, "dials", index, "turn", ticks)

    def build_controls(self, layout):
        self.clear_control_highlight()
        while child := self.controls.get_first_child():
            self.controls.remove(child)
        self.buttons.clear()
        self.rendered.clear()
        self.infobar = None
        self.dial_feedback.clear()
        self.dial_status.clear()
        self.dial_routes.clear()
        self.dial_turn_levels.clear()
        grid = Gtk.Grid(row_spacing=6, column_spacing=6, row_homogeneous=True, column_homogeneous=True)
        grid.set_halign(Gtk.Align.CENTER)
        self.controls.append(grid)
        self.empty_keys = Gtk.Label(label="No assigned keys on this page", css_classes=["subtle"], visible=False)
        self.controls.append(self.empty_keys)
        for row in range(layout.rows):
            for col in range(layout.columns):
                index = row * layout.columns + col
                name = layout.pedal_label(col, row) or f"Key {index + 1}"
                control = self.button(name, lambda index=index: self.tap("keys", index))
                control.add_css_class("panel-key")
                control.set_halign(Gtk.Align.CENTER)
                control.set_valign(Gtk.Align.CENTER)
                control.set_child(Gtk.Image(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER))
                gesture = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
                gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
                gesture.connect("pressed", self.key_pressed, index)
                gesture.connect("released", self.key_released, index)
                gesture.connect("cancel", lambda *_: self.cancel_inputs())
                control.add_controller(gesture)
                self.buttons[("keys", index)] = control
                grid.attach(control, col, row, 1, 1)
        if layout.infobar:
            row = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
            self.controls.append(row)
            self.infobar = InfobarPicture()
            for index, icon in enumerate(("go-previous-symbolic", "go-next-symbolic")):
                touch = self.button("Touch Point", lambda index=index: self.touch_point(index), icon)
                self.buttons[("touch_point", index)] = touch
                row.append(touch)
                if index == 0:
                    row.append(self.infobar)
        if layout.dials:
            strip = Gtk.Box(spacing=8, homogeneous=True, css_classes=["panel-dials"])
            self.controls.append(strip)
            for i in range(layout.dials):
                column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, valign=Gtk.Align.END)
                overlay = StatusOverlay(column)
                overlay.set_valign(Gtk.Align.END)
                strip.append(overlay)
                self.dial_status[i] = overlay
                preview = DialStripPreview()
                feedback = self.button(f"Tap touch strip above dial {i + 1}",
                                       lambda i=i: self.dial_touch(i, (100, 50)))
                feedback.set_child(preview)
                feedback.set_visible(False)
                gesture = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
                gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
                gesture.connect("pressed", self.feedback_pressed, i)
                gesture.connect("released", self.feedback_released, i)
                gesture.connect("cancel", lambda *_args, i=i: self.feedback_presses.pop(i, None))
                preview.add_controller(gesture)
                column.append(feedback)
                self.dial_feedback[i] = (feedback, preview)
                dial = Gtk.Box(spacing=3, hexpand=True)
                wheel = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL
                                                       | Gtk.EventControllerScrollFlags.DISCRETE)
                wheel.connect("scroll", self.scroll_dial, i)
                dial.add_controller(wheel)
                left = self.button(f"Turn dial {i + 1} left",
                                   lambda i=i: self.tap("dials", i, "turn", -1), "go-previous-symbolic")
                middle = self.button(f"Press dial {i + 1}", lambda i=i: self.tap("dials", i))
                middle.set_hexpand(True)
                middle.set_child(DialButtonContent())
                gesture = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
                gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
                gesture.connect("pressed", self.dial_pressed, i)
                gesture.connect("released", self.dial_released, i)
                gesture.connect("cancel", lambda *_: self.cancel_inputs())
                dial.add_controller(gesture)
                right = self.button(f"Turn dial {i + 1} right",
                                    lambda i=i: self.tap("dials", i, "turn", 1), "go-next-symbolic")
                for mode, turn in (("ccw", left), ("cw", right)):
                    face = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, halign=Gtk.Align.CENTER)
                    face.append(Gtk.Image(icon_name=turn.get_icon_name()))
                    level = Gtk.Label(ellipsize=3, max_width_chars=8, visible=False)
                    face.append(level)
                    turn.set_child(face)
                    self.dial_turn_levels[(mode, i)] = level
                for control in (left, middle, right):
                    dial.append(control)
                column.append(dial)
                route = self.button("Switch dial layer", lambda i=i: self.tap("dials", i, "layer"))
                route.set_visible(False)
                column.append(route)
                self.dial_routes[i] = route
                self.buttons[("dials", i)] = middle
                self.buttons[("ccw", i)] = left
                self.buttons[("cw", i)] = right

    def touch_point(self, index):
        if self.get_visible() and self.context == self.current_context:
            self.owner.activate_touch_point(index, device=self.view if self.runtime is not None else None)

    def dial_touch(self, index, position, *, hold=False):
        if self.get_visible() and self.context == self.current_context:
            self.owner.panel_dial_touch(self, index, position, hold=hold)

    def feedback_pressed(self, gesture, _count, _x, _y, index):
        if self.context != self.current_context:
            return
        binding = self.owner.deck_dial_binding(index, "press", device=self.view)
        self.feedback_presses[index] = (self.context, binding, self.owner.countdowns.clock())
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def feedback_released(self, _gesture, _count, x, y, index):
        press = self.feedback_presses.pop(index, None)
        if press and press[0] == self.context and press[1] is self.owner.deck_dial_binding(index, "press", device=self.view):
            _, preview = self.dial_feedback[index]
            if position := preview.position(x, y):
                self.dial_touch(index, position, hold=self.owner.countdowns.clock() - press[2] >= HOLD_MS / 1000)

    def key_pressed(self, gesture, _count, _x, _y, index):
        if self.context != self.current_context:
            return
        profile, page = self.owner.deck_position(self.view)
        binding = profile.key_binding(page, self.layout.key_address_at(index))
        if binding and (binding.kind in {"key_gestures", "countdown", "ha_room", *SYSTEM_HOLD_ACTIONS}
                        or binding.kind == "app" and hold_to_close(binding.settings)):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.held.add(index)
            self.owner.on_panel_input(self, "keys", index, "press", True)

    def key_released(self, gesture, _count, x, y, index):
        if index in self.held:
            self.held.remove(index)
            address = self.layout.key_address_at(index)
            if address in self.gestures.power_holds():
                widget = gesture.get_widget()
                if not (0 <= x < widget.get_width() and 0 <= y < widget.get_height()):
                    self.gestures.cancel_key(address)
                    return
            self.owner.on_panel_input(self, "keys", index, "press", False)

    def dial_pressed(self, gesture, _count, x, y, index):
        if self.context != self.current_context:
            return
        middle = self.buttons["dials", index]
        target = gesture.get_widget().pick(x, y, Gtk.PickFlags.DEFAULT)
        if target is None or (target is not middle and not target.is_ancestor(middle)):
            return
        profile, page = self.owner.deck_position(self.view)
        source = self.owner.deck_controls(self.view, profile, page)
        stack = source.dial_stacks.get(str(index))
        if stack is not None:
            if stack.wheel or stack.routed:
                return
        elif not (has_native_dial_hold(source.dial_binding(index, "press"))
                  or self.owner.plugins.is_active_encoder(f"{index}:press", source.dial_binding(index, "press"),
                                                       view=self.view.sdk_id)
                  or any(is_elgato_brightness_turn(source.dial_binding(index, mode)) for mode in ("cw", "ccw"))):
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if self.owner.on_panel_input(self, "dials", index, "press", True):
            self.held_dials.add(index)

    def dial_released(self, _gesture, _count, _x, _y, index):
        if index in self.held_dials:
            self.held_dials.remove(index)
            self.owner.on_panel_input(self, "dials", index, "press", False)

    def cancel_inputs(self):
        self.feedback_presses.clear()
        self.gestures.cancel()
        self.owner.plugins.release_input_source(self)
        self.countdown_presses.clear()
        self.held.clear()
        self.held_dials.clear()

    def queue_sync(self):
        if self.update_source is None:
            self.update_source = GLib.idle_add(self.sync)

    def sync(self):
        self.update_source = None
        owner = self.owner
        view = self.view
        profile, page = owner.deck_position(view)
        controls = owner.deck_controls(view, profile, page)
        context = self.current_context
        layout = context[2]
        if context != self.context:
            self.clear_control_highlight()
            self.cancel_inputs()
            self.context = context
        if layout != self.layout:
            self.layout = layout
            self.build_controls(layout)
        settings = self.settings
        self.hide_empty.set_active(settings.panel_hide_empty_keys)
        self.hide_after_action.set_active(settings.panel_hide_after_action)
        self.hide_on_leave.set_active(settings.panel_hide_on_leave)
        self.key_sizes[settings.panel_key_size].set_active(True)
        self.appearance.sync(settings)
        if self.dock is not None:
            self.dock.sync()
        name = owner.workspace.virtual_panels[view.panel_id].name if view.panel_id else profile.name
        if view.panel_id:
            title = f"{name} · Streamlux Controls"
            if self.get_title() != title:
                self.set_title(title)
        self.title_text.set_text(f"{name} · {page.name}")
        siblings = sibling_pages(profile, page)
        position = siblings.index(page)
        self.pages["previous"].set_sensitive(position > 0)
        self.pages["next"].set_sensitive(position + 1 < len(siblings))
        root_override = owner.plugin_profile(view) is not None and not page.parent
        self.pages["back"].set_sensitive(view.mixer is not None or bool(page.parent) or root_override)
        if view.mixer is not None:
            back_label = "Exit application mixer"
        else:
            back_label = "Return to previous profile" if root_override else "Parent page"
        self.pages["back"].set_tooltip_text(back_label)
        self.pages["back"].update_property([Gtk.AccessibleProperty.LABEL], [back_label])
        for control in self.pages.values():
            control.set_visible(self.infobar is None)
        now = clocks.clock_now()
        if self.infobar is not None:
            reading = owner.deck_infobar(now, device=view)
            self.infobar.sync(reading)
            for index, action in enumerate((reading.left, reading.right)):
                touch = self.buttons[("touch_point", index)]
                label_text = (back_label if action == "back" else "Previous page" if index == 0 else "Next page")
                touch.set_icon_name("go-up-symbolic" if action == "back" else
                                    "go-previous-symbolic" if index == 0 else "go-next-symbolic")
                touch.set_tooltip_text(label_text)
                touch.update_property([Gtk.AccessibleProperty.LABEL], [label_text])
                touch.set_sensitive(bool(action))
        self.paint_keys(controls, now)
        rack = view.mixer
        standalone_mixer = isinstance(rack, ApplicationMixer)
        for index in range(layout.dials):
            mixer_dials = view.mixer_dials if view.mixer_dials is not None and index in view.mixer_dials.slots else None
            mixer = standalone_mixer or mixer_dials is not None
            room = view.room_dials if view.room_dials is not None and index in view.room_dials.slots else None
            claude = view.claude_dials if view.claude_dials is not None and index in view.claude_dials.slots else None
            media_strip = owner.media_strip_for(view, index)
            address = f"{index}:press"
            binding = controls.dial_binding(index, "press")
            descriptions = owner.plugins.dial_trigger_descriptions(address, binding, view=view.sdk_id)
            encoder = owner.plugins.is_active_encoder(address, binding, view=view.sdk_id)
            status = owner.plugins.dial_status(controls, index, view=view.sdk_id)
            self.dial_status[index].sync(status)
            self.update_dial(index, controls, descriptions, status, encoder=encoder)
            feedback, preview = self.dial_feedback[index]
            frame = owner.dial_feedback(controls, index, device=view)
            preview.sync(frame)
            tap = controls.dial_strip_action(index)
            touch = format_trigger_descriptions(descriptions, ("touch", "longTouch"))
            name = f"Touch strip above dial {index + 1}"
            description = f"{name}\n{touch}" if touch else f"Tap {name.lower()}"
            if encoder or frame is not None:
                if feedback.get_child() is not preview:
                    feedback.set_child(preview)
                if room is not None:
                    description = room.room or "Home Assistant"
                    if binding is not None:
                        name, detail = owner.home_assistant.state_text(binding.value)
                        title = binding.title if binding.title and binding.title != binding.value else name
                        description += f"\n{title} · {detail}\nTap to toggle"
                        if has_native_dial_hold(binding):
                            description += " · Hold for full brightness"
                    elif room.status:
                        description += f"\n{room.status}"
                    if room.pages > 1:
                        description += f"\nRoom page {room.position + 1} of {room.pages} · Tap the bottom bar to browse"
                elif mixer:
                    description = "No app on this dial"
                    if reading := audio_reading(binding, owner.audio_monitor.readings):
                        operation = "Unmute" if reading.text == "Muted" else "Mute"
                        description = f"{audio_title(binding)} · {reading.summary}\nTap to {operation.lower()}"
                        if has_native_dial_hold(binding):
                            description += " · Hold to toggle solo"
                    if mixer_dials is not None and mixer_dials.pages > 1:
                        description += f"\nMixer page {mixer_dials.position + 1} of {mixer_dials.pages} · Tap the bottom bar to browse"
                    elif standalone_mixer and len(siblings) > 1:
                        description += f"\nMixer page {position + 1} of {len(siblings)}"
                elif frame is not None and not encoder and binding is not None:
                    caption = ACTIONS[binding.kind][0]
                    if (binding.kind == "media_restart" and media_strip is not None and media_strip.scrub is not None
                            and media_strip.scrub[0] == owner.media.track_identity(binding)):
                        caption = "Commit seek preview"
                    description = f"Tap {name.lower()} · {caption}"
                    if media_strip is not None:
                        labels = media_strip.labels(owner.media)
                        offset = media_strip.slots.index(index) if media_strip.slots else index
                        if offset < len(labels):
                            description += f"\n{labels[offset]}"
                    if binding.kind in ENTITY_STATE_ACTIONS:
                        name, detail = owner.home_assistant.state_text(binding.value)
                        description += f"\n{binding.title or name} · {detail}"
                    if session := owner.claude_binding_session(binding):
                        description += f"\n{session.title} · {session.status.value}"
                        if session.question:
                            description += f"\n{session.question}"
                    if has_native_dial_hold(binding):
                        description += " · Hold for full brightness"
                elif claude is not None:
                    description = "No running Claude Code session on this dial"
                if claude is not None and claude.pages > 1:
                    description += f"\nSession page {claude.position + 1} of {claude.pages} · Tap the bottom bar to browse"
            elif tap is not None:
                operation = ACTIONS[tap.kind][0]
                label = "Tap strip"
                if tap.kind == "mute" or (
                        tap.kind in {"audio_app", "audio_device"} and tap.settings.get("audio_operation") == "toggle"):
                    reading = audio_reading(tap, owner.audio_monitor.readings)
                    operation = "Unmute" if reading.text == "Muted" else "Mute"
                    label = operation
                if feedback.get_label() != label:
                    feedback.set_label(label)
                if not touch:
                    description = f"Tap {name.lower()} · {operation}"
            if status is not None:
                description += f"\n{status.value}"
            if feedback.get_tooltip_text() != description:
                feedback.set_tooltip_text(description)
                feedback.update_property([Gtk.AccessibleProperty.LABEL], [description])
            feedback.set_sensitive(binding is not None or not mixer and room is None and claude is None
                                   or mixer_dials is not None and mixer_dials.pages > 1
                                   or room is not None and room.pages > 1
                                   or claude is not None and claude.pages > 1)
            feedback.set_visible(encoder or frame is not None or tap is not None)
        self.schedule_artwork()
        return GLib.SOURCE_REMOVE

    def paint_keys(self, controls, now, *, animated_only=False):
        animation = AnimationSample()
        keys = {}
        settings = self.settings
        offset = {"small": -16, "standard": 0, "large": 20}[settings.panel_key_size]
        view = self.view.sdk_id
        size = (54 if self.layout.columns > 5 else 66) + offset
        power_holds = self.gestures.power_holds()
        visible_keys = False
        indices = sorted(self.animated_keys) if animated_only else range(self.layout.rows * self.layout.columns)
        for index in indices:
            if animated_only and self.animated_keys[index] > animation.elapsed:
                keys[index] = self.animated_keys[index]
                continue
            address = self.layout.key_address_at(index)
            binding = controls.keys.get(address)
            display = self.owner.display_key(address, binding, view=view) if binding else None
            control = self.buttons[("keys", index)]
            enabled = display is not None and display.kind != "empty"
            if not animated_only:
                visible = enabled or not settings.panel_hide_empty_keys
                control.set_visible(visible)
                visible_keys |= visible
                if not visible:
                    control.set_sensitive(False)
                    self.rendered.pop(index, None)
                    continue
            animation.deadline = None
            self.paint_button(index, display, now, size, self.owner.key_status(address, binding, device=self.view),
                              animation, power_hold=power_holds.get(address))
            if animation.deadline is not None:
                keys[index] = animation.deadline
        self.animated_keys = keys
        if not animated_only:
            self.empty_keys.set_visible(not visible_keys and not (self.layout.dials or self.layout.infobar))

    def stop_artwork(self):
        if self.artwork_source is not None:
            GLib.source_remove(self.artwork_source)
            self.artwork_source = None

    def pause_artwork(self):
        self.stop_artwork()
        for (group, _), button in self.buttons.items():
            if group == "dials":
                button.get_child().set_playing(False)

    def can_animate(self):
        return self.get_visible() and not (self.owner.input_paused or self.owner.app.exiting)

    def schedule_artwork(self):
        self.stop_artwork()
        if self.animated_keys and self.can_animate():
            delay = max(1, min(self.animated_keys.values()) - elapsed_ms())
            self.artwork_source = GLib.timeout_add(delay, self.refresh_artwork)

    def refresh_artwork(self):
        self.artwork_source = None
        if not self.can_animate():
            return GLib.SOURCE_REMOVE
        if self.context == self.current_context:
            profile, page = self.owner.deck_position(self.view)
            self.paint_keys(profile.visible_page(page), clocks.clock_now(), animated_only=True)
            self.schedule_artwork()
        else:
            self.queue_sync()
        return GLib.SOURCE_REMOVE

    def paint_button(self, index, binding, now, size, status, animation, *, power_hold=None):
        control = self.buttons[("keys", index)]
        timer = self.owner.countdown_frames.get(id(binding))
        audio = audio_reading(binding, self.owner.audio_monitor.readings)
        viewers = self.owner.twitch.binding_reading(binding)
        telemetry = self.owner.system_monitor.binding_reading(binding)
        face = binding.steps[switch_next(binding)] if binding and binding.kind in SWITCH_FACE_KINDS else binding
        title = (switch_face_title(face) if face is not binding else
                 (binding.title or ACTIONS[binding.kind][0]) if binding else "Unassigned")
        if binding and binding.kind in SYSTEM_HOLD_ACTIONS:
            detail = power_hold.label if power_hold else "Hold to confirm"
            title = f"{title} · {detail}"
        if audio:
            step = mixer_step_key(binding)
            operation = {"−": "Lower ", "+": "Raise "}.get(step, "")
            title = f"{operation}{audio_key_title(binding)} · {audio.summary}"
        if viewers:
            title = f"{title} · {viewers.text}"
            if viewers.detail:
                title += f" · {viewers.detail}"
        if telemetry:
            title = f"{title} · {telemetry.summary}"
        enabled = binding is not None and binding.kind != "empty"
        image = paint_key((96, 96), binding, self.owner.store.images, now, timer=timer, audio=audio, viewers=viewers,
                          telemetry=telemetry, animation=animation, live_artwork=self.owner.key_artwork(binding),
                          power_hold=power_hold)
        if status is not None:
            paint_status(image, status)
            title = f"{title} · {status.value}"
        signature = (title, enabled, image.tobytes(), size)
        if self.rendered.get(index) == signature:
            return
        self.rendered[index] = signature
        control.set_sensitive(enabled)
        row, col = divmod(index, self.layout.columns)
        control_name = self.layout.pedal_label(col, row) or f"Key {index + 1}"
        name = f"{control_name} · {title}"
        if control.get_tooltip_text() != name:
            control.set_tooltip_text(name)
            control.update_property([Gtk.AccessibleProperty.LABEL], [name])
        scaled = image.resize((size, size), Image.Resampling.LANCZOS)
        texture = Gdk.MemoryTexture.new(size, size, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(scaled.tobytes()), size * 3)
        picture = control.get_child()
        picture.set_pixel_size(size)
        picture.set_from_paintable(texture)

    def update_dial(self, index, page, descriptions, result=None, *, encoder):
        stack = page.dial_stacks.get(str(index))
        wheel = bool(stack and stack.wheel)
        wheel_moves = wheel and len(stack.layers) > 1
        bindings = {mode: self.owner.plugins.display("dials", f"{index}:{mode}", binding, view=self.view.sdk_id)
                    for mode in DIAL_MODES if (binding := page.dial_binding(index, mode)) is not None}
        press = bindings.get("press")
        turns = [binding for mode in ("cw", "ccw")
                 if (binding := bindings.get(mode)) and binding.kind != "empty"]
        brightness_level = self.owner.deck_brightness(self.view) if turns and all(
            turn.kind == "brightness" for turn in turns) else None
        fine_brightness = any(is_elgato_brightness_turn(turn) for turn in turns)
        if stack and (stack.wheel or stack.routed):
            fine_brightness = False
        slots = independent_dial_actions(bindings, stack)
        binding = next((b for b in bindings.values() if b and b.kind != "empty"), None)
        face = dial_artwork_face(binding, wheel=wheel)
        name = binding.title or ACTIONS[binding.kind][0] if binding else f"Dial {index + 1}"
        if face is not None and face is not binding:
            name = switch_face_title(face)
        readings = self.owner.audio_monitor.readings
        audio = audio_reading(dial_audio_binding(bindings.values()), readings)
        press_audio = audio_reading(press, readings) if audio is None else None
        middle = self.buttons[("dials", index)]
        mixer = self.view.mixer is not None
        middle.set_size_request(70 if mixer else -1, 56 if audio and binding.show_title and not mixer else -1)
        content = middle.get_child()
        path = None
        if face and face.image and not audio and face.kind not in {"clock", "countdown"}:
            candidate = self.owner.store.images / str(face.image)
            if candidate.is_file():
                path = candidate
        content.set_artwork(path, playing=not (self.owner.input_paused or self.owner.app.exiting))
        dial_label = content.caption
        show_caption = path is None or face.show_title
        if audio:
            name = audio_title(binding)
            if mixer:
                # The matching key already shows the application, volume, and mute state.
                caption = "Unmute" if audio.text == "Muted" else "Mute"
            else:
                caption = f"{audio.lines}\n{name}" if binding.show_title else audio.lines
            dial_label.set_css_classes(["audio-level", audio.color])
            name = f"{name} · {audio.summary}"
        elif press_audio:
            caption = f"{name}\n{press_audio.text}" if press.show_title else press_audio.text
            dial_label.set_css_classes(["audio-level", press_audio.color])
        elif brightness_level is not None:
            caption = f"{brightness_level}%\n{name}" if show_caption else f"{brightness_level}%"
            dial_label.set_css_classes([])
        else:
            caption = name
            dial_label.set_css_classes([])
        layer = f"Layer {stack.layer_position}" if stack and stack.layer_position else ""
        position = f"Action {stack.selected + 1} of {len(stack.layers)}" if wheel_moves else layer
        if position:
            caption = f"{caption}\n{position}" if show_caption or press_audio else position
        dial_label.set_label(caption)
        dial_label.set_visible(show_caption or bool(layer) or bool(press_audio) or brightness_level is not None)
        rotates_layers = stack and not stack.wheel and not stack.routed
        press_assigned = bool(press and press.kind != "empty")
        middle.set_sensitive(press_assigned or bool(rotates_layers) or fine_brightness)
        press_effect = "Next layer" if rotates_layers else descriptions.get("push", name)
        if not rotates_layers and (action := slots.get("press")):
            press_effect = dial_trigger_label(action, "press")
        if wheel and press_assigned:
            press_effect = f"Run {name}"
        if fine_brightness and not (press_assigned or rotates_layers):
            press_name = f"Brightness dial {index + 1}"
        else:
            press_name = f"Press dial {index + 1} · {press_effect}"
        if brightness_level is not None:
            press_name += f" · {brightness_level}%"
        if press_audio and not rotates_layers:
            press_name += f" · {press_audio.summary}"
        if position:
            press_name += f" · {position}"
        if result is not None:
            press_name += f" · {result.value}"
        wheel_kinds = {kind for mode in ("cw", "ccw") if (kind := wheel_turn_kind(bindings.get(mode), encoder=encoder))}
        hints = [press_name]
        if wheel_moves:
            hints.append("Scroll to select an action")
        elif wheel_kinds == {"brightness"}:
            hints.append("Scroll to adjust brightness")
        elif wheel_kinds == {"volume"}:
            hints.append("Scroll to adjust volume")
        elif wheel_kinds:
            hints.append("Scroll to turn")
        if fine_brightness and not rotates_layers:
            hints.append("Hold while scrolling for 1% steps")
        middle.set_tooltip_text("\n".join(hints))
        middle.update_property([Gtk.AccessibleProperty.LABEL], [press_name])
        route = self.dial_routes[index]
        routed = bool(stack and stack.routed and len(stack.layers) > 1)
        route.set_visible(routed)
        if routed:
            route.set_label(f"Layer {stack.selected + 1}/{len(stack.layers)} · Switch")
            following = stack.layer_title((stack.selected + 1) % len(stack.layers))
            detail = f"Switch dial {index + 1} to {following}"
            route.set_tooltip_text(detail)
            route.update_property([Gtk.AccessibleProperty.LABEL], [detail])
        for mode, direction in (("ccw", "left"), ("cw", "right")):
            turn = self.buttons[(mode, index)]
            turning = bindings.get(mode)
            assigned = turning is not None and turning.kind != "empty"
            status = audio_reading(turning, readings) if assigned else None
            meter = self.dial_turn_levels[(mode, index)]
            meter.set_visible(audio is None and status is not None)
            if meter.get_visible():
                meter.set_label(status.text)
                meter.set_css_classes(["audio-level", status.color])
            if wheel:
                turn.set_sensitive(wheel_moves)
            else:
                turn.set_sensitive(assigned or bool(
                    press and (press.kind == "clock" or press.kind == "plugin" and not press.dial_keypad)))
            detail = f"Turn dial {index + 1} {direction}"
            if wheel_moves:
                target = stack.wheel_target(1 if mode == "cw" else -1)
                detail += f" · Select {stack.layer_title(target)}"
            elif assigned:
                action = (dial_trigger_label(turning, mode) if mode in slots else audio_title(turning) if status
                          else turning.title or ACTIONS[turning.kind][0])
                detail += f" · {action}"
                if status:
                    detail += f" · {status.summary}"
            elif rotate := descriptions.get("rotate"):
                detail += f" · {rotate}"
            turn.set_tooltip_text(detail)
            turn.update_property([Gtk.AccessibleProperty.LABEL], [detail])

    def dispose_controls(self, *, save_appearance=True):
        self.close_finder()
        self.clear_control_highlight()
        self.appearance.flush(save=save_appearance)
        self.cancel_dismissal()
        self.cancel_inputs()
        self.pause_artwork()
        if self.dock is not None:
            self.dock.close()
            self.dock = None
        for surface, handler in self.surface_watches:
            surface.disconnect(handler)
        self.surface_watches.clear()
        if self.output_watch is not None:
            monitor, handler = self.output_watch
            monitor.disconnect(handler)
            self.output_watch = None
        if self.update_source is not None:
            GLib.source_remove(self.update_source)
            self.update_source = None
        if self.x11 is not None:
            self.x11.close()
            self.x11 = None

    def close_panel(self, _window):
        self.owner.close_control_panel(self)
        return True
