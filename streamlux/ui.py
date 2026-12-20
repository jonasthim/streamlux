import json
import os
import shlex
import zipfile
from collections import Counter, deque
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import gi

from .control_panel import (
    ControlPanel,
    DialFeedbackPicture,
    InfobarPicture,
    StatusOverlay,
)

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango
from StreamDeck.DeviceManager import ProbeError
from StreamDeck.Transport.Transport import TransportError

from . import __version__, clocks, countdowns
from .release_check import RELEASES, check_result, latest_release, version_key
from .action_picker import ActionPicker, action_choice
from .claude_sessions import (
    CLAUDE_ACTIONS,
    CLAUDE_DEFERRED_ACTIONS,
    CLAUDE_SESSION_ACTIONS,
    SESSION_ID,
    ClaudeDelivery,
    ClaudeSessions,
    claude_usage_reading,
    focus_claude_x11,
    resume_command,
    session_pids,
)
from .action_status import LIVE_STATUSES, ClaudeStatus, RoomStatus
from .action_sharing import ACTION_EXTENSION, copy_control, copy_folders, export_action, prepare_action
from .actions import (
    ACTIONS,
    APPLICATION_ACTIONS,
    CLAUDE_USAGE_CAPTION,
    MEDIA_PLAYER_ACTIONS,
    MEDIA_PLAY_PAUSE,
    OPEN_APPLICATION_HINTS,
    PLAYBACK_ACTIONS,
    SWITCH_FACE_KINDS,
    SYSTEM_HOLD_ACTIONS,
    SYSTEM_SESSION_ACTIONS,
    TEXT_ACTIONS,
    brightness_percent,
    command,
    dial_artwork_face,
    elgato_open_app,
    focus_existing_window,
    hold_to_close,
    is_elgato_brightness_turn,
    return_scene_target,
    signed_step,
    switch_face_title,
    switch_next,
)
from .animated_image import artwork_image
from .applications import (
    ApplicationChooser,
    ApplicationField,
    ApplicationFocusField,
    desktop_application,
)
from .audio_devices import (
    AUDIO_KINDS, MIXER_ACTIONS, AudioDevices, missing_volume_turn, shared_volume_turn, volume_dial_bindings,
    volume_turns_match,
)
from .audio_editor import AudioField, MixerOptions
from .audio_mixer import ApplicationMixer, MixerDialGroup, mixer_dial_slots
from .audio_monitor import AudioMonitor, audio_key_title, audio_reading, audio_target, audio_title, dial_audio_binding
from .classic_layout import (
    CLASSIC_REPLACEMENTS,
    CLASSIC_LAYOUT_EXTENSION,
    CLASSIC_SCENE,
    CLASSIC_SCENE_NUMBER,
    classic_scene_number,
)
from .backup import (
    export_backup,
    restore_backup,
    staged_assets,
    store_assets,
    store_media,
)
from .browser_editor import BrowserField
from .deck_runtime import DeckRuntime
from .device_check import CHECK_MODELS, INPUT_STEPS, DeviceCheck, load_completed_report, write_report
from .elgato_export import (
    ELGATO_ACTION_EXTENSION,
    ELGATO_BACKUP_EXTENSION,
    ELGATO_PROFILE_EXTENSION,
    EXPORT_TARGETS,
    prepare_elgato_action,
    prepare_elgato_backup,
    prepare_elgato_profile,
)
from .dial_presentation import DIAL_TRIGGER_MARKS, dial_trigger_label, independent_dial_actions, shared_brightness_turn
from .folder_exit import can_exit_folder
from .folder_exit_editor import FolderExitField
from .foreground import (
    GnomeFocus,
    X11Focus,
    desktop_key,
    is_gnome_wayland,
    match_profile,
    watch_focus,
)
from .gestures import HOLD_MS, SYSTEM_HOLD_CONFIRMED, KeyGestures, has_native_dial_hold
from .home_assistant import (
    ENTITY_STATE_ACTIONS,
    HA_ACTIONS,
    HA_CONTROL_ACTIONS,
    ROOM_ACTIONS,
    HomeAssistant,
    matching_room,
    validate_entity,
)
from .gnome_extension import install_extension
from .hardware import (
    AUTO,
    DIAL_LAYOUT_SIZE,
    IDLE,
    WHEEL_SIDE_FRACTION,
    Hardware,
    paint_clock,
)
from .icon_library import IconLibrary
from .image_animation import USB_ARTWORK_TICK_MS
from .importer import MAX_IMAGE, elgato_archive_profiles, read_profiles, store_image
from .infobar import INFOBAR_ADDRESS, read_infobar, sibling_pages
from .key_macro import KEY_MACRO
from .key_macro_editor import MacroField
from .keyboard import CAPTURE_MODIFIERS, Keyboard, captured_shortcut
from .keyboard import parse as parse_shortcut
from .launcher import repair_appimage_associations, repair_native_launcher
from .layout_editor import WindowLayoutPicker
from .layouts import (
    ELGATO_LAYOUTS,
    GALLEON_100_NAME,
    PREVIEW_MODELS,
    PREVIEWS,
    custom_key_layout,
    fit_profile,
    profile_preview,
)
from .login_startup import (
    login_enabled,
    repair_login_launcher,
    running_launcher,
    set_login_enabled,
)
from .model import (
    DECK_IDLE_MINUTES,
    DIAL_MODES,
    KEY_GESTURES,
    MAX_PREVIEW_GRID,
    PINNED_PARENT,
    Binding,
    DialStack,
    KeyAppearance,
    Page,
    PanelSettings,
    PluginProfileSource,
    PreviewGrid,
    Profile,
    Store,
    VirtualPanel,
    Workspace,
    uid,
)
from .media_editor import MediaPlayerField
from .media_players import (
    MEDIA_DIAL_ROLES, MEDIA_LEGEND, MEDIA_SETTINGS_ACTIONS, MediaPlayers, media_dial_role, media_step, player_preference,
)
from .native_rack import (
    InlineDialGroup, MediaStripState, NativeRack, RoomDialGroup, build_rack, claude_dial_slots, media_dial_controls, media_rack,
    page_media_dials, room_dial_config, room_entries, session_entries,
)
from .native_strip import MARQUEE_INTERVAL_MS, ClaudeStrip, MediaArtwork, claude_segment, mixer_segment, room_segment, status_segment
from .obs import (
    OBS_ACTIONS,
    OBS_OUTPUT_ACTIONS,
    OBS_TARGETS,
    ObsClient,
    ObsSettings,
    ObsSource,
    default_screenshot_folder,
)
from .obs_compat import (
    OBS_INPUT_MUTE_STATES,
    OBS_KEY_STATES,
    OBS_OUTPUT_HOLD,
    OBS_OUTPUT_HOLD_KINDS,
    OBS_STATE_APPEARANCES,
    OBS_STUDIO_MODES,
    OBS_TARGET_COLLECTION,
    classic_obs,
    obs_output_hold,
    obs_state_appearances,
    original_obs,
)
from .obs_editor import ClassicObsTargetField, ObsSceneReturnField, ObsSourceField
from .obs_monitor import ObsFeedbackTarget, ObsMonitor
from .panel_shortcut import SHORTCUT, PanelShortcut
from .panel_target import MAIN_PANEL, panel_profile, panel_target
from .panel_target_editor import PanelTargetField
from .plugin_logs import sdk_log_text
from .plugins import PluginHost, PluginPackage, format_trigger_descriptions
from .profile_controls import control_editor_page, profile_controls
from .profile_fitting import keys_outside, prepare_fitted_profile
from .profile_import import elgato_pack_entries, prepare_elgato_import
from .streamcontroller_import import (
    append_streamcontroller_pages, is_streamcontroller_export, prepare_streamcontroller_import,
    save_streamcontroller_append,
)
from .profile_setup import STREAMCONTROLLER_PAGE, application_setup, binding_setup, setup_issues
from .profile_sharing import (
    PROFILE_EXTENSION,
    add_profile_bundle,
    add_profiles,
    prepare_profile_export,
    prepare_profile_import,
    save_profile_bundle,
)
from .profile_switch import switch_deck_id, switch_page_id, switch_profile_target
from .profile_switch_editor import ProfileSwitchField
from .profile_templates import stream_deck_plus_starter
from .resource_assets import (
    ACTION_RESOURCE_LIMIT,
    MAX_ACTION_RESOURCES,
    RESOURCE_LIMIT,
    read_resource,
    resource_path,
    store_resource,
    valid_key,
)
from .screensaver import (
    IMAGE_PATTERNS,
    SCREENSAVER_FITS,
    read_artwork,
    store_artwork,
    verify_artwork,
)
from .scroll import wheel_event
from .scroll_editor import ScrollField
from .sequence import Sequences, random_action_index
from .sequence_editor import SequenceEditor
from .session_lock import SessionLock, SystemSleep
from .sleep_target import ALL_DECKS, sleep_target
from .sleep_target_editor import SleepTargetField
from .sound_assets import EXTENSIONS
from .sound_editor import SoundField
from .soundboard import Soundboard, local_sound
from .text_editor import TextField
from .tipeee import TIPEEE_TRIGGER, TipeeeClient, TipeeeSettings, TipeeeTarget
from .tipeee_editor import TipeeeElementField
from .system_monitor import SYSTEM_MONITORS, SYSTEM_NETWORK, SystemMonitor, interface_name, monitor_target
from .system_actions import SessionActions
from .twitch import TWITCH_VIEWERS, TwitchMonitor, channel_login, viewer_channel
from .twitch_chat import CHAT_PERMISSIONS, TWITCH_CHAT_ACTIONS, TwitchChat
from .twitch_chat_editor import TwitchChatField
from .twitch_compat import TWITCH_MODE_STATES
from .twitch_login import CALLBACK_PATH, CALLBACK_PORT, TwitchLogin
from .twitch_moderation import TwitchModeration, moderation_channel
from .text_paste import DEFAULT_PASTE, TextPaste
from .title_style_editor import TitleStyleField, style_preview_title
from .tray import Tray
from .tutorial_editor import TutorialField
from .tutorials import ELGATO_GUIDES, TUTORIALS
from .web_links import browser_target, website_url
from .window_layout import WindowActions
from .x_post import X_COMPOSE, X_POST_ACTIONS, X_PUBLISH, XAccount, compose_url
from .x_post_editor import XPostField, XSettingsCard
from .workspace_search import WorkspaceSearch, workspace_results


def box(vertical=False, spacing=0, css=None):
    item = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                   spacing=spacing)
    if css:
        item.add_css_class(css)
    return item


def label(text="", css=None, x=0):
    item = Gtk.Label(label=text, xalign=x)
    if css:
        item.add_css_class(css)
    return item


def button(text, callback, css=None, icon=None):
    if icon:
        item = Gtk.Button(icon_name=icon, tooltip_text=text)
        item.update_property([Gtk.AccessibleProperty.LABEL], [text])
    else:
        item = Gtk.Button(label=text)
    item.connect("clicked", callback)
    if css:
        item.add_css_class(css)
    return item


def clear(container):
    while child := container.get_first_child():
        container.remove(child)


ROUTED_DIAL_HOLD_SECONDS = 3


class Application(Gtk.Application):
    def __init__(self, args):
        flags = Gio.ApplicationFlags.HANDLES_COMMAND_LINE
        identity = "dev.streamlux.Streamlux"
        config = Path(args.config).absolute() if args.config else None
        if config is not None:
            try:
                config = config.resolve()
            except (OSError, RuntimeError):
                pass
        if args.preview:
            flags |= Gio.ApplicationFlags.NON_UNIQUE
        elif config is not None:
            identity += ".Workspace" + sha256(os.fsencode(config)).hexdigest()
        super().__init__(application_id=identity, flags=flags)
        self.add_main_option("panel", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Open on-screen controls", None)
        self.add_main_option("toggle-panel", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Toggle on-screen controls", None)
        self.add_main_option("panel-id", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING, "Target a saved panel", None)
        self.add_main_option("mixer", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Open application mixer", None)
        self.add_main_option("background", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Start with the editor hidden", None)
        self.args = args
        self.store = Store(config)
        self.load_error = None
        self.window = None
        self.tray = None
        self.exiting = False

    def do_startup(self):
        Gtk.Application.do_startup(self)
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.close_application())
        self.add_action(quit_action)
        self.set_accels_for_action("app.quit", ["<Control>q"])

    def close_application(self):
        if self.window and (self.window.text_paste.finish_before(self.close_application)
                            or self.window.finish_audio_before(self.close_application)):
            return
        self.exiting = True
        self.close_tray()
        if self.window:
            self.window.close()
        self.quit()

    def do_shutdown(self):
        self.close_tray()
        Gtk.Application.do_shutdown(self)

    def close_tray(self):
        if self.tray is not None:
            self.tray.close()
            self.tray = None

    def do_activate(self):
        if self.window:
            self.window.present()
            return
        self.create_editor()
        if not getattr(self.args, "background", False) or self.load_error:
            self.window.present()

    def do_command_line(self, command_line):
        options = command_line.get_options_dict()
        arguments = command_line.get_arguments()
        if len(arguments) > 1:
            target = arguments[1]
            scheme = (GLib.uri_parse_scheme(target) or "").casefold()
            if scheme == "streamdeck":
                return self.open_plugin_link(target, command_line)
            return self.open_local_argument(target, scheme, command_line)
        if any(options.contains(name) for name in ("panel", "toggle-panel", "mixer")):
            created = self.window is None
            if created:
                self.create_editor()
            target = options.lookup_value("panel-id", GLib.VariantType.new("s"))
            panel_id = target.get_string() if target is not None else ""
            if options.contains("mixer"):
                self.window.set_application_mixer(True, show_panel=True)
            else:
                try:
                    if options.contains("toggle-panel"):
                        self.window.toggle_control_panel(panel_id=panel_id)
                    else:
                        self.window.open_control_panel(panel_id=panel_id)
                except ValueError as error:
                    command_line.printerr_literal(f"{error}\n")
                    if created:
                        self.close_application()
                    return 1
        elif options.contains("background"):
            if self.window is None:
                self.create_editor()
                if self.load_error:
                    self.window.present()
        else:
            self.activate()
        return 0

    def open_local_argument(self, target, scheme, command_line):
        try:
            if scheme == "file":
                filename, host = GLib.filename_from_uri(target)
                if host and host.casefold() != "localhost":
                    raise ValueError("Choose a local profile or plugin package")
                path = Path(filename)
            elif not scheme:
                path = Path(command_line.create_file_for_arg(target).get_path())
            else:
                raise ValueError("Choose a local profile or plugin package, or a Stream Deck plugin link")
            suffix = path.suffix.casefold()
            plugin_package = suffix == ".streamdeckplugin"
            profile_extensions = {PROFILE_EXTENSION, ELGATO_PROFILE_EXTENSION.casefold(),
                                  ELGATO_BACKUP_EXTENSION.casefold(), CLASSIC_LAYOUT_EXTENSION, ".zip"}
            if not plugin_package and suffix not in profile_extensions:
                raise ValueError("Choose an Elgato layout, profile, profile backup, plugin package, or Streamlux profile bundle")
            if not path.is_file():
                kind = "Plugin package" if plugin_package else "Profile archive"
                raise ValueError(f"{kind} could not be opened. {path}")
        except (GLib.Error, OSError, ValueError) as error:
            command_line.printerr_literal(f"{error}\n")
            if self.window:
                self.window.flash(str(error), True)
            return 1
        if self.window is None:
            self.create_editor()
        self.window.present()
        if plugin_package:
            self.window.install_plugin(path)
        else:
            self.window.queue_profile_file(path)
        return 0

    def open_plugin_link(self, url, command_line):
        created = self.window is None
        if created:
            self.create_editor()
        try:
            passive = self.window.plugins.receive_deep_link(url)
        except ValueError as error:
            command_line.printerr_literal(f"{error}\n")
            if created:
                self.close_application()
            else:
                self.window.flash(str(error), True)
            return 1
        if not passive:
            self.window.present()
        return 0

    def create_editor(self):
        try:
            workspace = self.store.load()
        except (OSError, KeyError, TypeError, ValueError) as error:
            workspace = Workspace()
            self.load_error = f"Workspace could not be opened. {error}"
        self.window = MainWindow(self, workspace)
        if self.args.config or self.args.preview:
            return
        try:
            backup = repair_native_launcher()
        except (OSError, RuntimeError, ValueError) as error:
            self.window.flash(f"Could not restore the installed menu entry. {error}", True)
        else:
            if backup is not None:
                self.window.flash("Restored the installed Streamlux menu entry and backed up the previous entry.")
        try:
            repair_appimage_associations()
        except (OSError, ValueError) as error:
            self.window.flash(f"Could not register Streamlux file types. {error}", True)
        try:
            login_repaired = repair_login_launcher()
        except OSError as error:
            self.window.flash(f"Could not restore Streamlux login startup. {error}", True)
        else:
            if login_repaired:
                self.window.refresh_login_startup()
        if (bus := self.get_dbus_connection()) is not None:
            self.tray = Tray(bus, self.show_editor_from_tray, self.show_controls_from_tray,
                             lambda _token: self.close_application(), self.window.toggle_panel_from_desktop)
            self.window.refresh_tray_panels()

    def show_editor_from_tray(self, token):
        if self.window is not None and not self.exiting:
            if token:
                self.window.set_startup_id(token)
            self.window.present()

    def show_controls_from_tray(self, token):
        if self.window is not None and not self.exiting:
            self.window.open_control_panel(startup_id=token)


class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app, workspace):
        super().__init__(application=app, title="Streamlux", default_width=1280, default_height=800)
        self.app = app
        self.workspace = workspace
        self.store = app.store
        self.saver_artwork = None
        self.saver_error = ""
        self.load_screensaver()
        self.session_locked = False
        self.session_lock_watch = None
        self.system_sleeping = False
        self.decks_asleep_before_suspend = set()
        self.panel = None
        self.virtual_panels = {}
        self.saved_panel_shortcuts = {}
        self.panel_shortcut = (PanelShortcut(self.store.path.parent / "panel-shortcut", self.panel_shortcut_targets,
                                            self.toggle_panel_from_desktop, self.refresh_panel_shortcut)
                               if not (app.args.config or app.args.preview) else None)
        self.tutorial_window = None
        self.file_choosers = set()
        self.profile_files = deque()
        self.profile_open_source = None
        self.deck_view = self.create_deck_view()
        self.usb_views = {}
        self.device = IDLE
        self.device_options = {}
        self.device_labels = {}
        self.usb_discovery_error = ""
        self.preview = PREVIEWS[0]
        self.load_deck_assignment()
        self.selection = ("keys", "0,0")
        self.dial_index = 0
        self.dial_mode = "press"
        self.device_handler = None
        self.device_selection_source = None
        self.sync_source = None
        self.power_hold_source = None
        self.usb_artwork_source = None
        self.note_source = None
        self.clipboard = None
        self.dial_clipboard = None
        self.drag_token = uid()
        self.activity = []
        self.monitor_input = False
        self.usb_input_test = None
        self.device_check = None
        self.checked_view = None
        self.checked_position = None
        self.device_check_path = self.store.path.with_name(f"{self.store.path.name}.device-check.json")
        self.last_device_check = load_completed_report(self.device_check_path)
        self.focus_watcher = None
        self.focus_identity = None
        self.focus_error = ""
        self.dial_layer_selection = None
        self.dial_selection_save = None
        self.clock_widgets = []
        self.telemetry_widgets = []
        self.editor_infobar = None
        self.editor_dial_feedback = {}
        self.editor_dial_triggers = {}
        self.editor_key_status = {}
        self.editor_live_faces = {}
        self.editor_dial_status = {}
        self.refresh_dial_hint = None
        self.deck_has_clock = False
        self.deck_has_second_clock = False
        self.deck_has_media_strip = False
        self.strip_animation_source = None
        self.clock_source = None
        self.clock_minute = None
        self.countdowns = countdowns.Countdowns()
        self.countdown_source = None
        self.countdown_widgets = []
        self.countdown_frames = {}
        self.countdown_audio = None
        self.refresh_binding_controls = None
        self.keyboard = Keyboard(self.get_display(), self.report_shortcut_access)
        self.pending_switches = {}
        self.text_paste = TextPaste(self.keyboard)
        self.paste_from_deck = None
        self.soundboard = Soundboard(self.store.sounds, self.flash, self.update_soundboard)
        self.audio_devices = AudioDevices()
        self.closing_audio = False
        self.audio_close_pending = False
        self.media = MediaPlayers(self.refresh_live_key_feedback)
        self.media_artwork = MediaArtwork(self.refresh_live_key_feedback)
        self.session_actions = SessionActions(app, self)
        self.home_assistant = HomeAssistant(self.store.path.with_name("home-assistant.json"), self.redraw_plugin)
        self.claude_sessions = ClaudeSessions(self.refresh_claude_sessions)
        self.claude_strip = ClaudeStrip()
        self.claude_timer = None
        self.audio_widgets = []
        self.audio_monitor = AudioMonitor(self.refresh_audio_feedback)
        self.twitch_widgets = []
        self.twitch_status = None
        self.twitch_disconnect = None
        self.twitch_login = None
        self.twitch = TwitchMonitor(self.store.path.with_suffix(".twitch.json"), self.refresh_twitch_feedback)
        self.twitch_modes = TwitchModeration(self.twitch, self.refresh_live_key_feedback)
        self.twitch_chat = TwitchChat(self.twitch, self.twitch_modes.confirmed)
        self.system_monitor = SystemMonitor(self.refresh_system_feedback)
        self.x_account = XAccount(self.store.path.with_suffix(".x.json"))
        self.window_actions = WindowActions(self.get_display())
        self.obs = ObsClient()
        self.obs_monitor = ObsMonitor(self.refresh_live_key_feedback)
        self.obs_path = self.store.path.with_suffix(".obs.json")
        self.obs_config_error = ""
        try:
            self.obs_settings = ObsSettings.load(self.obs_path)
        except (OSError, ValueError, TypeError):
            self.obs_settings = ObsSettings()
            self.obs_config_error = "OBS connection settings could not be opened"
        self.tipeee = TipeeeClient()
        self.tipeee_path = self.store.path.with_suffix(".tipeee.json")
        self.tipeee_config_error = ""
        try:
            self.tipeee_settings = TipeeeSettings.load(self.tipeee_path)
        except (OSError, ValueError, TypeError):
            self.tipeee_settings = TipeeeSettings()
            self.tipeee_config_error = "TipeeeStream settings could not be opened"
        self.css = Gtk.CssProvider()
        self.css.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_display(self.get_display(), self.css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.add_css_class("streamlux")
        self.set_size_request(940, 640)
        self.build()
        self.sequences = Sequences(self.dispatch_action, self.flash, self.update_sequences,
                                   plugin_step=lambda binding, run, retry: self.plugins.multi_step(
                                       binding, (run.device or self.deck_view).sdk_id, retry))
        self.register_shortcuts()
        self.plugins = PluginHost(self.store.plugins, workspace, self.save,
                                  self.redraw_plugin, self.flash, redraw_feedback=self.redraw_feedback,
                                  switch_profile=self.switch_plugin_profile, action_used=self.plugin_action_used,
                                  plugin_changed=self.update_sdk_plugin_status)
        self.plugin_redraw = None
        self.list_sdk_plugins()
        self.connect("notify::visible", self.update_visible_monitors)
        self.views.connect("notify::visible-child-name", self.update_visible_monitors)
        self.configure_session_lock()
        self.system_sleep_watch = SystemSleep(self.system_sleep_changed)
        self.scan()
        self.refresh()
        self.twitch.start()
        self.media.start()
        self.tick_source = GLib.timeout_add_seconds(2, self.scan) if not app.args.preview else None
        self.connect("close-request", self.close_window)
        if self.panel_shortcut is not None:
            self.panel_shortcut.restore()
        if app.load_error:
            self.flash(app.load_error, True, timeout=0)

    def create_deck_view(self, panel_id=""):
        hardware = Hardware(GLib.idle_add, lambda *args: self.on_hardware(*args, device=view))
        hardware.output_ready = self.schedule_sync
        hardware.locked_input = lambda *args: self.track_locked_input(view, *args)
        hardware.set_input_locked(self.input_paused)
        gestures = KeyGestures(lambda *args: self.trigger(*args, deck=True, device=view),
                               plugin_event=lambda *args, **kwargs: self.gesture_plugin(*args, device=view, **kwargs),
                               power_changed=self.refresh_power_holds)
        view = DeckRuntime(hardware, gestures, panel_id=panel_id)
        return view

    @property
    def hardware(self):
        return self.deck_view.hardware

    @property
    def mixer(self):
        return self.deck_view.mixer

    def active_deck_views(self):
        return (self.deck_view, *(view for view in self.usb_views.values()
                                 if view is not self.deck_view and view.hardware.deck))

    @property
    def input_paused(self):
        return self.session_locked or self.system_sleeping

    @property
    def usb_layout(self):
        if self.hardware.deck or (self.auto_connect and self.hardware.preferred_name):
            return self.hardware.layout
        return None

    @property
    def layout(self):
        if self.usb_layout is not None:
            return self.usb_layout
        profile, _ = self.deck_position(self.deck_view, include_mixer=False)
        return profile_preview(profile, self.preview)

    def load_deck_assignment(self):
        self.auto_connect = not self.app.args.preview and self.workspace.preferred_deck != ""
        if self.auto_connect and (entry := self.workspace.deck_assignments.get(self.workspace.preferred_deck)):
            self.workspace.recall_deck()
            if self.hardware.deck is None:
                self.hardware.layout = entry.layout
                self.hardware.preferred_name = entry.layout.name

    @property
    def profile(self):
        return self.workspace.profile

    @property
    def page(self):
        return self.profile.page

    @property
    def editor_layout(self):
        return fit_profile(self.usb_layout or profile_preview(self.profile, self.preview), self.profile)

    @property
    def deck_profile(self):
        return self.deck_position(self.deck_view)[0]

    @property
    def active_plugin_profile(self):
        return self.plugin_profile(self.deck_view)

    @property
    def deck_page(self):
        return self.deck_position(self.deck_view)[1]

    def profile_by_id(self, identity):
        return next((profile for profile in self.workspace.profiles if profile.id == identity), None)

    def base_deck_position(self, view):
        if view is self.deck_view:
            return self.profile, self.page
        assignment = (self.workspace.virtual_panels[view.panel_id] if view.panel_id
                      else self.workspace.deck_assignments[view.sdk_id])
        profile = self.profile_by_id(assignment.profile_id) or self.workspace.profiles[0]
        return profile, next((page for page in profile.pages if page.id == assignment.page_id), profile.pages[0])

    def plugin_profile(self, view):
        if view.sdk_profiles:
            profile = self.profile_by_id(view.sdk_profiles[-1])
            if profile and profile.plugin_source:
                return profile
        return None

    def deck_position(self, view, *, include_mixer=True):
        if include_mixer and self.checking_device(view):
            return self.checked_position
        if include_mixer and view.mixer is not None:
            return view.mixer.profile, view.mixer.profile.page
        active = self.plugin_profile(view)
        profile = active or self.profile_by_id(view.linked_profile_id)
        if profile is not None:
            page_id = (view.sdk_pages if active else view.linked_pages).get(profile.id)
            return profile, next((page for page in profile.pages if page.id == page_id), profile.pages[0])
        return self.base_deck_position(view)

    def deck_controls(self, view, profile, page):
        controls = profile.visible_page(page)
        if not self.checking_device(view):
            context = profile.id, page.id
            for group in (view.mixer_dials, view.room_dials, view.claude_dials):
                if group is not None and group.context == context:
                    controls = group.controls(controls)
            controls = media_dial_controls(controls)
        return controls

    def build(self):
        root = box(True)
        self.set_child(root)
        header = Gtk.HeaderBar()
        header.add_css_class("topbar")
        self.set_titlebar(header)
        brand = box(spacing=9)
        brand.append(label("S", "mark", .5))
        brand.append(label("Streamlux", "wordmark"))
        header.pack_start(brand)
        self.device_picker = Gtk.DropDown()
        self.device_picker.set_tooltip_text("Select a USB deck or switch to virtual preview")
        self.device_handler = self.device_picker.connect("notify::selected", self.select_device)
        header.set_title_widget(self.device_picker)
        header.pack_end(button("Search  Ctrl K", lambda _: self.quick_search(), "quiet"))
        header.pack_end(button("Toggle on-screen controls (Ctrl+Shift+K)", lambda _: self.toggle_control_panel(),
                               "quiet", "input-dialpad-symbolic"))
        self.saved_panel_menu = Gtk.MenuButton(icon_name="view-list-symbolic", tooltip_text="Saved on-screen panels",
                                               css_classes=["quiet"], visible=False)
        self.saved_panel_menu.update_property([Gtk.AccessibleProperty.LABEL], ["Saved on-screen panels"])
        self.saved_panel_choices = box(True, 4)
        panel_scroll = Gtk.ScrolledWindow(child=self.saved_panel_choices, max_content_height=360,
                                          propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.saved_panel_menu.set_popover(Gtk.Popover(child=panel_scroll))
        header.pack_end(self.saved_panel_menu)
        self.mixer_button = button("Open application mixer", lambda _: self.set_application_mixer(
            self.mixer is None, show_panel=True), "quiet", "audio-volume-high-symbolic")
        header.pack_end(self.mixer_button)
        header.pack_end(button("Rescan devices", lambda _: self.scan(now=True), "quiet", "view-refresh-symbolic"))

        shell = box()
        shell.set_vexpand(True)
        root.append(shell)
        rail = box(True, 6, "rail")
        shell.append(rail)
        self.views = Gtk.Stack()
        self.views.set_hexpand(True)
        shell.append(self.views)
        self.rail_buttons = {}
        for page, title, icon in (("deck", "Deck", "input-dialpad-symbolic"),
                                  ("activity", "Activity", "document-open-recent-symbolic"),
                                  ("settings", "Settings", "emblem-system-symbolic")):
            item = button(title, lambda _, name=page: self.show_view(name), "rail-button")
            contents = box(True, 4)
            contents.append(Gtk.Image.new_from_icon_name(icon))
            contents.append(label(title, None, .5))
            item.set_child(contents)
            rail.append(item)
            self.rail_buttons[page] = item

        body = box()
        self.views.add_named(body, "deck")
        self.sidebar = box(True, 12, "sidebar")
        self.sidebar.set_size_request(202, -1)
        self.sidebar.set_hexpand(False)
        body.append(self.sidebar)
        profile_header = box(spacing=8)
        profile_label = label("Profiles", "section-title")
        profile_label.set_hexpand(True)
        profile_header.append(profile_label)
        self.delete_profile_button = button("Delete selected profile", lambda _: self.delete_profile(),
                                            "quiet", "edit-delete-symbolic")
        profile_header.append(self.delete_profile_button)
        self.sidebar.append(profile_header)
        self.profiles = box(True, 6)
        profile_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        profile_scroll.set_child(self.profiles)
        profile_scroll.set_vexpand(True)
        self.sidebar.append(profile_scroll)
        self.sidebar.append(button("New profile", lambda _: self.new_profile(), "quiet"))
        self.sidebar.append(button("Import profile", lambda _: self.import_profiles(), "quiet"))
        self.sidebar.append(button("Review profile setup", lambda _: self.review_profile_setup(), "quiet"))
        self.sidebar.append(button("Fit profile to deck", lambda _: self.fit_profile_to_deck(), "quiet"))
        self.sidebar.append(self.profile_export_menu())
        self.sidebar.append(Gtk.Separator())
        self.brightness_bar = box(spacing=10)
        self.brightness_bar.append(label("Brightness", "field-label"))
        self.brightness_label = label(f"{self.workspace.brightness}%")
        self.brightness_label.set_hexpand(True)
        self.brightness_label.set_xalign(1)
        self.brightness_bar.append(self.brightness_label)
        self.sidebar.append(self.brightness_bar)
        self.brightness = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.brightness.set_draw_value(False)
        self.brightness.set_value(self.workspace.brightness)
        self.brightness_handler = self.brightness.connect("value-changed", self.on_brightness)
        self.sidebar.append(self.brightness)
        self.sidebar.append(button("Load sample profile", lambda _: self.sample(), "quiet"))

        middle = box(True, 16, "middle")
        middle.set_hexpand(True)
        body.append(middle)
        titlebar = box(spacing=8)
        text = box(True, 3)
        text.set_hexpand(True)
        self.page_title = label("", "page-title")
        self.details = label("", "subtle")
        text.append(self.page_title)
        text.append(self.details)
        titlebar.append(text)
        self.rename_button = button("Edit profile and page", lambda _: self.rename(), "quiet",
                                    "document-edit-symbolic")
        self.rename_button.set_valign(Gtk.Align.CENTER)
        titlebar.append(self.rename_button)
        self.folder_settings_button = button("Folder settings", lambda _: self.edit_folder_exit(), "quiet",
                                             "preferences-system-symbolic")
        self.folder_settings_button.set_valign(Gtk.Align.CENTER)
        titlebar.append(self.folder_settings_button)
        self.undo_button = button("Undo edit", lambda _: self.change_history(True), "quiet", "edit-undo-symbolic")
        self.redo_button = button("Redo edit", lambda _: self.change_history(False), "quiet", "edit-redo-symbolic")
        for history_button in (self.undo_button, self.redo_button):
            history_button.set_valign(Gtk.Align.CENTER)
            titlebar.append(history_button)
        middle.append(titlebar)
        viewport = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                       vscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        viewport.set_vexpand(True)
        self.console = box(True, 12, "console")
        self.console.set_halign(Gtk.Align.CENTER)
        self.console.set_valign(Gtk.Align.CENTER)
        viewport.set_child(self.console)
        middle.append(viewport)
        pages = box(spacing=8, css="pages-bar")
        pages.append(label("Pages", "field-label"))
        self.pages = box(spacing=6)
        page_scroll = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER)
        page_scroll.set_propagate_natural_height(True)
        page_scroll.set_hexpand(True)
        page_scroll.set_child(self.pages)
        pages.append(page_scroll)
        self.new_page_button = button("New page", lambda _: self.new_page(), "quiet", "list-add-symbolic")
        pages.append(self.new_page_button)
        self.delete_page_button = button("Delete selected page", lambda _: self.delete_page(),
                                         "quiet", "edit-delete-symbolic")
        pages.append(self.delete_page_button)
        middle.append(pages)

        editor_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        editor_scroll.set_size_request(292, -1)
        editor_scroll.set_hexpand(False)
        self.editor = box(True, 12, "editor")
        editor_scroll.set_child(self.editor)
        body.append(editor_scroll)
        self.build_settings()
        self.build_activity()
        self.show_view("deck")
        dock = box(spacing=12, css="dock")
        self.status = label("Ready", "status")
        self.status.set_ellipsize(3)
        self.status.set_hexpand(True)
        self.active_profile = label("", "subtle")
        self.active_profile.set_ellipsize(3)
        self.active_profile.set_max_width_chars(32)
        dock.append(self.active_profile)
        self.return_profile = button("Return to previous profile", lambda _: self.return_from_plugin_profile(),
                                     "quiet", "go-previous-symbolic")
        self.return_profile.set_visible(False)
        dock.append(self.return_profile)
        dock.append(self.status)
        self.wake_button = button("Wake deck", lambda _: self.set_deck_sleep(False), "quiet")
        self.wake_button.set_visible(False)
        dock.append(self.wake_button)
        self.stop_sequences = button("Stop sequences", lambda _: self.sequences.stop(), "quiet",
                                     "media-playback-stop-symbolic")
        self.stop_sequences.set_visible(False)
        dock.append(self.stop_sequences)
        self.stop_sounds = button("Stop soundboard", lambda _: self.soundboard.stop(), "quiet",
                                  "media-playback-stop-symbolic")
        self.stop_sounds.set_visible(False)
        dock.append(self.stop_sounds)
        root.append(dock)
        self.apply_theme_fonts()

    def register_shortcuts(self):
        shortcuts = {
            "undo": (["<Control>z"], lambda: self.change_history(True)),
            "redo": (["<Control><Shift>z", "<Control>y"], lambda: self.change_history(False)),
            "search": (["<Control>k"], self.quick_search),
            "panel": (["<Control><Shift>k"], self.toggle_control_panel),
        }
        for name, (keys, callback) in shortcuts.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _, __, run=callback: run())
            self.add_action(action)
            self.app.set_accels_for_action("win." + name, keys)

    def apply_theme_fonts(self):
        from .theme import set_fonts

        set_fonts()

    def update_soundboard(self):
        self.stop_sounds.set_visible(bool(self.soundboard.clips))

    def update_sequences(self):
        self.stop_sequences.set_visible(bool(self.sequences.active))
        self.plugins.set_running_actions([((run.device or self.deck_view).sdk_id, run.steps)
                                          for run in self.sequences.active.values()])

    def show_view(self, name):
        if name != "activity":
            self.stop_usb_input_test()
            if self.checking_device(self.deck_view):
                self.cancel_device_check("Device check canceled when leaving Activity.")
        if name == "settings":
            self.refresh_login_startup()
        elif name == "activity":
            self.update_device_check()
        self.views.set_visible_child_name(name)
        for key, item in self.rail_buttons.items():
            if key == name:
                item.add_css_class("rail-current")
            else:
                item.remove_css_class("rail-current")

    @property
    def panel_visible(self):
        return self.panel is not None and self.panel.get_visible()

    def control_panels(self):
        return tuple(panel for panel in (self.panel, *self.virtual_panels.values()) if panel is not None)

    def panel_for_view(self, view):
        return self.panel if view is self.deck_view else self.virtual_panels.get(view.panel_id)

    def has_control_panel(self, panel):
        if panel.runtime is None:
            return self.panel is panel
        return self.virtual_panels.get(panel.runtime.panel_id) is panel

    def virtual_panel_layout(self, view):
        base, _ = self.deck_position(view, include_mixer=False)
        layout = profile_preview(base, self.preview)
        return layout if view.mixer is not None else fit_profile(layout, base)

    def deck_layout(self, view):
        if view is self.deck_view:
            return self.layout
        return self.virtual_panel_layout(view) if view.panel_id else view.hardware.layout

    def panel_view_context(self, panel):
        if panel.runtime is None:
            return self.panel_context
        profile, page = self.deck_position(panel.view)
        return profile.id, page.id, self.virtual_panel_layout(panel.view)

    def edit_panel_profile(self, panel):
        if panel.runtime is not None:
            profile, page = self.deck_position(panel.view, include_mixer=False)
            self.choose_profile(profile)
            self.choose_page(page)
            self.show_view("deck")
        self.present()

    def ensure_control_panel(self, panel_id):
        panel = self.virtual_panels.get(panel_id) if panel_id else self.panel
        if panel is None:
            if panel_id:
                config = self.workspace.virtual_panels.get(panel_id)
                if config is None:
                    raise ValueError("This on-screen panel is unavailable in the current workspace.")
                if self.profile_by_id(config.profile_id) is None:
                    raise ValueError(f"Choose a profile for {config.name} in Settings → Saved on-screen panels.")
            panel = ControlPanel(self, self.create_deck_view(panel_id) if panel_id else None)
            if panel_id:
                self.virtual_panels[panel_id] = panel
                self.update_deck_view(panel.view, None)
            else:
                self.panel = panel
            panel.report(self.status.get_text(), bool(self.app.load_error))
        return panel

    def open_control_panel(self, *, startup_id=None, panel_id=""):
        panel = self.ensure_control_panel(panel_id)
        if startup_id:
            panel.set_startup_id(startup_id)
        panel.show_controls()

    def toggle_control_panel(self, *, startup_id=None, panel_id="", opening_profile="", sequence_key=None):
        panel = self.virtual_panels.get(panel_id) if panel_id else self.panel
        if panel is not None and (panel.get_visible() or panel.opening):
            self.hide_control_panel(panel)
            return
        if opening_profile != "":
            profile = self.profile_by_id(opening_profile)
            if profile is None:
                raise ValueError("Choose an available profile to open on this panel.")
            saved = self.workspace.virtual_panels.get(panel_id)
            if saved is not None and self.profile_by_id(saved.profile_id) is None:
                updated = replace(saved, profile_id=profile.id, page_id=profile.page.id)
                if not self.save_panel_config(panel_id, updated):
                    raise ValueError(f"The profile for {saved.name} could not be saved.")
                self.refresh_virtual_panel_controls()
            else:
                panel = self.ensure_control_panel(panel_id)
                self.run_profile_switch(Binding("switch_profile", value=opening_profile), panel.view,
                                        sequence_key=sequence_key)
        self.open_control_panel(startup_id=startup_id, panel_id=panel_id)

    def hide_control_panel(self, panel=None, *, automatic=False):
        panel = panel or self.panel
        panel.hide_controls(automatic=automatic)
        self.sequences.stop(panel=panel)
        self.sync_deck_controls()

    def panel_input_pending(self, panel):
        return (any(run.panel is panel for run in self.sequences.active.values())
                or self.text_paste.active is not None or bool(self.pending_switches) or bool(self.window_actions.active)
                or self.plugins.has_unfinished_input(panel))

    def destroy_control_panel(self, panel, *, save_appearance=True):
        if not self.has_control_panel(panel):
            return
        if panel.runtime is None:
            self.panel = None
        else:
            del self.virtual_panels[panel.runtime.panel_id]
            panel.runtime.folder_return.cancel()
            self.discard_mixer(panel.view)
        self.sequences.stop(panel=panel)
        panel.dispose_controls(save_appearance=save_appearance)
        panel.destroy()

    def close_control_panel(self, panel):
        self.destroy_control_panel(panel)
        if panel.runtime is None and self.mixer is not None and self.hardware.deck is None:
            self.set_application_mixer(False)
        else:
            self.sync_deck_controls()
        if (not self.get_visible() and not any(p.get_visible() or p.opening for p in self.control_panels())
                and not (self.workspace.keep_running or getattr(self.app.args, "background", False))):
            self.app.close_application()

    def set_application_mixer(self, enabled, *, show_panel=False, device=None, settings=None, rack=None):
        view = device or self.deck_view
        if enabled != (view.mixer is not None) or rack is not None:
            self.discard_mixer(view)
            view.mixer = rack or (ApplicationMixer.from_settings(settings or {}) if enabled else None)
            view.key_gestures.cancel()
            view.clear_presses()
            self.sequences.stop(deck_only=True, device=view)
            if panel := self.panel_for_view(view):
                panel.cancel_inputs()
                self.sequences.stop(panel=panel)
            self.sync_deck_controls()
            if self.refresh_binding_controls is not None:
                self.refresh_binding_controls()
        if enabled and view is self.deck_view and (show_panel or self.hardware.deck is None):
            self.open_control_panel()

    def discard_mixer(self, view):
        mixer, view.mixer = view.mixer, None
        if isinstance(mixer, NativeRack):
            mixer.cancel_scrub()
        elif isinstance(mixer, ApplicationMixer):
            self.release_mixer_solo(mixer)

    def release_mixer_solo(self, mixer):
        restore = self.audio_devices.end_solo(owner=mixer)
        if restore is not None and restore.callback is None:
            restore.callback = self.audio_solo_finished

    def refresh_mixer_button(self):
        caption = (f"Exit {self.mixer.profile.name.lower()}" if self.mixer is not None else "Open application mixer")
        self.mixer_button.set_tooltip_text(caption)
        self.mixer_button.update_property([Gtk.AccessibleProperty.LABEL], [caption])
        if self.mixer is not None:
            self.mixer_button.add_css_class("selected")
        else:
            self.mixer_button.remove_css_class("selected")

    def build_settings(self):
        content = box(True, 16, "workspace-view")
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.set_child(content)
        self.views.add_named(scroll, "settings")
        content.append(label("Settings", "page-title"))
        content.append(self.release_settings_card())
        card = box(True, 12, "settings-card")
        content.append(card)
        card.append(label("Device preview", "section-title"))
        self.preview_choices = ("", *PREVIEW_MODELS)
        self.preview_picker = Gtk.DropDown.new_from_strings(["Use profile layout", *PREVIEW_MODELS])
        self.preview_picker.set_halign(Gtk.Align.START)
        self.preview_picker.update_property([Gtk.AccessibleProperty.LABEL], ["Device preview"])
        self.preview_handler = self.preview_picker.connect("notify::selected", self.change_preview)
        self.preview_status = label("", "subtle")
        self.preview_status.set_wrap(True)
        preview_actions = box(spacing=8)
        preview_actions.append(self.preview_picker)
        preview_actions.append(button("Custom key grid…", lambda _: self.edit_preview_grid(), "quiet"))
        card.append(preview_actions)
        card.append(self.preview_status)
        panels = box(True, 12, "settings-card")
        content.append(panels)
        panels.append(label("Saved on-screen panels", "section-title"))
        add_panel = button("Add panel…", lambda _: self.edit_virtual_panel(), "quiet")
        add_panel.set_halign(Gtk.Align.START)
        panels.append(add_panel)
        self.saved_panel_rows = box(True, 6)
        panels.append(self.saved_panel_rows)
        runtime = box(True, 12, "settings-card")
        content.append(runtime)
        runtime.append(label("Runtime", "section-title"))
        self.login_switch = Gtk.CheckButton(label="Start Streamlux when I log in")
        self.login_handler = self.login_switch.connect("toggled", self.toggle_login_startup)
        runtime.append(self.login_switch)
        self.background_switch = Gtk.CheckButton(label="Keep the deck active when I close the editor",
                                                active=self.workspace.keep_running)
        self.background_switch.connect("toggled", self.toggle_background)
        runtime.append(self.background_switch)
        if self.panel_shortcut is not None:
            runtime.append(label("On-screen controls shortcut", "field-label"))
            self.panel_shortcut_status = label(self.panel_shortcut.message, "subtle")
            self.panel_shortcut_status.set_wrap(True)
            runtime.append(self.panel_shortcut_status)
            shortcut_actions = box(spacing=8)
            self.panel_shortcut_enable = button("Set shortcut", lambda _: self.panel_shortcut.enable(), "quiet")
            self.panel_shortcut_configure = button("Change shortcut", lambda _: self.panel_shortcut.configure(), "quiet")
            self.panel_shortcut_disable = button("Disable shortcut", lambda _: self.panel_shortcut.disable(), "quiet")
            for control in (self.panel_shortcut_enable, self.panel_shortcut_configure, self.panel_shortcut_disable):
                shortcut_actions.append(control)
            runtime.append(shortcut_actions)
            self.refresh_panel_shortcut()
        self.multi_deck_switch = Gtk.CheckButton(label="Keep multiple USB decks active",
                                                 active=self.workspace.multi_deck,
                                                 sensitive=not self.app.args.preview)
        self.multi_deck_handler = self.multi_deck_switch.connect("toggled", self.toggle_multi_deck)
        runtime.append(self.multi_deck_switch)
        runtime.append(label("Sleep deck after inactivity", "field-label"))
        self.deck_idle_picker = Gtk.DropDown.new_from_strings(
            ("Never", "1 minute", "5 minutes", "15 minutes", "30 minutes", "1 hour"))
        self.deck_idle_picker.update_property([Gtk.AccessibleProperty.LABEL], ["Sleep deck after inactivity"])
        self.deck_idle_picker.set_halign(Gtk.Align.START)
        self.deck_idle_picker.set_selected(DECK_IDLE_MINUTES.index(self.workspace.deck_idle_minutes))
        self.deck_idle_handler = self.deck_idle_picker.connect("notify::selected", self.change_deck_idle)
        runtime.append(self.deck_idle_picker)
        quit_button = button("Quit Streamlux", lambda _: self.app.close_application(), "quiet")
        quit_button.set_halign(Gtk.Align.START)
        runtime.append(quit_button)
        content.append(self.build_screensaver_settings())
        content.append(self.profile_settings_card())
        backups = box(True, 12, "settings-card")
        content.append(backups)
        backups.append(label("Workspace backup", "section-title"))
        description = label("Keep profiles, icons and settings in a single archive.", "subtle")
        description.set_wrap(True)
        backups.append(description)
        self.backup_history = Gtk.CheckButton(label="Include undo and redo history", active=True)
        backups.append(self.backup_history)
        shortcuts = box(spacing=8)
        shortcuts.append(button("Export backup", lambda _: self.export_workspace(), "accent"))
        shortcuts.append(button("Restore backup", lambda _: self.restore_workspace(), "quiet"))
        backups.append(shortcuts)
        plugin_card = box(True, 12, "settings-card")
        content.append(plugin_card)
        plugin_card.append(label("SDK plugins", "section-title"))
        self.sdk_plugins = box(True, 10)
        self.sdk_plugin_rows = {}
        plugin_card.append(self.sdk_plugins)
        install_button = button("Install SDK plugin", lambda _: self.install_plugin(), "quiet")
        install_button.set_tooltip_text("Install or update an SDK plugin from a local package")
        install_button.set_halign(Gtk.Align.START)
        plugin_card.append(install_button)
        content.append(self.obs_settings_card())
        content.append(self.home_assistant_settings_card())
        content.append(self.tipeee_settings_card())
        content.append(self.twitch_settings_card())
        self.x_settings = XSettingsCard(self.x_account)
        content.append(self.x_settings)
        if self.keyboard.portal is not None:
            content.append(self.keyboard_settings_card())

    def release_settings_card(self):
        card = box(True, 12, "settings-card")
        card.append(label("Streamlux", "section-title"))
        card.append(label(f"Version {__version__}", "field-label"))
        try:
            path, appimage = running_launcher()
            caption = "AppImage" if appimage else "Launcher"
            source = label(f"{caption} · {path}", "subtle")
        except ValueError:
            source = label("Development launcher", "subtle")
        source.set_wrap(True)
        source.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        source.set_selectable(True)
        card.append(source)
        include_previews = Gtk.CheckButton(label="Include prereleases", active=not version_key(__version__)[3])
        card.append(include_previews)
        status = label("Check for a newer published version.", "subtle")
        status.set_wrap(True)
        card.append(status)
        actions = box(spacing=8)
        releases = Gtk.LinkButton(uri=RELEASES, label="View releases")

        def reset(_):
            status.set_text("Check for a newer published version.")
            releases.set_uri(RELEASES)
            releases.set_label("View releases")

        def check(_):
            include = include_previews.get_active()
            check_button.set_sensitive(False)
            include_previews.set_sensitive(False)
            status.set_text("Checking GitHub for releases…")
            releases.set_uri(RELEASES)
            releases.set_label("View releases")

            def finish(message, url=None):
                status.set_text(message)
                releases.set_uri(url or RELEASES)
                releases.set_label("View update" if url else "View releases")
                check_button.set_sensitive(True)
                include_previews.set_sensitive(True)
                return GLib.SOURCE_REMOVE

            def work():
                try:
                    message, url = check_result(latest_release(include))
                except (OSError, ValueError):
                    message, url = "Could not check for updates. Please try again.", None
                GLib.idle_add(finish, message, url)

            Thread(target=work, daemon=True).start()

        include_previews.connect("toggled", reset)
        check_button = button("Check for updates", check, "quiet")
        actions.append(check_button)
        actions.append(releases)
        card.append(actions)
        return card

    def build_screensaver_settings(self):
        card = box(True, 12, "settings-card")
        card.append(label("Deck screensaver", "section-title"))
        self.saver_preview = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True,
                                         height_request=115, halign=Gtk.Align.START)
        card.append(self.saver_preview)
        self.saver_status = label("", "subtle")
        self.saver_status.set_wrap(True)
        card.append(self.saver_status)
        actions = box(spacing=8)
        actions.append(button("Choose image or GIF", lambda _: self.pick_file(
            "Choose a deck screensaver", IMAGE_PATTERNS, self.choose_screensaver), "quiet"))
        self.saver_remove = button("Remove image", lambda _: self.apply_screensaver(
            replace(self.workspace.screensaver, asset=""), None), "quiet")
        actions.append(self.saver_remove)
        self.saver_test = button("Preview on deck", lambda _: self.set_deck_sleep(True), "quiet")
        actions.append(self.saver_test)
        card.append(actions)

        self.saver_fit = Gtk.DropDown.new_from_strings(("Fill display", "Fit entire image"))
        self.saver_fit.update_property([Gtk.AccessibleProperty.LABEL], ["Screensaver image fit"])
        self.saver_fit.set_halign(Gtk.Align.START)
        self.saver_fit_handler = self.saver_fit.connect("notify::selected", self.change_screensaver_settings)
        card.append(self.saver_fit)
        brightness = box(spacing=10)
        brightness.append(label("Idle brightness (%)", "field-label"))
        self.saver_brightness = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.saver_brightness.set_size_request(155, -1)
        self.saver_brightness.set_draw_value(True)
        self.saver_brightness.set_value_pos(Gtk.PositionType.RIGHT)
        self.saver_brightness.set_digits(0)
        self.saver_brightness.update_property([Gtk.AccessibleProperty.LABEL], ["Idle brightness percent"])
        self.saver_brightness_handler = self.saver_brightness.connect("value-changed",
                                                                      self.change_screensaver_settings)
        brightness.append(self.saver_brightness)
        card.append(brightness)
        self.saver_on_lock = Gtk.CheckButton(label="Start when the session locks")
        self.saver_lock_handler = self.saver_on_lock.connect("toggled", self.change_screensaver_lock)
        card.append(self.saver_on_lock)
        self.saver_lock_status = label("", "subtle")
        self.saver_lock_status.set_wrap(True)
        card.append(self.saver_lock_status)
        self.refresh_screensaver_settings()
        return card

    def load_screensaver(self):
        self.saver_artwork = None
        self.saver_error = ""
        if asset := self.workspace.screensaver.asset:
            try:
                data = read_artwork(self.store.screensavers / asset)
                self.saver_artwork = verify_artwork(asset, data)
            except (OSError, ValueError) as error:
                self.saver_error = f"Screensaver could not be opened. {error}"

    def refresh_screensaver_settings(self):
        settings = self.workspace.screensaver
        artwork = self.saver_artwork
        self.saver_remove.set_sensitive(bool(settings.asset))
        self.saver_fit.set_sensitive(artwork is not None)
        self.saver_brightness.set_sensitive(artwork is not None)
        for control, handler, value, set_value in (
            (self.saver_fit, self.saver_fit_handler, SCREENSAVER_FITS.index(settings.fit), self.saver_fit.set_selected),
            (self.saver_brightness, self.saver_brightness_handler, settings.brightness, self.saver_brightness.set_value),
            (self.saver_on_lock, self.saver_lock_handler, settings.on_lock, self.saver_on_lock.set_active),
        ):
            control.handler_block(handler)
            set_value(value)
            control.handler_unblock(handler)
        self.saver_preview.set_visible(artwork is not None)
        self.saver_lock_status.set_visible(settings.on_lock)
        self.saver_test.set_sensitive(artwork is not None and self.hardware.has_display and not self.session_locked)
        if artwork is None:
            self.saver_preview.set_paintable(None)
            self.saver_status.set_text(self.saver_error or "Blank display")
            self.saver_status.set_visible(True)
            return
        preview = artwork.frames[0].copy()
        preview.thumbnail((280, 115))
        with BytesIO() as data:
            preview.save(data, format="PNG")
            self.saver_preview.set_paintable(Gdk.Texture.new_from_bytes(GLib.Bytes.new(data.getvalue())))
        self.saver_status.set_text("Animated GIF" if len(artwork.frames) > 1 else "")
        self.saver_status.set_visible(len(artwork.frames) > 1)

    def choose_screensaver(self, path):
        try:
            name, artwork = store_artwork(self.store.screensavers, read_artwork(path))
        except (OSError, ValueError) as error:
            self.flash(str(error), True)
            return
        self.apply_screensaver(replace(self.workspace.screensaver, asset=name), artwork)

    def change_screensaver_settings(self, *_):
        selected = self.saver_fit.get_selected()
        if self.saver_artwork is not None and selected < len(SCREENSAVER_FITS):
            settings = replace(self.workspace.screensaver, fit=SCREENSAVER_FITS[selected],
                               brightness=round(self.saver_brightness.get_value()))
            self.apply_screensaver(settings, self.saver_artwork)

    def change_screensaver_lock(self, switch):
        settings = replace(self.workspace.screensaver, on_lock=switch.get_active())
        self.apply_screensaver(settings, self.saver_artwork)

    def apply_screensaver(self, settings, artwork):
        old = self.workspace.screensaver
        self.workspace.screensaver = settings
        if self.save():
            self.saver_artwork = artwork
            self.saver_error = ""
            if old.on_lock != settings.on_lock:
                self.configure_session_lock()
            for view in self.active_deck_views():
                self.stop_screensaver(view)
            self.schedule_sync()
        else:
            self.workspace.screensaver = old
        self.refresh_screensaver_settings()

    def configure_session_lock(self):
        if self.workspace.screensaver.on_lock:
            if self.session_lock_watch is None:
                self.saver_lock_status.set_text("Checking session lock status")
                self.session_lock_watch = SessionLock(self.session_lock_changed)
        elif self.session_lock_watch is not None:
            self.session_lock_watch.close()
            self.session_lock_watch = None
            self.session_lock_changed(False)

    def session_lock_changed(self, locked):
        if locked is None:
            status = ("Waiting for a confirmed unlock" if self.session_locked else "Session lock status is unavailable")
        else:
            status = "Session locked" if locked else "Session lock detection is active"
        self.saver_lock_status.set_text(status)
        if locked is None or locked == self.session_locked:
            return
        self.session_locked = locked
        views = self.active_deck_views()
        for view in views:
            view.hardware.set_input_locked(self.input_paused)
        if locked:
            self.pause_deck_input(views, "Device check canceled when the session locked.")
            for view in views:
                self.sleep_for_session_lock(view)
        else:
            for view in views:
                if view.lock_sleep_session is not None and view.lock_sleep_session is view.hardware.session:
                    self.set_deck_sleep(False, device=view)
                view.lock_sleep_session = None
                self.arm_deck_idle(view)
        self.refresh_deck()

    def pause_deck_input(self, views, reason):
        self.stop_usb_input_test()
        self.cancel_device_check(reason)
        for panel in self.control_panels():
            panel.cancel_inputs()
            panel.cancel_dismissal()
            panel.pause_artwork()
            if panel.runtime is not None:
                panel.runtime.folder_return.cancel()
        for view in views:
            view.key_gestures.cancel()
            view.clear_presses()
            view.folder_return.cancel()
            view.wake_release = None
            view.locked_presses.update(view.hardware.held_buttons)
            self.arm_deck_idle(view)
        self.sequences.stop()
        if self.text_paste.active is not None:
            self.text_paste.active.cancel()
        self.keyboard.release_keys()
        self.pending_switches.clear()
        self.window_actions.close()
        self.plugins.release_buttons()

    def system_sleep_changed(self, sleeping):
        self.system_sleeping = sleeping is True
        self.refresh_usb_problem()
        views = self.active_deck_views()
        for view in views:
            view.hardware.set_input_locked(self.input_paused)
        if sleeping:
            self.decks_asleep_before_suspend.update(
                view.sdk_id for view in views if view.hardware.sleeping and view.lock_sleep_session is None)
            self.pause_deck_input(views, "Device check canceled when the computer suspended.")
            self.wake_button.set_visible(False)
            return
        previous_contexts = self.plugins.visible_contexts()
        for view in views:
            view.hardware.invalidate_outputs()
        self.scan(now=True)
        self.refresh_deck()
        for view in self.active_deck_views():
            self.arm_deck_idle(view)
        if sleeping is False:
            self.plugins.system_did_wake(previous_contexts)

    def sleep_for_session_lock(self, view):
        if view.hardware.has_display and not view.hardware.sleeping:
            view.lock_sleep_session = view.hardware.session
            self.set_deck_sleep(True, device=view)

    def profile_settings_card(self):
        card = box(True, 12, "settings-card")
        card.append(label("Application profiles", "section-title"))
        self.profile_follow = Gtk.CheckButton(label="Switch the deck to the focused application's profile",
                                             active=self.workspace.follow_applications)
        self.profile_follow.connect("toggled", self.toggle_profile_follow)
        card.append(self.profile_follow)
        self.profile_follow_status = label("", "subtle")
        self.profile_follow_status.set_wrap(True)
        card.append(self.profile_follow_status)
        self.profile_link_name = label("", "field-label")
        self.profile_link_name.set_wrap(True)
        card.append(self.profile_link_name)
        controls = box(spacing=8)
        self.link_button = button("Choose application", lambda _: self.choose_profile_application(), "quiet")
        self.unlink_button = button("Remove link", lambda _: self.link_profile_application(self.profile, ""), "quiet")
        controls.append(self.link_button)
        controls.append(self.unlink_button)
        card.append(controls)
        if is_gnome_wayland(self.get_display()):
            setup = button("Install GNOME integration", lambda _: self.install_gnome_focus(), "quiet")
            setup.set_halign(Gtk.Align.START)
            card.append(setup)
            instructions = label("Enable Streamlux App Profiles in GNOME Extensions on GNOME Shell 46 or 50.",
                                 "subtle")
            instructions.set_wrap(True)
            card.append(instructions)
        return card

    def install_gnome_focus(self):
        try:
            install_extension()
        except (OSError, GLib.Error) as error:
            self.flash(f"GNOME integration could not be installed. {error}", True, timeout=0)
            return
        if isinstance(self.focus_watcher, GnomeFocus) and self.focus_identity is not None:
            self.flash("Streamlux App Profiles is enabled")
        else:
            self.flash("Sign out and back in, then enable Streamlux App Profiles in GNOME Extensions", timeout=0)

    def toggle_profile_follow(self, switch):
        self.workspace.follow_applications = switch.get_active()
        self.save()
        self.update_focus_watch()
        self.refresh_deck()
        if self.refresh_binding_controls is not None:
            self.refresh_binding_controls()

    def choose_profile_application(self, profile=None):
        profile = self.profile if profile is None else profile
        name = Path(profile.source_application).stem if not profile.application_id else ""
        hint = OPEN_APPLICATION_HINTS.get(name.casefold(), name)
        ApplicationChooser(self, lambda app: self.link_profile_application(profile, app.get_id()), hint).present()

    def link_profile_application(self, profile, application_id):
        if application_id and any(item is not profile and desktop_key(item.application_id) == desktop_key(application_id)
                                  for item in self.workspace.profiles):
            self.flash("This application is already linked to another profile", True)
            return
        before = self.workspace.snapshot()
        profile.application_id = application_id
        self.commit_edit("change linked application", before)

    def update_focus_watch(self):
        enabled = self.workspace.follow_applications and any(profile.application_id for profile in self.workspace.profiles)
        if enabled and self.focus_watcher is None:
            try:
                self.focus_watcher = watch_focus(self.get_display(), self.focus_changed)
            except (OSError, GLib.Error) as error:
                self.focus_error = str(error)
        elif not enabled:
            self.stop_focus_watch()

    def stop_focus_watch(self):
        if self.focus_watcher is not None:
            self.focus_watcher.close()
            self.focus_watcher = None
        self.focus_identity = None
        self.focus_error = ""

    def focus_changed(self, identity, error):
        if (identity, error) == (self.focus_identity, self.focus_error):
            return
        application_changed = identity != self.focus_identity
        self.focus_identity, self.focus_error = identity, error
        self.refresh_deck(application_changed=application_changed)
        if self.refresh_binding_controls is not None:
            self.refresh_binding_controls()

    def update_deck_view(self, view, linked, *, application_changed=False, sequence_key=None):
        if view.suppressed_focus is not None and view.suppressed_focus == self.focus_identity:
            linked = None
        else:
            view.suppressed_focus = None
        base, _ = self.base_deck_position(view)
        profile = linked or base
        device_changed = view.hardware.session is not view.deck_session
        if device_changed or (view.sdk_profiles and view.sdk_editor_origin != base.id):
            view.sdk_profiles.clear()
            view.sdk_pages.clear()
        profiles = {item.id for item in self.workspace.profiles if item.plugin_source}
        view.sdk_profiles[:] = [identity for identity in view.sdk_profiles if identity in profiles]
        view.sdk_pages = {identity: page for identity, page in view.sdk_pages.items() if identity in profiles}
        active = self.plugin_profile(view)
        context = (active.id, True) if active else (profile.id, linked is not None)
        profile_changed = (application_changed and active is None) or context != view.deck_context
        if view.hardware.deck and not self.system_sleeping and view.sdk_id in self.decks_asleep_before_suspend:
            self.decks_asleep_before_suspend.remove(view.sdk_id)
            self.set_deck_sleep(True, device=view)
        if device_changed:
            view.wake_release = None
            view.locked_presses.clear()
            if view.lock_sleep_session is not view.hardware.session:
                view.lock_sleep_session = None
            if self.session_locked:
                self.sleep_for_session_lock(view)
            view.pinned_folder_origins.clear()
            self.arm_deck_idle(view)
        if device_changed or (profile_changed and view.mixer is None):
            view.key_gestures.cancel()
            if profile_changed and (panel := self.panel_for_view(view)):
                panel.cancel_inputs()
                self.sequences.stop(panel=panel, except_key=sequence_key)
            view.clear_presses()
            self.sequences.stop(deck_only=True, device=view, except_key=sequence_key)
            if (self.text_paste.active is not None
                    and (self.paste_from_deck is view or (view is self.deck_view and profile_changed
                                                         and self.paste_from_deck is None))):
                self.text_paste.active.cancel()
        view.deck_context = context
        view.deck_session = view.hardware.session
        view.linked_profile_id = linked.id if linked is not None else ""

    def refresh_deck(self, *, application_changed=False, sequence_key=None):
        linked = match_profile(self.workspace.profiles, self.focus_identity)
        for view in self.active_deck_views():
            self.update_deck_view(view, linked, application_changed=application_changed, sequence_key=sequence_key)
        for panel in tuple(self.virtual_panels.values()):
            config = self.workspace.virtual_panels[panel.view.panel_id]
            if self.profile_by_id(config.profile_id) is None:
                self.destroy_control_panel(panel)
            else:
                self.update_deck_view(panel.view, None, sequence_key=sequence_key)
        linked = self.profile_by_id(self.deck_view.linked_profile_id)
        profile = linked or self.profile
        active = self.active_plugin_profile
        if active is not None and self.mixer is None:
            status = f"Deck uses bundled profile {active.name}"
        elif self.workspace.follow_applications:
            if linked is not None:
                status = f"Deck uses {profile.name}"
            elif self.focus_error:
                status = f"{self.focus_error}. Deck uses {profile.name}."
            elif self.focus_watcher is None:
                status = "Link an application to one of your profiles to start switching"
            else:
                status = f"Deck uses {profile.name} for unlinked apps"
        else:
            status = "The deck uses the profile selected in the editor"
        self.profile_follow_status.set_text(status)
        self.profile_link_name.set_text(f"Selected profile · {self.profile.name}")
        application_id = self.profile.application_id
        app = desktop_application(application_id)
        self.link_button.set_label(app.get_display_name() if app is not None else application_id or "Choose application")
        hint = application_setup(self.profile)
        self.link_button.set_tooltip_text(application_id or hint or "Link an installed application to the selected profile")
        self.unlink_button.set_sensitive(bool(application_id) and not self.profile.readonly)
        self.link_button.set_sensitive(not self.profile.readonly)
        self.wake_button.set_visible(self.hardware.sleeping and not self.input_paused)
        brightness_visible = not self.layout.is_pedal
        self.brightness_bar.set_visible(brightness_visible)
        self.brightness.set_visible(brightness_visible)
        self.saver_test.set_sensitive(self.saver_artwork is not None and self.hardware.has_display
                                      and not self.session_locked)
        self.sync_deck_controls()

    def sync_deck_controls(self):
        self.refresh_tray_panels()
        views = self.active_deck_views()
        panels = tuple(panel.view for panel in self.virtual_panels.values() if panel.get_visible())
        for view in (*views, *panels):
            self.update_mixer_page(view)
            self.update_room_dials(view)
            self.update_claude_dials(view)
            self.update_media_dials(view)
            profile, page = self.deck_position(view)
            view.folder_return.visit(self.folder_position(view, profile, page))
        self.refresh_mixer_button()
        profile = self.deck_profile
        sdk_device = self.deck_view.sdk_id
        page = profile.visible_page(self.deck_page)
        showing_test_pattern = self.checking_device(self.deck_view) and self.device_check.test_pattern
        plugin_page = Page("Device check") if showing_test_pattern else page
        layout = self.layout
        fitted = layout if self.mixer is not None else fit_profile(layout, profile)
        plugin_profile = self.mixer is None and self.active_plugin_profile is not None
        deck_override = (self.deck_view.linked_profile_id or plugin_profile) and self.mixer is None
        self.active_profile.set_text(f"Deck · {profile.name}" if deck_override else profile.name)
        self.active_profile.set_tooltip_text(f"{profile.name} · {page.name}")
        self.return_profile.set_visible(plugin_profile)
        self.panel_context = (profile.id, page.id, fitted)
        additional = []
        for view in views[1:]:
            other, current = self.deck_position(view)
            additional.append((view.sdk_id, other.visible_page(current), view.hardware.layout))
        for view in panels:
            other, current = self.deck_position(view)
            layout = self.virtual_panel_layout(view)
            name = self.workspace.virtual_panels[view.panel_id].name
            device_layout = replace(layout, name=name, model_name=layout.model_name or layout.name)
            additional.append((view.sdk_id, other.visible_page(current), device_layout))
        if self.hardware.deck:
            self.plugins.sync(plugin_page, sdk_device, layout, controls=fitted if fitted != layout else None,
                              additional=additional)
        else:
            self.plugins.sync(plugin_page, sdk_device, fitted, additional=additional)
        self.refresh_dial_feedback()
        deck_visible = self.hardware.deck is not None or self.panel_visible
        clock_pages = [(sdk_device, page, fitted)] if deck_visible else []
        self.deck_has_clock = any(
            (grid.infobar and shown.infobar is not None and shown.infobar.kind == "clock")
            or any(binding.kind == "clock" for binding in (*shown.keys.values(), *shown.visible_dials().values()))
            for _, shown, grid in (*clock_pages, *additional))
        self.deck_has_second_clock = any(
            clocks.show_seconds(binding) for _, shown, _ in (*clock_pages, *additional)
            for binding in (*shown.keys.values(), *shown.visible_dials().values()))
        visible = (*views, *panels) if deck_visible else (*views[1:], *panels)
        self.deck_has_media_strip = any(self.media_strips(view) and self.deck_layout(view).dials for view in visible)
        self.update_clock_timer()
        self.update_visible_monitors()
        self.update_device_check()
        self.schedule_sync()

    @staticmethod
    def displayed_audio_targets(page, layout):
        keys = (page.keys.get(layout.key_address_at(index)) for index in range(layout.rows * layout.columns))
        dials = (page.dial_binding(i, mode) for i in range(layout.dials) for mode in DIAL_MODES)
        return {target for binding in (*keys, *dials) if (target := audio_target(binding))}

    def update_visible_monitors(self, *_):
        targets, channels, moderation_channels, system = set(), set(), set(), set()
        obs_targets = set()
        launchers = set()
        visible_mixers = set()
        integrations = set()

        def watch(page, layout):
            targets.update(self.displayed_audio_targets(page, layout))
            keys = page.keys
            for index in range(layout.rows * layout.columns):
                binding = keys.get(layout.key_address_at(index))
                if binding is not None:
                    integrations.add(binding.kind)
                    if binding.kind == "app" and binding.value:
                        launchers.add(binding.value)
                channel = viewer_channel(binding)
                if channel is not None:
                    channels.add(channel)
                channel = moderation_channel(binding)
                if channel is not None:
                    moderation_channels.add(channel)
                if target := monitor_target(binding):
                    system.add(target)
                if target := ObsFeedbackTarget.from_binding(binding):
                    obs_targets.add(target)
            integrations.update(binding.kind for binding in page.visible_dials().values())

        def watch_view(view, layout):
            profile, current = self.deck_position(view)
            watch(self.deck_controls(view, profile, current), layout)
            if view.room_dials is not None:
                integrations.add("ha_room_channel")
            if view.claude_dials is not None:
                integrations.add("claude_session_channel")
            if isinstance(view.mixer, ApplicationMixer):
                visible_mixers.add(view.mixer)
            elif view.mixer_dials is not None:
                visible_mixers.add(view.mixer_dials.mixer)

        if not self.app.exiting:
            if self.get_visible() and self.views.get_visible_child_name() == "deck":
                watch(self.profile.visible_page(self.page), self.editor_layout)
            if self.panel_visible:
                watch_view(self.deck_view, self.panel_context[2])
            for panel in self.virtual_panels.values():
                if panel.get_visible():
                    watch_view(panel.view, self.virtual_panel_layout(panel.view))
            for view in self.active_deck_views():
                if view.hardware.deck and not view.hardware.sleeping:
                    watch_view(view, view.hardware.layout)
        if not self.app.exiting and (owner := self.audio_devices.solo_owner) is not None and owner not in visible_mixers:
            self.release_mixer_solo(owner)
        self.audio_monitor.watch(targets, discover=bool(visible_mixers))
        self.twitch.watch(channels)
        self.twitch_modes.watch(moderation_channels)
        self.system_monitor.watch(system)
        self.obs_monitor.watch(None if self.obs_config_error else self.obs_settings, obs_targets)
        self.plugins.application_monitor.watch_launchers(launchers, self.redraw_feedback)
        if integrations.intersection(HA_ACTIONS) and not self.app.exiting:
            self.home_assistant.observe()
        tracking_claude = bool(integrations.intersection(CLAUDE_ACTIONS) or any(
            isinstance(view.mixer, NativeRack) and view.mixer.kind == "claude_rack"
            for view in (*self.active_deck_views(), *(panel.view for panel in self.virtual_panels.values()))))
        if tracking_claude and self.claude_timer is None and not self.app.exiting:
            self.claude_sessions.refresh()
            self.claude_timer = GLib.timeout_add_seconds(3, self.refresh_claude_index)
        elif not tracking_claude and self.claude_timer is not None:
            GLib.source_remove(self.claude_timer)
            self.claude_timer = None

    def update_mixer_page(self, view=None):
        view = view or self.deck_view
        changed = self.update_mixer_dials(view)
        if view.mixer is None:
            return changed
        monitor = self.audio_monitor
        status = monitor.status.text if monitor.status else None
        options = {"playing": monitor.playing}
        if isinstance(view.mixer, ApplicationMixer):
            options["solo"] = self.audio_devices.solo_target
        updated = view.mixer.update(self.deck_layout(view), monitor.applications, status, **options)
        if updated:
            view.key_gestures.cancel()
        return updated or changed

    def update_mixer_dials(self, view):
        profile, page = self.deck_position(view)
        layout = self.deck_layout(view)
        slots = () if view.mixer is not None or self.checking_device(view) else mixer_dial_slots(
            profile.visible_page(page), layout)
        context = (profile.id, page.id)
        group = view.mixer_dials
        changed = False
        if group is not None and (not slots or (group.context, group.slots) != (context, slots)
                                  or group.settings != page.mixer_settings):
            self.release_mixer_solo(group.mixer)
            view.mixer_dials = group = None
            changed = True
        if not slots:
            return changed
        if group is None:
            view.mixer_dials = group = MixerDialGroup(context, slots, page.mixer_settings)
        monitor = self.audio_monitor
        status = monitor.status.text if monitor.status else None
        return group.update(layout, monitor.applications, status, playing=monitor.playing,
                            solo=self.audio_devices.solo_target) or changed

    def room_connection(self):
        hub = self.home_assistant
        return hub.url, hub.token, hub.dashboard

    def update_room_dials(self, view):
        if self.app.exiting or view.mixer is not None or self.checking_device(view):
            view.room_dials = None
            return
        profile, page = self.deck_position(view)
        slots, default = room_dial_config(profile.visible_page(page), self.deck_layout(view).dials)
        if not slots:
            view.room_dials = None
            return
        context, connection = (profile.id, page.id), self.room_connection()
        group = view.room_dials
        if group is None or (group.context, group.slots, group.default, group.connection) != (context, slots, default, connection):
            view.room_dials = group = RoomDialGroup(context, slots, default, connection)
        panel = self.panel_for_view(view)
        visible = view.hardware.deck is not None or panel is not None and panel.get_visible()
        saved_default, chosen = view.room_selections.get(context, (default, default))
        target = chosen if saved_default == default else default
        if visible and not group.target and target and all(connection[:2]):
            self.select_inline_room(view, group, target, explicit=False)

    def update_claude_dials(self, view):
        profile, page = self.deck_position(view)
        slots = () if view.mixer is not None or self.checking_device(view) else claude_dial_slots(
            profile.visible_page(page), self.deck_layout(view).dials)
        if not slots:
            view.claude_dials = None
            return
        context = profile.id, page.id
        group = view.claude_dials
        if group is None or (group.context, group.slots) != (context, slots):
            view.claude_dials = group = InlineDialGroup(context, slots)
        group.update_entries(session_entries(self.claude_sessions.running_slots(), running_only=True))

    def select_inline_room(self, view, group, target, *, explicit=True):
        hub = self.home_assistant
        request = group.begin(target)
        self.clear_inline_dial_presses(view)
        self.schedule_sync()

        def available():
            if (self.app.exiting or self.checking_device(view) or view.room_dials is not group
                    or group.request is not request or group.connection != self.room_connection()):
                return False
            profile, page = self.deck_position(view)
            return group.context == (profile.id, page.id)

        def found(rooms, error):
            if not available():
                return
            room = matching_room(rooms, target)
            entities = {} if error else rooms.get(room, {})
            if room is None and not error:
                error = "Home Assistant room not found"
            group.show(room, entities, hub.state_text, error)
            if explicit:
                if error:
                    self.flash(error, True)
                else:
                    view.room_selections[group.context] = (group.default, target)
            self.schedule_sync()

        try:
            hub.rooms(found, available=available)
        except (OSError, ValueError, GLib.Error) as error:
            found({}, str(error))

    def update_media_dials(self, view):
        profile, page = self.deck_position(view)
        old = view.media_dials
        current = {}
        if view.mixer is None and not self.checking_device(view):
            controls = self.deck_controls(view, profile, page)
            for player, roles in page_media_dials(controls, self.deck_layout(view).dials).items():
                context = profile.id, page.id, player, roles
                strip = old.pop(context, None)
                settings = {"media_player": player, "media_direct": True}
                current[context] = strip or MediaStripState(Binding("media_now_playing", settings=settings), roles=roles)
        for strip in old.values():
            strip.cancel_scrub()
        view.media_dials = current

    @staticmethod
    def media_strips(view):
        if isinstance(view.mixer, NativeRack) and view.mixer.media_strip is not None:
            return (view.mixer.media_strip,)
        return tuple(view.media_dials.values())

    def media_strip_for(self, view, index):
        return next((strip for strip in self.media_strips(view) if not strip.slots or index in strip.slots), None)

    def audio_widget(self, binding, *, compact=False):
        face = label("", "audio-level", 1 if compact else .5)
        face.set_ellipsize(3)
        face.set_single_line_mode(compact)
        face.set_max_width_chars(9 if compact else 13)
        self.audio_widgets.append((binding, face))
        return face

    def refresh_audio_widgets(self):
        for binding, face in self.audio_widgets:
            reading = audio_reading(binding, self.audio_monitor.readings)
            text = reading.text if face.get_single_line_mode() else reading.lines
            if face.get_text() != text or face.get_tooltip_text() != reading.summary:
                face.set_text(text)
                face.set_tooltip_text(reading.summary)
                face.set_css_classes(["audio-level", reading.color])

    def refresh_audio_feedback(self):
        self.refresh_audio_widgets()
        if (self.audio_monitor.discover and self.audio_monitor.status is None and not self.app.exiting
                and (request := self.audio_devices.refresh_solo(self.audio_monitor.mutes))):
            request.callback = self.audio_solo_streams_changed
        views = (*self.active_deck_views(), *(panel.view for panel in self.virtual_panels.values() if panel.get_visible()))
        changed = [self.update_mixer_page(view) for view in views]
        if any(changed):
            self.sync_deck_controls()
        else:
            self.schedule_sync()

    def refresh_twitch_widgets(self):
        for binding, face in self.twitch_widgets:
            reading = self.twitch.binding_reading(binding)
            face.set_text(reading.text)
            face.set_tooltip_text(reading.detail)
            face.set_css_classes(["audio-level", reading.color])
            face.update_property([Gtk.AccessibleProperty.LABEL], [f"{reading.text} · {reading.detail or 'Twitch'}"])

    def refresh_twitch_feedback(self):
        self.refresh_twitch_widgets()
        self.twitch_modes.account_changed()
        if self.twitch_status is not None and self.twitch_login is None:
            account = self.twitch.session
            self.twitch_status.set_text(self.twitch.settings_error or self.twitch.error
                                        or (f"Connected as {account.login}" if account else ""))
            self.twitch_disconnect.set_sensitive(account is not None)
        self.schedule_sync()

    def telemetry_reading(self, binding):
        if binding is not None and binding.kind == "claude_usage":
            return claude_usage_reading(self.claude_sessions.sessions, binding.value)
        return self.system_monitor.binding_reading(binding)

    def refresh_telemetry_widgets(self):
        for binding, face in self.telemetry_widgets:
            reading = self.telemetry_reading(binding)
            face.set_text("\n".join(reading.lines))
            face.set_tooltip_text(reading.summary)
            face.set_css_classes(["audio-level", reading.color])
            face.update_property([Gtk.AccessibleProperty.LABEL], [reading.summary])

    def refresh_system_feedback(self):
        self.refresh_telemetry_widgets()
        self.schedule_sync()

    def refresh_live_key_feedback(self):
        page = self.profile.visible_page(self.page)
        if any(binding.kind in MEDIA_PLAY_PAUSE for binding in page.keys.values()) or any(
               self.live_key_alternate(page.keys.get(address)) != face
               for address, face in self.editor_live_faces.items()):
            self.redraw_plugin()
        else:
            self.refresh_action_status(page)
        self.schedule_sync()

    def refresh_claude_index(self):
        self.claude_sessions.refresh()
        return GLib.SOURCE_CONTINUE

    def refresh_claude_sessions(self):
        self.claude_strip.retain_waiting(self.claude_sessions.sessions)
        self.sync_deck_controls()
        self.redraw_plugin()

    def update_clock_timer(self):
        bar = self.profile.infobar_source(self.page).infobar
        if self.clock_widgets or self.deck_has_clock or self.deck_has_media_strip or (
                self.editor_infobar is not None and bar and bar.kind == "clock"):
            if self.clock_source is None:
                self.clock_source = GLib.timeout_add_seconds(1, self.tick_clocks)
        elif self.clock_source is not None:
            GLib.source_remove(self.clock_source)
            self.clock_source = None

    def refresh_clock_widgets(self, now=None, *, seconds_only=False):
        now = now or clocks.clock_now()
        if self.editor_infobar is not None and not seconds_only:
            self.editor_infobar.sync(self.page_infobar(self.profile, self.page, now))
        for binding, face, caption, size in self.clock_widgets:
            if seconds_only and not clocks.show_seconds(binding):
                continue
            reading = clocks.clock_reading(binding, now)
            if isinstance(face, Gtk.Picture):
                image = paint_clock((size, size), replace(binding, show_title=False), reading)
                buffer = BytesIO()
                image.save(buffer, format="PNG")
                face.set_paintable(Gdk.Texture.new_from_bytes(GLib.Bytes.new(buffer.getvalue())))
                face.update_property([Gtk.AccessibleProperty.LABEL], [reading.text])
            else:
                face.set_text(reading.text)
            if caption is not None:
                caption.set_text(reading.caption)

    def clock_widget(self, binding, caption, *, size):
        if clocks.clock_format(binding.settings) == "analog":
            face = Gtk.Picture(width_request=size, height_request=size, can_shrink=False)
            face.set_halign(Gtk.Align.CENTER)
        else:
            face = label("", "clock-time", .5)
        self.clock_widgets.append((binding, face, caption, size))
        return face

    def tick_clocks(self):
        now = clocks.clock_now()
        minute = (int(now.timestamp()) // 60, now.astimezone().utcoffset())
        minute_changed = minute != self.clock_minute
        if minute_changed:
            self.clock_minute = minute
        self.refresh_clock_widgets(now, seconds_only=not minute_changed)
        if self.deck_has_media_strip:
            for view in (*self.active_deck_views(), *(panel.view for panel in self.control_panels() if panel.get_visible())):
                if not view.hardware.sleeping:
                    for strip in self.media_strips(view):
                        self.media.refresh_position(strip.binding)
        if self.deck_has_media_strip or self.deck_has_second_clock or (self.deck_has_clock and minute_changed):
            self.schedule_sync()
        return GLib.SOURCE_CONTINUE

    def countdown_widget(self, binding, caption):
        face = label("", "clock-time", .5)
        self.countdown_widgets.append((binding, face, caption))
        return face

    def refresh_countdown_widgets(self):
        for binding, face, caption in self.countdown_widgets:
            reading = self.countdown_frames.get(id(binding)) or countdowns.idle_reading(binding)
            face.set_text(reading.text)
            if caption is not None:
                caption.set_text(reading.caption(binding))

    def update_countdowns(self):
        for binding in self.countdowns.expire():
            self.flash(f"{binding.title or 'Timer'} finished")
            try:
                self.play_countdown_alarm(binding)
            except (OSError, ValueError, GLib.Error) as error:
                self.flash(f"Timer finished. {error}", True)
        frames = self.countdowns.frames()
        if self.countdown_frames != frames:
            for identity in self.countdown_frames.keys() - frames.keys():
                self.soundboard.stop(("countdown", identity))
            self.countdown_frames = frames
            self.refresh_countdown_widgets()
            self.schedule_sync()
        if self.countdown_source is None and self.countdowns.running:
            self.countdown_source = GLib.timeout_add(200, self.tick_countdowns)

    def tick_countdowns(self):
        self.update_countdowns()
        if self.countdowns.running:
            return GLib.SOURCE_CONTINUE
        self.countdown_source = None
        return GLib.SOURCE_REMOVE

    def power_hold_advancing(self):
        gestures = [view.key_gestures for view in self.active_deck_views()]
        gestures.extend(panel.gestures for panel in self.control_panels() if panel.get_visible())
        return any(not hold.armed for source in gestures for hold in source.power_holds().values())

    def refresh_power_holds(self):
        if self.app.exiting:
            return
        self.schedule_sync()
        if self.power_hold_source is None and self.power_hold_advancing():
            self.power_hold_source = GLib.timeout_add(100, self.tick_power_holds)

    def tick_power_holds(self):
        if not self.app.exiting:
            self.schedule_sync()
            if self.power_hold_advancing():
                return GLib.SOURCE_CONTINUE
        self.power_hold_source = None
        return GLib.SOURCE_REMOVE

    def reset_countdown(self, binding):
        self.countdowns.reset(binding)
        self.update_countdowns()

    def play_countdown_alarm(self, binding):
        mode = countdowns.alarm_mode(binding.settings)
        if mode == "none":
            return
        path = binding.settings.get("timer_file") if mode == "custom" else ""
        asset = binding.settings.get("sound_asset") if mode == "custom" else ""
        if not asset and (not isinstance(path, str) or not path):
            if self.countdown_audio is None:
                self.countdown_audio = TemporaryDirectory(prefix="streamlux-chime-")
            chime = Path(self.countdown_audio.name) / "chime.wav"
            if not chime.exists():
                countdowns.write_chime(chime)
            path = str(chime)
        clip = Binding("sound", binding.title or "Timer alarm", path or "",
                       settings={"actionType": 2, "sound_asset": asset or ""})
        delivery = self.soundboard.play(clip, ("countdown", id(binding)))
        if delivery is not None:
            delivery.callback = lambda error: self.flash(f"Timer alarm could not play. {error}", True) if error else None

    def keyboard_settings_card(self):
        card = box(True, 12, "settings-card")
        card.append(label("Desktop input", "section-title"))
        instructions = label("Your desktop will ask for permission to send shortcuts and mouse wheel events.",
                             "subtle")
        instructions.set_wrap(True)
        card.append(instructions)
        controls = box(True, 8)
        controls.set_halign(Gtk.Align.START)
        self.allow_mouse_wheel = Gtk.CheckButton(label="Include mouse wheel control")
        controls.append(self.allow_mouse_wheel)
        controls.append(button("Allow keyboard control", self.allow_shortcuts, "quiet"))
        controls.append(button("Allow keyboard and clipboard control",
                               lambda _: self.allow_shortcuts(None, clipboard=True), "quiet"))
        controls.append(button("Disable desktop input", self.disable_shortcuts, "quiet"))
        card.append(controls)
        self.shortcut_access = label("Desktop input control is off", "subtle")
        self.shortcut_access.set_wrap(True)
        card.append(self.shortcut_access)
        return card

    def report_shortcut_access(self, message):
        self.shortcut_access.set_text(message)

    def allow_shortcuts(self, _, *, clipboard=False):
        if self.text_paste.active is not None:
            self.report_shortcut_access("Wait for the text paste to finish")
            return
        try:
            self.keyboard.portal.enable(clipboard=clipboard, pointer=self.allow_mouse_wheel.get_active())
        except GLib.Error as error:
            self.report_shortcut_access(f"Keyboard portal unavailable. {error.message}")

    def disable_shortcuts(self, _):
        if self.text_paste.finish_before(self.keyboard.close):
            return
        self.keyboard.close()

    def record_shortcut(self, entry):
        dialog = Gtk.Dialog(title="Record shortcut", modal=True, transient_for=entry.get_root(), default_width=390)
        dialog.add_css_class("streamlux")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        dialog.connect("response", lambda *_: dialog.destroy())
        content = box(True, css="dialog-body")
        instructions = label("Press a shortcut, or hold and release one or more modifier keys.", "subtle")
        instructions.set_wrap(True)
        content.append(instructions)
        dialog.get_content_area().append(content)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        modifiers = {}

        def finish(shortcut):
            entry.set_text(shortcut)
            dialog.destroy()

        def capture(_, key, code, state):
            if shortcut := captured_shortcut(key, state):
                finish(shortcut)
            elif key in CAPTURE_MODIFIERS:
                modifiers[code] = CAPTURE_MODIFIERS[key]
            return True

        def release(_, _key, code, _state):
            if code in modifiers:
                finish("+".join(modifiers.values()))

        keys.connect("key-pressed", capture)
        keys.connect("key-released", release)
        dialog.add_controller(keys)
        dialog.present()

    def home_assistant_settings_card(self):
        card = box(True, 8, "settings-card")
        card.append(label("Home Assistant", "section-title"))
        hub = self.home_assistant
        url = Gtk.Entry(text=hub.url, placeholder_text="https://homeassistant.example.org")
        self.home_assistant_url = url
        token = Gtk.PasswordEntry(text=hub.token, placeholder_text="Long-lived access token", show_peek_icon=True)
        dashboard = Gtk.Entry(text=hub.dashboard, placeholder_text="Optional, e.g. dashboard-home/lights")
        for caption, field in (("Server URL", url), ("Access token", token), ("Dashboard path", dashboard)):
            card.append(label(caption, "field-label"))
            card.append(field)

        status = label("", "subtle")
        status.set_wrap(True)
        status.set_visible(False)

        def display_status(text, *, busy=False):
            status.set_text(text)
            status.set_visible(True)
            for field in (url, token, dashboard, save_button):
                field.set_sensitive(not busy)

        def save(_):
            display_status("Checking Home Assistant connection…", busy=True)
            try:
                hub.save_connection(url.get_text(), token.get_text(), dashboard.get_text(), checked)
            except (OSError, ValueError, GLib.Error) as error:
                checked(str(error))

        def checked(error):
            if not error:
                url.set_text(hub.url)
                token.set_text(hub.token)
                dashboard.set_text(hub.dashboard)
                for view in (*self.active_deck_views(), *(panel.view for panel in self.virtual_panels.values())):
                    view.room_selections.clear()
                    view.room_dials = None
                self.sync_deck_controls()
            message = error or ("Home Assistant connected" if hub.url else "Home Assistant connection cleared")
            display_status(message)
            self.flash(message, bool(error))

        save_button = button("Save connection", save, "quiet")
        card.append(save_button)
        card.append(status)
        return card

    def obs_settings_card(self):
        card = box(True, 12, "settings-card")
        card.append(label("OBS Studio", "section-title"))
        instructions = label("Enable the WebSocket server in OBS under Tools.", "subtle")
        instructions.set_wrap(True)
        card.append(instructions)
        card.append(label("Local port", "field-label"))
        port = Gtk.SpinButton.new_with_range(1, 65535, 1)
        port.set_value(self.obs_settings.port)
        port.set_halign(Gtk.Align.START)
        port.update_property([Gtk.AccessibleProperty.LABEL], ["Local OBS port"])
        card.append(port)
        card.append(label("WebSocket password", "field-label"))
        password = Gtk.PasswordEntry(show_peek_icon=True)
        password.set_text(self.obs_settings.password)
        password.update_property([Gtk.AccessibleProperty.LABEL], ["OBS WebSocket password"])
        card.append(password)
        card.append(label("Screenshot folder", "field-label"))
        folder = Gtk.Entry(placeholder_text=str(default_screenshot_folder()))
        folder.set_text(self.obs_settings.screenshot_folder)
        folder.update_property([Gtk.AccessibleProperty.LABEL], ["OBS screenshot folder"])
        card.append(folder)
        card.append(button("Choose screenshot folder", lambda _: self.pick_file(
            "Choose OBS screenshot folder", (), lambda path: folder.set_text(str(path)),
            folders=True, parent=folder.get_root()), "quiet"))
        controls = box(spacing=8)
        card.append(controls)
        status = label(self.obs_config_error, "subtle")
        status.set_wrap(True)
        card.append(status)

        def result(data, error):
            version = data.get("obsVersion") if data else None
            status.set_text(error or (f"Connected to OBS {version}" if version else "Connected to OBS"))

        def connect(_):
            try:
                self.obs.request(ObsSettings(port.get_value_as_int(), password.get_text()), "GetVersion",
                                 callback=result)
                status.set_text("Connecting to OBS…")
            except ValueError as error:
                status.set_text(str(error))

        def save_settings(_):
            try:
                settings = ObsSettings(port.get_value_as_int(), password.get_text(), folder.get_text())
                settings.save(self.obs_path)
            except (OSError, ValueError) as error:
                status.set_text(f"Could not save OBS settings. {error}")
                return
            self.obs_settings = settings
            self.obs_config_error = ""
            self.update_visible_monitors()
            status.set_text("OBS settings saved")

        controls.append(button("Test connection", connect, "quiet"))
        controls.append(button("Save OBS settings", save_settings, "quiet"))
        return card

    def checked_obs_settings(self):
        if self.obs_config_error:
            raise ValueError(f"{self.obs_config_error}. Save the connection details in Settings.")
        return self.obs_settings

    def tipeee_settings_card(self):
        card = box(True, 12, "settings-card")
        card.append(label("TipeeeStream", "section-title"))
        card.append(label("API key", "field-label"))
        key = Gtk.PasswordEntry(show_peek_icon=True)
        key.set_text(self.tipeee_settings.api_key)
        key.update_property([Gtk.AccessibleProperty.LABEL], ["TipeeeStream API key"])
        card.append(key)
        controls = box(spacing=8)
        card.append(controls)
        status = label(self.tipeee_config_error, "subtle")
        status.set_wrap(True)
        card.append(status)

        def result(catalog, error):
            status.set_text(error or f"Connected as {catalog.username}")

        def connect(_):
            try:
                self.tipeee.catalog(TipeeeSettings(key.get_text().strip()), result)
            except ValueError as error:
                status.set_text(str(error))
                return
            status.set_text("Connecting to TipeeeStream…")

        def save_settings(_):
            if self.tipeee.active:
                status.set_text("Wait for the current TipeeeStream request to finish")
                return
            try:
                settings = TipeeeSettings(key.get_text().strip())
                settings.save(self.tipeee_path)
            except (OSError, ValueError) as error:
                status.set_text(f"Could not save TipeeeStream settings. {error}")
                return
            self.tipeee_settings = settings
            self.tipeee_config_error = ""
            status.set_text("TipeeeStream settings saved")

        controls.append(button("Test TipeeeStream connection", connect, "quiet"))
        controls.append(button("Save TipeeeStream settings", save_settings, "quiet"))
        return card

    def checked_tipeee_settings(self):
        if self.tipeee_config_error:
            raise ValueError(f"{self.tipeee_config_error}. Save your API key in Settings.")
        return self.tipeee_settings

    def twitch_settings_card(self):
        card = box(True, 12, "settings-card")
        card.append(label("Twitch", "section-title"))
        card.append(Gtk.LinkButton(uri="https://dev.twitch.tv/console/apps", label="Register a public Twitch app"))
        card.append(label("OAuth redirect URL", "field-label"))
        redirect = Gtk.Entry(text=f"http://localhost:{CALLBACK_PORT}{CALLBACK_PATH}", editable=False)
        redirect.update_property([Gtk.AccessibleProperty.LABEL], ["Twitch OAuth redirect URL"])
        card.append(redirect)
        card.append(label("Twitch client ID", "field-label"))
        client_id = Gtk.Entry(text=self.twitch.session.client_id if self.twitch.session else "")
        client_id.update_property([Gtk.AccessibleProperty.LABEL], ["Twitch client ID"])
        card.append(client_id)
        account = self.twitch.session
        card.append(label("Optional permissions for chat keys", "field-label"))
        permissions = {}
        for scope, title in CHAT_PERMISSIONS.items():
            control = Gtk.CheckButton(label=title, active=bool(account and scope in account.scopes))
            card.append(control)
            permissions[scope] = control
        controls = box(spacing=8)
        card.append(controls)
        link = Gtk.LinkButton(label="Open Twitch sign-in", visible=False)
        card.append(link)
        status = label(self.twitch.settings_error or (f"Connected as {account.login}" if account else ""), "subtle")
        status.set_wrap(True)
        self.twitch_status = status
        card.append(status)

        def reset():
            self.twitch_login = None
            sign_in.set_sensitive(True)
            client_id.set_sensitive(True)
            for control in permissions.values():
                control.set_sensitive(True)
            disconnect.set_sensitive(self.twitch.session is not None)
            cancel.set_visible(False)
            link.set_visible(False)
            link.set_uri("")

        def done(session, error):
            if not error:
                try:
                    self.twitch.install(session)
                except OSError:
                    error = "Could not save your Twitch account"
                else:
                    for scope, control in permissions.items():
                        control.set_active(scope in session.scopes)
            reset()
            status.set_text(error or f"Connected as {session.login}")

        def connect(_):
            scopes = tuple(scope for scope, control in permissions.items() if control.get_active())
            try:
                self.twitch_login = TwitchLogin(self.twitch.client, client_id.get_text().strip(), done, scopes=scopes)
            except ValueError as error:
                status.set_text(str(error))
                return
            sign_in.set_sensitive(False)
            client_id.set_sensitive(False)
            for control in permissions.values():
                control.set_sensitive(False)
            disconnect.set_sensitive(False)
            cancel.set_visible(True)
            link.set_uri(self.twitch_login.url)
            link.set_visible(True)
            status.set_text("Complete Twitch sign-in in your browser")

        def cancel_login(_):
            if self.twitch_login is not None:
                self.twitch_login.close()
            reset()
            self.refresh_twitch_feedback()

        def disconnect_account(_):
            try:
                self.twitch.install(None)
            except OSError:
                status.set_text("Could not clear the local Twitch account settings")
                return
            disconnect.set_sensitive(False)
            status.set_text("Twitch account disconnected from Streamlux")

        sign_in = button("Connect Twitch", connect, "quiet")
        disconnect = button("Disconnect Twitch", disconnect_account, "quiet")
        disconnect.set_sensitive(account is not None)
        self.twitch_disconnect = disconnect
        cancel = button("Cancel sign-in", cancel_login, "quiet")
        cancel.set_visible(False)
        for control in (sign_in, disconnect, cancel):
            controls.append(control)
        return card

    def request_obs(self, name, arguments=None, callback=None, *, collection=""):
        return self.obs.request(self.checked_obs_settings(), name, arguments, callback, collection=collection)

    def choose_obs_target(self, entry, target, *, on_selected=None):
        scene = target == "scene"

        def selected(data, error):
            owner = entry.get_root()
            if owner is None:
                return
            if error:
                self.flash(error, True)
                return
            items = data.get("scenes" if scene else "inputs", [])
            if not isinstance(items, list):
                self.flash(f"OBS returned an invalid {target} list", True)
                return
            field = "sceneName" if scene else "inputName"
            names = [item[field] for item in (reversed(items) if scene else items) if isinstance(item, dict)
                     and isinstance(item.get(field), str) and item[field].strip()]
            if not scene:
                names.sort(key=str.casefold)
            if not names:
                self.flash(f"OBS has no {target}s in the current collection", True)
                return
            dialog = Gtk.Dialog(title=f"Choose OBS {target}", modal=True, transient_for=owner, default_width=390)
            dialog.add_css_class("streamlux")
            dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
            dialog.add_button(f"Use {target}", Gtk.ResponseType.OK).add_css_class("accent")
            content = box(True, css="dialog-body")
            picker = Gtk.DropDown.new_from_strings(names)
            picker.set_enable_search(True)
            if entry.get_text() in names:
                picker.set_selected(names.index(entry.get_text()))
            content.append(picker)
            dialog.get_content_area().append(content)

            def use_target(_, response):
                if response == Gtk.ResponseType.OK:
                    entry.set_text(names[picker.get_selected()])
                    if on_selected is not None:
                        on_selected()
                dialog.destroy()

            dialog.connect("response", use_target)
            dialog.present()

        try:
            self.request_obs("GetSceneList" if scene else "GetInputList", callback=selected)
        except ValueError as error:
            self.flash(str(error), True)

    def choose_home_assistant_target(self, entry, kind):
        hub = self.home_assistant
        is_room = kind in ROOM_ACTIONS
        target = "room" if is_room else "entity"

        def loaded(values, error):
            owner = entry.get_root()
            if owner is None:
                return
            if error:
                self.flash(error, True)
                return
            items = {}
            if is_room:
                items = {name: name for name, members in values.items() if members}
            elif isinstance(values, list):
                hub.state_snapshot(values, None)
                for entity in hub.states:
                    try:
                        validate_entity(kind, entity)
                    except ValueError:
                        continue
                    name, _ = hub.state_text(entity)
                    items[f"{name} · {entity}" if name != entity else entity] = entity
            if not items:
                self.flash(f"No matching Home Assistant {target}s found", True)
                return
            names = list(items) if is_room and hub.dashboard else sorted(items, key=str.casefold)
            dialog = Gtk.Dialog(title=f"Choose Home Assistant {target}", modal=True, transient_for=owner, default_width=390)
            dialog.add_css_class("streamlux")
            dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
            dialog.add_button(f"Use {target}", Gtk.ResponseType.OK).add_css_class("accent")
            content = box(True, css="dialog-body")
            picker = Gtk.DropDown.new_from_strings(names)
            picker.set_enable_search(True)
            content.append(picker)
            dialog.get_content_area().append(content)

            def use_target(_, response):
                if response == Gtk.ResponseType.OK and entry.get_root() is owner:
                    entry.set_text(items[names[picker.get_selected()]])
                dialog.destroy()

            dialog.connect("response", use_target)
            dialog.present()

        try:
            if is_room:
                hub.rooms(loaded)
            else:
                hub.request({"type": "get_states"}, loaded)
        except ValueError as error:
            self.flash(str(error), True)

    def choose_claude_session(self, entry, *, default="Most recent session"):
        owner = entry.get_root()
        if owner is None:
            return
        dialog = Gtk.Dialog(title="Choose Claude Code session", modal=True, transient_for=owner, default_width=460)
        dialog.add_css_class("streamlux")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        use_button = dialog.add_button("Use session", Gtk.ResponseType.OK)
        use_button.add_css_class("accent")
        use_button.set_sensitive(False)
        picker = Gtk.DropDown()
        picker.set_enable_search(True)
        picker.update_property([Gtk.AccessibleProperty.LABEL], ["Claude Code session"])
        picker.set_visible(False)
        hint = label("Reading local sessions…", "subtle")
        content = box(True, 8, "dialog-body")
        content.append(picker)
        content.append(hint)
        dialog.get_content_area().append(content)
        identities = [""]

        def loaded(sessions):
            if not dialog.get_visible() or entry.get_root() is not owner or self.app.exiting:
                return
            identities[:] = ["", *(session.identity for session in sessions)]
            names = []
            for session in sessions:
                state = session.state if session.processes else f"{session.state} (saved)"
                project = Path(session.directory).name
                names.append(" · ".join(filter(None, (session.title, project, state))))
            options = [f"{name} · {session.identity[:8]}" if names.count(name) > 1 else name
                       for name, session in zip(names, sessions)]
            selected = entry.get_text().strip().lower()
            if selected not in identities:
                identities.append(selected)
                options.append(f"Unavailable session · {selected[:8]}")
            picker.set_model(Gtk.StringList.new([default, *options]))
            picker.set_selected(identities.index(selected))
            picker.set_visible(True)
            hint.set_text("Open a Claude Code session to see it here.")
            hint.set_visible(not sessions)
            use_button.set_sensitive(True)

        def use_session(_, response):
            position = picker.get_selected()
            if response == Gtk.ResponseType.OK and position < len(identities) and entry.get_root() is owner:
                entry.set_text(identities[position])
            dialog.destroy()

        dialog.connect("response", use_session)
        dialog.present()
        self.claude_sessions.refresh(loaded)

    def toggle_background(self, switch):
        self.workspace.keep_running = switch.get_active()
        self.save()

    def panel_shortcut_targets(self):
        return {SHORTCUT: "Show or hide Streamlux on-screen controls",
                **{identity: f"Show or hide {panel.name}"
                   for identity, panel in self.workspace.virtual_panels.items()}}

    def toggle_panel_from_desktop(self, identity, token):
        if self.app.exiting or self.input_paused:
            return
        if identity == SHORTCUT:
            self.toggle_control_panel(startup_id=token)
        elif (panel := self.workspace.virtual_panels.get(identity)) and self.profile_by_id(panel.profile_id):
            self.toggle_control_panel(startup_id=token, panel_id=identity)

    def refresh_tray_panels(self):
        if self.app.tray is None:
            return
        panels = {}
        for identity, saved in self.workspace.virtual_panels.items():
            panel = self.virtual_panels.get(identity)
            panels[identity] = (saved.name, self.profile_by_id(saved.profile_id) is not None,
                                panel is not None and panel.get_visible())
        self.app.tray.set_panels(panels)

    def refresh_panel_shortcut(self):
        shortcut = self.panel_shortcut
        controls = {SHORTCUT: (self.panel_shortcut_status, self.panel_shortcut_enable,
                              self.panel_shortcut_configure, self.panel_shortcut_disable),
                    **self.saved_panel_shortcuts}
        for identity, (status, enable, configure, disable) in controls.items():
            bound = identity in shortcut.bindings
            status.set_text(shortcut.status(identity))
            enable.set_visible(not bound)
            enable.set_sensitive(not shortcut.busy)
            configure.set_visible(bound and shortcut.can_configure)
            disable.set_visible(bound or identity in shortcut.enabled)
            pending = shortcut.busy and identity == shortcut.adding and identity not in shortcut.enabled
            disable.set_label("Cancel setup" if pending else "Disable shortcut")
            disable.set_sensitive(not shortcut.busy or pending)

    def saved_panel_shortcut_menu(self, identity, name):
        tooltip = f"Global shortcut for {name}"
        menu = Gtk.MenuButton(icon_name="input-keyboard-symbolic", tooltip_text=tooltip, css_classes=["quiet"])
        menu.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
        content = box(vertical=True, spacing=8, css="dialog-body")
        status = label("", "subtle")
        status.set_wrap(True)
        status.set_max_width_chars(32)
        content.append(status)
        shortcut = self.panel_shortcut
        enable = button("Set shortcut", lambda _: shortcut.enable(identity), "quiet")
        configure = button("Change desktop shortcuts", lambda _: shortcut.configure(), "quiet")
        disable = button("Disable shortcut", lambda _: shortcut.disable(identity), "quiet")
        for control in (enable, configure, disable):
            content.append(control)
        popover = Gtk.Popover(child=content)
        menu.set_popover(popover)
        self.saved_panel_shortcuts[identity] = status, enable, configure, disable
        return menu

    def refresh_login_startup(self):
        enabled = False
        hint = "Start the deck in the background when the desktop session begins."
        try:
            if self.app.args.config or self.app.args.preview:
                raise ValueError("This setting is available from the default workspace.")
            enabled = login_enabled()
            if not enabled:
                running_launcher()
            available = True
        except (OSError, ValueError, GLib.Error) as error:
            hint, available = str(error), False
        self.login_switch.handler_block(self.login_handler)
        self.login_switch.set_active(enabled)
        self.login_switch.handler_unblock(self.login_handler)
        self.login_switch.set_sensitive(available)
        self.login_switch.set_tooltip_text(hint)

    def toggle_login_startup(self, switch):
        enabled = switch.get_active()
        try:
            set_login_enabled(enabled)
        except (OSError, ValueError, GLib.Error) as error:
            self.flash(f"Could not change login startup. {error}", True)
        else:
            self.flash("Streamlux will start at login" if enabled else "Streamlux login startup is off")
        self.refresh_login_startup()

    def build_activity(self):
        content = box(True, 14, "workspace-view")
        self.views.add_named(content, "activity")
        content.append(label("Activity", "page-title"))
        monitor = Gtk.CheckButton(label="Monitor deck input")
        monitor.connect("toggled", lambda widget: setattr(self, "monitor_input", widget.get_active()))
        content.append(monitor)
        self.usb_input_test_button = button("Pause actions and test input", lambda _: self.toggle_usb_input_test(),
                                            "quiet")
        self.usb_input_test_button.set_halign(Gtk.Align.START)
        content.append(self.usb_input_test_button)
        self.usb_input_test_status = label("", "subtle")
        self.usb_input_test_status.set_wrap(True)
        self.usb_input_test_status.set_visible(False)
        content.append(self.usb_input_test_status)
        check = box(True, 8, "settings-card")
        check.append(label("USB device check", "section-title"))
        self.check_prompt = label("", "subtle")
        self.check_prompt.set_wrap(True)
        check.append(self.check_prompt)
        controls = box(spacing=8)
        self.check_start = button("Start check", lambda _: self.start_device_check(), "quiet")
        self.check_confirm = button("Confirm display", lambda _: self.confirm_device_check(), "accent")
        self.check_retry = button("Retry connection", lambda _: self.scan(now=True), "quiet")
        self.check_stop = button("Cancel check", lambda _: self.cancel_device_check("Device check canceled."), "quiet")
        self.check_save = button("Save test report", lambda _: self.save_device_check(), "quiet")
        for control in (self.check_start, self.check_confirm, self.check_retry, self.check_stop, self.check_save):
            controls.append(control)
        check.append(controls)
        self.check_results = Gtk.Grid(column_spacing=16, row_spacing=6, margin_top=4)
        for column, title in enumerate(("Input", "Before reconnect", "After reconnect")):
            self.check_results.attach(label(title, "field-label"), column, 0, 1, 1)
        self.check_input_cells = {}
        for row, (event, (name, _prompt)) in enumerate(INPUT_STEPS.items(), start=1):
            self.check_results.attach(label(name, "subtle"), 0, row, 1, 1)
            before, after = label(), label()
            for column, cell in enumerate((before, after), start=1):
                self.check_results.attach(cell, column, row, 1, 1)
            self.check_input_cells[event] = before, after
        check.append(self.check_results)
        self.last_check_row = box(spacing=8)
        self.last_check_summary = label("", "subtle")
        self.last_check_summary.set_wrap(True)
        self.last_check_row.append(self.last_check_summary)
        self.check_save_last = button("Save last completed check",
                                      lambda _: self.save_device_check(previous=True), "quiet")
        self.last_check_row.append(self.check_save_last)
        check.append(self.last_check_row)
        self.usb_problem_card = box(True, 8, "settings-card")
        self.usb_problem_card.set_visible(False)
        self.usb_problem_card.append(label("USB connection", "section-title"))
        self.usb_problem = label("", "event-error")
        self.usb_problem.set_wrap(True)
        self.usb_problem.set_selectable(True)
        self.usb_problem_card.append(self.usb_problem)
        self.usb_retry = button("Retry USB connection", lambda _: self.scan(now=True), "quiet")
        self.usb_retry.set_halign(Gtk.Align.START)
        self.usb_problem_card.append(self.usb_retry)
        content.append(self.usb_problem_card)
        content.append(check)
        self.activity_rows = box(True, 6)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.set_child(self.activity_rows)
        scroll.set_vexpand(True)
        content.append(scroll)
        self.update_activity()

    def checking_device(self, view):
        return self.device_check is not None and self.device_check.active and view is self.checked_view

    def has_device_check_target(self):
        hardware = self.hardware
        return (hardware.owns_input(hardware.session)
                and hardware.layout.name in CHECK_MODELS and hardware.deck.is_touch())

    def can_check_device(self):
        return not self.input_paused and self.usb_input_test is None and self.has_device_check_target()

    def can_test_usb_input(self):
        return (not self.input_paused and not self.checking_device(self.deck_view)
                and self.hardware.owns_input(self.hardware.session))

    def toggle_usb_input_test(self):
        if self.usb_input_test is not None:
            self.stop_usb_input_test()
        elif self.can_test_usb_input():
            view = self.deck_view
            self.isolate_usb_input(view)
            view.key_gestures.cancel()
            view.clear_presses()
            view.folder_return.cancel()
            view.wake_release = None
            self.usb_input_test = view
            self.sequences.stop(deck_only=True, device=view)
            if self.text_paste.active is not None and self.paste_from_deck is view:
                self.text_paste.active.cancel()
            self.plugins.release_input_source(None, view=view.sdk_id)
            self.restore_sleeping_deck(view)
            self.arm_deck_idle(view)
            self.flash(f"{view.hardware.layout.name} · USB actions paused for input testing")
        self.update_device_check()

    def stop_usb_input_test(self):
        view = self.usb_input_test
        if view is not None:
            self.usb_input_test = None
            self.isolate_usb_input(view)
            self.arm_deck_idle(view)
            self.update_usb_input_test_controls()
            self.flash("USB input test ended")

    def update_usb_input_test_controls(self):
        testing = self.usb_input_test is not None
        self.usb_input_test_button.set_label("Resume deck actions" if testing else "Pause actions and test input")
        self.usb_input_test_button.set_sensitive(testing or self.can_test_usb_input())
        self.usb_input_test_status.set_visible(testing)
        if testing:
            self.usb_input_test_button.add_css_class("accent")
            self.usb_input_test_status.set_text(f"{self.hardware.layout.name} · USB actions paused")
        else:
            self.usb_input_test_button.remove_css_class("accent")

    def update_device_check(self):
        self.refresh_usb_problem()
        if (self.usb_input_test is not None
                and (self.usb_input_test is not self.deck_view or not self.can_test_usb_input())):
            self.stop_usb_input_test()
        self.update_usb_input_test_controls()
        testing = self.usb_input_test is not None
        check = self.device_check
        active = check is not None and check.active
        self.check_start.set_visible(not active)
        self.check_start.set_sensitive(not active and self.can_check_device())
        self.check_confirm.set_visible(active and check.confirmable)
        if active and check.confirmable:
            self.check_confirm.set_label(check.confirmation)
        self.check_retry.set_visible(active and check.retryable)
        self.check_stop.set_visible(active)
        self.check_save.set_visible(check is not None and not testing)
        self.check_results.set_visible(check is not None and not testing)
        if check is not None and not testing:
            pending = "Pending" if active else "Unrecorded"
            for event, results in check.input_results().items():
                for cell, result in zip(self.check_input_cells[event], results, strict=True):
                    cell.set_text(result or pending)
                    if result:
                        cell.remove_css_class("subtle")
                    else:
                        cell.add_css_class("subtle")
        last_report = self.last_device_check
        show_last = last_report is not None and (check is None or check.phase != "complete")
        self.last_check_row.set_visible(show_last)
        if show_last:
            model = last_report["hardware"]["model"]
            self.last_check_summary.set_text(f"{model} · Streamlux {last_report['streamlux_version']}")
        if testing and self.has_device_check_target():
            self.check_prompt.set_text("Resume deck actions to start a reconnect check.")
        elif check is not None and not testing:
            self.check_prompt.set_text(check.prompt)
        elif self.can_check_device():
            self.check_prompt.set_text("Test the keys, dials, touch strip, and USB reconnect. Deck actions pause during the check.")
        else:
            self.check_prompt.set_text("Connect and select a Stream Deck + or + XL.")

    def refresh_usb_problem(self):
        views = dict.fromkeys((self.deck_view, *self.usb_views.values()))
        issues = [f"{view.hardware.preferred_name} · {view.hardware.open_error}" for view in views
                  if view.hardware.open_error and not self.checking_device(view)]
        if self.usb_discovery_error:
            issues.insert(0, self.usb_discovery_error)
        self.usb_problem.set_text("\n".join(issues))
        self.usb_problem_card.set_visible(bool(issues))
        self.usb_retry.set_sensitive(not self.system_sleeping)

    def start_device_check(self):
        if not self.can_check_device() or self.checking_device(self.deck_view):
            return
        view = self.deck_view
        self.restore_sleeping_deck(view)
        view.key_gestures.cancel()
        view.clear_presses()
        view.wake_release = None
        view.folder_return.cancel()
        self.sequences.stop(device=view)
        if self.panel is not None:
            self.panel.cancel_inputs()
        hardware = view.hardware
        self.isolate_usb_input(view)
        self.checked_position = self.deck_position(view)
        self.checked_view = view
        self.device_check = DeviceCheck(hardware.layout, hardware.preference, hardware.session,
                                        self.deck_brightness(view))
        hardware.invalidate_outputs()
        self.arm_deck_idle(view)
        self.sync_deck_controls()

    def observe_device_check(self):
        check = self.device_check
        if not self.checking_device(self.deck_view):
            return
        hardware = self.hardware
        phase = check.phase
        retryable = check.retryable
        present = any(identity.sdk_id == check.identity for identity in hardware.identities.values())
        session = hardware.session if hardware.owns_input(hardware.session) and self.deck_view.sdk_id == check.identity else None
        check.observe_connection(present, session)
        if not check.active:
            self.device_check_finished()
        elif phase != check.phase or retryable != check.retryable:
            self.update_device_check()
            if phase != check.phase:
                self.schedule_sync()

    def confirm_device_check(self):
        check = self.device_check
        if not self.checking_device(self.deck_view) or not check.confirmable:
            return
        self.scan()
        if not check.active or self.usb_discovery_error:
            return
        if check.phase == "verify_restored_display":
            self.sync_usb_view(self.deck_view)
            if not check.active:
                return
        if not self.hardware.owns_input(check.session):
            self.observe_device_check()
            return
        if check.phase == "verify_reconnected_display":
            self.isolate_usb_input(self.deck_view)
        check.confirm_display()
        if check.active:
            self.update_device_check()
        else:
            self.device_check_finished()

    def cancel_device_check(self, reason):
        if self.checking_device(self.deck_view):
            self.device_check.cancel(reason)
            self.device_check_finished()

    @staticmethod
    def isolate_usb_input(view):
        view.hardware.discard_queued_input()
        view.locked_presses.update(view.hardware.held_buttons)

    def device_check_finished(self):
        view = self.checked_view
        self.checked_view = self.checked_position = None
        self.isolate_usb_input(view)
        self.arm_deck_idle(view)
        self.sync_deck_controls()
        if self.device_check.phase == "complete":
            try:
                report = self.current_device_report()
                self.last_device_check = report
                write_report(self.device_check_path, report)
            except (OSError, ValueError) as error:
                self.flash(f"Could not keep the completed test report locally. {error}", True)

    def current_device_report(self):
        if self.device_check is None:
            return None
        backend = type(self.get_display()).__name__.lower()
        desktop = "wayland" if "wayland" in backend else "x11" if "x11" in backend else "unknown"
        return self.device_check.report(desktop)

    def save_device_check(self, *, previous=False):
        try:
            report = self.last_device_check if previous else self.current_device_report()
        except (OSError, ValueError) as error:
            self.flash(f"Test report could not be saved. {error}", True)
            return
        if report is None:
            return

        def write(path):
            try:
                if (path.resolve() in {self.store.path.resolve(), self.device_check_path.resolve()}
                        or path.suffix.casefold() != ".json"):
                    raise ValueError("Choose a separate JSON file for the test report")
                write_report(path, report)
            except (OSError, ValueError) as error:
                self.flash(f"Test report could not be saved. {error}", True)
            else:
                self.flash(f"Test report saved to {path}")

        self.pick_file("Save device check report", ["*.json"], write, save_name="streamlux-device-check.json")

    def update_activity(self):
        clear(self.activity_rows)
        if not self.activity:
            self.activity_rows.append(label("Recent actions and errors will appear here.", "subtle"))
        for message, error in reversed(self.activity):
            row = label(message, "event-error" if error else "event-row")
            row.set_wrap(True)
            row.set_selectable(True)
            self.activity_rows.append(row)

    def quick_search(self):
        def jump(result):
            profile, page = result.profile, result.page
            if not any(item is profile for item in self.workspace.profiles):
                return
            if result.control is not None:
                self.open_profile_control(profile, result.control)
                return
            if not any(item is page for item in profile.pages):
                return
            self.deck_view.sdk_profiles.clear()
            self.workspace.profile_id = profile.id
            profile.page_id = page.id
            self.show_view("deck")
            self.save()
            self.refresh()

        WorkspaceSearch(self, workspace_results(self.workspace.profiles, self.plugins), jump).present()

    def scan(self, *, now=False):
        if self.system_sleeping:
            return True
        if self.app.args.preview:
            self.fill_devices({})
            return False
        previous_layout = self.layout
        previous_identities = self.hardware.identities
        previous_error = self.usb_discovery_error
        try:
            options = self.hardware.scan()
        except (ProbeError, OSError, TransportError) as error:
            if not self.device_keys_exist():
                self.fill_devices({})
            self.usb_discovery_error = f"USB devices are unavailable. {error}"
            if self.usb_discovery_error != previous_error:
                self.flash(self.usb_discovery_error, True)
            self.refresh_usb_problem()
            return True

        self.usb_discovery_error = ""
        disconnected = self.device != IDLE and not self.hardware.deck
        inventory_changed = (options != self.device_options or self.hardware.identities != previous_identities
                             or not self.device_keys_exist())
        self.device_options = options
        if disconnected:
            self.device = IDLE
        others_changed = self.scan_other_decks(now=now)
        candidate = None
        if self.auto_connect and self.device == IDLE and not disconnected:
            candidate = self.hardware.reconnect_candidate(now=now, remembered=self.workspace.preferred_deck)
        if candidate:
            self.connect_device(candidate, previous_layout=previous_layout)
        elif disconnected or inventory_changed or others_changed:
            self.fill_devices(options)
            if disconnected:
                self.refresh(rebuild_editor=self.layout != previous_layout)
                self.flash(self.device_status())
            elif others_changed:
                self.refresh_deck()
                if self.note_source is None:
                    self.reset_status()
        self.observe_device_check()
        self.refresh_usb_problem()
        if previous_error and self.status.get_text() == previous_error:
            self.flash(self.device_status(), timeout=0)
        return True

    def scan_other_decks(self, *, now=False):
        if not self.workspace.multi_deck:
            return False
        changed = False
        for identity in self.workspace.deck_assignments:
            if identity == self.workspace.preferred_deck:
                continue
            view = self.usb_views.get(identity)
            if view is self.deck_view:
                continue
            if view is None:
                if not any(item.sdk_id == identity for item in self.hardware.identities.values()):
                    continue
                view = self.create_deck_view()
                self.usb_views[identity] = view
            transport = view.hardware
            previous = transport.session
            transport.use_inventory(self.hardware)
            if previous is not None and transport.session is None:
                self.retire_usb_input(view)
                changed = True
            path = transport.reconnect_candidate(now=now, remembered=identity)
            if path:
                previous_error = transport.open_error
                try:
                    transport.open(path)
                except (TransportError, OSError, ValueError):
                    if previous_error != transport.open_error:
                        self.flash(f"Could not open {transport.preferred_name}. {transport.open_error}", True)
                else:
                    changed = True
        return changed

    def retire_usb_input(self, view):
        self.stop_screensaver(view)
        view.lock_sleep_session = None
        view.locked_presses.clear()
        view.key_gestures.cancel()
        view.clear_presses()
        view.wake_release = None
        view.sdk_profiles.clear()
        view.sdk_pages.clear()
        view.folder_return.cancel()
        view.suppressed_focus = None
        self.discard_mixer(view)
        view.deck_session = None
        self.arm_deck_idle(view)
        self.sequences.stop(deck_only=True, device=view)
        if self.text_paste.active is not None and self.paste_from_deck is view:
            self.text_paste.active.cancel()

    def close_other_decks(self):
        for view in self.usb_views.values():
            if view is not self.deck_view:
                self.restore_sleeping_deck(view)
                view.hardware.close()
                self.retire_usb_input(view)
        self.usb_views.clear()

    def toggle_multi_deck(self, switch):
        self.workspace.multi_deck = switch.get_active()
        if self.workspace.multi_deck and self.hardware.deck:
            self.usb_views[self.deck_view.sdk_id] = self.deck_view
        if not self.workspace.multi_deck:
            self.close_other_decks()
        self.save()
        self.scan(now=True)
        self.refresh_deck()

    def device_keys_exist(self):
        return self.device_picker.get_model() is not None

    def fill_devices(self, options):
        self.device_options = options
        entries = ["Virtual preview"]
        ids = [IDLE]
        if not self.app.args.preview:
            automatic = "Auto-connect"
            if self.device == IDLE and self.auto_connect and self.workspace.preferred_deck:
                automatic = self.device_status()
            entries.append(automatic)
            ids.append(AUTO)
        models = Counter(options.values())
        names = {}
        for path, model in options.items():
            identity = self.hardware.identities[path]
            suffix = identity.serial[-6:] or path
            names[path] = f"{model} · {suffix}" if models[model] > 1 else model
        duplicates = Counter(names.values())
        self.device_labels = {path: f"{name} · {path}" if duplicates[name] > 1 else name
                              for path, name in names.items()}
        entries.extend(self.device_labels.values())
        ids.extend(options)
        self.picker_ids = ids
        selected = AUTO if self.device == IDLE and self.auto_connect else self.device
        self.device_picker.handler_block(self.device_handler)
        self.device_picker.set_model(Gtk.StringList.new(entries))
        self.device_picker.set_selected(ids.index(selected) if selected in ids else 0)
        self.device_picker.handler_unblock(self.device_handler)

    def deck_target_choices(self, *, displays_only=False):
        decks = {identity: f"{entry.layout.name} · {identity[-6:]} (offline)"
                 for identity, entry in self.workspace.deck_assignments.items()
                 if not displays_only or not entry.layout.is_pedal}
        for path, name in self.device_labels.items():
            identity = self.hardware.identities.get(path)
            if identity is not None and (not displays_only or self.hardware.options[path].is_visual()):
                decks[identity.sdk_id] = name
        return decks

    def select_device(self, picker, _):
        index = picker.get_selected()
        if index < len(self.picker_ids):
            if self.device_selection_source is not None:
                GLib.source_remove(self.device_selection_source)
            # Rebuilding a Gtk.DropDown model from its selection notification can invalidate GTK's active item.
            self.device_selection_source = GLib.idle_add(self.apply_device_selection, self.picker_ids[index])

    def apply_device_selection(self, selected):
        self.device_selection_source = None
        if selected not in {AUTO, IDLE} and selected not in self.hardware.options:
            self.fill_devices(self.device_options)
            self.flash("That deck is no longer available", True)
            self.arm_deck_idle()
            return GLib.SOURCE_REMOVE
        self.stop_usb_input_test()
        if self.checking_device(self.deck_view):
            self.cancel_device_check("The selected deck changed before the check finished.")
            self.sync_usb_view(self.deck_view)
        if not self.workspace.multi_deck:
            self.restore_sleeping_deck()
        previous_layout = self.layout
        self.auto_connect = selected != IDLE
        if selected == AUTO:
            if self.workspace.multi_deck and self.hardware.deck:
                self.select_deck_view(self.fresh_deck_view())
            self.hardware.open(IDLE)
            self.workspace.preferred_deck = None
            self.save()
            self.device = IDLE
            self.fill_devices(self.device_options)
            self.refresh(rebuild_editor=self.layout != previous_layout)
            self.scan(now=True)
        else:
            self.connect_device(selected, previous_layout=previous_layout)
        return GLib.SOURCE_REMOVE

    def connect_device(self, device, *, previous_layout):
        remembered = self.workspace.preferred_deck
        identity = "" if device == IDLE else self.hardware.identities[device].sdk_id
        if self.workspace.multi_deck:
            self.pick_usb_view(identity, remembered)
        still_connected = self.hardware.deck is not None and self.hardware.deck.id() == device
        previous_error = self.hardware.open_error
        try:
            if not still_connected:
                self.hardware.open(device)
            self.device = device
        except (TransportError, OSError, ValueError):
            self.device = IDLE
            if self.checking_device(self.deck_view) and identity == self.device_check.identity:
                self.device_check.reopen_failed(self.hardware.open_error)
            if previous_error != self.hardware.open_error:
                self.flash(f"Could not open the deck. {self.hardware.open_error}", True)
        else:
            self.flash(self.device_status())
        self.workspace.preferred_deck = identity
        if identity and identity != remembered:
            self.workspace.recall_deck()
            self.show_brightness()
        self.save()
        self.fill_devices(self.device_options)
        self.refresh(rebuild_editor=identity != remembered or self.layout != previous_layout,
                     preserve_inputs=still_connected and self.workspace.multi_deck)

    def fresh_deck_view(self):
        view = self.create_deck_view()
        view.hardware.use_inventory(self.hardware)
        return view

    def select_deck_view(self, view):
        if view is self.deck_view:
            return
        if self.hardware.deck is None:
            self.deck_view.folder_return.cancel()
        if self.panel is not None:
            self.panel.cancel_inputs()
            self.panel.context = None
            self.sequences.stop(panel=self.panel)
        self.plugins.close_inspector()
        self.deck_view = view

    def pick_usb_view(self, identity, remembered):
        if identity:
            view = self.usb_views.get(identity)
            if view is None:
                view = self.deck_view if remembered == identity and not self.hardware.deck else self.fresh_deck_view()
                self.usb_views[identity] = view
            self.select_deck_view(view)
        elif self.hardware.deck or self.deck_view in self.usb_views.values():
            self.select_deck_view(self.fresh_deck_view())

    def device_status(self):
        if self.hardware.deck:
            status = f"{self.layout.name} connected"
        elif self.auto_connect:
            if self.hardware.preferred_name:
                status = f"Waiting for {self.hardware.preferred_name}"
            elif self.workspace.preferred_deck:
                status = "Waiting for the saved Stream Deck"
            else:
                status = "Waiting for a Stream Deck"
        else:
            status = "Virtual preview"
        other = sum(bool(view.hardware.deck) for view in self.active_deck_views()[1:])
        if other:
            status += f" · {other} more USB {'deck' if other == 1 else 'decks'} active"
        return status

    def change_preview(self, picker, _):
        index = picker.get_selected()
        if index >= len(self.preview_choices) or self.profile.preview_model == self.preview_choices[index]:
            return
        before = self.workspace.snapshot()
        previous = self.layout
        self.profile.preview_model = self.preview_choices[index]
        self.profile.preview_grid = None
        self.commit_preview_edit("change device preview", before, previous)

    def commit_preview_edit(self, description, before, previous):
        if self.usb_layout is None and self.layout != previous:
            self.deck_view.sdk_profiles.clear()
            self.deck_view.sdk_pages.clear()
            self.selection = ("keys", self.editor_layout.key_address(0, 0))
        self.commit_edit(description, before)

    def show_preview(self):
        selected = self.profile.preview_model
        index = self.preview_choices.index(selected) if selected in self.preview_choices else 0
        if self.preview_picker.get_selected() != index:
            self.preview_picker.handler_block(self.preview_handler)
            self.preview_picker.set_selected(index)
            self.preview_picker.handler_unblock(self.preview_handler)
        layout = profile_preview(self.profile, self.preview)
        details = layout.name
        if self.profile.preview_grid:
            details = f"{layout.columns} × {layout.rows} custom key grid"
            fitted = fit_profile(layout, self.profile)
            if (layout.columns, layout.rows) != (fitted.columns, fitted.rows):
                details += f" · {fitted.columns} × {fitted.rows} with current assignments"
        self.preview_status.set_text(f"{self.profile.name} · {details}")
        self.preview_status.set_tooltip_text(self.profile.source_model or details)

    def refresh_virtual_panel_controls(self):
        self.saved_panel_shortcuts.clear()
        for parent in (self.saved_panel_choices, self.saved_panel_rows):
            while child := parent.get_first_child():
                parent.remove(child)
        self.saved_panel_menu.set_visible(bool(self.workspace.virtual_panels))
        for identity, config in self.workspace.virtual_panels.items():
            profile = self.profile_by_id(config.profile_id)

            def toggle(_, target=identity, needs_profile=profile is None):
                self.saved_panel_menu.popdown()
                if needs_profile:
                    self.edit_virtual_panel(target)
                else:
                    self.toggle_control_panel(panel_id=target)

            choice = button(config.name if profile else f"{config.name} · Choose profile…", toggle, "quiet")
            self.saved_panel_choices.append(choice)
            row = box(spacing=8)
            self.saved_panel_rows.append(row)
            profile_name = profile.name if profile else "Profile unavailable"
            caption = label(f"{config.name} · {profile_name}")
            caption.set_hexpand(True)
            caption.set_ellipsize(3)
            row.append(caption)
            toggle_button = button("Show or hide", lambda _, target=identity: self.toggle_control_panel(panel_id=target),
                                   "quiet", "input-dialpad-symbolic")
            toggle_button.set_sensitive(profile is not None)
            row.append(toggle_button)
            if self.panel_shortcut is not None:
                row.append(self.saved_panel_shortcut_menu(identity, config.name))
            if not self.app.get_flags() & Gio.ApplicationFlags.NON_UNIQUE:
                row.append(button("Copy shortcut command", lambda _, target=identity: self.copy_panel_command(target),
                                  "quiet", "edit-copy-symbolic"))
            def edit(_, target=identity):
                self.edit_virtual_panel(target)

            row.append(button("Edit panel", edit, "quiet", "document-edit-symbolic") if profile
                       else button("Choose profile…", edit, "quiet"))
            row.append(button("Remove panel", lambda _, target=identity: self.confirm_remove_virtual_panel(target),
                              "quiet", "edit-delete-symbolic"))
        if self.panel_shortcut is not None:
            self.panel_shortcut.sync_targets()
            self.refresh_panel_shortcut()
        self.refresh_tray_panels()

    def edit_virtual_panel(self, identity=""):
        workspace = self.workspace
        previous = workspace.virtual_panels.get(identity)
        if identity and previous is None:
            return
        profiles = list(workspace.profiles)
        profile = self.profile_by_id(previous.profile_id) if previous else self.profile
        needs_profile = profile is None
        title = "Choose a panel profile" if needs_profile else "Edit on-screen panel" if previous else "Add on-screen panel"
        dialog = Gtk.Dialog(title=title,
                            transient_for=self, modal=True, default_width=400, css_classes=["streamlux"])
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        content.append(label("Panel name", "field-label"))
        name = Gtk.Entry(max_length=80, text=previous.name if previous else profile.name[:80], activates_default=True)
        name.update_property([Gtk.AccessibleProperty.LABEL], ["Panel name"])
        content.append(name)
        content.append(label("Profile", "field-label"))
        choices = [item.name for item in profiles]
        profile_ids = [item.id for item in profiles]
        if needs_profile:
            detail = label("This panel keeps its appearance and shortcuts when you assign another profile.", "subtle")
            detail.set_wrap(True)
            content.append(detail)
            choices.insert(0, "Choose a profile")
            profile_ids.insert(0, "")
        picker = Gtk.DropDown.new_from_strings(choices)
        picker.set_selected(profile_ids.index(profile.id if profile else ""))
        picker.update_property([Gtk.AccessibleProperty.LABEL], ["Profile"])
        content.append(picker)
        hint = label("", "error")
        hint.set_wrap(True)
        content.append(hint)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        confirm = "Assign profile" if needs_profile else "Save panel" if previous else "Add panel"
        dialog.add_button(confirm, Gtk.ResponseType.OK).add_css_class("accent")
        if needs_profile:
            dialog.set_response_sensitive(Gtk.ResponseType.OK, False)
            picker.connect("notify::selected", lambda control, _: dialog.set_response_sensitive(
                Gtk.ResponseType.OK, control.get_selected() not in {0, Gtk.INVALID_LIST_POSITION}))
        dialog.set_default_response(Gtk.ResponseType.OK)

        def finish(_, response):
            if response != Gtk.ResponseType.OK or self.workspace is not workspace:
                dialog.destroy()
                return
            title = name.get_text().strip()
            if not title or not title.isprintable():
                hint.set_text("Enter a name for this panel.")
                return
            if any(config.name.casefold() == title.casefold() for key, config in workspace.virtual_panels.items()
                   if key != identity):
                hint.set_text("A panel already uses that name.")
                return
            index = picker.get_selected()
            selected = self.profile_by_id(profile_ids[index]) if index < len(profile_ids) else None
            if selected is None:
                hint.set_text("Choose an available profile.")
                return
            target = identity or "streamlux-panel-" + uid().replace("-", "")
            current = workspace.virtual_panels.get(target)
            if current:
                page = current.page_id if current.profile_id == selected.id else selected.page.id
                updated = replace(current, name=title, profile_id=selected.id, page_id=page)
            elif identity:
                dialog.destroy()
                return
            else:
                occupied = {config.settings.panel_dock for config in workspace.virtual_panels.values()}
                dock = next((position for position in ("top-left", "top-right", "bottom-left", "bottom-right",
                                                       "top-center", "bottom-center") if position not in occupied), "")
                updated = VirtualPanel(title, selected.id, selected.page.id, settings=PanelSettings(panel_dock=dock))
            if not self.save_panel_config(target, updated):
                hint.set_text("The panel could not be saved.")
                return
            dialog.destroy()
            self.refresh_virtual_panel_controls()
            self.refresh_deck()
            if previous is None:
                self.open_control_panel(panel_id=target)

        dialog.connect("response", finish)
        dialog.present()

    def save_panel_config(self, identity, config):
        panels = self.workspace.virtual_panels
        previous = panels.get(identity)
        panels[identity] = config
        if self.save():
            return True
        if previous is None:
            del panels[identity]
        else:
            panels[identity] = previous
        return False

    def confirm_remove_virtual_panel(self, identity):
        workspace = self.workspace
        config = workspace.virtual_panels[identity]

        def remove():
            if self.workspace is not workspace or workspace.virtual_panels.get(identity) is not config:
                return
            del workspace.virtual_panels[identity]
            if not self.save():
                workspace.virtual_panels[identity] = config
                return
            if panel := self.virtual_panels.get(identity):
                self.destroy_control_panel(panel, save_appearance=False)
            self.refresh_virtual_panel_controls()
            self.sync_deck_controls()

        self.confirm_delete(f"Remove {config.name}?", "The assigned profile and its actions stay in your workspace.",
                            remove, "Remove panel")

    def copy_panel_command(self, identity):
        try:
            path, appimage = running_launcher()
            command = [str(path), "--appimage-extract-and-run"] if appimage else [str(path)]
        except ValueError:
            command = ["streamlux"]
        if self.app.args.config:
            command.extend(("--config", str(self.store.path.resolve())))
        command.extend(("--toggle-panel", "--panel-id", identity))
        self.get_clipboard().set(shlex.join(command))
        self.flash("Panel shortcut command copied")

    def edit_preview_grid(self):
        source = self.profile
        preview = profile_preview(source, self.preview)
        dialog = Gtk.Dialog(title="Custom key grid", transient_for=self, modal=True, default_width=400)
        dialog.add_css_class("streamlux")
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        content.append(label(source.name, "section-title"))
        controls = box(spacing=12, css="preview-grid")
        content.append(controls)
        fields = {}
        for caption, size in (("Rows", preview.rows), ("Columns", preview.columns)):
            control = Gtk.SpinButton.new_with_range(1, MAX_PREVIEW_GRID, 1)
            control.set_value(min(size, MAX_PREVIEW_GRID))
            control.set_numeric(True)
            control.update_property([Gtk.AccessibleProperty.LABEL], [caption])
            controls.append(label(caption))
            controls.append(control)
            fields[caption] = control
        hint = label("", "subtle")
        hint.set_wrap(True)
        content.append(hint)
        if source.preview_grid is not None:
            dialog.add_button("Reset grid", Gtk.ResponseType.REJECT).add_css_class("quiet")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        apply = dialog.add_button("Apply", Gtk.ResponseType.OK)
        apply.add_css_class("accent")

        def grid_and_target():
            grid = PreviewGrid(fields["Rows"].get_value_as_int(), fields["Columns"].get_value_as_int())
            return grid, custom_key_layout(fit_profile(preview, source), grid)

        def update(*_args):
            _, target = grid_and_target()
            overflow = keys_outside(source, target)
            apply.set_label("Review fitted copy" if overflow else "Apply")
            hint.set_text("Review where assignments will move in a new profile." if overflow
                          else "Used in Virtual preview and its on-screen controls.")

        def respond(_, response):
            if response not in (Gtk.ResponseType.OK, Gtk.ResponseType.REJECT) or self.profile is not source:
                dialog.destroy()
                return
            for control in fields.values():
                control.update()
            grid, target = grid_and_target()
            if response == Gtk.ResponseType.REJECT:
                grid = None
            elif keys_outside(source, target):
                profile, notes, remaining = prepare_fitted_profile(self.workspace, source, target)
                if remaining:
                    hint.set_text(f"Some assignments cannot fit. {remaining[0]}")
                    return
                dialog.destroy()
                self.review_profile_changes("Review fitted profile", profile.name, notes,
                                            "Create fitted copy", lambda: self.save_fitted_profile(profile))
                return
            dialog.destroy()
            before, previous = self.workspace.snapshot(), self.layout
            source.preview_grid = grid
            self.commit_preview_edit("change custom key grid", before, previous)

        for control in fields.values():
            control.connect("value-changed", update)
        update()
        dialog.connect("response", respond)
        dialog.present()

    def on_brightness(self, scale):
        brightness = int(scale.get_value())
        self.workspace.brightness = brightness
        self.brightness_label.set_text(f"{brightness}%")
        self.save()
        self.schedule_sync()

    def show_brightness(self):
        value = self.workspace.brightness
        self.brightness.handler_block(self.brightness_handler)
        self.brightness.set_value(value)
        self.brightness.handler_unblock(self.brightness_handler)
        self.brightness_label.set_text(f"{value}%")

    def deck_brightness(self, view):
        if view is self.deck_view:
            return self.workspace.brightness
        if view.panel_id:
            return self.workspace.virtual_panels[view.panel_id].brightness
        return self.workspace.deck_assignments[view.sdk_id].brightness

    def set_deck_brightness(self, view, value):
        layout = self.deck_layout(view)
        if layout.is_pedal:
            raise ValueError("Brightness requires a deck with a display")
        if view is self.deck_view:
            self.brightness.set_value(value)
        elif view.panel_id:
            self.workspace.virtual_panels[view.panel_id].brightness = value
            self.save()
            self.schedule_sync()
        else:
            identity = view.sdk_id
            self.workspace.deck_assignments[identity] = replace(
                self.workspace.deck_assignments[identity], brightness=value)
            self.save()
            self.schedule_sync()

    def refresh(self, *, rebuild_editor=True, preserve_inputs=False, sequence_key=None):
        if not preserve_inputs:
            self.deck_view.key_gestures.cancel()
        self.page_title.set_text(self.page.name)
        self.undo_button.set_sensitive(bool(self.workspace.undo))
        self.redo_button.set_sensitive(bool(self.workspace.redo))
        if self.workspace.undo:
            self.undo_button.set_tooltip_text("Undo " + self.workspace.undo[-1]["label"])
        if self.workspace.redo:
            self.redo_button.set_tooltip_text("Redo " + self.workspace.redo[-1]["label"])
        layout = self.editor_layout
        self.show_preview()
        self.refresh_virtual_panel_controls()
        rows, cols, dials = layout.rows, layout.columns, layout.dials
        unit = "controls" if layout.is_pedal else "keys"
        details = f"{layout.name}  ·  {cols * rows} {unit}"
        if dials:
            details += f"  ·  {dials} dials"
        self.details.set_text(f"{details}  ·  Read-only plugin profile" if self.profile.readonly else details)
        self.editor.set_sensitive(not self.profile.readonly)
        self.rename_button.set_sensitive(not self.profile.readonly)
        self.folder_settings_button.set_visible(bool(self.page.parent))
        self.folder_settings_button.set_sensitive(not self.profile.readonly)
        self.new_page_button.set_sensitive(not self.profile.readonly)
        self.delete_profile_button.set_sensitive(len(self.workspace.profiles) > 1)
        self.delete_page_button.set_sensitive(
            not self.profile.readonly and (bool(self.page.parent) or sum(not page.parent for page in self.profile.pages) > 1))
        self.list_profiles()
        self.list_pages()
        if rebuild_editor:
            group, slot = self.selection
            if group == "keys":
                x, y = map(int, slot.split(","))
                valid = layout.contains_key(x, y)
            else:
                valid = self.dial_index < dials
            if not valid:
                self.selection = ("keys", layout.key_address(0, 0))
        if self.countdown_frames:
            self.countdowns.retain(binding for profile in self.workspace.profiles
                                   for parent in profile.bindings() for binding in parent.walk()
                                   if binding.kind == "countdown")
            self.update_countdowns()
        if not preserve_inputs:
            self.deck_view.clear_presses()
        self.update_focus_watch()
        self.refresh_deck(sequence_key=sequence_key)
        self.build_console()
        if rebuild_editor:
            self.build_editor()

    def list_profiles(self):
        clear(self.profiles)
        for profile in self.workspace.profiles:
            item = button(profile.name, lambda _, item=profile: self.choose_profile(item),
                          "profile-active" if profile is self.profile else "profile")
            item.get_child().set_ellipsize(3)
            item.get_child().set_xalign(0)
            self.profiles.append(item)

    def list_pages(self):
        clear(self.pages)
        for page in self.profile.pages:
            item = button(page.name, lambda _, item=page: self.choose_page(item),
                          "pill-active" if page is self.page else "pill")
            item.set_tooltip_text(f"Folder {page.name}" if page.parent else page.name)
            title = item.get_child()
            title.set_ellipsize(3)
            title.set_max_width_chars(17)
            if page.icon:
                try:
                    picture = artwork_image(self.store.images / page.icon, 18, scale_static=True)
                except GLib.Error:
                    pass
                else:
                    contents = box(spacing=6)
                    item.set_child(None)
                    contents.append(picture)
                    contents.append(title)
                    item.set_child(contents)
                    item.update_property([Gtk.AccessibleProperty.LABEL], [page.name])
            self.pages.append(item)

    def build_console(self):
        self.clock_widgets.clear()
        self.editor_infobar = None
        self.editor_dial_feedback.clear()
        self.editor_dial_triggers.clear()
        self.editor_key_status.clear()
        self.editor_live_faces.clear()
        self.editor_dial_status.clear()
        self.countdown_widgets.clear()
        self.audio_widgets.clear()
        self.twitch_widgets.clear()
        self.telemetry_widgets.clear()
        clear(self.console)
        layout = self.editor_layout
        grid = Gtk.Grid(column_spacing=8, row_spacing=8, column_homogeneous=True, row_homogeneous=True)
        self.console.append(grid)
        visible_page = self.profile.visible_page(self.page)
        keys = visible_page.keys
        for row in range(layout.rows):
            for col in range(layout.columns):
                coordinate = layout.key_address(col, row)
                inherited = coordinate in keys and coordinate not in self.page.keys
                saved = keys.get(coordinate, Binding())
                binding = self.display_key(coordinate, saved)
                if saved.plugin_alternate is not None and (
                        saved.kind in TWITCH_MODE_STATES or obs_state_appearances(saved.kind, saved.settings)):
                    self.editor_live_faces[coordinate] = self.live_key_alternate(saved)
                name = layout.pedal_label(col, row) or f"Key {row * layout.columns + col + 1}"
                item = self.make_key(binding, "keys", coordinate, name,
                                     compact=layout.columns > 5, pinned=inherited)
                if (binding.kind in {"app", "plugin", *CLAUDE_SESSION_ACTIONS} or binding.kind in OBS_KEY_STATES
                        or binding.kind in TWITCH_MODE_STATES or binding.kind in PLAYBACK_ACTIONS
                        or binding.kind in MEDIA_SETTINGS_ACTIONS):
                    content = item.get_child()
                    item.set_child(None)
                    overlay = StatusOverlay(content)
                    item.set_child(overlay)
                    self.editor_key_status[coordinate] = (item, overlay)
                grid.attach(item, col, row, 1, 1)
        if layout.infobar:
            self.editor_infobar = InfobarPicture()
            edit = button("Edit Neo Infobar", lambda _: self.edit_infobar(), "quiet")
            edit.set_halign(Gtk.Align.CENTER)
            edit.set_tooltip_text("Edit Neo Infobar")
            edit.update_property([Gtk.AccessibleProperty.LABEL], ["Edit Neo Infobar"])
            edit.set_child(self.editor_infobar)
            self.console.append(edit)
        if layout.dials:
            strip = box(spacing=4, css="dial-strip")
            self.console.append(strip)
            for i in range(layout.dials):
                page = visible_page
                stack = page.dial_stacks.get(str(i))
                bindings = {mode: self.plugins.display("dials", f"{i}:{mode}", binding)
                            for mode in DIAL_MODES
                            if (binding := page.dial_binding(i, mode)) and binding.kind != "empty"}
                volume = shared_volume_turn(bindings)
                brightness = shared_brightness_turn(bindings)
                mode, binding = ("cw", volume) if volume is not None else next(
                    iter(bindings.items()), ("press", Binding()))
                slots = independent_dial_actions(bindings, stack)
                layer = stack.selected if stack else None
                selected_dial = self.selection[0] == "dials" and self.dial_index == i
                if slots:
                    dial = Gtk.Frame(css_classes=["dial", "dial-triggers"])
                else:
                    dial = button("", lambda widget, index=i, trigger=mode, layer=layer:
                                  self.choose_dial(index, trigger, layer=layer, control=widget), "dial")
                dial.set_hexpand(True)
                dial_text = box(True, 2 if slots else 5)
                name = stack.layer_title(stack.selected) if stack else f"Dial {i + 1}"
                if brightness is not None and not stack:
                    name = "Brightness"
                text = label(audio_title(volume) if volume is not None else binding.title or name, None, .5)
                text.set_ellipsize(3)
                text.set_max_width_chars(13)
                if slots:
                    audio = dial_audio_binding(bindings.values())
                    shared_reading = audio_reading(audio, self.audio_monitor.readings)
                    tap = stack and not stack.routed
                    trigger_names = {"ccw": "counterclockwise turn", "press": "strip tap" if tap else "press",
                                     "cw": "clockwise turn"}
                    for trigger, action in slots.items():
                        mark = "Tap" if trigger == "press" and tap else DIAL_TRIGGER_MARKS[trigger]
                        row = box(spacing=4)
                        row.append(label(mark, "subtle"))
                        caption = label(dial_trigger_label(action, trigger))
                        caption.set_ellipsize(3)
                        caption.set_max_width_chars(15)
                        if action.kind == "clock":
                            row.append(self.clock_widget(action, caption, size=17))
                        elif action.kind == "countdown":
                            row.append(self.countdown_widget(action, caption))
                        else:
                            face = dial_artwork_face(action) or action
                            if face.image and (image := self.store.images / face.image).is_file():
                                row.append(artwork_image(image, 15))
                            elif not face.show_title:
                                row.append(label("◉", "subtle"))
                            caption.set_visible(face.show_title)
                        row.append(caption)
                        if shared_reading is None and audio_reading(action, self.audio_monitor.readings) is not None:
                            caption.set_hexpand(True)
                            row.append(self.audio_widget(action, compact=True))
                        edit = button("", lambda widget, index=i, trigger=trigger, layer=layer:
                                      self.choose_dial(index, trigger, layer=layer, control=widget), "dial-trigger")
                        edit.set_child(row)
                        detail = f"Edit dial {i + 1} {trigger_names[trigger]} · {dial_trigger_label(action, trigger)}"
                        edit.set_tooltip_text(detail)
                        edit.update_property([Gtk.AccessibleProperty.LABEL], [detail])
                        if selected_dial and self.dial_mode == trigger and (
                                stack is None or self.editing_layer(stack) == layer):
                            edit.add_css_class("selected")
                            edit.update_property([Gtk.AccessibleProperty.DESCRIPTION], ["Selected trigger"])
                        self.editor_dial_triggers[i, trigger] = edit
                        dial_text.append(edit)
                    if shared_reading is not None:
                        dial_text.append(self.audio_widget(audio))
                    text.set_visible(False)
                elif binding.kind == "clock":
                    dial_text.append(self.clock_widget(binding, text, size=28))
                elif binding.kind == "countdown":
                    dial_text.append(self.countdown_widget(binding, text))
                elif ((audio := dial_audio_binding(page.dial_binding(i, mode) for mode in DIAL_MODES))
                      and audio_reading(audio, self.audio_monitor.readings) is not None):
                    dial_text.append(self.audio_widget(audio))
                    text.set_text(audio_title(audio))
                    text.set_visible(audio.show_title)
                elif face := dial_artwork_face(binding, wheel=bool(stack and stack.wheel)):
                    face_path = self.store.images / face.image
                    if face.image and face_path.is_file():
                        graphic = artwork_image(face_path, 26)
                    else:
                        mark = f"{switch_next(binding) + 1}/2" if face is not binding else "◉"
                        graphic = label(mark, "dial-mark", .5)
                    dial_text.append(graphic)
                    if face is not binding:
                        text.set_text(switch_face_title(face))
                    text.set_visible(face.show_title)
                    style_preview_title(text, face.title_style)
                else:
                    dial_text.append(label("◉", "dial-mark", .5))
                dial_text.append(text)
                has_feedback = (binding.kind == "plugin" and not binding.dial_keypad
                                or binding.kind in CLAUDE_SESSION_ACTIONS)
                if has_feedback and mode == "press" and not slots and not (stack and stack.wheel):
                    picture = DialFeedbackPicture()
                    face = Gtk.Stack(hhomogeneous=False, vhomogeneous=False)
                    face.add_named(dial_text, "caption")
                    face.add_named(picture, "feedback")
                    self.editor_dial_feedback[i] = (face, picture)
                else:
                    face = dial_text
                overlay = StatusOverlay(face)
                dial.set_child(overlay)
                self.editor_dial_status[i] = (dial, overlay)
                details = f"Dial {i + 1}"
                if self.profile.dial_source(self.page, i) is self.profile.pinned:
                    details += " · Pinned"
                if stack:
                    item_name = "Action" if stack.wheel else "Layer"
                    details += f" · {item_name} {stack.selected + 1} of {len(stack.layers)}"
                tooltip = f"Edit {details.lower()}"
                describes_shared_turns = volume is not None or (brightness is not None and not slots)
                described_slots = bindings if describes_shared_turns else slots
                if described_slots:
                    trigger_names = {"ccw": "Left", "press": "Tap" if stack and not stack.routed else "Press",
                                     "cw": "Right"}
                    for trigger in DIAL_TRIGGER_MARKS:
                        if (action := described_slots.get(trigger)) is None:
                            continue
                        if describes_shared_turns:
                            action = replace(action, title="")
                        action_line = f"\n{trigger_names[trigger]} · {dial_trigger_label(action, trigger)}"
                        details += action_line
                        tooltip += action_line
                dial.set_tooltip_text(tooltip)
                dial.update_property([Gtk.AccessibleProperty.LABEL], [details])
                if selected_dial:
                    dial.add_css_class("selected")
                self.accept_action_drop(dial, "dials", f"{i}:press")
                if not self.profile.readonly and not self.profile.pinned.has_dial(i):
                    move = Gtk.DropTarget.new(str, Gdk.DragAction.MOVE)
                    move.connect("drop", lambda _, value, _x, _y, index=i: self.drop_dial(value, index))
                    dial.add_controller(move)
                    if self.page.has_dial_actions(i):
                        drag = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
                        drag.connect("prepare", lambda *_, index=i: Gdk.ContentProvider.new_for_value(
                            json.dumps([self.drag_token, self.profile.id, self.page.id, "dials", index])))
                        dial.add_controller(drag)
                strip.append(dial)
        if self.clock_widgets or self.editor_infobar is not None:
            self.refresh_clock_widgets()
        self.refresh_dial_feedback()
        self.refresh_action_status(visible_page)
        if self.countdown_widgets:
            self.refresh_countdown_widgets()
        self.refresh_audio_widgets()
        self.refresh_twitch_widgets()
        self.refresh_telemetry_widgets()
        self.update_clock_timer()

    def make_key(self, binding, group, address, name, *, compact, pinned=False):
        kind, icon, color, _ = ACTIONS[binding.kind]
        switch_state = switch_next(binding) if binding.kind in SWITCH_FACE_KINDS else None
        if switch_state is not None:
            face = binding.steps[switch_state]
            binding = replace(binding, title=switch_face_title(face), image=face.image, show_title=face.show_title,
                              title_style=face.title_style)
        item = button("", lambda _: self.pick(group, address), "key")
        item.set_size_request(57 if compact else 78, 62 if compact else 89)
        item.add_css_class(color)
        caption = audio_key_title(binding) if binding.kind in MIXER_ACTIONS else binding.title or kind
        detail = f"{caption} · Pinned" if pinned else caption
        item.set_tooltip_text(f"{name} · {detail}")
        item.update_property([Gtk.AccessibleProperty.LABEL], [f"{name}, {detail}"])
        if self.selection == (group, address):
            item.add_css_class("selected")
        content = box(True, 7)
        content.set_valign(Gtk.Align.CENTER)
        content.set_halign(Gtk.Align.FILL)
        live_key_kinds = MIXER_ACTIONS | {TWITCH_VIEWERS, "claude_usage", *SYSTEM_MONITORS}
        if binding.kind not in {"clock", "countdown", *live_key_kinds} or (
                binding.kind in live_key_kinds and binding.image):
            path = self.store.images / binding.image
            if (cover := self.key_artwork(binding)) is not None:
                width, height = cover.size
                texture = Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8,
                                                GLib.Bytes.new(cover.tobytes()), width * 3)
                graphic = Gtk.Image.new_from_paintable(texture)
                graphic.set_pixel_size(36)
            elif switch_state is not None and not (binding.image and path.is_file()):
                graphic = label(str(switch_state + 1), "dial-mark", .5)
            else:
                graphic = (artwork_image(path, 24) if binding.image and path.is_file()
                           else Gtk.Image.new_from_icon_name(icon))
                graphic.set_pixel_size(24)
            content.append(graphic)
        title = None
        if binding.kind != "empty" and binding.show_title:
            usage_default = binding.kind == "claude_usage" and not binding.title
            display_caption = caption
            if usage_default:
                display_caption = "Usage" if compact else CLAUDE_USAGE_CAPTION
            title = label(display_caption, "key-title", .5)
            title.set_ellipsize(3)
            title.set_max_width_chars(6 if compact else 12 if usage_default else 11)
            style_preview_title(title, binding.title_style)
        if binding.kind == "clock":
            content.append(self.clock_widget(binding, title, size=36))
        elif binding.kind == "countdown":
            content.append(self.countdown_widget(binding, title))
        elif binding.kind in MIXER_ACTIONS:
            content.append(self.audio_widget(binding))
        elif binding.kind == TWITCH_VIEWERS:
            face = label("", "audio-level", .5)
            face.set_ellipsize(3)
            face.set_max_width_chars(9)
            self.twitch_widgets.append((binding, face))
            content.append(face)
        elif binding.kind in {"claude_usage", *SYSTEM_MONITORS}:
            face = label("", "audio-level", .5)
            face.set_ellipsize(3)
            face.set_max_width_chars(12)
            self.telemetry_widgets.append((binding, face))
            content.append(face)
        position = binding.title_style.position if title is not None and binding.title_style else None
        if title is not None and position is None:
            content.append(title)
        if pinned:
            content.append(label("Pinned", "field-label", .5))
        if position:
            frame = Gtk.CenterBox(orientation=Gtk.Orientation.VERTICAL)
            if position == "top":
                frame.set_start_widget(title)
                frame.set_center_widget(content)
            elif position == "middle":
                frame.set_start_widget(content)
                frame.set_center_widget(title)
            else:
                frame.set_center_widget(content)
                frame.set_end_widget(title)
            item.set_child(frame)
        else:
            item.set_child(content)
        if binding.kind != "empty" and not pinned and not self.profile.readonly:
            drag = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
            drag.connect("prepare", lambda *_: Gdk.ContentProvider.new_for_value(
                json.dumps([self.drag_token, self.profile.id, self.page.id, address])))
            item.add_controller(drag)
        drop = Gtk.DropTarget.new(str, Gdk.DragAction.MOVE)
        drop.connect("drop", lambda _, value, x, y: self.drop_key(value, address))
        item.add_controller(drop)
        self.accept_action_drop(item, group, address)
        return item

    def accept_action_drop(self, widget, group, address):
        file_list = getattr(Gdk, "FileList", None)
        if self.profile.readonly or file_list is None:
            return
        target = Gtk.DropTarget.new(file_list, Gdk.DragAction.COPY)

        def drop(_, value, _x, _y):
            files = value.get_files()
            if len(files) != 1 or not (path := files[0].get_path()):
                return False
            path = Path(path)
            if path.suffix.casefold() not in {ACTION_EXTENSION, ".streamdeckaction"}:
                return False
            self.import_shared_action(path, self.profile, self.page, group, address)
            return True

        target.connect("drop", drop)
        widget.add_controller(target)

    def drop_key(self, payload, target):
        try:
            token, profile_id, page_id, source = json.loads(payload)
        except (TypeError, ValueError):
            return False
        if (token, profile_id, page_id) != (self.drag_token, self.profile.id, self.page.id):
            return False
        return self.move_key(source, target)

    def move_key(self, source, target):
        keys = self.page.keys
        if self.profile.readonly or source == target or source not in keys:
            return False
        before = self.workspace.snapshot()
        source_binding = keys.pop(source)
        if target in keys:
            keys[source] = keys[target]
        keys[target] = source_binding
        self.selection = ("keys", target)
        self.commit_edit("move key", before)
        return True

    def drop_dial(self, payload, target):
        try:
            token, profile_id, page_id, group, source = json.loads(payload)
        except (TypeError, ValueError):
            return False
        if (token, profile_id, page_id, group) != (self.drag_token, self.profile.id, self.page.id, "dials"):
            return False
        return self.arrange_dial(source, target)

    def can_arrange_dial(self, source, target, *, duplicate=False):
        layout = self.editor_layout
        if (self.profile.readonly or type(source) is not int or type(target) is not int or source == target
                or not (0 <= source < layout.dials and 0 <= target < layout.dials)
                or self.profile.pinned.has_dial(target)):
            return False
        if duplicate:
            return (not self.page.has_dial(target)
                    and self.profile.dial_source(self.page, source).has_dial_actions(source))
        return not self.profile.pinned.has_dial(source) and self.page.has_dial_actions(source)

    def arrange_dial(self, source, target, *, duplicate=False):
        if not self.can_arrange_dial(source, target, duplicate=duplicate):
            return False
        before = self.workspace.snapshot()
        if duplicate:
            origin = self.profile.dial_source(self.page, source)
            copy_control(origin, "dials", f"{source}:press", self.page, f"{target}:press")
            description = "duplicate dial"
            message = f"Duplicated dial {source + 1} to dial {target + 1}"
        else:
            occupied = self.page.has_dial(target)
            self.page.swap_dials(source, target)
            description = "swap dials" if occupied else "move dial"
            message = (f"Swapped dials {source + 1} and {target + 1}" if occupied
                       else f"Moved dial {source + 1} to dial {target + 1}")
        self.select_arranged_dial(target)
        return self.commit_edit(description, before, message)

    def select_arranged_dial(self, target):
        self.dial_index = target
        self.dial_mode = next((mode for mode in DIAL_MODES
                              if (binding := self.page.dial_binding(target, mode)) and binding.kind != "empty"), "press")
        self.selection = ("dials", f"{target}:{self.dial_mode}")
        self.dial_layer_selection = None

    def dial_arrangement_targets(self, source):
        return [index for index in range(self.editor_layout.dials)
                if self.can_arrange_dial(source, index) or self.can_arrange_dial(source, index, duplicate=True)]

    def choose_dial_arrangement(self, _button):
        source, profile, page = self.dial_index, self.profile, self.page
        targets = self.dial_arrangement_targets(source)
        if not targets:
            return
        dialog = Gtk.Dialog(title="Arrange dial", transient_for=self, modal=True, default_width=360)
        dialog.add_css_class("streamlux")
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        content.append(label(f"Destination for dial {source + 1}", "field-label"))
        picker = Gtk.DropDown.new_from_strings([
            f"Dial {index + 1} · {'Assigned' if page.has_dial(index) else 'Empty'}" for index in targets
        ])
        picker.update_property([Gtk.AccessibleProperty.LABEL], ["Destination dial"])
        content.append(picker)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        move = dialog.add_button("Move dial", Gtk.ResponseType.OK)
        duplicate = dialog.add_button("Duplicate dial", Gtk.ResponseType.YES)

        def update(*_):
            target = targets[picker.get_selected()]
            move.set_label("Swap dials" if page.has_dial(target) else "Move dial")
            move.set_sensitive(self.can_arrange_dial(source, target))
            duplicate.set_sensitive(self.can_arrange_dial(source, target, duplicate=True))
            for control, primary in ((move, move.get_sensitive()), (duplicate, not move.get_sensitive())):
                control.remove_css_class("quiet" if primary else "accent")
                control.add_css_class("accent" if primary else "quiet")
            dialog.set_default_response(Gtk.ResponseType.OK if move.get_sensitive() else Gtk.ResponseType.YES)

        def arrange(_, response):
            dialog.destroy()
            if response in {Gtk.ResponseType.OK, Gtk.ResponseType.YES} and self.profile is profile and self.page is page:
                self.arrange_dial(source, targets[picker.get_selected()], duplicate=response == Gtk.ResponseType.YES)

        picker.connect("notify::selected", update)
        dialog.connect("response", arrange)
        update()
        dialog.present()

    def copy_binding(self):
        source, address = self.binding_target()
        if binding := source.get(address):
            self.clipboard = deepcopy(binding)
            self.flash("Binding copied")
            self.build_editor()

    def copy_complete_dial(self, profile, page, index):
        source = profile.dial_source(page, index)
        if not source.has_dial_actions(index):
            return
        control = Page(page.name)
        copy_control(source, "dials", f"{index}:press", control, "0:press")
        self.dial_clipboard = Profile(control.name, pages=[control, *copy_folders(profile, page, control)])
        self.flash(f"Copied dial {index + 1}")
        self.build_editor()

    def can_paste_dial(self, profile, page, index):
        return (self.dial_clipboard is not None and profile is self.profile and page is self.page
                and not profile.readonly and 0 <= index < self.editor_layout.dials
                and not page.has_dial(index) and not profile.pinned.has_dial(index))

    def paste_complete_dial(self, profile, page, index):
        if not self.can_paste_dial(profile, page, index):
            return
        clip = self.dial_clipboard
        staged = Page(page.name, id=page.id)
        copy_control(clip.page, "dials", "0:press", staged, f"{index}:press")
        folders = copy_folders(clip, clip.page, staged)
        page_ids = {item.id for item in (*profile.pages, *folders)}
        missing = sum(step.kind == "page" and step.value not in page_ids
                      for item in (staged, *folders) for binding in item.bindings() for step in binding.walk())
        before = self.workspace.snapshot()
        page.dials.update(staged.dials)
        page.dial_stacks.update(staged.dial_stacks)
        profile.pages.extend(folders)
        self.select_arranged_dial(index)
        message = f"Pasted dial {index + 1}"
        if missing:
            message += ". Reassign page shortcuts to pages in this profile" if missing > 1 else (
                ". One page shortcut needs a destination in this profile")
        self.commit_edit("paste dial", before, message)

    def paste_binding(self):
        if not self.clipboard:
            return
        page_ids = {page.id for page in self.profile.pages}
        if any(binding.kind == "page" and binding.value not in page_ids
               for binding in self.clipboard.walk()):
            self.flash("That destination belongs to another profile", True)
            return
        group, _ = self.selection
        stack = self.editor_dial_source().dial_stacks.get(str(self.dial_index)) if group == "dials" else None
        dial_keypad = False
        if self.clipboard.kind == "key_gestures" and group != "keys":
            self.flash("Key gestures require a keypad key", True)
            return
        if self.clipboard.kind == "plugin":
            action = self.clipboard.value
            dial_keypad = (group == "dials" and not (stack and stack.wheel)
                           and (self.clipboard.dial_keypad or self.dial_mode != "press"
                                or not self.plugins.supports("dials", action)))
            plugin_group = "keys" if dial_keypad or stack and stack.wheel else group
            if not self.plugins.supports(plugin_group, action):
                self.flash("This plugin action cannot run on the selected control", True)
                return
        before = self.workspace.snapshot()
        source, address = self.binding_target()
        if group == "keys":
            source = self.page.keys
        source[address] = replace(deepcopy(self.clipboard), dial_keypad=dial_keypad)
        self.commit_edit("paste binding", before)

    def editing_layer(self, stack):
        if self.dial_layer_selection is not None:
            profile_id, page_id, dial, layer = self.dial_layer_selection
            if ((profile_id, page_id, dial) == (self.profile.id, self.page.id, self.dial_index)
                    and 0 <= layer < len(stack.layers)):
                return layer
        return stack.selected

    def remember_dial_layer(self, layer):
        self.dial_layer_selection = (self.profile.id, self.page.id, self.dial_index, layer)

    def binding_target(self):
        group, address = self.selection
        if group == "dials":
            page = self.editor_dial_source()
            if stack := page.dial_stacks.get(str(self.dial_index)):
                return stack.layers[self.editing_layer(stack)], self.dial_mode
            return page.dials, address
        if (group == "keys" and address not in self.page.keys and self.profile.inherited_key(self.page, address)):
            return self.profile.pinned_keys, address
        return getattr(self.page, group), address

    def set_key_pinned(self, pinned):
        group, address = self.selection
        if group != "keys":
            return
        before = self.workspace.snapshot()
        if self.profile.set_key_pinned(self.page, address, pinned):
            self.commit_edit("pin key" if pinned else "unpin key", before)

    def customize_pinned_key(self, address):
        if self.profile.readonly or address in self.page.keys:
            return
        if binding := self.profile.inherited_key(self.page, address):
            before = self.workspace.snapshot()
            self.page.keys[address] = deepcopy(binding)
            self.commit_edit("customize pinned key on this page", before)

    def editor_dial_source(self):
        return self.profile.dial_source(self.page, self.dial_index)

    def change_dial_pin(self, operation):
        page, pinned, index = self.page, self.profile.pinned, self.dial_index
        if self.profile.readonly or page.parent and operation in {"pin", "unpin"}:
            return
        before = self.workspace.snapshot()
        if operation == "restore":
            page.clear_dial(index)
        else:
            source, target = (page, pinned) if operation == "pin" else (pinned, page)
            for mode in DIAL_MODES:
                address = f"{index}:{mode}"
                if address in source.dials:
                    target.dials[address] = deepcopy(source.dials[address]) if operation == "customize" else source.dials[address]
            key = str(index)
            if key in source.dial_stacks:
                target.dial_stacks[key] = (deepcopy(source.dial_stacks[key]) if operation == "customize"
                                           else source.dial_stacks[key])
            if operation != "customize":
                source.clear_dial(index)
        self.dial_layer_selection = None
        self.commit_edit({"pin": "pin dial", "unpin": "unpin dial", "restore": "restore pinned dial",
                          "customize": "customize pinned dial on this page"}[operation], before)

    def select_dial_layer(self, index):
        self.remember_dial_layer(index)
        self.build_console()
        self.build_editor()

    def add_dial_layer(self, _, *, wheel=False, routed=False):
        page = self.editor_dial_source()
        index = str(self.dial_index)
        stack = page.dial_stacks.get(index)
        before = self.workspace.snapshot()
        if stack is None:
            controls = media_dial_controls(page)
            if wheel and any(f"{index}:{mode}" in controls.dials for mode in ("cw", "ccw")):
                return
            first = {mode: controls.dials[f"{index}:{mode}"] for mode in DIAL_MODES
                     if f"{index}:{mode}" in controls.dials}
            for mode in DIAL_MODES:
                page.dials.pop(f"{index}:{mode}", None)
            stack = page.dial_stacks[index] = DialStack([first, {}] if first or routed else [{}],
                                                        wheel=wheel, routed=routed)
        elif len(stack.layers) < stack.layer_limit:
            stack.layers.append({})
        else:
            return
        self.remember_dial_layer(len(stack.layers) - 1)
        self.commit_edit("add wheel action" if stack.wheel else "add dial layer", before)

    def remove_dial_layer(self, _):
        page = self.editor_dial_source()
        index = str(self.dial_index)
        stack = page.dial_stacks[index]
        selected = self.editing_layer(stack)
        before = self.workspace.snapshot()
        del stack.layers[selected]
        if not stack.layers or (len(stack.layers) == 1 and not stack.wheel):
            del page.dial_stacks[index]
            for mode in DIAL_MODES:
                page.dials.pop(f"{index}:{mode}", None)
            if stack.layers:
                page.dials.update({f"{index}:{mode}": binding for mode, binding in stack.layers[0].items()})
            self.dial_layer_selection = None
        else:
            stack.selected = min(stack.selected - (selected < stack.selected), len(stack.layers) - 1)
            self.remember_dial_layer(min(selected, len(stack.layers) - 1))
        self.commit_edit("remove wheel action" if stack.wheel else "remove dial layer", before)

    def move_dial_layer(self, offset):
        page = self.editor_dial_source()
        stack = page.dial_stacks[str(self.dial_index)]
        selected = self.editing_layer(stack)
        target = selected + offset
        if not 0 <= target < len(stack.layers):
            return
        before = self.workspace.snapshot()
        stack.layers[selected], stack.layers[target] = stack.layers[target], stack.layers[selected]
        if stack.selected == selected:
            stack.selected = target
        elif stack.selected == target:
            stack.selected = selected
        self.remember_dial_layer(target)
        self.commit_edit("reorder wheel actions" if stack.wheel else "reorder dial layers", before)

    def activate_dial_layer(self, stack, index):
        if stack.selected == index:
            return
        stack.selected = index
        if stack.wheel:
            if self.dial_selection_save is not None:
                GLib.source_remove(self.dial_selection_save)
            self.dial_selection_save = GLib.timeout_add(200, self.save_dial_selection)
        else:
            self.save()
        self.redraw_plugin()
        self.sync_deck_controls()
        if self.refresh_binding_controls is not None:
            self.refresh_binding_controls()

    def save_dial_selection(self):
        self.dial_selection_save = None
        self.save()
        return GLib.SOURCE_REMOVE

    def invert_wheel(self, toggle, stack):
        before = self.workspace.snapshot()
        stack.inverted = toggle.get_active()
        self.commit_edit("change wheel rotation", before)

    def show_dial_layer_position(self, toggle, stack):
        before = self.workspace.snapshot()
        stack.show_indicator = toggle.get_active()
        self.commit_edit("change dial layer indicator", before)

    def dial_layer_controls(self, stack):
        if stack is None:
            self.editor.append(button("Create dial stack", self.add_dial_layer, "quiet"))
            layout = self.editor_layout
            if (layout.model_name or layout.name) == GALLEON_100_NAME:
                self.editor.append(button("Create dial set", lambda widget: self.add_dial_layer(widget, routed=True),
                                          "quiet"))
            wheel = button("Create action wheel", lambda widget: self.add_dial_layer(widget, wheel=True), "quiet")
            dials = media_dial_controls(self.editor_dial_source()).dials
            possible = not any(f"{self.dial_index}:{mode}" in dials for mode in ("cw", "ccw"))
            wheel.set_sensitive(possible)
            if not possible:
                wheel.set_tooltip_text("Clear the turn bindings to create an action wheel")
            self.editor.append(wheel)
            return
        selected = self.editing_layer(stack)
        item = "action" if stack.wheel else "layer"
        heading = "Dial set layer" if stack.routed else "Action wheel" if stack.wheel else "Dial stack layer"
        self.editor.append(label(heading, "field-label"))
        layers = Gtk.DropDown.new_from_strings([
            f"{i + 1} · {stack.layer_title(i)}" for i in range(len(stack.layers))
        ])
        layers.set_selected(selected)
        layers.connect("notify::selected", lambda picker, _: self.select_dial_layer(picker.get_selected()))
        self.editor.append(layers)
        controls = box(spacing=6)
        add = button(f"Add {item}", self.add_dial_layer, "quiet")
        add.set_sensitive(len(stack.layers) < stack.layer_limit)
        controls.append(add)
        for offset, direction, icon in ((-1, "earlier", "go-up-symbolic"), (1, "later", "go-down-symbolic")):
            move = button(f"Move {item} {direction}", lambda _, offset=offset: self.move_dial_layer(offset),
                          "quiet", icon)
            move.set_sensitive(0 <= selected + offset < len(stack.layers))
            controls.append(move)
        controls.append(button(f"Remove {item}", self.remove_dial_layer, "quiet"))
        self.editor.append(controls)
        if stack.wheel:
            invert = Gtk.CheckButton(label="Reverse dial rotation", active=stack.inverted)
            invert.connect("toggled", self.invert_wheel, stack)
            self.editor.append(invert)
        elif not stack.routed:
            indicator = Gtk.CheckButton(label="Show layer position", active=stack.show_indicator)
            indicator.connect("toggled", self.show_dial_layer_position, stack)
            self.editor.append(indicator)
        text = "Select action on deck" if stack.wheel else "Activate layer"
        self.editor.append(button(text, lambda _: self.activate_dial_layer(stack, selected), "quiet"))

    def binding_image_row(self, draft, *, second=False, caption=None):
        row = box(spacing=8)
        if caption is None:
            caption = label("Custom icon" if draft[0] else "Default icon", "subtle")
        caption.set_hexpand(True)
        row.append(caption)
        pick = button("Choose image", lambda _: self.choose_image(draft, caption),
                      "quiet", "image-x-generic-symbolic")
        remove = button("Remove image", lambda _: self.remove_image(draft, caption),
                        "quiet", "edit-clear-symbolic")
        library = button("Icon library", lambda _: self.choose_library_icon(draft, caption), "quiet")
        library.set_halign(Gtk.Align.START)
        if second:
            pick.update_property([Gtk.AccessibleProperty.LABEL], ["Choose second image"])
            remove.update_property([Gtk.AccessibleProperty.LABEL], ["Remove second image"])
            library.update_property([Gtk.AccessibleProperty.LABEL], ["Choose second image from icon library"])
        row.append(pick)
        row.append(remove)
        images = box(True, 5)
        images.append(row)
        images.append(library)
        return images

    def key_faces_editor(self, state_names, appearances, initial, *, user_title_enabled, service=None):
        fields = box(True, 7)
        start_label = f"Appearance when {service} is unavailable" if service else "Starting state"
        title_placeholder = "Use action title" if service else "Use plugin title"
        fields.append(label(start_label, "field-label"))
        start = Gtk.DropDown.new_from_strings(state_names)
        start.set_selected(initial)
        start.update_property([Gtk.AccessibleProperty.LABEL], [start_label])
        fields.append(start)
        drafts = []
        for state_name, appearance in zip(state_names, appearances, strict=True):
            expander = Gtk.Expander(label=f"{state_name} appearance")
            controls = box(True, 7)
            title = Gtk.Entry(text=appearance.title, placeholder_text=title_placeholder)
            title.update_property([Gtk.AccessibleProperty.LABEL], [f"{state_name} title"])
            shown = Gtk.CheckButton(label="Show title", active=appearance.show_title)
            style = TitleStyleField(appearance.title_style)
            for control in (title, shown, style):
                control.set_visible(user_title_enabled)
            image = [appearance.image]
            controls.append(title)
            controls.append(shown)
            controls.append(style)
            controls.append(self.binding_image_row(image))
            expander.set_child(controls)
            fields.append(expander)
            drafts.append((appearance, title, image, shown, style))

        def read():
            return start.get_selected(), tuple(
                KeyAppearance(title.get_text() if service else title.get_text().strip(), image[0],
                              shown.get_active(), style.read())
                if user_title_enabled else KeyAppearance(appearance.title, image[0], appearance.show_title,
                                                         appearance.title_style)
                for appearance, title, image, shown, style in drafts
            )

        return fields, read

    def build_editor(self, *, setup_steps=(), setup_volume=False):
        clear(self.editor)
        self.refresh_dial_hint = None
        group, address = self.selection
        dial_source = self.editor_dial_source() if group == "dials" else None
        stack = dial_source.dial_stacks.get(str(self.dial_index)) if dial_source is not None else None
        wheel = stack is not None and stack.wheel
        if wheel:
            self.dial_mode = "press"
            address = f"{self.dial_index}:press"
            self.selection = group, address
        if stack is not None:
            self.remember_dial_layer(self.editing_layer(stack))
        source, binding_address = self.binding_target()
        binding = source.get(binding_address, Binding())
        dial_slots = {}
        if group == "dials" and not wheel:
            dial_slots = {mode: mode if stack is not None else f"{self.dial_index}:{mode}" for mode in DIAL_MODES}
        existing = {mode: source[slot] for mode, slot in dial_slots.items()
                    if slot in source and source[slot].kind != "empty"}
        free_volume_turns = bool(dial_slots) and existing.keys() <= {"press"}
        press_binding = existing.get("press")
        owns_rotation = press_binding and (press_binding.kind == "clock" or (
            press_binding.kind == "plugin" and not press_binding.dial_keypad))
        inherited = source is self.profile.pinned_keys
        if group == "keys":
            x, y = map(int, address.split(","))
            layout = self.editor_layout
            row = y - layout.key_row_offset
            name = layout.pedal_label(x, row) or f"Key {row * layout.columns + x + 1:02}"
        else:
            name = f"Dial {self.dial_index + 1}"
        self.editor.append(label("Binding", "field-label"))
        self.editor.append(label(name, "editor-title"))
        if group == "keys":
            if inherited:
                self.editor.append(label("Pinned binding · Edits apply across this profile", "muted"))
                self.editor.append(button("Customize on this page", lambda _: self.customize_pinned_key(address),
                                          "quiet"))
                if not self.page.parent:
                    self.editor.append(button("Unpin and keep on this page", lambda _: self.set_key_pinned(False),
                                              "quiet"))
            elif self.profile.inherited_key(self.page, address):
                self.editor.append(label("Overrides a pinned binding on this page", "muted"))
                self.editor.append(button("Restore pinned binding", lambda _: self.clear_binding(), "quiet"))
            elif not self.page.parent and binding.kind != "empty":
                self.editor.append(button("Pin to profile", lambda _: self.set_key_pinned(True), "quiet"))
        if group == "dials" and not wheel:
            if free_volume_turns and not owns_rotation and not self.profile.readonly and not setup_volume:
                setup = button("Set up volume dial", lambda _: self.pick(
                    "dials", f"{self.dial_index}:cw", setup_volume=True), "quiet")
                setup.set_tooltip_text("Set one volume step for both turn directions")
                self.editor.append(setup)
            layout = self.editor_layout
            model = layout.model_name or layout.name
            press = "Tap strip" if stack else "Press or tap"
            if (stack and stack.routed) or model in {GALLEON_100_NAME, "Stream Deck Studio"}:
                press = "Press dial"
            if not setup_volume:
                self.editor.append(label("Trigger", "field-label"))
                mode_picker = Gtk.DropDown.new_from_strings([press, "Turn clockwise", "Turn counterclockwise"])
                mode_picker.set_selected(DIAL_MODES.index(self.dial_mode))
                mode_picker.connect("notify::selected", lambda picker, _: self.pick(
                    "dials", f"{self.dial_index}:{DIAL_MODES[picker.get_selected()]}"))
                self.editor.append(mode_picker)
        if group == "dials":
            if dial_source is self.profile.pinned:
                self.editor.append(label("Pinned dial · Edits apply across this profile", "muted"))
                self.editor.append(button("Customize dial on this page", lambda _: self.change_dial_pin("customize"), "quiet"))
                if not self.page.parent:
                    self.editor.append(button("Unpin dial and keep on this page", lambda _: self.change_dial_pin("unpin"), "quiet"))
            elif self.profile.pinned.has_dial(self.dial_index):
                self.editor.append(button("Restore pinned dial", lambda _: self.change_dial_pin("restore"), "quiet"))
            elif not self.page.parent and self.page.has_dial(self.dial_index):
                self.editor.append(button("Pin dial to profile", lambda _: self.change_dial_pin("pin"), "quiet"))
            if dial_source.has_dial_actions(self.dial_index) and not self.profile.readonly:
                arrange = button("Arrange dial", self.choose_dial_arrangement, "quiet")
                arrange.set_sensitive(bool(self.dial_arrangement_targets(self.dial_index)))
                self.editor.append(arrange)
            self.dial_layer_controls(stack)
            if dial_slots and not self.profile.readonly:
                self.offer_missing_volume_turn(source, dial_slots)

        action_label = "Volume target" if setup_volume else "Action"
        self.editor.append(label(action_label, "field-label"))
        actions = [(k, "", False, model[0]) for k, model in ACTIONS.items()
                   if k not in {"plugin", "unavailable", "delay"}
                   and (k not in {"audio_mixer_channel", "ha_room_channel", "claude_session_channel", "media_dial"}
                        or (group == "dials" and self.dial_mode == "press" and not stack))
                   and (group == "keys" or k not in {"key_gestures", TWITCH_VIEWERS, *SYSTEM_MONITORS, *SYSTEM_SESSION_ACTIONS})
                   and (group == "keys" or self.dial_mode == "press"
                        or (k not in SWITCH_FACE_KINDS and k not in {"random_action", "audio_mixer"}))]
        if group == "keys" or self.dial_mode == "press":
            plugin_group = "keys" if wheel else group
            actions.extend(("plugin", action, False, name) for action, name in self.plugins.choices(plugin_group))
        if group == "dials" and not wheel:
            actions.extend(("plugin", action, True, f"{name} · Keypad")
                           for action, name in self.plugins.choices("keys"))
        current = (binding.kind, binding.value if binding.kind in {"plugin", "unavailable"} else "",
                   binding.dial_keypad and not wheel)
        if setup_volume:
            actions = [("volume", "", False, "System volume"),
                       ("audio_device", "", False, "Audio device"),
                       ("audio_app", "", False, "Playback application")]
            current = actions[0][:3]
        elif current not in [item[:3] for item in actions]:
            plugin_name = self.plugins.action_name(binding.value) if binding.kind == "plugin" else None
            actions.append((*current, plugin_name or ACTIONS[binding.kind][0]))
        selection = [item[:3] for item in actions].index(current)
        if setup_volume:
            kind_picker = Gtk.DropDown.new_from_strings([item[3] for item in actions])
            kind_picker.set_selected(selection)
            kind_picker.update_property([Gtk.AccessibleProperty.LABEL], [action_label])
        else:
            choices = [action_choice(kind, action, name, self.plugins) for kind, action, _, name in actions]
            kind_picker = ActionPicker(choices, selection, install=self.install_plugin,
                                       marketplace=self.open_plugin_marketplace)
        self.editor.append(kind_picker)
        if group == "dials" and self.dial_mode == "press" and not wheel and binding.kind == "plugin" and not binding.dial_keypad:
            hint = label("", "subtle")
            hint.set_wrap(True)
            self.editor.append(hint)
            selected = kind_picker.get_selected()

            def describe_dial(*_):
                descriptions = self.plugins.dial_trigger_descriptions(address, binding)
                free_turns = [direction for mode, direction in (("cw", "clockwise"), ("ccw", "counterclockwise"))
                              if (turn := source.get(dial_slots[mode])) is None or turn.kind == "empty"]
                events = ["rotate"] if free_turns else []
                if stack is None or stack.routed:
                    events.append("push")
                events.extend(("touch", "longTouch"))
                turn_label = f"Turn {free_turns[0]}" if len(free_turns) == 1 else "Turn"
                text = format_trigger_descriptions(descriptions, events, turn_label=turn_label)
                if hint.get_text() != text:
                    hint.set_text(text)
                hint.set_visible(bool(text) and kind_picker.get_selected() == selected)

            self.refresh_dial_hint = describe_dial
            kind_picker.connect("notify::selected", describe_dial)
            describe_dial()
        first_face, second_face = binding.steps if binding.kind in SWITCH_FACE_KINDS else (binding, Binding())
        title_caption = label("Key title" if group == "keys" else "Action title", "field-label")
        self.editor.append(title_caption)
        title = Gtk.Entry(text=first_face.title, placeholder_text="Use action name")
        self.editor.append(title)
        value_caption = label("", "field-label")
        self.editor.append(value_caption)
        value = Gtk.Entry(text=first_face.value, activates_default=False)
        self.editor.append(value)
        browser = BrowserField(binding.settings if binding.kind in {"url", X_COMPOSE} else {})
        self.editor.append(browser)
        tutorial = TutorialField(binding.value)
        self.editor.append(tutorial)
        path_buttons = self.path_buttons(value)
        self.editor.append(path_buttons)
        clock_caption = label("Clock face", "field-label")
        self.editor.append(clock_caption)
        clock_face = Gtk.DropDown.new_from_strings(["24-hour digital", "12-hour digital", "Analog"])
        clock_face.set_selected(clocks.FORMATS.index(clocks.clock_format(binding.settings)))
        self.editor.append(clock_face)
        clock_seconds = Gtk.CheckButton(label="Show seconds", active=clocks.show_seconds(binding))
        self.editor.append(clock_seconds)
        network_label = label("Network interface", "field-label")
        network_picker = Gtk.DropDown(enable_search=True)
        network_picker.update_property([Gtk.AccessibleProperty.LABEL], ["Network interface"])
        self.editor.append(network_label)
        self.editor.append(network_picker)
        network_names = []
        timer_caption = label("End alert", "field-label")
        self.editor.append(timer_caption)
        timer_alarm = Gtk.DropDown.new_from_strings(["Chime", "Silent", "Audio file"])
        timer_alarm.set_selected(countdowns.ALARM_MODES.index(countdowns.alarm_mode(binding.settings)))
        self.editor.append(timer_alarm)
        alarm_asset = binding.settings.get("sound_asset", "") if binding.kind == "countdown" else ""
        timer_file = Gtk.Entry(text=str(binding.settings.get("timer_file") or ""),
                               placeholder_text="Embedded alarm" if alarm_asset else "Local audio file")
        self.editor.append(timer_file)
        timer_choose = button("Choose audio file", lambda _: self.pick_file(
            "Choose timer alert", [f"*{extension}" for extension in EXTENSIONS],
            lambda path: timer_file.set_text(str(path))), "quiet")
        self.editor.append(timer_choose)
        timer_reset = button("Reset timer", lambda _: self.reset_countdown(binding), "quiet")
        self.editor.append(timer_reset)
        text = TextField(binding.value, binding.settings) if binding.kind in TEXT_ACTIONS else TextField()
        self.editor.append(text)
        macro = MacroField(self, binding)
        self.editor.append(macro)
        scroll = ScrollField(binding.value, binding.settings if binding.kind == "scroll" else {},
                             dial_turn=group == "dials" and not wheel and self.dial_mode != "press")
        self.editor.append(scroll)
        sound = SoundField(self.store.sounds, binding.value if binding.kind == "sound" else "",
                           binding.settings if binding.kind == "sound" else None)
        self.editor.append(sound)
        audio = (AudioField(binding.value, binding.settings, application=binding.kind == "audio_app")
                 if binding.kind in AUDIO_KINDS else AudioField(adjust_only=setup_volume))
        self.editor.append(audio)
        mixer_options = MixerOptions(binding.settings)
        page_mixer_options = MixerOptions(self.page.mixer_settings, on_page=True)
        initial_page_mixer_settings = page_mixer_options.read()
        self.editor.append(mixer_options)
        self.editor.append(page_mixer_options)
        linked_turn = None
        shared_volume = shared_volume_turn(existing)
        paired_volume = volume_turns_match(existing)
        keep_volume_press = (self.dial_mode != "press" and shared_volume is None
                             and ("press" in existing or paired_volume))
        use_volume_dial = bool(dial_slots) and (existing.keys() <= {self.dial_mode} or shared_volume is not None)
        volume_dial_label = "Use both turns and press to mute"
        if dial_slots:
            if press == "Tap strip":
                volume_dial_label = "Use both turns and tap the strip to mute"
            if shared_volume is not None and self.dial_mode == "press" and binding.kind in AUDIO_KINDS:
                linked_turn = shared_volume
                volume_dial_label = "Use this target for both turns and mute"
        if keep_volume_press:
            use_volume_dial = paired_volume or (free_volume_turns and not owns_rotation)
            volume_dial_label = "Use both volume turns"
        volume_dial = Gtk.CheckButton(label=volume_dial_label, active=use_volume_dial)
        volume_dial.set_tooltip_text("Use the same volume step in both directions and keep the press binding"
                                    if keep_volume_press else
                                    "Replace the turn and mute assignments for the selected dial layer")
        self.editor.append(volume_dial)
        use_brightness_dial = (not ({"cw", "ccw", self.dial_mode} & existing.keys())
                               or (self.dial_mode != "press" and shared_brightness_turn(existing) is not None))
        brightness_dial = Gtk.CheckButton(label="Use both turns", active=use_brightness_dial)
        brightness_dial.set_tooltip_text("Replace the clockwise and counterclockwise assignments for this dial layer")
        self.editor.append(brightness_dial)
        media = MediaPlayerField(self.media, binding.settings)
        self.editor.append(media)
        media_dial_options = box(True, 4)
        media_role = Gtk.DropDown.new_from_strings(MEDIA_LEGEND)
        media_role.update_property([Gtk.AccessibleProperty.LABEL], ["Dial role"])
        initial_role = (MEDIA_DIAL_ROLES.index(media_dial_role(binding.settings))
                        if "media_dial_role" in binding.settings else self.dial_index % len(MEDIA_DIAL_ROLES))
        media_role.set_selected(initial_role)
        media_dial_options.append(label("Dial role", "field-label"))
        media_dial_options.append(media_role)
        media_step_row = box(spacing=8)
        media_step_caption = label("")
        media_step_row.append(media_step_caption)
        media_dial_step = Gtk.SpinButton.new_with_range(1, 600, 1)
        try:
            initial_step = int(binding.value) if binding.kind == "media_dial" and binding.value else 5
        except ValueError:
            initial_step = 5
        media_dial_step.set_value(max(1, initial_step))
        media_step_row.append(media_dial_step)
        media_dial_options.append(media_step_row)
        media_replace_turns = Gtk.CheckButton(label="Replace existing turn assignments")
        media_replace_turns.set_visible(any((turn := existing.get(mode)) and turn.kind != "empty" for mode in ("cw", "ccw")))
        media_dial_options.append(media_replace_turns)
        self.editor.append(media_dial_options)
        media_rows = box(True, 4)
        media_options = {}
        for key, caption in (("media_title", "Show track title"), ("media_artist", "Show artist"),
                             ("media_scroll", "Scroll long track text")):
            option = Gtk.CheckButton(label=caption, active=binding.settings.get(key) is not False)
            media_rows.append(option)
            media_options[key] = option
        self.editor.append(media_rows)
        choose_ha = button("Choose Home Assistant target", lambda _: self.choose_home_assistant_target(
            value, actions[kind_picker.get_selected()][0]), "quiet")
        self.editor.append(choose_ha)
        choose_claude = button("Choose session", lambda _: self.choose_claude_session(
            value, default="All recent sessions" if actions[kind_picker.get_selected()][0] == "claude_usage"
            else "Most recent session"), "quiet")
        self.editor.append(choose_claude)
        slot = binding.settings.get("claude_slot") if binding.kind == "claude_session" else None
        slot_caption = label(f"Follows session {slot} in the Claude Code rack" if type(slot) is int else "", "subtle")
        self.editor.append(slot_caption)
        ha_amount = Gtk.SpinButton.new_with_range(1, 100, 1)
        ha_amount.set_value(binding.settings.get("ha_step", 10) if type(binding.settings.get("ha_step")) is int else 10)
        ha_amount.set_tooltip_text("Brightness change per detent, in percent")
        ha_amount_label = label("Brightness step (%)", "field-label")
        self.editor.append(ha_amount_label)
        self.editor.append(ha_amount)
        layout_picker = WindowLayoutPicker(binding.value)
        self.editor.append(layout_picker)
        obs_source = ObsSourceField(self, binding)
        self.editor.append(obs_source)
        obs_original = ClassicObsTargetField(self, binding, value, obs_source)
        choose_obs = button("", lambda _: self.choose_obs_target(
            value, OBS_TARGETS[actions[kind_picker.get_selected()][0]],
            on_selected=obs_original.clear_collection), "quiet")
        self.editor.append(choose_obs)
        self.editor.append(obs_original)
        scene_return = ObsSceneReturnField(self, binding)
        self.editor.append(scene_return)
        tipeee = TipeeeElementField(self, binding)
        self.editor.append(tipeee)
        twitch = TwitchChatField(binding)
        self.editor.append(twitch)
        x_post = XPostField(self.x_account, binding)
        self.editor.append(x_post)
        if binding.kind == "unavailable" and (replacement := CLASSIC_REPLACEMENTS.get(binding.value)):
            replacement_kind = replacement[1]
            replacement_index = [item[0] for item in actions].index(replacement_kind)
            use_replacement = button(
                f"Use {ACTIONS[replacement_kind][0]}",
                lambda _: kind_picker.set_selected(replacement_index), "quiet")
            self.editor.append(use_replacement)
            replacement_hint = binding_setup(binding, group, self.profile, self.workspace.profiles,
                                             self.plugins, self.workspace.virtual_panels)
        else:
            use_replacement = None
        record_shortcut = button("Record shortcut", lambda _: self.record_shortcut(value), "quiet")
        self.editor.append(record_shortcut)
        application = ApplicationField(self, binding.value if binding.kind in APPLICATION_ACTIONS else "",
                                       suggested_name=binding.settings.get("app_name", ""))
        self.editor.append(application)
        app_focus = ApplicationFocusField(binding)
        self.editor.append(app_focus)
        app_hold = Gtk.CheckButton(label="Hold to close this app’s windows",
                                   active=binding.kind == "app" and hold_to_close(binding.settings))
        self.editor.append(app_hold)
        obs_hold = Gtk.CheckButton(label="Hold for 1 second to run",
                                   active=obs_output_hold(binding.kind, binding.settings))
        self.editor.append(obs_hold)
        imported_app = elgato_open_app(binding.settings) if binding.kind == "app" else None
        force_quit = label("Imported Force quit. Enable this option to request a normal window close.", "subtle")
        force_quit.set_wrap(True)
        self.editor.append(force_quit)
        original_target = (binding.settings.get("path") if binding.settings.get("elgato_open") is True
                           or binding.settings.get("elgato_close") is True else "")
        original_caption = label("Imported target", "field-label")
        original = Gtk.Entry(text=original_target if isinstance(original_target, str) else "", editable=False)
        self.editor.append(original_caption)
        self.editor.append(original)
        settings_caption = label("Plugin settings (JSON)", "field-label")
        self.editor.append(settings_caption)
        initial_settings = json.dumps(binding.settings)
        plugin_settings = Gtk.Entry(text=initial_settings)
        self.editor.append(plugin_settings)
        inspector_button = button("Open plugin settings",
                                  lambda _: self.launch_inspector(group, address), "quiet")
        self.editor.append(inspector_button)
        files_button = button("Plugin files", lambda _: self.edit_plugin_files(binding), "quiet")
        self.editor.append(files_button)
        destinations = tuple(self.profile.pages)
        page_ids = [page.id for page in destinations]
        create_destination = len(destinations) + 1
        target = Gtk.DropDown.new_from_strings(["Choose a destination", *(page.name for page in destinations),
                                                "Create a page…"])
        target.set_enable_search(True)
        target.update_property([Gtk.AccessibleProperty.LABEL], ["Destination page"])
        target.set_selected(page_ids.index(binding.value) + 1 if binding.value in page_ids else 0)
        self.editor.append(target)
        imported_page_name = binding.settings.get(STREAMCONTROLLER_PAGE) if binding.value not in page_ids else ""
        if not isinstance(imported_page_name, str):
            imported_page_name = ""
        imported_page_hint = label(f"Original destination · {imported_page_name}", "subtle")
        imported_page_hint.set_wrap(True)
        self.editor.append(imported_page_hint)
        destination_name = Gtk.Entry(text=imported_page_name, max_length=80, placeholder_text="New page name")
        destination_name.update_property([Gtk.AccessibleProperty.LABEL], ["New page name"])
        self.editor.append(destination_name)
        profile_switch = ProfileSwitchField(self, binding)
        self.editor.append(profile_switch)
        sleep_deck = SleepTargetField(self, binding)
        self.editor.append(sleep_deck)
        toggle_panel = PanelTargetField(self, binding)
        self.editor.append(toggle_panel)
        folder_exit_caption = label("Folder exit", "field-label")
        folder_exit_field = FolderExitField(binding.folder_exit_ms, action=True)
        self.editor.append(folder_exit_caption)
        self.editor.append(folder_exit_field)
        show_title = Gtk.CheckButton(label="Show title on key", active=first_face.show_title)
        self.editor.append(show_title)
        title_appearance = TitleStyleField(first_face.title_style)
        self.editor.append(title_appearance)
        draft_image = [first_face.image]
        image_caption = label("Custom icon" if draft_image[0] else "Default icon", "subtle")
        image_row = self.binding_image_row(draft_image, caption=image_caption)
        self.editor.append(image_row)
        plugin_faces = Gtk.Stack(vhomogeneous=False)
        self.editor.append(plugin_faces)
        plugin_face_drafts = {}

        def show_plugin_faces(action, keypad):
            names = self.plugins.state_names(action)
            same_action = binding.kind == "plugin" and binding.value == action
            saved_faces = same_action and binding.plugin_alternate is not None
            if not (saved_faces or keypad and len(names) == 2):
                return False
            if action not in plugin_face_drafts:
                if len(names) != 2 or names[0] == names[1]:
                    names = ["State 1", "State 2"]
                user_title_enabled = self.plugins.user_title_enabled(action)
                if same_action:
                    appearances = binding.plugin_face(0), binding.plugin_face(1)
                else:
                    appearance = KeyAppearance(image=draft_image[0])
                    if user_title_enabled:
                        appearance = KeyAppearance(title.get_text(), draft_image[0],
                                                   show_title.get_active(), title_appearance.read())
                    appearances = appearance, KeyAppearance()
                fields, read = self.key_faces_editor(names, appearances,
                                                     binding.plugin_initial_state if same_action else 0,
                                                     user_title_enabled=user_title_enabled)
                plugin_faces.add_named(fields, action)
                plugin_face_drafts[action] = read
            plugin_faces.set_visible_child_name(action)
            return True

        separate_live_faces = Gtk.CheckButton(
            active=binding.plugin_alternate is not None and (
                binding.kind in TWITCH_MODE_STATES or obs_state_appearances(binding.kind, binding.settings)),
        )
        self.editor.append(separate_live_faces)
        live_faces = Gtk.Stack(vhomogeneous=False)
        self.editor.append(live_faces)
        live_face_drafts = {}
        classic_live_replacement = None
        if binding.kind == "unavailable":
            classic_live_replacement = CLASSIC_REPLACEMENTS.get(binding.value, ("", None))[1]

        def shared_live_face():
            return KeyAppearance(title.get_text(), draft_image[0], show_title.get_active(), title_appearance.read())

        def set_live_faces(kind, initial, appearances):
            if old := live_faces.get_child_by_name(kind):
                live_faces.remove(old)
            twitch = kind in TWITCH_MODE_STATES
            names = TWITCH_MODE_STATES[kind] if twitch else OBS_KEY_STATES[kind]
            fields, read = self.key_faces_editor(names, appearances, initial,
                                                 user_title_enabled=True, service="Twitch" if twitch else "OBS")
            live_faces.add_named(fields, kind)
            live_face_drafts[kind] = read

        def show_live_faces(kind, key_face):
            twitch = kind in TWITCH_MODE_STATES
            available = (key_face and kind in OBS_KEY_STATES) or (group == "keys" and twitch)
            separate_live_faces.set_visible(available)
            if available:
                service = "Twitch" if twitch else "OBS"
                separate_live_faces.set_label(f"Use separate {service} appearances")
            visible = available and separate_live_faces.get_active()
            if visible:
                if kind not in live_face_drafts:
                    primary = shared_live_face()
                    saved_alternate = binding.plugin_alternate if kind in (binding.kind, classic_live_replacement) else None
                    initial = binding.plugin_initial_state if saved_alternate is not None else 0
                    alternate = saved_alternate or primary
                    set_live_faces(kind, initial, (alternate, primary) if initial else (primary, alternate))
                live_faces.set_visible_child_name(kind)
            live_faces.set_visible(visible)
            return visible

        def toggle_live_faces(_):
            kind = actions[kind_picker.get_selected()][0]
            if read := live_face_drafts.get(kind):
                initial, appearances = read()
                primary = appearances[initial]
                if separate_live_faces.get_active():
                    shared = shared_live_face()
                    if shared != primary:
                        alternate = appearances[1 - initial]
                        set_live_faces(kind, initial, (alternate, shared) if initial else (shared, alternate))
                else:
                    title.set_text(primary.title)
                    draft_image[0] = primary.image
                    image_caption.set_text("Custom icon" if primary.image else "Default icon")
                    show_title.set_active(primary.show_title)
                    title_appearance.set_style(primary.title_style)
            visibility()

        switch_fields = box(True, 7)
        shortcut_fields = box(True, 7)
        shortcut_fields.append(label("Second shortcut", "field-label"))
        second_shortcut = Gtk.Entry(text=second_face.value, placeholder_text="Ctrl+Shift+R")
        shortcut_fields.append(second_shortcut)
        shortcut_fields.append(button("Record second shortcut", lambda _: self.record_shortcut(second_shortcut), "quiet"))
        switch_fields.append(shortcut_fields)
        branch_fields = box(True, 7)
        branch_steps = [first_face.steps, second_face.steps] if binding.kind == "sequence_switch" else [[], []]

        def edit_branch(index, step=None):
            def use_steps(steps):
                branch_steps[index] = steps
                describe_branches()

            title = "Edit first sequence" if index == 0 else "Edit second sequence"
            SequenceEditor(self, branch_steps[index], use_steps, title=title, focus_step=step).present()

        def describe_branches():
            for index, control in enumerate(branch_buttons):
                count = len(branch_steps[index])
                postfix = f"{count} step{'s' if count != 1 else ''}" if count else "Add steps"
                control.set_label(f"{'First' if index == 0 else 'Second'} sequence · {postfix}")

        branch_buttons = [button("", lambda _, index=index: edit_branch(index), "quiet") for index in range(2)]
        for control in branch_buttons:
            branch_fields.append(control)
        describe_branches()
        switch_fields.append(branch_fields)
        faces = Gtk.Expander(label="Shortcut titles and images")
        appearance = box(True, 7)
        appearance.append(label("First title", "field-label"))
        first_title = Gtk.Entry(text=first_face.title, placeholder_text="Use first shortcut as title")
        appearance.append(first_title)
        show_first_title = Gtk.CheckButton(label="Show first title", active=first_face.show_title)
        appearance.append(show_first_title)
        first_appearance = TitleStyleField(first_face.title_style)
        appearance.append(first_appearance)
        appearance.append(self.binding_image_row(draft_image))
        appearance.append(label("Second title", "field-label"))
        second_title = Gtk.Entry(text=second_face.title, placeholder_text="Use shortcut as title")
        appearance.append(second_title)
        show_second_title = Gtk.CheckButton(label="Show second title", active=second_face.show_title)
        appearance.append(show_second_title)
        second_appearance = TitleStyleField(second_face.title_style)
        appearance.append(second_appearance)
        second_image = [second_face.image]
        appearance.append(self.binding_image_row(second_image, second=True))
        faces.set_child(appearance)
        switch_fields.append(faces)
        switch_status = label("", "subtle")
        switch_fields.append(switch_status)
        self.editor.append(switch_fields)
        draft_steps = [binding.steps if binding.kind == "sequence" else []]
        draft_choices = [binding.steps if binding.kind == "random_action" else []]
        draft_gestures = [binding.steps if binding.kind == "key_gestures" else [Binding() for _ in KEY_GESTURES]]
        avoid_repeat = Gtk.CheckButton(label="Avoid repeating the last choice",
                                      active=binding.settings.get("avoid_repeat") is True)

        def edit_steps(_, step=None):
            choices = actions[kind_picker.get_selected()][0] == "random_action"
            draft = draft_choices if choices else draft_steps

            def use_steps(steps):
                draft[0] = steps
                show_step_count()

            SequenceEditor(self, draft[0], use_steps, choices=choices, focus_step=step).present()

        def show_step_count():
            choices = actions[kind_picker.get_selected()][0] == "random_action"
            count = len((draft_choices if choices else draft_steps)[0])
            noun = "choice" if choices else "step"
            sequence_button.set_label(f"Edit {count} {noun}{'s' if count != 1 else ''}" if count else f"Add {noun}s")
            avoid_repeat.set_sensitive(len(draft_choices[0]) > 1)

        sequence_button = button("", edit_steps, "quiet")
        show_step_count()
        self.editor.append(sequence_button)
        self.editor.append(avoid_repeat)
        def edit_gestures(_, step=None):
            def use_gestures(steps):
                draft_gestures[0] = steps

            SequenceEditor(self, draft_gestures[0], use_gestures, gestures=True, focus_step=step).present()

        gestures_button = button("Edit gestures", edit_gestures, "quiet")
        self.editor.append(gestures_button)
        primary = button("Save binding", lambda _: save_binding(), "accent")
        self.editor.append(primary)
        toolbar = box(spacing=8)
        test = button("Run action", lambda _: self.test_action(group, address, binding), "quiet")
        test.set_hexpand(True)
        if binding.kind == "key_gestures":
            menu = Gtk.MenuButton(label="Run gesture", hexpand=True)
            menu.add_css_class("quiet")
            popover = Gtk.Popover()
            options = box(True, 4)
            popover.set_child(options)
            for index, (gesture_label, action) in enumerate(zip(KEY_GESTURES, binding.steps, strict=True)):
                location = ("gestures", f"{address}:{index}") if action.kind == "plugin" else (group, address)

                def run_gesture(_, action=action, location=location):
                    popover.popdown()
                    self.test_action(*location, action)

                option = button(gesture_label, run_gesture, "quiet")
                option.set_sensitive(action.kind not in {"empty", "unavailable"}
                                     and (action.kind not in APPLICATION_ACTIONS | {"file"} or bool(action.value)))
                options.append(option)
                if (action.kind == "plugin" and self.page is self.deck_page
                        and self.plugins.has_inspector(*location)):
                    def inspect_gesture(_, location=location):
                        popover.popdown()
                        self.launch_inspector(*location)

                    options.append(button(f"Settings for {gesture_label.lower()}", inspect_gesture, "quiet"))
            menu.set_popover(popover)
            toolbar.append(menu)
        else:
            toolbar.append(test)
        copy = button("Copy binding", lambda _: self.copy_binding(), "quiet", "edit-copy-symbolic")
        copy.set_sensitive(binding.kind != "empty")
        toolbar.append(copy)
        paste = button("Paste binding", lambda _: self.paste_binding(), "quiet", "edit-paste-symbolic")
        paste.set_sensitive(self.clipboard is not None)
        toolbar.append(paste)
        if not inherited:
            toolbar.append(button("Clear binding", lambda _: self.clear_binding(), "quiet", "edit-delete-symbolic"))
        self.editor.append(toolbar)
        self.editor.append(self.action_sharing_menu(group, address))
        if group == "keys" and binding.kind == "empty":
            self.editor.append(button("Create folder on this key",
                                      lambda _: self.new_folder(address), "quiet"))

        def visibility(*_):
            kind, action, dial_keypad, _ = actions[kind_picker.get_selected()]
            switch = kind in SWITCH_FACE_KINDS
            shortcut_switch = kind == "hotkey_switch"
            key_face = group == "keys" or dial_keypad or wheel
            editing_plugin_faces = show_plugin_faces(action, key_face) if kind == "plugin" else False
            plugin_faces.set_visible(editing_plugin_faces)
            editing_live_faces = show_live_faces(kind, key_face)
            value_label = ACTIONS[kind][3]
            value_caption.set_text(value_label)
            value_caption.set_wrap(False)
            value_caption.set_visible(bool(value_label))
            value.set_visible(bool(value_label)
                              and kind not in APPLICATION_ACTIONS | TEXT_ACTIONS | {"page", "sound", "window_layout"})
            browser.show_for_website(kind in {"url", X_COMPOSE})
            tutorial.set_visible(kind == "tutorial")
            text.set_visible(kind in TEXT_ACTIONS)
            if kind in TEXT_ACTIONS:
                text.show_mode(kind == "type_text")
            macro.set_visible(kind == KEY_MACRO)
            scroll.set_visible(kind == "scroll")
            sound.set_visible(kind == "sound")
            audio.set_visible(kind in AUDIO_KINDS)
            mixer_options.set_visible(kind == "audio_mixer")
            page_mixer_options.set_visible(kind == "audio_mixer_channel")
            if kind in AUDIO_KINDS:
                audio.set_application(kind == "audio_app")
            operation = audio.operations[audio.operation.get_selected()]
            volume_dial.set_visible(not setup_volume and bool(dial_slots) and (
                kind == "volume" or kind in AUDIO_KINDS and (
                    operation == "adjust" or operation == "toggle" and linked_turn is not None and kind == binding.kind)))
            brightness_dial.set_visible(bool(dial_slots) and kind == "brightness")
            media.set_visible(kind in {*MEDIA_PLAYER_ACTIONS, "media_dial", "media_rack"})
            media_dial_options.set_visible(kind == "media_dial")
            role = MEDIA_DIAL_ROLES[media_role.get_selected()]
            media_step_row.set_visible(role in {"seek", "vol"})
            step_caption = "Seconds per step" if role == "seek" else "Percent per step"
            media_step_caption.set_text(step_caption)
            media_dial_step.set_range(1, 100 if role == "vol" else 600)
            media_dial_step.update_property([Gtk.AccessibleProperty.LABEL], [step_caption])
            media_rows.set_visible(kind == "media_rack")
            choose_ha.set_visible(kind in HA_ACTIONS)
            room_label = "Choose default room" if kind == "ha_room_channel" else "Choose room"
            choose_ha.set_label(room_label if kind in ROOM_ACTIONS else "Choose entity")
            choose_claude.set_visible(kind in {"claude_session", "claude_usage"})
            slot_caption.set_visible(kind == "claude_session" and type(slot) is int and not value.get_text().strip())
            ha_amount.set_visible(kind == "ha_brightness")
            ha_amount_label.set_visible(kind == "ha_brightness")
            if kind in SYSTEM_HOLD_ACTIONS:
                value_caption.set_text("Hold the key for 1.6 seconds, then release to run this action.")
                value_caption.set_wrap(True)
                value_caption.set_visible(True)
            layout_picker.set_visible(kind == "window_layout")
            obs_source.set_visible(kind == "obs_source")
            value.set_placeholder_text({"hotkey": "Ctrl+Shift+S", "hotkey_switch": "Ctrl+Shift+S", "volume": "5",
                                        "brightness": "5",
                                        "clock": "Local, Europe/Stockholm",
                                        "file": "Choose a local file or folder",
                                        TWITCH_VIEWERS: "My Twitch channel"}.get(kind))
            path_buttons.set_visible(kind == "file")
            clock_caption.set_visible(kind == "clock")
            clock_face.set_visible(kind == "clock")
            clock_seconds.set_visible(kind == "clock" and clocks.FORMATS[clock_face.get_selected()] != "analog")
            network_label.set_visible(kind == SYSTEM_NETWORK)
            network_picker.set_visible(kind == SYSTEM_NETWORK)
            if kind == SYSTEM_NETWORK and not network_names:
                saved = binding.value if binding.kind == SYSTEM_NETWORK else ""
                available = self.system_monitor.interfaces()
                network_names.extend(["", *available])
                labels = ["All except loopback", *available]
                if saved and saved not in network_names:
                    network_names.append(saved)
                    labels.append(f"{saved} (unavailable)")
                network_picker.set_model(Gtk.StringList.new(labels))
                network_picker.set_selected(network_names.index(saved))
            timer_caption.set_visible(kind == "countdown")
            timer_alarm.set_visible(kind == "countdown")
            custom_alarm = kind == "countdown" and countdowns.ALARM_MODES[timer_alarm.get_selected()] == "custom"
            timer_file.set_visible(custom_alarm)
            timer_choose.set_visible(custom_alarm)
            timer_reset.set_visible(kind == "countdown" and binding.kind == "countdown")
            choose_obs.set_visible(kind in OBS_TARGETS)
            if kind in OBS_TARGETS:
                choose_obs.set_label(f"Choose OBS {OBS_TARGETS[kind]}")
            obs_original.show_kind(kind)
            scene_return.set_visible(kind == "obs_scene")
            tipeee.set_visible(kind == TIPEEE_TRIGGER)
            twitch.show_kind(kind)
            x_post.show_kind(kind)
            if use_replacement is not None:
                use_replacement.set_visible(kind == "unavailable")
            record_shortcut.set_visible(kind in {"hotkey", "hotkey_switch"})
            record_shortcut.set_label("Record first shortcut" if shortcut_switch else "Record shortcut")
            switch_fields.set_visible(switch)
            shortcut_fields.set_visible(shortcut_switch)
            branch_fields.set_visible(kind == "sequence_switch")
            switch_status.set_visible(binding.kind == kind and switch)
            if switch:
                action_label = "shortcut" if shortcut_switch else "sequence"
                switch_status.set_text(f"Next {action_label} {switch_next(binding) + 1} of 2")
                faces.set_label("Shortcut titles and images" if shortcut_switch else "Sequence titles and images")
                first_title.set_placeholder_text(f"Use first {action_label} as title")
                second_title.set_placeholder_text(f"Use {action_label} as title")
            application.set_visible(kind in APPLICATION_ACTIONS)
            app_focus.set_visible(kind == "app")
            app_hold.set_visible(kind == "app" and group == "keys")
            obs_hold.set_visible(kind in OBS_OUTPUT_HOLD_KINDS and group == "keys")
            force_quit.set_visible(app_hold.get_visible() and imported_app is not None
                                   and imported_app.get("long_press") == "force_kill"
                                   and "hold_to_close" not in binding.settings)
            show_original = kind in APPLICATION_ACTIONS | {"file"} and bool(original.get_text())
            original_caption.set_visible(show_original)
            original.set_visible(show_original)
            target.set_visible(kind == "page")
            add_destination = kind == "page" and target.get_selected() == create_destination
            imported_page_hint.set_visible(kind == "page" and bool(imported_page_name) and not add_destination)
            destination_name.set_visible(add_destination)
            profile_switch.set_visible(kind == "switch_profile")
            sleep_deck.set_visible(kind == "sleep_deck")
            toggle_panel.set_visible(kind == "toggle_panel")
            show_folder_exit = self.page.parent and can_exit_folder(kind)
            folder_exit_caption.set_visible(bool(show_folder_exit))
            folder_exit_field.set_visible(bool(show_folder_exit))
            simple_appearance = not (switch or editing_plugin_faces or editing_live_faces or kind == "empty")
            title_fields = simple_appearance and (kind != "plugin" or self.plugins.user_title_enabled(action))
            title_caption.set_visible(title_fields)
            title.set_visible(title_fields)
            image_row.set_visible(simple_appearance and key_face and kind not in {"clock", "countdown"})
            show_title.set_visible(title_fields and key_face)
            title_appearance.set_visible(title_fields and key_face)
            sequence_button.set_visible(kind in {"sequence", "random_action"})
            avoid_repeat.set_visible(kind == "random_action")
            show_step_count()
            gestures_button.set_visible(kind == "key_gestures")
            settings_caption.set_visible(kind == "plugin")
            plugin_settings.set_visible(kind == "plugin")
            files_button.set_visible(kind == "plugin" and binding.kind == kind and action == binding.value)
            inspector_button.set_visible(kind == "plugin" and action == binding.value
                                         and self.page is self.deck_page
                                         and (stack is None or self.editing_layer(stack) == stack.selected)
                                         and self.plugins.has_inspector(group, address))
            test.set_sensitive(binding.kind not in {"empty", "unavailable", "audio_mixer_channel", "ha_room_channel",
                                                   "claude_session_channel", "media_dial", *SYSTEM_HOLD_ACTIONS}
                               and (binding.kind != "plugin" or binding.value in self.plugins.actions)
                               and (binding.kind not in APPLICATION_ACTIONS | {"file"} or bool(binding.value)))
            if kind in {"plugin", "unavailable"}:
                value_caption.set_text(replacement_hint if use_replacement is not None else action)
                value_caption.set_wrap(True)
                value_caption.set_visible(True)

        def save_binding():
            kind, action, dial_keypad, _ = actions[kind_picker.get_selected()]
            if kind == "empty":
                self.clear_binding()
                return
            argument = value.get_text()
            display_title = title.get_text().strip()
            if kind == "sequence" and not draft_steps[0]:
                self.flash("Add at least one step before saving", True)
                return
            if kind == "random_action" and not draft_choices[0]:
                self.flash("Add at least one choice before saving", True)
                return
            if kind == "sequence_switch" and not all(branch_steps):
                self.flash("Add at least one step to each sequence before saving", True)
                return
            if kind == "key_gestures" and all(slot.kind == "empty" for slot in draft_gestures[0]):
                self.flash("Assign at least one gesture before saving", True)
                return
            if kind in OBS_TARGETS and not argument.strip():
                self.flash(f"Enter or choose an OBS {OBS_TARGETS[kind]}", True)
                return
            action_settings = None
            created_destination = None
            if kind == "url":
                try:
                    argument = website_url(argument)
                    action_settings = browser.read(validate=True)
                except ValueError as error:
                    self.flash(str(error), True)
                    return
            elif kind in X_POST_ACTIONS:
                try:
                    argument, action_settings = x_post.read(kind, validate=True)
                    if kind == X_COMPOSE:
                        action_settings.update(browser.read(validate=True))
                except ValueError as error:
                    self.flash(str(error), True)
                    return
            elif kind == KEY_MACRO:
                try:
                    argument, action_settings = "", macro.read(validate=True)
                except ValueError as error:
                    self.flash(str(error), True)
                    return
            elif kind in TEXT_ACTIONS:
                try:
                    argument, action_settings = text.read(validate=True)
                except ValueError as error:
                    self.flash(str(error), True)
                    return
            elif kind == "scroll":
                argument, action_settings = scroll.read()
            elif kind == "sound":
                try:
                    argument, action_settings = sound.read(validate=True)
                except (OSError, ValueError) as error:
                    self.flash(str(error), True)
                    return
            elif kind in AUDIO_KINDS:
                try:
                    argument, action_settings = audio.read(validate=True)
                except ValueError as error:
                    self.flash(str(error), True)
                    return
                if kind == "audio_app":
                    display_title = display_title or action_settings["audio_label"]
            elif kind == "audio_mixer":
                action_settings = mixer_options.read()
            elif kind == "media_dial":
                role = MEDIA_DIAL_ROLES[media_role.get_selected()]
                action_settings = {**media.read(), "media_dial_role": role}
                if role in {"seek", "vol"}:
                    media_dial_step.update()
                    argument = str(media_dial_step.get_value_as_int())
                else:
                    argument = ""
            elif kind in {*MEDIA_PLAYER_ACTIONS, "media_rack"}:
                action_settings = media.read()
                if kind == binding.kind and (role := binding.settings.get("media_dial_role")):
                    action_settings["media_dial_role"] = role
                if kind == "media_rack":
                    action_settings.update({key: False for key, option in media_options.items()
                                            if not option.get_active()})
                try:
                    argument = str(media_step(kind, argument)) if kind in {"media_seek", "media_volume"} else ""
                except ValueError as error:
                    self.flash(str(error), True)
                    return
            elif kind in HA_ACTIONS:
                try:
                    validate_entity(kind, argument)
                except ValueError as error:
                    self.flash(str(error), True)
                    return
                if kind == "ha_brightness":
                    ha_amount.update()
                    action_settings = {"ha_step": ha_amount.get_value_as_int()}
            elif kind in {"claude_session", "claude_usage"}:
                if argument and not SESSION_ID.fullmatch(argument):
                    self.flash("Choose a Claude Code session or enter a valid session ID", True)
                    return
                if kind == "claude_session" and not argument and binding.kind == kind and (
                        slot := binding.settings.get("claude_slot")):
                    action_settings = {"claude_slot": slot}
            elif kind == "window_layout":
                try:
                    argument = layout_picker.read(validate=True)
                except ValueError as error:
                    self.flash(str(error), True)
                    return
            elif kind == "obs_source":
                try:
                    argument, action_settings = obs_source.read(validate=True)
                except ValueError as error:
                    self.flash(str(error), True)
                    return
                display_title = display_title or argument
            elif kind == TIPEEE_TRIGGER:
                try:
                    argument, action_settings = tipeee.read(validate=True)
                except ValueError as error:
                    self.flash(str(error), True)
                    return
                display_title = display_title or argument
            elif kind == TWITCH_VIEWERS:
                try:
                    argument = channel_login(argument)
                except ValueError as error:
                    self.flash(str(error), True)
                    return
            elif kind == SYSTEM_NETWORK:
                try:
                    argument = interface_name(network_names[network_picker.get_selected()])
                except (IndexError, ValueError):
                    self.flash("Choose a network interface", True)
                    return
            elif kind in TWITCH_CHAT_ACTIONS:
                try:
                    argument, action_settings = twitch.read(kind, validate=True)
                except ValueError as error:
                    self.flash(str(error), True)
                    return
            elif kind in APPLICATION_ACTIONS:
                argument = application.application_id
                if not argument:
                    self.flash("Choose an installed application", True)
                    return
                display_title = display_title or application.application_name
            elif kind == "file" and not argument.strip():
                self.flash("Choose a local file or folder", True)
                return
            elif kind == "page":
                position = target.get_selected()
                if position == create_destination:
                    page_name = destination_name.get_text().strip()
                    if not page_name:
                        self.flash("Enter a name for the new page", True)
                        return
                    created_destination = Page(page_name)
                    back_address = self.editor_layout.key_address(0, 0)
                    created_destination.keys[back_address] = Binding("page_history", "Back")
                    argument = created_destination.id
                    display_title = display_title or created_destination.name
                elif 0 < position < create_destination and destinations[position - 1] in self.profile.pages:
                    argument = destinations[position - 1].id
                else:
                    self.flash("Choose a destination page", True)
                    return
            elif kind == "switch_profile":
                try:
                    argument, action_settings = profile_switch.read(validate=True)
                except ValueError as error:
                    self.flash(str(error), True)
                    return
            elif kind == "sleep_deck":
                argument, action_settings = "", sleep_deck.read()
            elif kind == "toggle_panel":
                argument, action_settings = "", toggle_panel.read()
            elif kind == "tutorial":
                argument = tutorial.read()
                if not display_title or display_title == TUTORIALS.get(binding.value, ("", ""))[0]:
                    display_title = TUTORIALS[argument][0]
            elif kind in {"volume", "brightness"}:
                try:
                    argument = str(signed_step(argument))
                except ValueError:
                    self.flash("Enter a whole number for the step", True)
                    return
            elif kind == "set_brightness":
                try:
                    argument = str(brightness_percent(argument))
                except ValueError as error:
                    self.flash(str(error), True)
                    return
            elif kind == "clock":
                try:
                    argument = ", ".join(clocks.parse_zones(argument))
                except ValueError as error:
                    self.flash(str(error), True)
                    return
                index = binding.settings.get("clock_selected", 0) if argument == binding.value else 0
                action_settings = {"clock_format": clocks.FORMATS[clock_face.get_selected()], "clock_selected": index}
                if clock_seconds.get_active() or (binding.kind == "clock" and "clock_seconds" in binding.settings):
                    action_settings["clock_seconds"] = clock_seconds.get_active()
            elif kind == "countdown":
                mode = countdowns.ALARM_MODES[timer_alarm.get_selected()]
                embedded = ""
                try:
                    argument = str(countdowns.duration_seconds(argument))
                    path = ""
                    if mode == "custom":
                        selected_path = timer_file.get_text().strip()
                        if selected_path:
                            if not Path(selected_path).expanduser().is_file():
                                raise ValueError("Choose a local audio file for the timer")
                            path = str(local_sound(selected_path, None, self.store.sounds))
                        elif alarm_asset:
                            local_sound("", alarm_asset, self.store.sounds)
                            embedded = alarm_asset
                        else:
                            raise ValueError("Choose a local audio file for the timer")
                except (OSError, ValueError) as error:
                    self.flash(str(error), True)
                    return
                action_settings = {"timer_alarm": mode, "timer_file": path}
                if embedded:
                    action_settings["sound_asset"] = embedded
            elif kind in {"hotkey", "hotkey_switch"}:
                try:
                    parse_shortcut(argument)
                    if kind == "hotkey_switch":
                        parse_shortcut(second_shortcut.get_text())
                except ValueError as error:
                    self.flash(str(error), True)
                    return
            elif kind in {"plugin", "unavailable"}:
                argument = action
            elif not ACTIONS[kind][3]:
                argument = ""
            imported_obs = kind == binding.kind and original_obs(kind, binding.settings)
            classic_import = kind == binding.kind and classic_obs(kind, binding.settings)
            saved_obs_faces = kind == binding.kind and obs_state_appearances(kind, binding.settings)
            same_binding = (kind, argument) == (binding.kind, binding.value)
            settings = binding.settings if same_binding or imported_obs or saved_obs_faces else {}
            if kind == "obs_scene":
                scene_settings = binding.settings if binding.kind == kind else settings
                try:
                    settings = scene_return.read(argument, scene_settings, validate=True)
                except ValueError as error:
                    self.flash(str(error), True)
                    return
                if binding.kind == "unavailable" and binding.value == CLASSIC_SCENE:
                    number = classic_scene_number(binding.settings)
                    if number is not None:
                        settings[CLASSIC_SCENE_NUMBER] = number
            if kind in {"file", "app"} and binding.settings.get("elgato_open") is True:
                settings = binding.settings.copy()
            if kind == "app" and imported_app is not None:
                settings = binding.settings.copy()
            if kind == "app":
                settings = {**settings, **app_focus.changes()}
            if kind == "app" and group == "keys" and app_hold.get_active() != hold_to_close(settings):
                settings = {**settings, "hold_to_close": app_hold.get_active()}
            if obs_hold.get_visible() and obs_hold.get_active() != obs_output_hold(kind, settings):
                settings = {**settings, OBS_OUTPUT_HOLD: obs_hold.get_active()}
            if kind == "close_app" and binding.settings.get("elgato_close") is True:
                settings = binding.settings.copy()
            if action_settings is not None:
                settings = {**(binding.settings if binding.kind == kind else {}), **action_settings}
            settings = obs_original.read(kind, settings)
            if kind in OBS_KEY_STATES and separate_live_faces.get_visible():
                settings = settings.copy()
                if live_faces.get_visible() and not classic_import:
                    settings[OBS_STATE_APPEARANCES] = True
                else:
                    settings.pop(OBS_STATE_APPEARANCES, None)
            if kind == "random_action":
                settings = settings.copy()
                if avoid_repeat.get_active():
                    settings["avoid_repeat"] = True
                    if draft_choices[0] != binding.steps:
                        settings.pop("random_last", None)
                else:
                    settings.pop("avoid_repeat", None)
                    settings.pop("random_last", None)
            if kind == "plugin":
                try:
                    if action == binding.value and plugin_settings.get_text() == initial_settings:
                        settings = binding.settings
                    else:
                        settings = json.loads(plugin_settings.get_text())
                    if not isinstance(settings, dict):
                        raise TypeError("Expected an object")
                except (TypeError, ValueError):
                    self.flash("Plugin settings must be a JSON object", True)
                    return
            before = self.workspace.snapshot()
            exit_delay = folder_exit_field.read() if folder_exit_field.get_visible() else binding.folder_exit_ms
            changed_titles = {}
            appearance_only = False
            if switch_kind := SWITCH_FACE_KINDS.get(kind):
                shortcuts = (argument, second_shortcut.get_text()) if kind == "hotkey_switch" else ("", "")
                sequences = branch_steps if kind == "sequence_switch" else ([], [])
                steps = [
                    Binding(switch_kind, face_title.get_text().strip(), shortcut, image[0],
                            show_title=visible.get_active(), steps=branch, title_style=style.read())
                    for face_title, shortcut, image, visible, branch, style in zip(
                        (first_title, second_title), shortcuts, (draft_image, second_image),
                        (show_first_title, show_second_title), sequences, (first_appearance, second_appearance),
                        strict=True
                    )
                ]
                source[binding_address] = Binding(kind, settings=binding.settings if kind == binding.kind else {},
                                                  steps=steps, folder_exit_ms=exit_delay)
            else:
                steps = {"sequence": draft_steps[0], "key_gestures": draft_gestures[0],
                         "random_action": draft_choices[0]}.get(kind, [])
                same_action = (kind, argument) == (binding.kind, binding.value)
                resources = dict(binding.resources) if same_action else {}
                origin = dict(binding.plugin_source) if same_action or imported_obs else {}
                appearance = (shared_live_face() if kind in OBS_KEY_STATES else
                              KeyAppearance(display_title, draft_image[0], show_title.get_active(), title_appearance.read()))
                if kind == "plugin" and not self.plugins.user_title_enabled(argument):
                    appearance = (KeyAppearance(binding.title, draft_image[0], binding.show_title, binding.title_style)
                                  if same_action else KeyAppearance(image=draft_image[0]))
                keep_saved_faces = (
                    imported_obs or (saved_obs_faces and not separate_live_faces.get_visible())
                    or (same_action and kind in TWITCH_MODE_STATES and group != "keys")
                    or (same_action and classic_live_replacement is not None)
                )
                initial = binding.plugin_initial_state if keep_saved_faces else 0
                alternate = binding.plugin_alternate if keep_saved_faces else None
                if live_faces.get_visible():
                    initial, appearances = live_face_drafts[kind]()
                    appearance, alternate = appearances[initial], appearances[1 - initial]
                elif imported_obs and alternate is not None and kind in live_face_drafts:
                    initial, appearances = live_face_drafts[kind]()
                    alternate = appearances[1 - initial]
                elif plugin_faces.get_visible():
                    initial, appearances = plugin_face_drafts[action]()
                    appearance, alternate = appearances[initial], appearances[1 - initial]
                    if same_action and binding.plugin_alternate is None and initial == 0 and appearance == alternate:
                        previous = KeyAppearance(binding.title, binding.image, binding.show_title, binding.title_style)
                        if appearance == previous:
                            alternate = None
                updated = Binding(kind, appearance.title, argument, appearance.image, settings, appearance.show_title,
                                  steps, resources=resources, folder_exit_ms=exit_delay, plugin_source=origin,
                                  dial_keypad=dial_keypad, title_style=appearance.title_style,
                                  plugin_alternate=alternate, plugin_initial_state=initial)
                dial_actions = {}
                if setup_volume or (volume_dial.get_visible() and volume_dial.get_active()):
                    adjustment = updated
                    if linked_turn is not None and updated.settings.get("audio_operation") == "toggle":
                        adjustment = replace(updated, value=linked_turn.value,
                                             settings={**updated.settings, "audio_operation": "adjust"})
                    original_turns = (existing if paired_volume and keep_volume_press and updated.kind == binding.kind
                                      else None)
                    dial_actions = volume_dial_bindings(adjustment, original_turns=original_turns)
                    if keep_volume_press:
                        dial_actions.pop("press", None)
                    dial_action = "volume"
                elif brightness_dial.get_visible() and brightness_dial.get_active():
                    dial_actions = {mode: deepcopy(updated) for mode in ("cw", "ccw")}
                    dial_action = "brightness"
                if dial_actions:
                    dial_updates = {dial_slots[mode]: action for mode, action in dial_actions.items()}
                    if all(source.get(slot) == action for slot, action in dial_updates.items()):
                        return
                    source.update(dial_updates)
                    self.dial_mode = "cw"
                    self.selection = group, f"{self.dial_index}:cw"
                    self.commit_edit(f"set {dial_action} dial", before, f"{name} {dial_action} saved")
                    return
                replace_turns = (kind == "media_dial" and media_replace_turns.get_visible()
                                 and media_replace_turns.get_active())
                page_mixer_changed = False
                if kind == "audio_mixer_channel":
                    options = page_mixer_options.read()
                    if options != initial_page_mixer_settings:
                        self.page.mixer_settings = options
                        page_mixer_changed = True
                if updated == binding and not (replace_turns or page_mixer_changed):
                    return
                if replace_turns:
                    for mode in ("cw", "ccw"):
                        source.pop(dial_slots[mode], None)
                if same_action and kind == "plugin":
                    for state in ((0, 1) if alternate is not None else (None,)):
                        old, new = binding.plugin_face(state), updated.plugin_face(state)
                        if (old.title, old.show_title, old.title_style) != (new.title, new.show_title, new.title_style):
                            changed_titles[state] = old.title != new.title
                    names = ("title", "show_title", "title_style", "plugin_alternate")
                    if alternate is not None and (group == "keys" or dial_keypad or wheel):
                        names += ("image",)
                    edits = {name: getattr(updated, name) for name in names}
                    appearance_only = replace(binding, **edits) == updated
                    if appearance_only:
                        for attribute, appearance in edits.items():
                            setattr(binding, attribute, appearance)
                        updated = binding
                source[binding_address] = updated
            description, message = "edit binding", f"{name} saved"
            if created_destination is not None:
                self.profile.pages.append(created_destination)
                description, message = "create linked page", f"Created and linked {created_destination.name}"
            if self.commit_edit(description, before, message, preserve_inputs=appearance_only):
                for state, text_changed in changed_titles.items():
                    self.plugins.notify_title_changed(updated, text_changed=text_changed, state=state)

        def action_visibility(*_):
            kind = actions[kind_picker.get_selected()][0]
            if (kind == classic_live_replacement and binding.plugin_alternate is not None and kind not in live_face_drafts
                    and not separate_live_faces.get_active() and (group == "keys" or wheel)):
                separate_live_faces.set_active(True)
            else:
                visibility()

        kind_picker.connect("notify::selected", action_visibility)
        separate_live_faces.connect("toggled", toggle_live_faces)
        def update_draft(*_):
            kind, action, _, _ = actions[kind_picker.get_selected()]
            default_argument = "60" if kind == "countdown" else ""
            value.set_text(first_face.value if kind == binding.kind else default_argument)
            plugin_settings.set_text(json.dumps(binding.settings) if action == binding.value else "{}")

        kind_picker.connect("notify::selected", update_draft)
        target.connect("notify::selected", visibility)
        clock_face.connect("notify::selected", visibility)
        media_role.connect("notify::selected", visibility)
        audio.operation.connect("notify::selected", visibility)
        timer_alarm.connect("notify::selected", visibility)
        title.connect("activate", lambda _: save_binding())
        value.connect("activate", lambda _: save_binding())
        destination_name.connect("activate", lambda _: save_binding())
        second_shortcut.connect("activate", lambda _: save_binding())
        self.refresh_binding_controls = visibility
        visibility()
        if setup_volume:
            kind_picker.grab_focus()

        if setup_steps:
            if binding.kind == "sequence_switch" and len(setup_steps) == 2:
                edit_branch(*setup_steps)
            elif binding.kind in {"sequence", "random_action"}:
                edit_steps(None, setup_steps[0])
            elif binding.kind == "key_gestures":
                edit_gestures(None, setup_steps[0])
            elif binding.kind == "hotkey_switch":
                (second_shortcut if setup_steps[0] == 1 else value).grab_focus()

    def offer_missing_volume_turn(self, source, slots):
        candidate = missing_volume_turn({mode: source.get(slot) for mode, slot in slots.items()})
        if candidate is None:
            return
        mode, turn = candidate
        direction = "clockwise" if mode == "cw" else "counterclockwise"

        def add_turn(_):
            slot = slots[mode]
            if (binding := source.get(slot)) and binding.kind != "empty":
                return
            before = self.workspace.snapshot()
            source[slot] = deepcopy(turn)
            self.dial_mode = mode
            self.selection = "dials", f"{self.dial_index}:{mode}"
            self.commit_edit(f"add {direction} volume", before, f"Added {direction} volume")

        add = button(f"Add {direction} volume", add_turn, "quiet")
        add.set_tooltip_text("Use the saved volume step and target for this turn")
        self.editor.append(add)

    def pick(self, group, address, *, setup_steps=(), setup_volume=False):
        self.selection = (group, address)
        if group == "dials":
            index, self.dial_mode = address.split(":")
            self.dial_index = int(index)
        self.build_console()
        self.build_editor(setup_steps=setup_steps, setup_volume=setup_volume)

    def choose_dial(self, index, trigger=None, *, layer=None, control=None):
        trigger = trigger or self.dial_mode
        focused = control is not None and self.get_focus() is control
        if layer is not None:
            self.dial_layer_selection = (self.profile.id, self.page.id, index, layer)
        self.pick("dials", f"{index}:{trigger}")
        if focused:
            replacement = self.editor_dial_triggers.get((index, trigger), self.editor_dial_status[index][0])
            replacement.grab_focus()

    def edit_infobar(self):
        profile, page = self.profile, self.page
        if profile.readonly:
            return
        source = profile.infobar_source(page)
        existing = source.infobar
        dialog = Gtk.Dialog(title="Neo Infobar", transient_for=self, modal=True, default_width=360)
        dialog.add_css_class("streamlux")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Save Infobar", Gtk.ResponseType.OK).add_css_class("accent")
        if page is self.deck_page and self.plugins.has_inspector("infobar", INFOBAR_ADDRESS):
            dialog.add_button("Open plugin settings", Gtk.ResponseType.APPLY)
        saved_files = (dialog.add_button("Plugin files", Gtk.ResponseType.HELP)
                       if existing and existing.kind == "plugin" else None)
        content = box(True, 8, "dialog-body")
        dialog.get_content_area().append(content)
        displays = [("default", "", "Profile and page"), ("clock", "", "World clock"),
                    ("page_indicator", "", "Page number")]
        choices = self.plugins.choices("infobar")
        if existing and existing.kind == "plugin" and not any(existing.value == action for action, _ in choices):
            name = self.plugins.action_name(existing.value)
            choices.append((existing.value, name or f"{existing.title or existing.value} (not installed)"))
        displays.extend(("plugin", action, name) for action, name in choices)
        mode = Gtk.DropDown.new_from_strings([name for _, _, name in displays])
        selected = next((index for index, (kind, action, _) in enumerate(displays)
                         if existing and existing.kind == kind and (kind != "plugin" or existing.value == action)), 0)
        mode.set_selected(selected)
        mode.update_property([Gtk.AccessibleProperty.LABEL], ["Infobar display"])
        content.append(mode)
        scope = Gtk.DropDown.new_from_strings(["This page only", "Across this profile"])
        scope.update_property([Gtk.AccessibleProperty.LABEL], ["Infobar scope"])
        scope.set_selected(int(source is profile.pinned))
        fields = box(True, 7)
        content.append(fields)
        fields.append(label("Time zone", "field-label"))
        existing_clock = existing if existing and existing.kind == "clock" else None
        zone = Gtk.Entry(text=existing_clock.value if existing_clock else clocks.LOCAL,
                         placeholder_text="Local or Europe/Stockholm")
        zone.update_property([Gtk.AccessibleProperty.LABEL], ["Time zone"])
        fields.append(zone)
        format_picker = Gtk.DropDown.new_from_strings(["24-hour", "12-hour"])
        format_picker.set_selected(int(existing_clock is not None and clocks.clock_format(existing_clock.settings) == "12h"))
        format_picker.update_property([Gtk.AccessibleProperty.LABEL], ["Clock format"])
        fields.append(format_picker)
        plugin_fields = box(True, 7)
        plugin_fields.append(label("Plugin settings (JSON)", "field-label"))
        settings_entry = Gtk.Entry()
        settings_entry.update_property([Gtk.AccessibleProperty.LABEL], ["Plugin settings (JSON)"])
        plugin_fields.append(settings_entry)
        content.append(plugin_fields)
        content.append(scope)
        error_text = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["event-error"])
        content.append(error_text)

        def display_changed(picker, *_):
            kind, action, _ = displays[picker.get_selected()]
            fields.set_visible(kind == "clock")
            plugin_fields.set_visible(kind == "plugin")
            if saved_files:
                saved_files.set_visible(kind == "plugin" and existing.value == action)
            if kind == "plugin":
                settings = existing.settings if existing and existing.kind == kind and existing.value == action else {}
                settings_entry.set_text(json.dumps(settings))
            error_text.set_visible(False)

        def finish(_, response):
            if response == Gtk.ResponseType.OK:
                kind, action, title = displays[mode.get_selected()]
                settings = dict(existing.settings) if existing and existing.kind == kind else {}
                try:
                    if kind == "clock":
                        zones = clocks.parse_zones(zone.get_text())
                        if len(zones) != 1:
                            raise ValueError("Choose one time zone for the Infobar")
                        action = zones[0]
                        settings["clock_format"] = ("24h", "12h")[format_picker.get_selected()]
                    elif kind == "plugin":
                        settings = json.loads(settings_entry.get_text())
                        if not isinstance(settings, dict):
                            raise ValueError("Plugin settings must be a JSON object")
                        if existing and existing.value == action:
                            title = existing.title
                except ValueError as error:
                    error_text.set_text(str(error))
                    error_text.set_visible(True)
                    return
                before = self.workspace.snapshot()
                target = profile.pinned if scope.get_selected() else page
                if existing and kind == existing.kind == "plugin" and action == existing.value:
                    target.infobar = replace(existing, settings=settings)
                else:
                    target.infobar = (None if kind == "default" else
                                      Binding(kind, title if kind == "plugin" else "", action, settings=settings))
                if target is profile.pinned and kind != "default":
                    page.infobar = None
                self.commit_edit("change Neo Infobar", before, "Infobar saved")
            elif response == Gtk.ResponseType.APPLY:
                self.launch_inspector("infobar", INFOBAR_ADDRESS)
            elif response == Gtk.ResponseType.HELP:
                dialog.destroy()
                self.edit_plugin_files(existing)
                return
            dialog.destroy()

        mode.connect("notify::selected", display_changed)
        display_changed(mode)
        dialog.connect("response", finish)
        dialog.present()

    def edit_plugin_files(self, binding):
        original = dict(binding.resources)
        draft = dict(original)
        dialog = Gtk.Dialog(title="Plugin files", transient_for=self, modal=True, default_width=420)
        dialog.add_css_class("streamlux")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        dialog.add_button("Save files", Gtk.ResponseType.OK).add_css_class("accent")
        content = box(True, 8, "dialog-body")
        dialog.get_content_area().append(content)
        rows = Gtk.ListBox(css_classes=["plugin-files"])
        scroll = Gtk.ScrolledWindow(max_content_height=220, propagate_natural_height=True)
        scroll.set_child(rows)
        content.append(scroll)
        inputs = box(spacing=8)
        name = Gtk.Entry(placeholder_text="Resource name", hexpand=True)
        name.update_property([Gtk.AccessibleProperty.LABEL], ["Resource name expected by the plugin"])
        inputs.append(name)
        inputs.append(button("Choose file", lambda _: choose(), "quiet"))
        content.append(inputs)
        remove = button("Remove selected file", lambda _: remove_selected(), "quiet")
        remove.set_halign(Gtk.Align.START)
        content.append(remove)
        error = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["event-error"])
        content.append(error)

        def explain(message):
            error.set_text(message)
            error.set_visible(bool(message))

        def fill():
            while row := rows.get_first_child():
                rows.remove(row)
            for key, reference in sorted(draft.items()):
                item = Gtk.ListBoxRow()
                item.resource_key = key
                description = f"{key} · {reference.split('/', 1)[1]}"
                title = label(description, None)
                title.set_ellipsize(3)
                title.set_max_width_chars(44)
                title.set_tooltip_text(description)
                item.set_child(title)
                rows.append(item)
            scroll.set_visible(bool(draft))
            remove.set_sensitive(False)

        def select(_, row):
            remove.set_sensitive(row is not None)
            if row:
                name.set_text(row.resource_key)

        def remove_selected():
            if row := rows.get_selected_row():
                draft.pop(row.resource_key)
                fill()
                explain("")

        def choose():
            key = name.get_text().strip()
            if not valid_key(key):
                explain("Enter the resource name expected by the plugin")
                return
            if key not in draft and len(draft) >= MAX_ACTION_RESOURCES:
                explain(f"Each plugin action can have up to {MAX_ACTION_RESOURCES} files")
                return

            def attach(path):
                if not dialog.get_visible():
                    return
                try:
                    used = sum(resource_path(self.store.resources, ref).stat().st_size
                               for draft_key, ref in draft.items() if draft_key != key)
                    data = read_resource(path, min(RESOURCE_LIMIT, ACTION_RESOURCE_LIMIT - used))
                    draft[key] = store_resource(self.store.resources, path.name, data)
                except (OSError, ValueError) as failure:
                    explain(str(failure))
                    return
                fill()
                explain("")

            self.pick_file("Choose plugin file", (), attach, parent=dialog)

        def finish(_, response):
            if response == Gtk.ResponseType.OK and draft != original:
                removed = original.keys() - draft.keys()
                resources = {key: reference for key, reference in binding.resources.items() if key not in removed}
                resources.update({key: reference for key, reference in draft.items() if original.get(key) != reference})
                try:
                    used = sum(resource_path(self.store.resources, ref).stat().st_size for ref in resources.values())
                except (OSError, ValueError) as failure:
                    explain(str(failure))
                    return
                if len(resources) > MAX_ACTION_RESOURCES or used > ACTION_RESOURCE_LIMIT:
                    explain("The plugin files exceed the action’s size or file count limit")
                    return
                before = self.workspace.snapshot()
                binding.resources = resources
                self.commit_edit("change plugin files", before, "Plugin files saved")
                self.plugins.notify_resources(binding)
            dialog.destroy()

        rows.connect("row-selected", select)
        fill()
        dialog.connect("response", finish)
        dialog.present()

    def clear_binding(self):
        source, address = self.binding_target()
        if source is self.profile.pinned_keys:
            self.flash("Unpin this key before clearing it", True)
            return
        before = self.workspace.snapshot()
        source.pop(address, None)
        self.commit_edit("clear binding", before, "Binding cleared")

    def choose_page(self, page):
        self.profile.page_id = page.id
        self.save()
        self.refresh()

    def choose_profile(self, profile):
        self.deck_view.sdk_profiles.clear()
        self.workspace.profile_id = profile.id
        saved = self.save()
        self.refresh()
        return saved

    def entry_dialog(self, title, values, callback, *, extra=None):
        dialog = Gtk.Dialog(title=title, transient_for=self, modal=True)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Save", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        contents = box(True, 8, "dialog-body")
        dialog.get_content_area().append(contents)
        fields = []
        for name, value in values:
            contents.append(label(name, "field-label"))
            entry = Gtk.Entry(text=value, activates_default=True, max_length=80)
            contents.append(entry)
            fields.append(entry)
        if extra is not None:
            contents.append(extra)

        def response(_, answer):
            if answer == Gtk.ResponseType.OK:
                names = [entry.get_text().strip() for entry in fields]
                if not all(names):
                    return
                callback(*names)
            dialog.destroy()

        dialog.connect("response", response)
        dialog.present()
        fields[0].grab_focus()

    def new_profile(self):
        fields = box(True, 8)
        fields.append(label("Profile template", "field-label"))
        template = Gtk.DropDown.new_from_strings(["Blank profile", "Stream Deck + starter"])
        template.update_property([Gtk.AccessibleProperty.LABEL], ["Profile template"])
        fields.append(template)

        def add(name):
            profile = stream_deck_plus_starter(name) if template.get_selected() == 1 else Profile(name)
            before = self.workspace.snapshot()
            self.workspace.profiles.append(profile)
            self.workspace.profile_id = profile.id
            self.commit_edit("add profile", before)
        self.entry_dialog("New profile", [("Profile name", "")], add, extra=fields)

    def new_page(self):
        def add(name):
            page = Page(name)
            before = self.workspace.snapshot()
            self.profile.pages.append(page)
            self.profile.page_id = page.id
            self.commit_edit("add page", before)
        self.entry_dialog("New page", [("Page name", "")], add)

    def new_folder(self, address):
        def add(name):
            before = self.workspace.snapshot()
            parent = self.page
            folder = Page(name, parent=parent.id)
            folder.keys[self.editor_layout.key_address(0, 0)] = Binding("back", "Back")
            self.profile.pages.append(folder)
            parent.keys[address] = Binding("page", name, folder.id)
            self.profile.page_id = folder.id
            self.commit_edit("add folder", before)

        self.entry_dialog("New folder", [("Folder name", "")], add)

    def edit_folder_exit(self):
        profile, folder = self.profile, self.page
        if not folder.parent or profile.readonly:
            return
        dialog = Gtk.Dialog(title="Folder settings", transient_for=self, modal=True, default_width=360)
        dialog.add_css_class("streamlux")
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        content.append(label("Folder exit after an action", "field-label"))
        field = FolderExitField(folder.folder_exit_ms)
        content.append(field)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        dialog.add_button("Save folder settings", Gtk.ResponseType.OK).add_css_class("accent")

        def finish(_, response):
            if (response == Gtk.ResponseType.OK and any(item is profile for item in self.workspace.profiles)
                    and any(item is folder for item in profile.pages)):
                before = self.workspace.snapshot()
                folder.folder_exit_ms = field.read()
                self.commit_edit("change folder exit", before, "Folder settings saved")
            dialog.destroy()

        dialog.connect("response", finish)
        dialog.present()

    def confirm_delete(self, title, explanation, action, confirm_label="Delete"):
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, text=title,
                                   secondary_text=explanation)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        remove = dialog.add_button(confirm_label, Gtk.ResponseType.OK)
        remove.add_css_class("destructive-action")
        dialog.set_default_response(Gtk.ResponseType.CANCEL)

        def response(_, answer):
            dialog.destroy()
            if answer == Gtk.ResponseType.OK:
                action()

        dialog.connect("response", response)
        dialog.present()

    def delete_profile(self):
        workspace = self.workspace
        profile = self.profile

        def remove():
            if (self.workspace is not workspace or len(workspace.profiles) < 2
                    or not any(item is profile for item in workspace.profiles)):
                return
            before = workspace.snapshot()
            workspace.profiles.remove(profile)
            workspace.profile_id = workspace.profiles[0].id
            self.commit_edit("delete profile", before)

        detail = "This removes all pages and bindings in this profile."
        panel_count = sum(panel.profile_id == profile.id for panel in workspace.virtual_panels.values())
        if panel_count == 1:
            detail += "\n\nOne saved panel keeps its settings and will need a profile before it can open again."
        elif panel_count:
            detail += f"\n\n{panel_count} saved panels keep their settings and will need profiles before they can open again."
        self.confirm_delete(f"Delete {profile.name}?", detail, remove)

    def delete_page(self):
        current = self.page
        profile = self.profile
        pending = [current.id]
        children = {}
        for page in profile.pages:
            children.setdefault(page.parent, []).append(page.id)
        removed = set()
        while pending:
            page_id = pending.pop()
            if page_id not in removed:
                removed.add(page_id)
                pending.extend(children.get(page_id, []))

        if len(removed) == len(profile.pages):
            self.flash("Keep at least one page in the profile", True)
            return

        def remove():
            before = self.workspace.snapshot()
            profile.pages[:] = [p for p in profile.pages if p.id not in removed]
            groups = (group for page in (profile.pinned, *profile.pages) for group in page.binding_maps())
            for group in groups:
                for address, binding in list(group.items()):
                    if binding.kind == "page" and binding.value in removed:
                        del group[address]
            parent_id = self.folder_parent(profile, current, self.deck_view)
            parent = next((page for page in profile.pages if page.id == parent_id), None)
            profile.page_id = (parent or next((p for p in profile.pages if not p.parent), profile.pages[0])).id
            self.commit_edit("delete page", before)

        self.confirm_delete(f"Delete {current.name}?",
                            "This removes its bindings, nested folders, and links to them.", remove)

    def rename(self):
        profile, page = self.profile, self.page
        image = [page.icon]
        controls = box(True, 6)
        controls.append(label("Page icon", "field-label"))
        caption = label("Custom icon selected" if page.icon else "Default icon", "muted")
        controls.append(caption)
        row = box(spacing=8)
        row.append(button("Choose icon", lambda _: self.choose_image(image, caption, page_icon=True), "quiet"))
        row.append(button("Icon library", lambda _: self.choose_library_icon(image, caption), "quiet"))
        row.append(button("Remove icon", lambda _: self.remove_image(image, caption), "quiet"))
        controls.append(row)

        def update(profile_name, page_name):
            if not any(item is profile for item in self.workspace.profiles) or not any(
                item is page for item in profile.pages
            ):
                return
            before = self.workspace.snapshot()
            profile.name, page.name, page.icon = profile_name, page_name, image[0]
            self.commit_edit("edit profile and page", before)

        self.entry_dialog("Edit profile and page", [("Profile name", profile.name), ("Page name", page.name)],
                          update, extra=controls)

    def path_buttons(self, field):
        controls = box(spacing=8)
        for title, folders in (("Choose file", False), ("Choose folder", True)):
            controls.append(button(title, lambda _, title=title, folders=folders: self.pick_file(
                title, (), lambda path: field.set_text(str(path)), folders=folders, parent=field.get_root()), "quiet"))
        return controls

    def pick_file(self, title, patterns, action, save_name=None, *, folders=False, parent=None):
        mode = Gtk.FileChooserAction.SELECT_FOLDER if folders else Gtk.FileChooserAction.OPEN
        if save_name:
            mode = Gtk.FileChooserAction.SAVE
        dialog = Gtk.FileChooserNative(title=title, transient_for=parent or self, action=mode)
        if save_name:
            dialog.set_current_name(save_name)
        if patterns:
            file_filter = Gtk.FileFilter()
            file_filter.set_name(title)
            for pattern in patterns:
                file_filter.add_pattern(pattern)
            dialog.add_filter(file_filter)

        def response(_, result):
            try:
                if result == Gtk.ResponseType.ACCEPT and (file := dialog.get_file()):
                    path = file.get_path()
                    if path:
                        action(Path(path))
                    else:
                        self.flash("Choose a local file or folder", True)
            finally:
                self.file_choosers.discard(dialog)
                dialog.destroy()

        dialog.connect("response", response)
        self.file_choosers.add(dialog)
        dialog.show()

    def export_workspace(self):
        include_history = self.backup_history.get_active()

        def write(path):
            if path.resolve() == self.store.path.resolve():
                self.flash("Choose a path outside the active workspace file", True)
                return
            try:
                export_backup(path, self.workspace, self.store.images, include_history=include_history)
            except (OSError, ValueError, TypeError) as error:
                self.flash(f"Backup failed. {error}", True)
                return
            self.flash(f"Backup saved to {path}")

        self.pick_file("Export Streamlux workspace", ["*.streamlux"], write,
                       save_name="streamlux-workspace.streamlux")

    def profile_export_menu(self):
        menu = Gtk.MenuButton(label="Export profiles")
        menu.add_css_class("quiet")
        popover = Gtk.Popover()
        options = box(True, 4)
        popover.set_child(options)
        menu.set_popover(popover)
        for title, export in (("Export Streamlux profiles", self.choose_profile_export),
                              ("Export Elgato profile", self.export_profile),
                              ("Export Elgato backup", self.choose_elgato_backup)):
            def open_export(_, action=export):
                popover.popdown()
                action()
            options.append(button(title, open_export, "quiet"))
        return menu

    def choose_profile_export(self):
        dialog = Gtk.Dialog(title="Export Streamlux profiles", transient_for=self, modal=True, default_width=440)
        dialog.add_css_class("streamlux")
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        content.append(label("Profiles to include", "field-label"))
        choices = box(True, 5)
        scroll = Gtk.ScrolledWindow(max_content_height=275, propagate_natural_height=True)
        scroll.set_child(choices)
        content.append(scroll)
        checks = {}
        for profile in self.workspace.profiles:
            check = Gtk.CheckButton(label=profile.name, active=profile is self.profile)
            choices.append(check)
            checks[profile.id] = check
        linked = Gtk.CheckButton(label="Include destinations linked by Switch profile")
        content.append(linked)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        review_button = dialog.add_button("Review export", Gtk.ResponseType.OK)
        review_button.add_css_class("accent")

        def update_review(_):
            review_button.set_sensitive(any(check.get_active() for check in checks.values()))

        def review(_, response):
            identities = [identity for identity, check in checks.items() if check.get_active()]
            include_linked = linked.get_active()
            dialog.destroy()
            if response != Gtk.ResponseType.OK:
                return
            try:
                bundle = prepare_profile_export(self.workspace, identities, include_linked=include_linked)
            except (OSError, ValueError, TypeError) as error:
                self.flash(f"Profile export failed. {error}", True)
                return
            self.review_profile_bundle("Review Streamlux export", bundle, "Save bundle",
                                       lambda: self.save_streamlux_profiles(bundle))

        for check in checks.values():
            check.connect("toggled", update_review)
        dialog.connect("response", review)
        dialog.present()

    def review_profile_bundle(self, title, bundle, confirm_label, finish):
        dialog = Gtk.Dialog(title=title, transient_for=self, modal=True, default_width=580, default_height=320)
        dialog.add_css_class("streamlux")
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        details = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                               top_margin=8, bottom_margin=8, left_margin=8, right_margin=8)
        lines = ["Profiles in this bundle", "", *(profile.name for profile in bundle.profiles)]
        if bundle.notes:
            lines.extend(("", "Items to reassign", "", *dict.fromkeys(bundle.notes)))
        details.get_buffer().set_text("\n".join(lines))
        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_child(details)
        content.append(scroll)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        dialog.add_button(confirm_label, Gtk.ResponseType.OK).add_css_class("accent")

        def confirm(_, response):
            dialog.destroy()
            if response == Gtk.ResponseType.OK:
                finish()

        dialog.connect("response", confirm)
        dialog.present()

    def save_streamlux_profiles(self, bundle):
        def write(path):
            try:
                save_profile_bundle(path, self.store, bundle)
            except (OSError, ValueError, TypeError) as error:
                self.flash(f"Profile export failed. {error}", True)
            else:
                self.flash(f"Profile bundle saved to {path}")

        self.pick_file("Save Streamlux profiles", [f"*{PROFILE_EXTENSION}"], write,
                       save_name=f"streamlux{PROFILE_EXTENSION}")

    def fit_profile_to_deck(self):
        source = self.profile
        layout = self.usb_layout or profile_preview(source, self.preview)
        targets = {**PREVIEW_MODELS, layout.name: layout}
        dialog = Gtk.Dialog(title="Fit profile to deck", transient_for=self, modal=True, default_width=400)
        dialog.add_css_class("streamlux")
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        content.append(label(source.name, "section-title"))
        content.append(label("Target deck", "field-label"))
        picker = Gtk.DropDown.new_from_strings(list(targets))
        picker.set_selected(list(targets).index(layout.name))
        content.append(picker)
        hint = label("Fit keys and dials to the selected deck and save a new profile.", "muted")
        hint.set_wrap(True)
        content.append(hint)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        dialog.add_button("Review copy", Gtk.ResponseType.OK).add_css_class("accent")

        def review(_, response):
            dialog.destroy()
            if response != Gtk.ResponseType.OK:
                return
            target = targets[picker.get_selected_item().get_string()]
            profile, notes, remaining = prepare_fitted_profile(self.workspace, source, target)
            self.review_profile_changes("Review fitted profile", profile.name, [*notes, *remaining],
                                        "Create fitted copy", lambda: self.save_fitted_profile(profile))

        dialog.connect("response", review)
        dialog.present()

    def save_fitted_profile(self, profile):
        if self.app.load_error:
            self.flash(self.app.load_error, True, timeout=0)
            return
        try:
            add_profiles(self.store, self.workspace, [profile], "fit profile to deck", selected=profile.id,
                         deck_layout=self.hardware.layout if self.auto_connect else None)
        except (OSError, ValueError, TypeError) as error:
            self.flash(f"Could not create fitted profile. {error}", True)
            return
        self.deck_view.sdk_profiles.clear()
        self.deck_view.sdk_pages.clear()
        self.deck_view.suppressed_focus = self.focus_identity
        self.refresh()
        self.flash(f"Created fitted profile {profile.name}")

    def elgato_export_model(self, profile):
        layout = self.editor_layout if profile is self.profile else profile_preview(profile, self.preview)
        source = ELGATO_LAYOUTS.get(profile.source_model.upper())
        return profile.preview_model or (source.name if source else layout.model_name or layout.name)

    def choose_elgato_backup(self):
        dialog = Gtk.Dialog(title="Export Elgato backup", transient_for=self, modal=True, default_width=530)
        dialog.add_css_class("streamlux")
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        content.append(label("Profiles and target decks", "field-label"))
        rows = box(True, 5)
        scroll = Gtk.ScrolledWindow(child=rows, max_content_height=275, propagate_natural_height=True)
        content.append(scroll)
        targets = list(EXPORT_TARGETS)
        choices = []
        for profile in self.workspace.profiles:
            row = box(spacing=10)
            check = Gtk.CheckButton(label=profile.name, active=profile is self.profile, hexpand=True)
            picker = Gtk.DropDown.new_from_strings(targets)
            model = self.elgato_export_model(profile)
            if model in targets:
                picker.set_selected(targets.index(model))
            picker.update_property([Gtk.AccessibleProperty.LABEL], [f"Target deck for {profile.name}"])
            picker.set_sensitive(check.get_active())
            row.append(check)
            row.append(picker)
            rows.append(row)
            choices.append((profile, check, picker))
        fit_controls = Gtk.CheckButton(label="Fit extra keys and dials to each target deck")
        content.append(fit_controls)
        keep_application = Gtk.CheckButton(label="Keep original Windows application links")
        if any(profile.windows_application for profile, _, _ in choices):
            content.append(keep_application)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        review_button = dialog.add_button("Review backup", Gtk.ResponseType.OK)
        review_button.add_css_class("accent")

        def update_review(check, picker):
            picker.set_sensitive(check.get_active())
            review_button.set_sensitive(any(selected.get_active() for _, selected, _ in choices))

        def review(_, response):
            dialog.destroy()
            if response != Gtk.ResponseType.OK:
                return
            selected = [(profile, targets[picker.get_selected()]) for profile, check, picker in choices
                        if check.get_active()]
            try:
                archive = prepare_elgato_backup(self.store, selected, plugins=self.plugins.actions,
                                                fit_keys=fit_controls.get_active(), fit_dials=fit_controls.get_active(),
                                                include_windows_application=keep_application.get_active())
            except (OSError, ValueError, TypeError) as error:
                self.flash(f"Elgato backup export failed. {error}", True)
                return
            profiles = "\n".join(f"{name} · {model}" for name, model in archive.profiles)
            changes = [f"Profiles in this backup\n{profiles}", *archive.setup_notes, *archive.adjustments,
                       *archive.omissions]
            caption = "Save compatible backup" if archive.omissions else "Save backup"
            self.review_profile_changes("Review Elgato backup",
                                        "Restoring this backup in Elgato Stream Deck replaces its existing profiles.",
                                        changes, caption, lambda: self.save_elgato_backup(archive))

        for _, check, picker in choices:
            check.connect("toggled", update_review, picker)
        dialog.connect("response", review)
        dialog.present()

    def save_elgato_backup(self, archive):
        def write(path):
            try:
                archive.save(path, compatible_only=True)
            except (OSError, ValueError, TypeError) as error:
                self.flash(f"Elgato backup export failed. {error}", True)
            else:
                self.flash(f"Elgato backup exported to {path}")

        self.pick_file("Save Elgato backup", [f"*{ELGATO_BACKUP_EXTENSION}"], write,
                       save_name=f"streamlux-profiles{ELGATO_BACKUP_EXTENSION}")

    def export_profile(self):
        profile = self.profile
        targets = list(EXPORT_TARGETS)
        dialog = Gtk.Dialog(title="Export Elgato profile", transient_for=self, modal=True, default_width=400)
        dialog.add_css_class("streamlux")
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        content.append(label(profile.name, "section-title"))
        content.append(label("Target deck", "field-label"))
        target = Gtk.DropDown.new_from_strings(targets)
        model = self.elgato_export_model(profile)
        if model in targets:
            target.set_selected(targets.index(model))
        content.append(target)
        fit_controls = Gtk.CheckButton(label="Fit extra keys and dials to the target deck")
        fit_controls.set_tooltip_text("Move compatible assignments to unused positions or into More folders.")
        content.append(fit_controls)
        keep_application = Gtk.CheckButton(label="Keep original Windows application")
        keep_application.set_tooltip_text("Include the original executable path in the Windows export.")
        if profile.windows_application:
            content.append(keep_application)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        dialog.add_button("Review export", Gtk.ResponseType.OK).add_css_class("accent")

        def review(_, response):
            dialog.destroy()
            if response != Gtk.ResponseType.OK:
                return
            try:
                archive = prepare_elgato_profile(self.store, profile, targets[target.get_selected()],
                                                 plugins=self.plugins.actions, fit_keys=fit_controls.get_active(),
                                                 fit_dials=fit_controls.get_active(),
                                                 include_windows_application=keep_application.get_active())
            except (OSError, ValueError, TypeError) as error:
                self.flash(f"Profile export failed. {error}", True)
                return
            if archive.omissions or archive.adjustments or archive.setup_notes:
                self.review_profile_export(archive)
            else:
                self.save_profile_export(archive)

        dialog.connect("response", review)
        dialog.present()

    def review_profile_export(self, archive):
        caption = "Export compatible controls" if archive.omissions else "Save profile"
        self.review_profile_changes("Review profile export", "Review this export before saving the Windows profile.",
                                    [*archive.setup_notes, *archive.adjustments, *archive.omissions], caption,
                                    lambda: self.save_profile_export(archive, compatible_only=True))

    def review_profile_changes(self, title, heading, changes, caption, finish, *, cleanup=None,
                               destinations=(), describe=None):
        dialog = Gtk.Dialog(title=title, transient_for=self, modal=True,
                            default_width=580, default_height=320)
        dialog.add_css_class("streamlux")
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        title_label = label(heading, "field-label")
        title_label.set_wrap(True)
        content.append(title_label)
        destination = None
        if destinations:
            content.append(label("Import into", "field-label"))
            destination = Gtk.DropDown.new_from_strings([name for _, name in destinations])
            destination.update_property([Gtk.AccessibleProperty.LABEL], ["Import into"])
            content.append(destination)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        details = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                               top_margin=8, bottom_margin=8, left_margin=8, right_margin=8)
        details.get_buffer().set_text("\n\n".join(changes))
        scroll.set_child(details)
        content.append(scroll)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        accept = dialog.add_button(caption, Gtk.ResponseType.OK)
        accept.add_css_class("accent")

        def destination_changed(picker, _):
            profile_id, _ = destinations[picker.get_selected()]
            target_heading, entries, button_text = describe(profile_id)
            title_label.set_text(target_heading)
            details.get_buffer().set_text("\n\n".join(entries))
            accept.set_label(button_text)

        if destination is not None:
            destination.connect("notify::selected", destination_changed)

        def confirm(_, response):
            target = destinations[destination.get_selected()][0] if destination is not None else None
            dialog.destroy()
            try:
                if response == Gtk.ResponseType.OK:
                    if destination is not None:
                        finish(target)
                    else:
                        finish()
            finally:
                if cleanup is not None:
                    cleanup()

        dialog.connect("response", confirm)
        dialog.present()

    def save_profile_export(self, archive, *, compatible_only=False):
        def write(path):
            try:
                archive.save(path, compatible_only=compatible_only)
            except (OSError, ValueError, TypeError) as error:
                self.flash(f"Profile export failed. {error}", True)
            else:
                self.flash(f"Profile exported to {path}")

        self.pick_file("Save Elgato profile", [f"*{ELGATO_PROFILE_EXTENSION}"], write,
                       save_name=f"streamlux-profile{ELGATO_PROFILE_EXTENSION}")

    def action_sharing_menu(self, group, address):
        profile, page = self.profile, self.page
        menu = Gtk.MenuButton(label="Share action")
        menu.add_css_class("quiet")
        popover = Gtk.Popover()
        popover.add_css_class("action-sharing")
        options = box(True, 4)
        popover.set_child(options)
        menu.set_popover(popover)

        if group == "dials":
            index = int(address.partition(":")[0])

            def use_clipboard(action):
                popover.popdown()
                action(profile, page, index)

            copy = button("Copy dial", lambda _: use_clipboard(self.copy_complete_dial), "quiet")
            copy.set_sensitive(profile.dial_source(page, index).has_dial_actions(index))
            options.append(copy)
            paste = button("Paste dial", lambda _: use_clipboard(self.paste_complete_dial), "quiet")
            paste.set_sensitive(self.can_paste_dial(profile, page, index))
            options.append(paste)

        def choose_export(extension, title, exporter):
            def write(path):
                if path.suffix.casefold() != extension.casefold():
                    self.flash(f"Use the {extension} extension to save a shared action", True)
                    return
                try:
                    exporter(path)
                except (OSError, ValueError, TypeError) as error:
                    self.flash(f"Action export failed. {error}", True)
                else:
                    self.flash(f"Action exported to {path}")

            self.pick_file(title, [f"*{extension}"], write, save_name=f"shared{extension}")

        def choose_native_export(_):
            popover.popdown()
            choose_export(ACTION_EXTENSION, "Export action",
                          lambda path: export_action(path, self.store, profile, page, group, address))

        def choose_windows_export(_):
            popover.popdown()
            try:
                archive = prepare_elgato_action(self.store, profile, page, group, address, plugins=self.plugins.actions)
            except (OSError, ValueError, TypeError) as error:
                self.flash(f"Action export failed. {error}", True)
                return

            def save():
                choose_export(ELGATO_ACTION_EXTENSION, "Export for Elgato on Windows", archive.save)

            if notes := archive.setup_notes:
                self.review_profile_changes("Review Elgato action", "Set up this action on Windows.",
                                            notes, "Save action", save)
            else:
                save()

        def choose_import(_):
            popover.popdown()
            self.pick_file("Import action", [f"*{ACTION_EXTENSION}", "*.streamDeckAction", "*.streamdeckaction"],
                           lambda path: self.import_shared_action(path, profile, page, group, address))

        load = button("Import action", choose_import, "quiet")
        options.append(load)
        if group == "keys":
            binding = profile.key_binding(page, address)
            can_export = binding is not None and binding.kind != "empty"
        else:
            can_export = profile.dial_source(page, index).has_dial_actions(index)
        export = button("Export action", choose_native_export, "quiet")
        export.set_sensitive(can_export)
        options.append(export)
        windows = button("Export for Elgato on Windows", choose_windows_export, "quiet")
        windows.set_sensitive(can_export)
        options.append(windows)
        return menu

    def import_shared_action(self, path, profile, page, group, address):
        if self.profile is not profile or self.page is not page or profile.readonly:
            self.flash("Return to the page where you chose to import this action", True)
            return
        try:
            control, folders, media = prepare_action(path, page, group, address)
            store_media(self.store, media)
        except (OSError, TypeError, KeyError, IndexError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
            self.flash(f"Action import failed. {error}", True)
            return
        before = self.workspace.snapshot()
        if group == "dials":
            index = address.partition(":")[0]
            page.clear_dial(index)
            page.dials.update(control.dials)
            page.dial_stacks.update(control.dial_stacks)
            self.dial_index, self.dial_mode = int(index), "press"
            self.dial_layer_selection = None
            address = f"{index}:press"
        else:
            page.keys.update(control.keys)
        profile.pages.extend(folders)
        self.selection = group, address
        self.commit_edit("import action", before, "Action imported")

    def restore_workspace(self):
        def confirm(path):
            self.confirm_delete("Restore this workspace?",
                                "Streamlux saves the current workspace before replacing it. "
                                "Only restore a backup from a source you trust.",
                                lambda: self.restore_file(path), "Restore backup")

        self.pick_file("Restore Streamlux workspace", ["*.streamlux"], confirm)

    def restore_file(self, path):
        if self.app.load_error:
            self.flash(self.app.load_error, True, timeout=0)
            return
        warnings = []
        try:
            restored, recovery = restore_backup(path, self.store, self.workspace, recovery_warning=warnings.append)
        except (OSError, TypeError, KeyError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
            self.flash(f"Restore failed. {error}", True)
            return
        self.sequences.stop()
        for panel in tuple(self.virtual_panels.values()):
            self.destroy_control_panel(panel, save_appearance=False)
        self.soundboard.stop()
        self.audio_devices.clear()
        self.close_other_decks()
        if not self.app.args.preview:
            current = self.hardware.preference.sdk_id if self.hardware.preference else None
            if restored.preferred_deck is None and self.hardware.deck:
                restored.preferred_deck = current
            if restored.preferred_deck != current:
                self.restore_sleeping_deck()
                self.hardware.open(IDLE)
                self.device = IDLE
        self.workspace = restored
        self.load_screensaver()
        self.stop_screensaver(self.deck_view)
        self.refresh_screensaver_settings()
        self.plugins.workspace = restored
        self.load_deck_assignment()
        if restored.multi_deck and self.hardware.deck:
            self.usb_views[self.deck_view.sdk_id] = self.deck_view
        self.multi_deck_switch.handler_block(self.multi_deck_handler)
        self.multi_deck_switch.set_active(restored.multi_deck)
        self.multi_deck_switch.handler_unblock(self.multi_deck_handler)
        self.show_brightness()
        self.background_switch.set_active(restored.keep_running)
        self.deck_idle_picker.handler_block(self.deck_idle_handler)
        self.deck_idle_picker.set_selected(DECK_IDLE_MINUTES.index(restored.deck_idle_minutes))
        self.deck_idle_picker.handler_unblock(self.deck_idle_handler)
        self.arm_deck_idle()
        self.deck_view.linked_pages.clear()
        self.deck_view.sdk_profiles.clear()
        self.deck_view.sdk_pages.clear()
        self.deck_view.suppressed_focus = None
        self.profile_follow.set_active(restored.follow_applications)
        self.fill_devices(self.device_options)
        self.configure_session_lock()
        self.refresh()
        self.scan(now=True)
        self.save()
        status = f"Workspace restored. Previous workspace saved to {recovery}"
        self.flash("\n".join((status, *warnings)), bool(warnings), timeout=0)

    def import_profiles(self):
        self.pick_file("Import profile", [f"*{PROFILE_EXTENSION}", "*.streamDeckProfile", f"*{ELGATO_BACKUP_EXTENSION}",
                                         "*.streamdeckprofile", f"*{CLASSIC_LAYOUT_EXTENSION}",
                                         f"*{CLASSIC_LAYOUT_EXTENSION.upper()}", "*.scpage", "*.json", "*.zip", "*.ZIP"],
                       self.import_file)

    def queue_profile_file(self, path):
        self.profile_files.append(path)
        if self.profile_open_source is None:
            self.profile_open_source = GLib.timeout_add(100, self.open_next_profile_file)

    def open_next_profile_file(self):
        if self.file_choosers or any(window.get_visible() and window.get_modal()
                                     for window in Gtk.Window.list_toplevels()):
            return GLib.SOURCE_CONTINUE
        self.import_file(self.profile_files.popleft())
        if self.profile_files:
            return GLib.SOURCE_CONTINUE
        self.profile_open_source = None
        return GLib.SOURCE_REMOVE

    def review_profile_setup(self):
        profile = self.profile
        dialog = Gtk.Dialog(title="Review profile setup", transient_for=self, modal=True,
                            default_width=540, default_height=400)
        dialog.add_css_class("streamlux")
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        heading = Gtk.Label(label=profile.name, xalign=0, wrap=True, css_classes=["section-title"])
        content.append(heading)
        application = application_setup(profile)
        if application:
            content.append(Gtk.Label(label=application, wrap=True, xalign=0, css_classes=["subtle"]))

            def choose_application(_button):
                dialog.destroy()
                self.choose_profile_application(profile)

            choose = button("Choose Linux application", choose_application, "quiet")
            choose.set_halign(Gtk.Align.START)
            choose.set_sensitive(not profile.readonly)
            content.append(choose)
        needs_home_assistant = (not (self.home_assistant.url and self.home_assistant.token)
                                and any(binding.kind in HA_ACTIONS for _, _, binding in profile_controls(profile)))
        if needs_home_assistant:
            content.append(Gtk.Label(label="Connect Home Assistant to use this profile’s Home Assistant actions.",
                                     wrap=True, xalign=0, css_classes=["subtle"]))

            def open_connection_settings(_):
                dialog.destroy()
                self.show_view("settings")
                self.home_assistant_url.grab_focus()

            connect = button("Home Assistant settings", open_connection_settings, "quiet")
            connect.set_halign(Gtk.Align.START)
            content.append(connect)
        issues = list(setup_issues(profile, self.workspace.profiles, self.plugins, panels=self.workspace.virtual_panels))
        if issues:
            scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
            rows = box(True, 6)
            scroll.set_child(rows)
            content.append(scroll)

            def open_issue(issue):
                dialog.destroy()
                self.open_profile_control(profile, issue)

            for issue in issues:
                page = control_editor_page(profile, issue)
                entry = button("", lambda _, issue=issue: open_issue(issue), "quiet")
                row = box(True, 3)
                head = Gtk.Label(label=issue.location, wrap=True, max_width_chars=60, xalign=0)
                row.append(head)
                detail = f"{issue.title}. {issue.message}"
                if page is None:
                    detail += " This pinned assignment is overridden on every page."
                row.append(Gtk.Label(label=detail, wrap=True, max_width_chars=60, xalign=0, css_classes=["subtle"]))
                entry.set_child(row)
                entry.set_sensitive(page is not None and not profile.readonly)
                entry.update_property([Gtk.AccessibleProperty.LABEL], [f"{issue.location}. {detail}"])
                rows.append(entry)
        elif not (application or needs_home_assistant):
            content.append(label("No setup items for this profile.", "subtle"))
        dialog.add_button("Close", Gtk.ResponseType.CLOSE).add_css_class("quiet")
        dialog.connect("response", lambda *_: dialog.destroy())
        dialog.present()

    def open_profile_control(self, profile, control):
        if not any(item is profile for item in self.workspace.profiles):
            return
        page = control_editor_page(profile, control)
        if page is None:
            if control.page is profile.pinned:
                self.flash("This pinned assignment is overridden on every page", True)
            return
        self.show_view("deck")
        if self.profile is not profile:
            self.choose_profile(profile)
        if self.page is not page:
            self.choose_page(page)
        if control.group == "infobar":
            self.edit_infobar()
            return
        if control.group == "dials":
            index = int(control.address.partition(":")[0])
            self.dial_layer_selection = ((profile.id, page.id, index, control.layer)
                                         if control.layer is not None else None)
        self.pick(control.group, control.address, setup_steps=() if profile.readonly else control.steps)

    def import_file(self, path):
        if path.suffix.casefold() == PROFILE_EXTENSION:
            self.import_streamlux_profiles(path)
            return
        if self.app.load_error:
            self.flash(self.app.load_error, True, timeout=0)
            return
        if path.suffix.casefold() == CLASSIC_LAYOUT_EXTENSION:
            self.review_elgato_file(path)
            return
        try:
            if is_streamcontroller_export(path):
                self.review_external_profiles("Review StreamController import", lambda staging:
                    prepare_streamcontroller_import(path, staging, self.workspace, self.plugins, include_setup=False),
                    streamcontroller=True)
                return
            entries = elgato_pack_entries(path)
            profiles = [] if entries else elgato_archive_profiles(path)
        except (OSError, TypeError, KeyError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
            self.flash(f"Profile import failed. {error}", True)
            return
        if len(entries) > 1:
            choices = [(item, item.filename.replace("\\", "/")) for item in entries]
            self.choose_elgato_profiles(path, "Choose profiles from ZIP", choices,
                                        lambda selected, _: self.review_elgato_file(path, selected))
        elif len(profiles) > 1:
            choices = [(item.manifest, f"{item.name} · {item.model}" if item.model else item.name) for item in profiles]
            title = ("Choose profiles from Elgato backup"
                     if path.suffix.casefold() == ELGATO_BACKUP_EXTENSION.casefold() else "Choose Elgato profiles")
            self.choose_elgato_profiles(path, title, choices,
                                        lambda selected, linked: self.review_elgato_file(
                                            path, selected_roots=selected, include_linked=linked),
                                        all_selected=True, offer_linked=True)
        else:
            self.review_elgato_file(path, entries)

    def choose_elgato_profiles(self, path, title, choices, finish, *, all_selected=False, offer_linked=False):
        dialog = Gtk.Dialog(title=title, transient_for=self, modal=True,
                            default_width=520, default_height=320)
        dialog.add_css_class("streamlux")
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        content.append(Gtk.Label(label=path.name, wrap=True, xalign=0, css_classes=["section-title"]))
        selectors = box(spacing=6)
        content.append(selectors)
        scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        rows = box(True, 6)
        scroll.set_child(rows)
        content.append(scroll)
        linked = Gtk.CheckButton(label="Include profiles linked by Switch profile") if offer_linked else None
        if linked is not None:
            content.append(linked)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        review_button = dialog.add_button("Review import", Gtk.ResponseType.OK)
        review_button.add_css_class("accent")
        review_button.set_sensitive(all_selected)
        checks = []

        def update_review(_check):
            review_button.set_sensitive(any(check.get_active() for check in checks))

        for _, name in choices:
            check = Gtk.CheckButton(label=name, active=all_selected)
            if isinstance(caption := check.get_last_child(), Gtk.Label):
                caption.set_wrap(True)
                caption.set_max_width_chars(64)
            check.connect("toggled", update_review)
            rows.append(check)
            checks.append(check)

        def select_all(active):
            for check in checks:
                check.set_active(active)

        selectors.append(button("Select all", lambda _: select_all(True), "quiet"))
        selectors.append(button("Clear selection", lambda _: select_all(False), "quiet"))

        def review(_, response):
            selected = [item for (item, _), check in zip(choices, checks, strict=True) if check.get_active()]
            include_linked = linked is not None and linked.get_active()
            dialog.destroy()
            if response == Gtk.ResponseType.OK and selected:
                finish(selected, include_linked)

        dialog.connect("response", review)
        dialog.present()

    def review_elgato_file(self, path, entries=None, *, selected_roots=None, include_linked=False):
        self.review_external_profiles("Review Elgato import", lambda staging:
            prepare_elgato_import(path, staging, self.workspace, self.plugins, entries=entries,
                                  selected_roots=selected_roots, include_linked=include_linked))

    def review_external_profiles(self, title, prepare, *, streamcontroller=False):
        temporary = None
        try:
            temporary = TemporaryDirectory(prefix="streamlux-profile-")
            staging = Store(Path(temporary.name) / "workspace.json")
            profiles, contents, notes = prepare(staging)
        except (OSError, TypeError, KeyError, IndexError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
            if temporary is not None:
                temporary.cleanup()
            self.flash(f"Profile import failed. {error}", True)
            return

        def finish(destination=None):
            deck_layout = self.hardware.layout if self.auto_connect else None
            try:
                if destination is not None:
                    target = self.profile_by_id(destination)
                    if target is None:
                        raise ValueError("The destination profile is unavailable")
                    appended, pages, repaired = append_streamcontroller_pages(target, profiles[0])
                store_assets(self.store, staged_assets(staging, Workspace(profiles=profiles)))
                if destination is None:
                    add_profiles(self.store, self.workspace, profiles, "import profiles", selected=profiles[0].id,
                                 deck_layout=deck_layout)
                    message = f"Imported {len(profiles)} profile{'s' if len(profiles) != 1 else ''}"
                else:
                    save_streamcontroller_append(self.store, self.workspace, appended, deck_layout=deck_layout)
                    message = f"Added {len(pages)} {'page' if len(pages) == 1 else 'pages'} to {appended.name}"
                    if repaired:
                        message += f" · Restored {repaired} {'link' if repaired == 1 else 'links'}"
            except (OSError, TypeError, ValueError) as error:
                self.flash(f"Profile import failed. {error}", True)
                return
            self.deck_view.sdk_profiles.clear()
            self.deck_view.sdk_pages.clear()
            self.deck_view.suppressed_focus = self.focus_identity
            self.refresh()
            self.flash(message)

        if streamcontroller:
            def describe(destination):
                if destination is None:
                    heading, entries, caption = "Profiles to add", contents, "Add profiles"
                    preview = profiles[0]
                else:
                    target = self.profile_by_id(destination)
                    if target is None:
                        return "Destination profile unavailable", [], "Add pages"
                    preview, pages, repaired = append_streamcontroller_pages(target, profiles[0])
                    heading, entries, caption = f"Add pages to {preview.name}", [page.name for page in pages], "Add pages"
                    if repaired:
                        entries.append(f"Restores {repaired} {'page link' if repaired == 1 else 'page links'}")
                issues = [f"{issue.location} · {issue.title}. {issue.message}" for issue in setup_issues(
                    preview, [preview, *self.workspace.profiles], self.plugins, panels=self.workspace.virtual_panels)]
                review = [*notes, *issues]
                return heading, [*entries, "Setup needed", *review] if review else entries, caption

            destinations = [(None, "New profile"), *((item.id, item.name) for item in self.workspace.profiles
                                                     if not item.readonly)]
            heading, entries, caption = describe(None)
            self.review_profile_changes(title, heading, entries, caption, finish, cleanup=temporary.cleanup,
                                        destinations=destinations if len(destinations) > 1 else (), describe=describe)
            return

        if notes:
            contents.extend(["Setup needed", *notes])
        self.review_profile_changes(title, "Profiles to add", contents, "Add profiles", finish,
                                    cleanup=temporary.cleanup)

    def import_streamlux_profiles(self, path):
        if self.app.load_error:
            self.flash(self.app.load_error, True, timeout=0)
            return
        try:
            bundle = prepare_profile_import(path, self.workspace)
        except (OSError, TypeError, KeyError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
            self.flash(f"Profile import failed. {error}", True)
            return

        def add():
            try:
                add_profile_bundle(self.store, self.workspace, bundle)
            except (OSError, TypeError, ValueError) as error:
                self.flash(f"Profile import failed. {error}", True)
                return
            self.refresh()
            self.flash(f"Imported {len(bundle.profiles)} profile{'s' if len(bundle.profiles) != 1 else ''}")

        self.review_profile_bundle("Review Streamlux import", bundle, "Add profiles", add)

    def launch_inspector(self, group, address):
        if self.page is not self.deck_page:
            self.flash("The plugin settings are available while its page is on the deck", True)
            return
        try:
            url = self.plugins.open_inspector(group, address)
            if not Gio.AppInfo.launch_default_for_uri(url, None):
                raise OSError("No browser accepted the plugin settings page")
        except (GLib.Error, OSError, ValueError) as error:
            self.plugins.close_inspector()
            self.flash(f"Plugin settings could not open. {error}", True)
            return
        self.flash("Plugin settings opened in your browser")

    def list_sdk_plugins(self):
        clear(self.sdk_plugins)
        self.sdk_plugin_rows.clear()
        self.sdk_plugins.set_visible(bool(self.plugins.installed))
        for plugin in sorted(self.plugins.installed.values(), key=lambda item: (item.name.casefold(), item.identity)):
            row = box(spacing=12)
            title = label(plugin.name, "field-label")
            title.set_ellipsize(3)
            title.set_tooltip_text(plugin.identity)
            info = box(True, 3)
            info.set_hexpand(True)
            info.append(title)
            status = label("", "subtle")
            status.set_ellipsize(3)
            info.append(status)
            row.append(info)
            logs = button("Logs", lambda _, plugin=plugin: self.show_sdk_plugin_logs(plugin), "quiet")
            description = f"View logs for {plugin.name}"
            logs.set_tooltip_text(description)
            logs.update_property([Gtk.AccessibleProperty.LABEL], [description])
            logs.set_valign(Gtk.Align.CENTER)
            row.append(logs)
            restart = button("", lambda _, plugin=plugin: self.plugins.restart(plugin), "quiet")
            restart.set_valign(Gtk.Align.CENTER)
            row.append(restart)
            uninstall = button("Uninstall", lambda _, plugin=plugin: self.uninstall_sdk_plugin(plugin), "quiet")
            description = f"Uninstall {plugin.name}"
            uninstall.set_tooltip_text(description)
            uninstall.update_property([Gtk.AccessibleProperty.LABEL], [description])
            uninstall.set_valign(Gtk.Align.CENTER)
            row.append(uninstall)
            self.sdk_plugins.append(row)
            self.sdk_plugin_rows[plugin.identity] = status, restart, uninstall
            self.update_sdk_plugin_status(plugin)

    def update_sdk_plugin_status(self, plugin):
        if row := self.sdk_plugin_rows.get(plugin.identity):
            status, control, uninstall = row
            status.set_text(f"{plugin.version} · {plugin.runtime_status}")
            action = "Start" if plugin.process is None else "Restart"
            control.set_label(action)
            description = f"{action} {plugin.name}"
            control.set_tooltip_text(description)
            control.update_property([Gtk.AccessibleProperty.LABEL], [description])
            ready = not plugin.restarting and plugin.update is None
            control.set_sensitive(ready)
            uninstall.set_sensitive(ready)

    def uninstall_sdk_plugin(self, plugin):
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, text=f"Uninstall {plugin.name}?",
            secondary_text="Streamlux moves the package to the removed folder in the plugin directory. "
                           "Your profiles, action assignments, and settings are kept.")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Uninstall", Gtk.ResponseType.OK).add_css_class("destructive-action")
        dialog.set_default_response(Gtk.ResponseType.CANCEL)

        def respond(_, answer):
            dialog.destroy()
            if answer != Gtk.ResponseType.OK:
                return
            try:
                archive = self.plugins.uninstall(plugin)
            except (OSError, ValueError) as error:
                self.flash(f"Plugin uninstall failed. {error}", True)
                return
            bundled = {profile.id for profile in self.workspace.profiles
                       if profile.plugin_source and profile.plugin_source.plugin == plugin.identity}
            for view in self.active_deck_views():
                view.sdk_profiles[:] = [identity for identity in view.sdk_profiles if identity not in bundled]
                for identity in bundled:
                    view.sdk_pages.pop(identity, None)
            self.list_sdk_plugins()
            self.refresh()
            location = f" Package saved at {archive}." if archive is not None else ""
            self.flash(f"Uninstalled {plugin.name}.{location}")

        dialog.connect("response", respond)
        dialog.present()

    def show_sdk_plugin_logs(self, plugin):
        dialog = Gtk.Dialog(title=f"{plugin.name} logs", transient_for=self, modal=True,
                            default_width=720, default_height=460)
        dialog.add_css_class("streamlux")
        dialog.add_css_class("plugin-log-dialog")
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        tabs = Gtk.Notebook(vexpand=True)
        content.append(tabs)
        views = []
        for heading in ("Session", "SDK log files"):
            view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                top_margin=8, bottom_margin=8, left_margin=8, right_margin=8)
            scroll = Gtk.ScrolledWindow()
            scroll.set_child(view)
            tabs.append_page(scroll, label(heading))
            views.append(view)

        def refresh_logs():
            messages = (plugin.log.text() or "No session messages yet.",
                        sdk_log_text(plugin.root) or "No SDK log files found.")
            for view, message in zip(views, messages, strict=True):
                buffer = view.get_buffer()
                buffer.set_text(message)
                buffer.place_cursor(buffer.get_end_iter())
                view.scroll_to_mark(buffer.get_insert(), 0, False, 0, 0)

        def respond(_, answer):
            if answer == Gtk.ResponseType.APPLY:
                refresh_logs()
            else:
                dialog.destroy()

        refresh = dialog.add_button("Refresh", Gtk.ResponseType.APPLY)
        close = dialog.add_button("Close", Gtk.ResponseType.CLOSE)
        for control in (refresh, close):
            control.add_css_class("quiet")
            control.set_margin_bottom(12)
        refresh.set_margin_end(6)
        close.set_margin_end(12)
        dialog.connect("response", respond)
        refresh_logs()
        dialog.present()

    def open_plugin_marketplace(self):
        try:
            if not Gio.AppInfo.launch_default_for_uri("https://marketplace.elgato.com/stream-deck/plugins", None):
                raise OSError("No browser accepted the Marketplace link")
        except (GLib.Error, OSError) as error:
            self.flash(f"Marketplace could not open. {error}", True)

    def install_plugin(self, path=None):
        def confirm(path):
            try:
                package = PluginPackage(path, self.store.plugins)
            except (OSError, KeyError, TypeError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
                self.flash(f"Could not open plugin package. {error}", True)
                return
            candidate = package.plugin
            previous = self.plugins.installed.get(candidate.identity)
            if previous is None:
                title = f"Install {candidate.name}?"
                details = "Plugin code runs with your Linux user permissions."
                action = "Install plugin"
            else:
                title = f"Replace {previous.name}?"
                details = (f"Installed version {previous.version}. Selected version {candidate.version}.\n"
                           "Your saved action and plugin settings will be kept.")
                action = "Replace plugin"
            dialog = Gtk.MessageDialog(transient_for=self, modal=True, text=title, secondary_text=details)
            dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
            dialog.add_button(action, Gtk.ResponseType.OK)

            def finish(plugin, error=None):
                if error is not None:
                    self.flash(f"Plugin update failed. {error}", True)
                    return
                imported = self.install_bundled_profiles(plugin, auto_switch=previous is None)
                self.list_sdk_plugins()
                self.refresh()
                suffix = f" with {imported} bundled profile{'s' if imported != 1 else ''}" if imported else ""
                result = "Installed" if previous is None else "Updated"
                self.flash(f"{result} {plugin.name} {plugin.version}{suffix}")

            def response(_, answer):
                dialog.destroy()
                if answer != Gtk.ResponseType.OK:
                    package.close()
                    return
                try:
                    if previous is not None:
                        self.plugins.update_plugin(previous, package, lambda error: finish(previous, error))
                    else:
                        with package:
                            plugin = package.install()
                        self.plugins.add(plugin)
                        finish(plugin)
                except (OSError, KeyError, TypeError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
                    package.close()
                    self.flash(f"Plugin install failed. {error}", True)

            dialog.connect("response", response)
            dialog.present()

        if path is None:
            self.pick_file("Install SDK plugin", ["*.streamDeckPlugin", "*.streamdeckplugin", "*.zip"], confirm)
        else:
            confirm(path)

    def load_bundled_profile(self, plugin, declaration):
        source = PluginProfileSource(plugin.identity, declaration.name, declaration.device_type, declaration.readonly)
        for profile in self.workspace.profiles:
            saved = profile.plugin_source
            if saved and (saved.plugin, saved.name, saved.device_type) == (source.plugin, source.name, source.device_type):
                return profile
        profiles = read_profiles(declaration.path, self.store.images, sound_dir=self.store.sounds,
                                 resource_dir=self.store.resources)
        if len(profiles) != 1:
            raise ValueError(f"{declaration.name} must contain one bundled deck profile")
        profile = profiles[0]
        if not isinstance(profile.name, str) or any(not isinstance(page.name, str) for page in profile.pages):
            raise ValueError("A bundled profile contains an invalid name")
        profile.plugin_source = source
        return profile

    def install_bundled_profiles(self, plugin, *, auto_switch=True):
        before = self.workspace.snapshot()
        imported = 0
        switch = None
        device_type = self.plugins.device_type(self.layout)
        for declaration in plugin.profiles.values():
            if not declaration.auto_install:
                continue
            try:
                profile = self.load_bundled_profile(plugin, declaration)
            except (OSError, KeyError, TypeError, IndexError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
                self.flash(f"Could not import {declaration.name}. {error}", True)
                continue
            if profile not in self.workspace.profiles:
                self.workspace.profiles.append(profile)
                imported += 1
                if auto_switch and switch is None and declaration.auto_switch and declaration.device_type == device_type:
                    switch = profile
        if imported:
            self.commit_edit("install bundled profiles", before)
            if switch is not None:
                self.activate_plugin_profile(switch)
        return imported

    def view_by_sdk_id(self, target):
        if panel := self.virtual_panels.get(target):
            return panel.view
        return next((view for view in self.active_deck_views() if view.sdk_id == target), None)

    def require_profile_switch_available(self, view):
        if self.checking_device(view):
            raise ValueError("Finish the USB device check before switching this deck’s profile.")

    def switch_plugin_profile(self, plugin, name, page_index, target):
        view = self.deck_view if target == "streamlux-controls" else self.view_by_sdk_id(target)
        if view is None:
            return
        self.require_profile_switch_available(view)
        if name is None:
            current = self.plugin_profile(view)
            if current and current.plugin_source.plugin == plugin.identity:
                self.return_from_plugin_profile(device=view)
            return
        layout = self.deck_layout(view)
        declared = plugin.profiles.get((name, self.plugins.device_type(layout)))
        if declared is None:
            raise ValueError("This plugin has no matching bundled profile for the active deck")
        try:
            profile = self.load_bundled_profile(plugin, declared)
        except (OSError, KeyError, TypeError, IndexError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
            raise ValueError(f"Could not load {declared.name}. {error}") from error
        page = None
        if page_index is not None:
            pages = [candidate for candidate in profile.pages if not candidate.parent]
            if page_index >= len(pages):
                raise ValueError("Requested bundled profile page does not exist")
            page = pages[page_index]
        if profile not in self.workspace.profiles:
            before = self.workspace.snapshot()
            self.workspace.profiles.append(profile)
            self.commit_edit("install bundled profile", before)
        self.activate_plugin_profile(profile, page, device=view)

    def activate_plugin_profile(self, profile, page=None, *, device=None):
        view = device or self.deck_view
        view.sdk_editor_origin = self.base_deck_position(view)[0].id
        if profile.id in view.sdk_profiles:
            del view.sdk_profiles[view.sdk_profiles.index(profile.id) + 1:]
        else:
            view.sdk_profiles.append(profile.id)
        if page:
            view.sdk_pages[profile.id] = page.id
        self.refresh_deck()
        if self.refresh_binding_controls is not None:
            self.refresh_binding_controls()

    def return_from_plugin_profile(self, *, device=None):
        view = device or self.deck_view
        if view.sdk_profiles:
            view.sdk_profiles.pop()
            self.refresh_deck()
            if self.refresh_binding_controls is not None:
                self.refresh_binding_controls()

    def choose_library_icon(self, image, message):
        def apply(identity):
            image[0] = identity
            message.set_text("Custom icon selected")

        IconLibrary(message.get_root(), self.store, self.pick_file, apply).present()

    def choose_image(self, image, message, *, page_icon=False):
        def apply(path):
            try:
                with path.open("rb") as handle:
                    svg = page_icon and path.suffix.casefold() == ".svg"
                    image[0] = store_image(self.store.images, handle.read(MAX_IMAGE + 1), svg=svg)
            except (OSError, ValueError, Image.DecompressionBombError,
                    Image.DecompressionBombWarning) as error:
                self.flash(f"Could not load the image. {error}", True)
                return
            message.set_text("Custom icon selected")
        from PIL import Image
        patterns = ["*.png", "*.apng", "*.jpg", "*.jpeg", "*.webp", "*.bmp", "*.gif"]
        if page_icon:
            self.pick_file("Choose a page icon", [*patterns, "*.svg"], apply, parent=message.get_root())
        else:
            self.pick_file("Choose a key image", patterns, apply)

    @staticmethod
    def remove_image(image, message):
        image[0] = ""
        message.set_text("Default icon")

    def sample(self):
        existing = next((p for p in self.workspace.profiles if p.name == "Sample deck"), None)
        if existing:
            self.choose_profile(existing)
            return
        profile = Profile("Sample deck")
        main, second = Page("Studio"), Page("Web")
        profile.pages = [main, second]
        main.keys = {
            "0,0": Binding("play", "Play / pause"), "1,0": Binding("prev_track", "Previous"),
            "2,0": Binding("next_track", "Next track"), "3,0": Binding("mute", "Mute"),
            "0,1": Binding("file", "Home folder", "~"),
            "1,1": Binding("url", "Elgato SDK", "https://docs.elgato.com/streamdeck/sdk/"),
            "2,1": Binding("page", "Web links", second.id)
        }
        main.dials = {
            "0:press": Binding("mute", "Mute"), "0:cw": Binding("volume", "Volume"),
            "0:ccw": Binding("volume", "Volume"),
            "1:cw": Binding("brightness", "Brightness"), "1:ccw": Binding("brightness", "Brightness"),
            "2:press": Binding("play", "Play / pause"), "3:press": Binding("page", "Web", second.id),
        }
        second.keys = {"0,0": Binding("page", "Studio", main.id),
                       "1,0": Binding("url", "Elgato", "https://www.elgato.com/"),
                       "2,0": Binding("url", "Wikipedia", "https://www.wikipedia.org/")}
        before = self.workspace.snapshot()
        self.workspace.profiles.append(profile)
        self.workspace.profile_id = profile.id
        self.commit_edit("load sample profile", before)

    @staticmethod
    def track_locked_input(view, group, index, mode, value):
        if mode == "press":
            address = group, index
            if value:
                view.locked_presses.add(address)
            else:
                view.locked_presses.discard(address)

    def log_deck_input(self, view, group, index, mode, value):
        layout = view.hardware.layout
        if group == "touch":
            message = f"Touch strip · {str(index).lower()}"
        elif group == "touch_point":
            message = f"{'Left' if index == 0 else 'Right'} Touch Point · {'down' if value else 'up'}"
        elif mode == "turn":
            message = f"Dial {index + 1} · {value:+d}"
        else:
            name = f"Dial {index + 1}"
            if group == "keys":
                row, col = divmod(index, layout.columns)
                name = layout.pedal_label(col, row) or f"Key {index + 1}"
            message = f"{name} · {'down' if value else 'up'}"
        self.flash(f"{layout.name} · {message}" if self.workspace.multi_deck else message)

    def on_hardware(self, group, index, mode, value, *, device=None):
        view = device or self.deck_view
        hardware = view.hardware
        physical_address = group, index
        if self.input_paused:
            self.track_locked_input(view, group, index, mode, value)
            return
        if self.usb_input_test is view:
            self.track_locked_input(view, group, index, mode, value)
            self.log_deck_input(view, group, index, mode, value)
            return
        if physical_address in view.locked_presses:
            if mode == "press" and not value:
                view.locked_presses.discard(physical_address)
            return
        if self.device_selection_source is not None and not self.workspace.multi_deck:
            return
        if self.checking_device(view):
            check = self.device_check
            phase = check.phase
            check.capture(hardware.session, group, index, mode, value)
            if phase != check.phase and check.phase == "restore":
                hardware.invalidate_outputs()
                self.sync_deck_controls()
            else:
                self.update_device_check()
            return
        held = view.countdown_presses.pop(physical_address, None) if mode == "press" and not value else None
        if mode == "press" and view.wake_release == (group, index):
            if not value:
                view.wake_release = None
            return
        activity = index in {"SHORT", "LONG", "DRAG"} if group == "touch" else bool(value)
        if hardware.sleeping:
            if activity:
                if mode == "press":
                    view.wake_release = (group, index)
                self.set_deck_sleep(False, device=view)
                return
            if mode != "press":
                return
        elif activity or mode == "press":
            self.arm_deck_idle(view)
        if isinstance(self.focus_watcher, X11Focus):
            self.focus_watcher.poll()
        if self.monitor_input:
            self.log_deck_input(view, group, index, mode, value)
        if group == "touch_point":
            if value:
                self.activate_touch_point(index, device=view)
            return
        if group == "touch":
            if index in {"SHORT", "LONG"} and hardware.layout.dials:
                profile, page = self.deck_position(view)
                width, height = hardware.deck.touchscreen_image_format()["size"]
                section = width / hardware.layout.dials
                x = max(0, min(width - 1, value["x"]))
                dial = int(x / section)
                page = self.deck_controls(view, profile, page)
                offset = x - dial * section
                stack = page.dial_stacks.get(str(dial))
                if stack and stack.wheel:
                    self.tap_action_wheel(dial, stack, offset / section, hold=index == "LONG", device=view)
                    return
                canvas_width, canvas_height = DIAL_LAYOUT_SIZE
                position = (int(offset * canvas_width / section),
                            max(0, min(canvas_height - 1, int(value["y"] * canvas_height / height))))
                self.tap_dial_strip(dial, position, page.dial_binding(dial, "press"),
                                    hold=index == "LONG", device=view)
            elif index == "DRAG" and abs(value["x"] - value["x_out"]) > 70:
                step = 1 if value["x_out"] < value["x"] else -1
                if hardware.layout.dials:
                    width, _ = hardware.deck.touchscreen_image_format()["size"]
                    start = int(value["x"] * hardware.layout.dials / width)
                    if dials := self.paged_inline_dials(view, start):
                        self.page_inline_dials(view, dials, dials.position + step)
                        return
                self.navigate("next" if step > 0 else "previous", deck=True, device=view)
            return
        self.route_control(group, index, mode, value, held, device=view)

    def page_infobar(self, profile, page, now=None, *, device=None):
        view = device or self.deck_view
        binding = profile.infobar_source(page).infobar
        back_at_root = (view.mixer is not None and profile is view.mixer.profile
                        or profile is self.plugin_profile(view))
        reading = read_infobar(profile, page, back_at_root=back_at_root,
                               now=now, frame=self.plugins.feedback_frame(
                                   "infobar", INFOBAR_ADDRESS, binding, view=view.sdk_id))
        if binding and binding.kind == "plugin" and not self.plugins.supports("infobar", binding.value):
            return replace(reading, caption="Neo plugin action unavailable")
        return reading

    def deck_infobar(self, now=None, *, device=None):
        view = device or self.deck_view
        return self.page_infobar(*self.deck_position(view), now, device=view)

    def activate_touch_point(self, index, *, device=None):
        if self.input_paused or self.checking_device(device or self.deck_view):
            return
        layout = self.deck_layout(device or self.deck_view)
        if not layout.infobar or index not in (0, 1):
            return
        reading = self.deck_infobar(device=device)
        if direction := (reading.left, reading.right)[index]:
            self.navigate(direction, deck=True, device=device)

    def on_panel_input(self, panel, group, index, mode, value):
        if (self.input_paused or not self.has_control_panel(panel) or not panel.get_visible()
                or panel.context != panel.current_context or self.checking_device(panel.view)):
            return False
        layout = panel.layout
        limit = layout.rows * layout.columns if group == "keys" else layout.dials
        if not 0 <= index < limit:
            return False
        held = panel.countdown_presses.pop((group, index), None) if mode == "press" and not value else None
        self.route_control(group, index, mode, value, held, panel=panel, device=panel.view)
        return True

    def dial_feedback(self, page, index, *, device=None, hardware=False):
        rack = device.mixer if device else None
        if device is not None and (media_strip := self.media_strip_for(device, index)) is not None:
            binding = media_strip.binding
            title, artist, artwork = self.media.track(binding)
            track = self.media.track_identity(binding)
            identity, target = media_strip.scrub or (None, 0)
            scrubbing = bool(identity and identity == track)
            progress = self.media.progress(binding, preview=target if scrubbing else None)
            count = len(media_strip.slots) or self.deck_layout(device).dials
            offset = media_strip.slots.index(index) if media_strip.slots else index
            options = binding.settings
            frame = media_strip.strip.segment(count, offset, title if options.get("media_title") is not False else "",
                                              artist if options.get("media_artist") is not False else "",
                                              self.media_artwork.cover(artwork), progress, scrubbing=scrubbing,
                                              identity=track, labels=media_strip.labels(self.media),
                                              scrolling=options.get("media_scroll") is not False)
            if media_strip.strip.scrolling:
                self.animate_strips()
            return frame
        binding = page.dial_binding(index, "press")
        room = device.room_dials if device else None
        if room is not None and index in room.slots:
            title, detail = "", ""
            if binding is not None:
                name, detail = self.home_assistant.state_text(binding.value)
                title = binding.title if binding.title and binding.title != binding.value else name
            elif room.status:
                detail = room.status
            return room_segment(room.slots.index(index), len(room.slots), room.position, room.pages,
                                room.room or "Home Assistant", title, detail)
        mixer = device.mixer_dials if device else None
        if mixer is not None and index in mixer.slots:
            reading = audio_reading(binding, self.audio_monitor.readings)
            physical_index = mixer.slots.index(index)
            return mixer_segment(physical_index, len(mixer.slots), mixer.position, mixer.pages,
                                 audio_title(binding) if reading else "", reading)
        if isinstance(rack, ApplicationMixer):
            pages = rack.profile.pages
            if binding is not None or len(pages) > 1:
                reading = audio_reading(binding, self.audio_monitor.readings)
                return mixer_segment(index, self.deck_layout(device).dials, pages.index(rack.profile.page),
                                     len(pages), audio_title(binding) if reading else "", reading)
        if binding and binding.kind in ENTITY_STATE_ACTIONS:
            name, detail = self.home_assistant.state_text(binding.value)
            return status_segment(binding.title or name, detail)
        sessions = device.claude_dials if device else None
        pager = (sessions.slots.index(index), len(sessions.slots), sessions.position, sessions.pages) if (
            sessions is not None and index in sessions.slots) else ()
        if session := self.claude_binding_session(binding):
            if session.status is ClaudeStatus.WAITING:
                self.animate_strips()
            return self.claude_strip.segment(session, pager=pager)
        if pager:
            empty = pager[0] == 0 and not sessions.entries
            return claude_segment("Claude Code" if empty else "", "No running sessions" if empty else "",
                                  None, None, pager)
        return self.plugins.feedback_frame("dials", f"{index}:press", page.dial_binding(index, "press"),
                                           view=device.sdk_id if device else None, hardware=hardware)

    def claude_binding_session(self, binding):
        if binding and binding.kind in CLAUDE_SESSION_ACTIONS:
            return self.claude_sessions.select(binding.value, waiting=binding.kind == "claude_continue",
                                               slot=binding.settings.get("claude_slot"),
                                               running_only=binding.settings.get("claude_running_only") is True)

    def waiting_claude_dial(self, profile, page, index):
        source = profile.dial_source(page, index)
        session = self.claude_binding_session(source.dial_binding(index, "press"))
        return session is not None and session.status is ClaudeStatus.WAITING

    def strip_needs_animation(self, view, dials):
        if not dials:
            return False
        if any(strip.strip.scrolling for strip in self.media_strips(view)):
            return True
        profile, page = self.deck_position(view)
        source = self.deck_controls(view, profile, page)
        return any((session := self.claude_binding_session(source.dial_binding(index, "press"))) is not None
                   and session.status is ClaudeStatus.WAITING for index in range(dials))

    def animate_strips(self):
        if self.strip_animation_source is None and not (self.app.exiting or self.input_paused):
            self.strip_animation_source = GLib.timeout_add(MARQUEE_INTERVAL_MS, self.tick_strip_animation)

    def tick_strip_animation(self):
        if self.app.exiting or self.input_paused:
            self.strip_animation_source = None
            return GLib.SOURCE_REMOVE
        views = tuple(view for view in self.active_deck_views() if view.hardware.deck and not view.hardware.sleeping
                      and self.strip_needs_animation(view, view.hardware.layout.dials))
        panels = tuple(panel for panel in self.control_panels() if panel.get_visible()
                       and self.strip_needs_animation(panel.view, panel.layout.dials))
        editor = ()
        if self.get_visible() and self.views.get_visible_child_name() == "deck":
            editor = tuple(index for index in self.editor_dial_feedback
                           if self.waiting_claude_dial(self.profile, self.page, index))
        if not (views or panels or editor):
            self.strip_animation_source = None
            return GLib.SOURCE_REMOVE
        for view in views:
            self.sync_usb_view(view)
        for panel in panels:
            panel.queue_sync()
        if editor:
            self.refresh_dial_feedback(only=editor)
        return GLib.SOURCE_CONTINUE

    def scrub_media(self, view, index, strip, binding, ticks, *, panel=None):
        identity = self.media.track_identity(binding)
        bounds = self.media.position_and_length(binding)
        if identity is None or bounds is None or not self.media.can_preview_seek(binding):
            self.trigger(binding, ticks, deck=True, device=view, panel=panel)
            return
        position, length = bounds
        previous_identity, previous_target = strip.scrub or (None, 0)
        strip.cancel_scrub()
        start = previous_target if previous_identity == identity else position
        target = max(0, min(length, start + ticks * media_step(binding.kind, binding.value) * 1_000_000))
        strip.scrub = identity, target

        def finish():
            strip.scrub_timer = None
            self.finish_media_scrub(view, index, strip, binding, panel=panel)
            return GLib.SOURCE_REMOVE

        strip.scrub_timer = GLib.timeout_add(300, finish)
        self.schedule_sync()

    def finish_media_scrub(self, view, index, strip, binding, *, panel=None):
        if strip.scrub is None:
            return False
        identity, target = strip.scrub
        strip.cancel_scrub()
        if (not self.app.exiting and not self.input_paused and self.media_strip_for(view, index) is strip
                and self.view_by_sdk_id(view.sdk_id) is view and not view.hardware.sleeping
                and (panel is None or self.has_control_panel(panel) and panel.get_visible())
                and identity == self.media.track_identity(binding)):
            try:
                request = self.media.seek(binding, identity, target)
            except ValueError as error:
                self.flash(str(error), True)
            else:
                request.callback = lambda error: self.report_playback(Binding("media_seek", settings=binding.settings), error)
        self.schedule_sync()
        return True

    def deck_dial_binding(self, index, mode, *, device=None):
        view = device or self.deck_view
        profile, page = self.deck_position(view)
        return self.deck_controls(view, profile, page).dial_binding(index, mode)

    def panel_dial_touch(self, panel, index, position, *, hold):
        if self.input_paused or not self.has_control_panel(panel) or self.checking_device(panel.view):
            return
        if not panel.get_visible() or panel.context != panel.current_context:
            return
        view = panel.view
        profile, page = self.deck_position(view)
        source = self.deck_controls(view, profile, page)
        binding = source.dial_binding(index, "press")
        if (binding is not None and binding.kind in {"media_now_playing", *ENTITY_STATE_ACTIONS, *CLAUDE_SESSION_ACTIONS}
                or self.media_strip_for(view, index) is not None
                or view.mixer_dials is not None and index in view.mixer_dials.slots
                or view.room_dials is not None and index in view.room_dials.slots
                or view.claude_dials is not None and index in view.claude_dials.slots
                or source.dial_strip_action(index) is not None or self.plugins.is_active_encoder(
                    f"{index}:press", binding, view=view.sdk_id)):
            self.tap_dial_strip(index, position, binding, hold=hold, panel=panel, device=view)

    def tap_dial_strip(self, index, position, binding, *, hold, device, panel=None):
        width, _ = DIAL_LAYOUT_SIZE
        if position[1] >= 88 and (dials := self.paged_inline_dials(device, index)):
            if not hold:
                offset = dials.slots.index(index) * width + position[0]
                page = min(dials.pages - 1, offset * dials.pages // (width * len(dials.slots)))
                self.page_inline_dials(device, dials, page)
                return
            if dials is device.room_dials:
                return
        if self.plugin_dial_touch(index, position, hold=hold, panel=panel, device=device) or not binding:
            return
        if not hold:
            if (binding.kind == "media_restart" and (strip := self.media_strip_for(device, index)) is not None
                    and self.finish_media_scrub(device, index, strip, binding, panel=panel)):
                return
            self.trigger(binding, 1, ("dials", f"{index}:press"), deck=True, panel=panel, device=device)
        elif binding.kind == "countdown":
            self.reset_countdown(binding)
            if panel and (dismiss := panel.after_action(binding)):
                dismiss()
        elif binding.settings.get("mixer_hold_solo") is True and binding.kind == "audio_app":
            self.toggle_audio_solo(binding, device)
        elif binding.kind == "ha_toggle" and binding.settings.get("ha_hold_full") is True:
            self.trigger(replace(binding, kind="ha_brightness", settings={"ha_brightness_pct": 100}),
                         1, ("dials", f"{index}:press"), deck=True, panel=panel, device=device)

    def toggle_audio_solo(self, binding, view):
        mixer = view.mixer_dials.mixer if view.mixer_dials is not None else view.mixer
        if not isinstance(mixer, ApplicationMixer):
            return
        try:
            request = self.audio_devices.solo(binding.settings.get("audio_target"), owner=mixer)
            request.callback = self.audio_solo_finished
        except ValueError as error:
            self.flash(str(error), True)

    def audio_solo_finished(self, error):
        self.flash(error or ("Application soloed" if self.audio_devices.solo_target else "Playback mute states restored"),
                   bool(error))
        self.refresh_audio_feedback()

    def audio_solo_streams_changed(self, error):
        if error or not self.audio_devices.solo_target:
            self.flash(error or "Solo ended · playback mute states restored", bool(error))
            self.sync_deck_controls()

    def plugin_dial_touch(self, index, position, *, hold, device=None, panel=None):
        address = f"{index}:press"
        view = device.sdk_id if device else None
        if not hold and self.plugins.tap("dials", address, view=view, source=panel, keypad_only=True):
            return True
        return self.plugins.event("dials", address, "touchTap", tapPos=list(position), hold=hold,
                                  view=view, source=panel)

    @staticmethod
    def paged_inline_dials(view, index):
        return next((dials for dials in (view.mixer_dials, view.room_dials, view.claude_dials)
                     if dials is not None and index in dials.slots and dials.pages > 1), None)

    def clear_inline_dial_presses(self, view):
        view.clear_presses()
        if panel := self.panel_for_view(view):
            panel.cancel_inputs()

    def page_inline_dials(self, view, dials, position):
        if dials.choose_page(position):
            self.clear_inline_dial_presses(view)
            self.sync_deck_controls()

    def route_control(self, group, index, mode, value, held, *, panel=None, device=None):
        view = device or self.deck_view
        profile, page = self.deck_position(view)
        sdk_id = view.sdk_id
        if group == "dials":
            page = self.deck_controls(view, profile, page)
            stack = page.dial_stacks.get(str(index))
            if mode == "layer":
                if stack and stack.routed:
                    view.dial_route_presses.pop(index, None)
                    self.activate_dial_layer(stack, (stack.selected + 1) % len(stack.layers))
                return
        if group == "keys":
            layout = view.hardware.layout if panel is None else panel.layout
            address = layout.key_address_at(index)
            if self.plugins.event(group, address, "keyDown" if value else "keyUp", source=panel, view=sdk_id):
                return
            binding = profile.key_binding(page, address)
            gestures = view.key_gestures if panel is None else panel.gestures
            available = self.deck_input_guard(view) if panel is None else panel.get_visible
            if value and binding and binding.kind in SYSTEM_HOLD_ACTIONS:
                source_available = available
                action_kind = binding.kind

                def available():
                    if (self.app.exiting or self.input_paused or self.checking_device(view)
                            or (source_available is not None and not source_available())):
                        return False
                    active_profile, active_page = self.deck_position(view)
                    return (active_profile is profile and active_page is page
                            and binding.kind == action_kind
                            and active_profile.key_binding(active_page, address) is binding)

            if gestures.event(address, binding, bool(value), available=available):
                return
        elif stack and stack.wheel:
            address = f"{index}:press"
            if mode == "turn":
                self.activate_dial_layer(stack, stack.wheel_target(value))
                return
            if self.plugins.event("dials", address, "keyDown" if value else "keyUp", source=panel, view=sdk_id):
                return
            binding = stack.active.get("press")
        elif mode == "turn":
            turn = "cw" if value > 0 else "ccw"
            address = f"{index}:{turn}"
            binding = page.dial_binding(index, turn)
            held_dial = index in (view.hardware.held_dials if panel is None else panel.held_dials)
            if binding is None or binding.kind == "empty":
                address = f"{index}:press"
                rotation = {"ticks": value}
                if panel is None or held_dial:
                    rotation["pressed"] = held_dial
                if self.plugins.event(group, address, "dialRotate", source=panel, view=sdk_id, **rotation):
                    return
                binding = page.dial_binding(index, "press")
                if binding is None or binding.kind != "clock":
                    return
            elif binding.kind == "plugin":
                if not self.plugins.tap(group, address, view=sdk_id, source=panel, count=abs(value), keypad_only=True):
                    self.flash("Install a compatible keypad plugin to run this dial turn", True)
                return
            if (binding.kind == "media_seek" and (strip := self.media_strip_for(view, index)) is not None
                    and player_preference(binding.settings) == player_preference(strip.binding.settings)):
                self.scrub_media(view, index, strip, binding, value, panel=panel)
                return
            if binding.kind == "scroll" and held_dial:
                held_direction = binding.settings.get("wheel_held_direction")
                if isinstance(held_direction, str) and held_direction:
                    binding = replace(binding, value=held_direction)
            if is_elgato_brightness_turn(binding):
                brightness = self.deck_brightness(view)
                if held_dial:
                    brightness += value
                else:
                    # Round toward the next detent in the direction of rotation.
                    step = 5
                    if value < 0:
                        brightness += step - 1
                    brightness = (brightness // step + value) * step
                binding = replace(binding, kind="set_brightness", value=str(max(0, min(100, brightness))))
        else:
            address = f"{index}:press"
            if stack:
                if stack.routed:
                    self.routed_dial_press(view, stack, index, value, panel)
                elif value:
                    self.activate_dial_layer(stack, (stack.selected + 1) % len(stack.layers))
                return
            if self.plugins.event(group, address, "dialDown" if value else "dialUp", source=panel, view=sdk_id):
                return
            binding = page.dial_binding(index, "press")
        dial_hold = group == "dials" and has_native_dial_hold(binding)
        if mode == "press" and binding and (binding.kind == "countdown" or dial_hold):
            now = self.countdowns.clock()
            if value:
                presses = view.countdown_presses if panel is None else panel.countdown_presses
                presses.setdefault((group, index), (binding, now))
            elif held and held[0] is binding:
                if now - held[1] >= HOLD_MS / 1000:
                    if dial_hold and binding.kind == "audio_app":
                        self.toggle_audio_solo(binding, view)
                    elif dial_hold:
                        self.trigger(replace(binding, kind="ha_brightness", settings={"ha_brightness_pct": 100}),
                                     1, (group, address), deck=True, panel=panel, device=view)
                        return
                    else:
                        self.reset_countdown(binding)
                    if panel and (dismiss := panel.after_action(binding)):
                        dismiss()
                else:
                    self.trigger(binding, 1, (group, address), deck=True, panel=panel, device=view)
            return
        if mode == "press" and not value:
            return
        if binding:
            if (group == "dials" and mode == "press" and binding.kind == "media_restart"
                    and (strip := self.media_strip_for(view, index)) is not None
                    and self.finish_media_scrub(view, index, strip, binding, panel=panel)):
                return
            self.trigger(binding, value if mode == "turn" else 1, (group, address), deck=True, panel=panel, device=view)

    def routed_dial_press(self, view, stack, index, down, panel):
        if panel is None:
            now = self.countdowns.clock()
            if down:
                view.dial_route_presses.setdefault(index, (stack, stack.selected, now))
                return
            press = view.dial_route_presses.pop(index, None)
            if press is None or press[0] is not stack or press[1] != stack.selected:
                return
            if now - press[2] >= ROUTED_DIAL_HOLD_SECONDS:
                self.activate_dial_layer(stack, (stack.selected + 1) % len(stack.layers))
                return
        elif not down:
            return
        address = f"{index}:press"
        if (not self.plugins.tap("dials", address, view=view.sdk_id, source=panel)
                and (binding := stack.active.get("press"))):
            self.trigger(binding, 1, ("dials", address), deck=True, panel=panel, device=view)

    def tap_action_wheel(self, dial, stack, position, *, hold=False, device=None):
        if len(stack.layers) > 1:
            if position < WHEEL_SIDE_FRACTION:
                if not hold:
                    self.activate_dial_layer(stack, (stack.selected - 1) % len(stack.layers))
                return
            if position >= 1 - WHEEL_SIDE_FRACTION:
                if not hold:
                    self.activate_dial_layer(stack, (stack.selected + 1) % len(stack.layers))
                return
        address = f"{dial}:press"
        if hold:
            binding = stack.active.get("press")
            if binding and binding.kind == "countdown":
                self.reset_countdown(binding)
            return
        if (not self.plugins.tap("dials", address, view=device.sdk_id if device else None)
                and (binding := stack.active.get("press"))):
            self.trigger(binding, 1, ("dials", address), deck=True, device=device)

    def set_deck_sleep(self, sleeping, *, device=None):
        view = device or self.deck_view
        if (not view.hardware.has_display or view.hardware.sleeping == sleeping
                or sleeping and self.checking_device(view) or not sleeping and self.session_locked):
            return
        view.hardware.sleeping = sleeping
        self.stop_screensaver(view)
        if sleeping:
            view.folder_return.cancel()
            self.plugins.cancel_pending_input(view=view.sdk_id)
        self.arm_deck_idle(view)
        if view is self.deck_view:
            self.wake_button.set_visible(sleeping and not self.session_locked)
        view.key_gestures.cancel()
        view.clear_presses()
        self.update_visible_monitors()
        self.schedule_sync()
        self.flash("Deck asleep" if sleeping else "Deck awake")

    def change_deck_idle(self, picker, _):
        selected = picker.get_selected()
        if selected >= len(DECK_IDLE_MINUTES):
            return
        self.workspace.deck_idle_minutes = DECK_IDLE_MINUTES[selected]
        self.save()
        for view in self.active_deck_views():
            self.arm_deck_idle(view)

    def arm_deck_idle(self, view=None):
        view = view or self.deck_view
        if view.deck_idle_source is not None:
            GLib.source_remove(view.deck_idle_source)
            view.deck_idle_source = None
        session = view.hardware.session
        minutes = self.workspace.deck_idle_minutes
        if (minutes and view.hardware.has_display and not self.input_paused
                and self.usb_input_test is not view and not self.checking_device(view) and not view.hardware.sleeping
                and view.hardware.owns_input(session)):
            view.deck_idle_source = GLib.timeout_add_seconds(minutes * 60, self.sleep_idle_deck, view, session)

    def sleep_idle_deck(self, view, session):
        view.deck_idle_source = None
        if (self.device_selection_source is None or self.workspace.multi_deck) and view.hardware.owns_input(session):
            self.set_deck_sleep(True, device=view)
        return GLib.SOURCE_REMOVE

    def restore_sleeping_deck(self, view=None):
        view = view or self.deck_view
        if self.session_locked or not view.hardware.sleeping or not view.hardware.owns_input(view.hardware.session):
            return
        view.hardware.sleeping = False
        self.stop_screensaver(view)
        self.sync_usb_view(view)

    def stop_screensaver(self, view):
        if view.screensaver_source is not None:
            GLib.source_remove(view.screensaver_source)
            view.screensaver_source = None
        view.screensaver_since = None

    def sync_screensaver(self, view):
        settings = self.workspace.screensaver
        brightness = min(self.deck_brightness(view), settings.brightness)
        frame, delay = None, None
        if self.saver_artwork is not None and brightness:
            now = GLib.get_monotonic_time()
            if view.screensaver_since is None:
                view.screensaver_since = now
            frame, delay = self.saver_artwork.sample((now - view.screensaver_since) // 1000)
        view.hardware.sync_idle(frame, brightness, settings.fit)
        if delay is None:
            self.stop_screensaver(view)
        elif view.screensaver_source is None:
            view.screensaver_source = GLib.timeout_add(delay, self.screensaver_tick, view, view.hardware.session)

    def screensaver_tick(self, view, session):
        view.screensaver_source = None
        if view.hardware.owns_input(session) and view.hardware.sleeping:
            self.sync_usb_view(view)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def folder_position(view, profile, page):
        return (id(profile), id(page), page.parent, page.folder_exit_ms, view.hardware.session)

    def folder_action_started(self, view, binding, panel):
        profile, page = self.deck_position(view)
        if not page.parent or not can_exit_folder(binding.kind):
            return None
        position = self.folder_position(view, profile, page)
        view.folder_return.visit(position)
        delay = page.folder_exit_ms if binding.folder_exit_ms is None else binding.folder_exit_ms
        transport = view.hardware
        session = transport.session

        def available():
            return (not self.app.exiting and not transport.sleeping
                    and (self.view_by_sdk_id(view.sdk_id) is view if view.panel_id else view in self.active_deck_views())
                    and (session is None or transport.owns_input(session))
                    and (panel is None or (self.has_control_panel(panel) and view is panel.view
                                           and (panel.get_visible() or panel.automatically_hidden)))
                    and self.folder_position(view, *self.deck_position(view)) == position)

        return view.folder_return.after_action(delay, available, lambda: self.finish_folder_return(view))

    def finish_folder_return(self, view):
        if not self.plugins.has_pressed_actions(view.sdk_id):
            self.navigate("back", deck=True, device=view)

    def plugin_action_used(self, sdk_id, binding, panel):
        view = self.view_by_sdk_id(sdk_id)
        if view is not None and (complete := self.folder_action_started(view, binding, panel)):
            complete()
        if panel and (dismiss := panel.after_action(binding)):
            dismiss()

    def gesture_plugin(self, address, index, action, event, *, device=None, panel=None, notify=True):
        view = (device or self.deck_view).sdk_id
        slot = f"{address}:{index}"
        options = {"view": view, "source": panel, "notify": notify, "completion_binding": action}
        if event == "tap":
            handled = self.plugins.tap("gestures", slot, **options)
        else:
            handled = self.plugins.event("gestures", slot, event, **options)
        if not handled and event != "keyUp":
            self.flash("Install a compatible keypad plugin to run this gesture", True)

    def test_action(self, group, address, binding):
        if binding.kind == "plugin":
            if self.page is not self.deck_page:
                self.flash("The plugin action is available while its page is on the deck", True)
                return
            if group == "dials" and self.editor_dial_source().dial_binding(self.dial_index, self.dial_mode) is not binding:
                self.flash("Activate this dial layer to run its plugin action", True)
                return
            if not self.plugins.tap(group, address, notify=False):
                self.flash("This plugin action cannot run on the selected control", True)
        else:
            self.trigger(binding, -1 if group == "dials" and address.endswith(":ccw") else 1,
                         (group, address))

    @staticmethod
    def folder_parent(profile, folder, view):
        if folder.parent != PINNED_PARENT:
            return folder.parent
        origin = view.pinned_folder_origins.get((profile.id, folder.id))
        if origin and any(page.id == origin for page in profile.pages):
            return origin
        return next((page.id for page in profile.pages if not page.parent), "")

    def remember_folder_origin(self, profile, folder, source, view):
        pages = {page.id: page for page in profile.pages}
        ancestor = source
        visited = set()
        while ancestor is not None and ancestor.id not in visited:
            if ancestor is folder:
                return
            visited.add(ancestor.id)
            ancestor = pages.get(self.folder_parent(profile, ancestor, view))
        view.pinned_folder_origins[profile.id, folder.id] = source.id

    def navigate(self, kind, value="", *, deck=False, device=None):
        view = device or self.deck_view
        if deck and view.mixer is not None and kind == "back":
            self.set_application_mixer(False, device=view)
            return
        profile, current = self.deck_position(view) if deck else (self.profile, self.page)
        active = self.plugin_profile(view)
        pages = profile.pages
        target = value
        history = view.page_history.setdefault(profile.id, [])
        if kind == "page_history":
            valid = {page.id for page in pages}
            while history:
                target = history.pop()
                if target != current.id and target in valid:
                    break
            else:
                self.flash("No previous page in this profile")
                return
        elif kind == "page_home":
            target = next((page.id for page in pages if not page.parent), current.id)
        elif kind == "back":
            target = self.folder_parent(profile, current, view)
            if deck and not target and profile is active:
                self.return_from_plugin_profile(device=view)
                return
        elif kind in {"next", "previous"}:
            siblings = sibling_pages(profile, current)
            index = siblings.index(current) + (1 if kind == "next" else -1)
            if 0 <= index < len(siblings):
                target = siblings[index].id
        if page := next((p for p in pages if p.id == target), None):
            if page is current:
                return
            if kind != "page_history" and view.mixer is None:
                history.append(current.id)
                del history[:-32]
            if kind == "page" and page.parent == PINNED_PARENT:
                self.remember_folder_origin(profile, page, current, view)
            elif kind in {"next", "previous"} and page.parent == PINNED_PARENT:
                origin = self.folder_parent(profile, current, view)
                if source := next((item for item in pages if item.id == origin), None):
                    self.remember_folder_origin(profile, page, source, view)
            if deck and view.mixer is not None:
                profile.page_id = page.id
                view.key_gestures.cancel()
                self.sync_deck_controls()
            elif deck and (active is not None or view.linked_profile_id):
                positions = view.sdk_pages if profile is active else view.linked_pages
                positions[profile.id] = page.id
                view.key_gestures.cancel()
                view.clear_presses()
                if panel := self.panel_for_view(view):
                    panel.cancel_inputs()
                self.refresh_deck()
                if self.refresh_binding_controls is not None:
                    self.refresh_binding_controls()
            elif not deck or view is self.deck_view:
                self.choose_page(page)
            elif view.panel_id:
                self.workspace.virtual_panels[view.panel_id].page_id = page.id
                if panel := self.panel_for_view(view):
                    panel.cancel_inputs()
                self.save()
                self.sync_deck_controls()
            else:
                identity = view.sdk_id
                self.workspace.deck_assignments[identity] = replace(
                    self.workspace.deck_assignments[identity], profile_id=profile.id, page_id=page.id)
                view.key_gestures.cancel()
                view.clear_presses()
                self.save()
                self.sync_deck_controls()
        elif kind == "page":
            raise ValueError("The destination page is unavailable. Edit the action to choose a page.")

    def trigger(self, binding, direction, location=None, *, deck=False, panel=None, device=None):
        if self.input_paused:
            return
        view = (device or self.deck_view) if deck else None
        profile, page = self.deck_position(view) if view else (self.profile, self.page)
        key = (view, profile.id, page.id, location or self.selection)
        return_to_parent = None
        if view and key not in self.sequences.active:
            return_to_parent = self.folder_action_started(view, binding, panel)
        dismiss = panel.after_action(binding) if panel else None

        def after_action():
            if return_to_parent:
                return_to_parent()
            if dismiss:
                dismiss()

        if binding.kind in {"sequence", "sequence_switch", "random_action"}:
            available = panel.get_visible if panel is not None else (self.deck_input_guard(view) if view else None)
            run_binding = binding
            completed = None
            if binding.kind == "sequence_switch":
                state = switch_next(binding)
                run_binding = binding.steps[state]
                if not run_binding.title:
                    run_binding = replace(run_binding, title=f"Sequence {state + 1}")

                def completed():
                    self.update_switch_state(binding, "sequence_next", 1 - state)
            elif binding.kind == "random_action" and binding.steps and key not in self.sequences.active:
                index = random_action_index(binding)
                run_binding = replace(binding, title=binding.title or ACTIONS[binding.kind][0],
                                      steps=[binding.steps[index]])
                if binding.settings.get("avoid_repeat") is True:
                    def completed():
                        if self.has_binding(binding):
                            binding.settings["random_last"] = index
                            self.save()
            def after_sequence():
                if completed:
                    completed()
                after_action()

            self.sequences.start(key, run_binding, direction, deck=deck, available=available,
                                 on_complete=after_sequence if completed or return_to_parent or dismiss else None,
                                 panel=panel, device=view)
            return
        completion = after_action if return_to_parent or dismiss else None
        turn_group = ((*key[:-1], location[1].partition(":")[0])
                      if deck and completion is None and location and location[0] == "dials"
                      and location[1].endswith((":cw", ":ccw")) else None)
        try:
            wait = ((completion is not None and (
                binding.kind in TEXT_ACTIONS | {"hotkey", KEY_MACRO, "window_layout", "scroll", "close_app",
                                                *MEDIA_PLAYER_ACTIONS, *HA_CONTROL_ACTIONS, *CLAUDE_DEFERRED_ACTIONS}
                or binding.kind == "app" and focus_existing_window(binding.settings)))
                or (dismiss is not None and binding.kind in (*MIXER_ACTIONS, *OBS_ACTIONS, TIPEEE_TRIGGER,
                                                             *TWITCH_CHAT_ACTIONS, X_PUBLISH, "sound")))
            delivery = self.dispatch_action(binding, direction, deck=deck, slot=key, panel=panel, device=view,
                                            wait=wait, after_shortcut=completion, wait_for_sound_end=False,
                                            turn_group=turn_group)
        except (OSError, ValueError, GLib.Error) as error:
            self.flash(str(error), True)
            return
        if completion is None or binding.kind == "hotkey_switch":
            return
        if wait and delivery is not None:
            if binding.kind in (*OBS_ACTIONS, TIPEEE_TRIGGER, *TWITCH_CHAT_ACTIONS, X_PUBLISH, *HA_CONTROL_ACTIONS):
                report = delivery.callback

                def delivered(data, error):
                    report(data, error)
                    if error is None:
                        completion()

                delivery.callback = delivered
            elif isinstance(delivery, Gio.Subprocess):
                def process_finished(process, result):
                    self.action_finished(process, result, binding.title or ACTIONS[binding.kind][0])
                    if process.get_successful():
                        completion()

                delivery.wait_async(None, process_finished)
            else:
                delivery.callback = lambda error: self.complete_action_delivery(binding, error, completion)
        else:
            completion()

    def complete_action_delivery(self, binding, error, complete):
        kind = binding.kind
        if kind == "hotkey":
            self.shortcut_finished(error)
        elif kind == KEY_MACRO:
            self.macro_finished(error)
        elif kind == "window_layout":
            self.window_placed(error)
        elif kind == "close_app":
            self.window_closed(error)
        elif kind == "app":
            self.flash(error or "Application requested", error is not None)
        elif kind == "scroll":
            self.scroll_finished(error)
        elif kind in MIXER_ACTIONS:
            name = binding.title or ACTIONS[kind][0]
            self.flash(error or f"{name} applied", error is not None)
        elif kind in MEDIA_PLAYER_ACTIONS:
            self.report_playback(binding, error)
        elif kind in CLAUDE_DEFERRED_ACTIONS:
            if error:
                self.flash(error, True)
        elif kind == "sound":
            self.flash(error or "Sound started", error is not None)
        else:
            message = "Text typed" if kind == "type_text" else "Text pasted"
            self.flash(error or message, error is not None)
        if error is None:
            complete()

    def deck_input_guard(self, device=None):
        view = device or self.deck_view
        transport = view.hardware
        session = transport.session
        epoch = transport.input_epoch
        if session is not None:
            return lambda: (not self.input_paused and (self.device_selection_source is None or self.workspace.multi_deck)
                            and self.usb_input_test is not view and transport.input_epoch is epoch
                            and transport.owns_input(session))
        return None

    def show_tutorial(self, topic, panel):
        lesson = TUTORIALS.get(topic)
        if lesson is None:
            raise ValueError("Choose an available help topic")
        title, instructions = lesson
        if self.tutorial_window is None:
            self.tutorial_window = Gtk.Window(application=self.app, default_width=440, resizable=False,
                                              hide_on_close=True, css_classes=["streamlux"])
        window = self.tutorial_window
        window.set_title(f"Streamlux Help · {title}")
        parent = self if self.get_visible() else None
        if panel is not None and panel.get_visible():
            parent = panel
        window.set_transient_for(parent)
        content = box(True, 12)
        content.add_css_class("dialog-body")
        content.append(label(title, "section-title"))
        detail = label(instructions)
        detail.set_wrap(True)
        detail.set_max_width_chars(55)
        content.append(detail)
        if guide := ELGATO_GUIDES.get(topic):
            name, uri = guide
            link = Gtk.LinkButton(uri=uri, label=name, halign=Gtk.Align.START)
            content.append(link)
        close = button("Close", lambda _: window.close(), "quiet")
        close.set_halign(Gtk.Align.END)
        content.append(close)
        window.set_child(content)
        window.present()

    def sleep_decks(self, binding, source):
        target = sleep_target(binding.settings)
        if target is None:
            raise ValueError("Choose a local deck for this Sleep action")
        views = (source,) if not target else self.active_deck_views()
        matches = [view for view in views if view.hardware.owns_input(view.hardware.session)
                   and (target in {"", ALL_DECKS} or view.sdk_id == target)]
        if not matches:
            if target not in {"", ALL_DECKS}:
                raise ValueError("The deck selected for Sleep is offline or inactive")
            raise ValueError("Connect a Stream Deck to use Sleep deck")
        displays = [view for view in matches if view.hardware.has_display]
        if not displays:
            raise ValueError("Sleep deck requires a deck with a display")
        for view in displays:
            self.set_deck_sleep(True, device=view)

    def run_profile_switch(self, binding, source, *, sequence_key=None):
        target = switch_deck_id(binding.settings)
        if target is None:
            raise ValueError("Choose a local destination deck for the profile switch")
        view = (next((item for item in self.active_deck_views() if item.hardware.deck and item.sdk_id == target), None)
                if target else source)
        if view is None:
            raise ValueError("The destination deck is offline or inactive")
        self.require_profile_switch_available(view)
        profile = switch_profile_target(binding, self.workspace.profiles)
        if profile is None:
            raise ValueError("Choose an available destination profile")
        page_id = switch_page_id(binding, profile)
        if page_id is None:
            raise ValueError("Choose an available destination page")
        base, current = self.base_deck_position(view)
        page = next((item for item in profile.pages if item.id == page_id), current if profile is base else profile.page)

        view.sdk_profiles.clear()
        view.sdk_pages.clear()
        self.discard_mixer(view)
        view.suppressed_focus = self.focus_identity
        view.key_gestures.cancel()
        view.clear_presses()
        self.sequences.stop(deck_only=True, device=view, except_key=sequence_key)
        if panel := self.panel_for_view(view):
            panel.cancel_inputs()
            self.sequences.stop(panel=panel, except_key=sequence_key)
        if view is self.deck_view:
            self.workspace.profile_id = profile.id
            profile.page_id = page.id
        elif view.panel_id:
            config = self.workspace.virtual_panels[view.panel_id]
            config.profile_id, config.page_id = profile.id, page.id
            self.refresh_virtual_panel_controls()
        else:
            identity = view.sdk_id
            self.workspace.deck_assignments[identity] = replace(
                self.workspace.deck_assignments[identity], profile_id=profile.id, page_id=page.id)
        self.save()
        if view is self.deck_view:
            self.refresh(sequence_key=sequence_key)
        else:
            self.refresh_deck(sequence_key=sequence_key)
        self.flash(f"Switched to {profile.name} · {page.name}")

    def has_binding(self, binding):
        return any(item is binding for profile in self.workspace.profiles for item in profile.bindings())

    def update_switch_state(self, binding, setting, state):
        if not self.has_binding(binding):
            return False
        binding.settings[setting] = state
        saved = self.save()
        self.build_console()
        self.schedule_sync()
        if self.refresh_binding_controls is not None:
            self.refresh_binding_controls()
        return saved

    def run_shortcut_switch(self, binding, *, deck, panel=None, device=None, completed=None):
        guard = panel.target_focused if panel is not None else (self.deck_input_guard(device) if deck else None)
        request = (guard, completed)
        identity = id(binding)
        if (pending := self.pending_switches.get(identity)) is not None:
            if len(pending) >= 16:
                raise ValueError("Wait for the queued shortcuts to finish")
            pending.append(request)
            return
        pending = self.pending_switches[identity] = deque([request])

        def send_next():
            while pending and (available := pending[0][0]) is not None and not available():
                pending.popleft()
            if not pending or not self.has_binding(binding):
                self.pending_switches.pop(identity, None)
                return
            _, done = pending.popleft()
            state = switch_next(binding)

            def finish(error):
                if error is not None:
                    self.pending_switches.pop(identity, None)
                    self.shortcut_finished(error)
                    return
                if self.update_switch_state(binding, "shortcut_next", 1 - state):
                    self.shortcut_finished(None)
                if done is not None:
                    done()
                send_next()

            try:
                if self.text_paste.active is not None:
                    raise ValueError("Wait for the text paste to finish")
                shortcut = binding.steps[state].value
                if not shortcut:
                    raise ValueError(f"Assign shortcut {state + 1} before running this switch")
                delivery = self.keyboard.send(shortcut, 1)
            except (OSError, ValueError, GLib.Error) as error:
                finish(str(error))
                return
            if delivery is None:
                finish(None)
            else:
                delivery.callback = finish

        send_next()

    def dispatch_action(self, binding, direction, *, wait=False, deck=False, slot=None, panel=None, device=None,
                        sequence_key=None, after_shortcut=None, wait_for_sound_end=True, turn_group=None):
        view = device or self.deck_view
        if panel is not None and binding.kind in TEXT_ACTIONS | {"hotkey", "hotkey_switch", KEY_MACRO, "window_layout"}:
            panel.require_target()
        if binding.kind == "tutorial":
            self.show_tutorial(binding.value, panel)
            return None
        if binding.kind == "countdown":
            self.update_countdowns()
            prior = self.countdown_frames.get(id(binding))
            if prior and prior.status == "finished":
                self.soundboard.stop(("countdown", id(binding)))
            self.countdowns.toggle(binding)
            self.update_countdowns()
            return None
        if binding.kind == "clock":
            zones = clocks.parse_zones(binding.value)
            selected = clocks.selected_zone(binding.settings, zones)
            target = (selected + direction) % len(zones)
            if target != selected:
                binding.settings["clock_selected"] = target
                self.save()
                self.refresh_clock_widgets()
                self.schedule_sync()
            reading = clocks.clock_reading(binding)
            self.flash(f"{reading.caption} · {reading.text}")
            return None
        if binding.kind == "sleep_deck":
            self.sleep_decks(binding, view)
            return None
        if binding.kind == "audio_mixer":
            self.set_application_mixer(True, device=view, settings=binding.settings)
            return None
        if binding.kind == "audio_mixer_channel":
            raise ValueError("Assign the mixer channel directly to a dial’s press action")
        if binding.kind == "ha_room_channel":
            raise ValueError("Assign the room channel directly to a dial’s press action")
        if binding.kind == "claude_session_channel":
            raise ValueError("Assign the session channel directly to a dial’s press action")
        if binding.kind == "media_dial":
            raise ValueError("Assign the media player dial directly to a dial’s press action")
        if binding.kind == "media_rack":
            media = replace(binding, settings={**binding.settings, "media_direct": True})
            rack = NativeRack("Media controls", lambda layout: media_rack(layout, media.settings), media=media)
            self.set_application_mixer(True, device=view, rack=rack)
            return None
        if binding.kind in HA_CONTROL_ACTIONS:
            action = self.home_assistant.control(binding.kind, binding.value, binding.settings, direction)
            action.callback = self.report_home_assistant
            return action if wait else None
        if binding.kind == "ha_room":
            if deck and view.room_dials is not None:
                validate_entity(binding.kind, binding.value)
                self.select_inline_room(view, view.room_dials, binding.value)
            else:
                self.open_home_assistant_room(binding, view)
            return None
        if binding.kind in CLAUDE_ACTIONS:
            delivery = self.run_claude_action(binding, view, panel=panel)
            return delivery if wait else None
        if binding.kind == "toggle_panel":
            target = panel_target(binding.settings)
            if target is None:
                raise ValueError("Choose a local panel for this action.")
            panel_id = "" if target == MAIN_PANEL else target or view.panel_id
            profile = panel_profile(binding.settings, self.workspace.profiles)
            self.toggle_control_panel(panel_id=panel_id, opening_profile=profile, sequence_key=sequence_key)
            return None
        if binding.kind == "switch_profile":
            self.run_profile_switch(binding, view, sequence_key=sequence_key)
            return None
        if binding.kind in {"page", "next", "previous", "back", "page_history", "page_home"}:
            self.navigate(binding.kind, binding.value, deck=deck, device=view)
            return None
        if binding.kind in SYSTEM_SESSION_ACTIONS:
            if binding.kind in SYSTEM_HOLD_ACTIONS and binding.settings.get("system_hold") is not SYSTEM_HOLD_CONFIRMED:
                raise ValueError("Hold and release the assigned key to run this action")
            if binding.kind == "keep_awake":
                enabled = self.session_actions.toggle_awake()
                self.flash("Keeping the computer awake" if enabled else "Automatic sleep restored")
                self.redraw_plugin()
            else:
                process = self.session_actions.run(binding.kind)
                process.wait_async(None, self.action_finished, ACTIONS[binding.kind][0])
            return None
        if binding.kind == "brightness":
            value = self.deck_brightness(view) + signed_step(binding.value) * direction
            self.set_deck_brightness(view, max(0, min(100, value)))
            return None
        if binding.kind == "set_brightness":
            self.set_deck_brightness(view, brightness_percent(binding.value))
            return None
        if binding.kind in OBS_ACTIONS:
            request = self.run_obs(binding)
            return request if wait else None
        if binding.kind == TIPEEE_TRIGGER:
            target = TipeeeTarget.from_binding(binding)

            def reported(element, error):
                self.flash(error or f"TipeeeStream trigger sent for {element.name}", error is not None)

            request = self.tipeee.trigger(self.checked_tipeee_settings(), target, reported)
            return request if wait else None
        if binding.kind == TWITCH_VIEWERS:
            self.twitch.manual_refresh()
            return None
        if binding.kind in SYSTEM_MONITORS:
            self.flash(self.system_monitor.binding_reading(binding).summary)
            return None
        if binding.kind in TWITCH_CHAT_ACTIONS:
            request = self.twitch_chat.run(binding, lambda message, error: self.flash(error or message, bool(error)))
            return request if wait else None
        if binding.kind == X_PUBLISH:
            request = self.x_account.publish(binding, lambda message, error: self.flash(error or message, bool(error)))
            return request if wait else None
        if binding.kind == X_COMPOSE:
            url = compose_url(binding.value)
            if browser_id := browser_target(binding.settings):
                self.open_in_browser(browser_id, url, "X composer")
            elif not Gio.AppInfo.launch_default_for_uri(url, self.get_display().get_app_launch_context()):
                raise ValueError("Could not open the X composer")
            else:
                self.flash("Opened the X composer")
            return None
        if binding.kind == "hotkey_switch":
            self.run_shortcut_switch(binding, deck=deck, panel=panel, device=view, completed=after_shortcut)
            return None
        if binding.kind == KEY_MACRO:
            if self.text_paste.active is not None:
                raise ValueError("Wait for the text paste to finish")
            available = panel.get_visible if panel is not None else (self.deck_input_guard(view) if deck else None)
            delivery = self.keyboard.send_macro(binding.settings, available=available)
            if delivery is None:
                self.macro_finished(None)
            elif wait:
                return delivery
            else:
                delivery.callback = self.macro_finished
            return None
        if binding.kind == "hotkey":
            if self.text_paste.active is not None:
                raise ValueError("Wait for the text paste to finish")
            delivery = self.keyboard.send(binding.value, direction)
            if delivery is not None:
                if wait:
                    return delivery
                delivery.callback = self.shortcut_finished
            else:
                self.shortcut_finished(None)
            return None
        if binding.kind in TEXT_ACTIONS:
            available = panel.target_focused if panel is not None else (self.deck_input_guard(view) if deck else None)
            send_enter = binding.settings.get("send_enter") is True
            if binding.kind == "type_text":
                if self.text_paste.active is not None:
                    raise ValueError("Wait for the text paste to finish")
                delivery = self.keyboard.type_text(binding.value, send_enter, available=available)
                if not wait:
                    if delivery is None:
                        self.flash("Text typed")
                    else:
                        delivery.callback = lambda error: self.flash(error or "Text typed", error is not None)
                return delivery
            delivery = self.text_paste.start(binding.value, binding.settings.get("paste_shortcut", DEFAULT_PASTE),
                                             send_enter, available=available)
            self.paste_from_deck = view if deck and panel is None else None
            if wait:
                return delivery
            delivery.callback = lambda error: self.flash(error or "Text pasted", error is not None)
            return None
        if binding.kind == "scroll":
            delivery = self.keyboard.scroll(*wheel_event(binding, direction))
            if wait:
                return delivery
            if delivery is not None:
                delivery.callback = self.scroll_finished
            else:
                self.scroll_finished(None)
            return None
        if binding.kind == "sound":
            delivery = self.soundboard.play(binding, slot, wait=wait and wait_for_sound_end)
            if wait:
                return delivery
            if delivery is not None:
                delivery.callback = lambda error: self.flash(error or "Sound started", error is not None)
            return None
        if binding.kind == "stop_sound":
            self.soundboard.stop()
            return None
        if binding.kind in {"window_layout", "close_app"}:
            if binding.kind == "window_layout":
                request = self.window_actions.place(binding.value)
                report = self.window_placed
            else:
                request = self.window_actions.close_windows(binding.value)
                report = self.window_closed
            if wait:
                return request
            if request is not None:
                request.callback = report
            else:
                report(None)
            return None
        if binding.kind in MIXER_ACTIONS:
            request = self.audio_devices.control(binding, direction, turn_group=turn_group if not wait else None)
            if wait:
                return request
            name = binding.title or ACTIONS[binding.kind][0]
            request.callback = lambda error: self.flash(error or f"{name} applied", error is not None)
            return None
        if binding.kind in MEDIA_PLAYER_ACTIONS:
            request = self.media.run(binding, direction)
            if wait:
                return request
            request.callback = lambda error: self.report_playback(binding, error)
            return None
        if binding.kind == "app":
            app = desktop_application(binding.value)
            if app is None:
                raise ValueError(f"{binding.title or binding.value or 'Application'} is unavailable. "
                                 "Edit the binding to choose an installed application.")
            def launch():
                if not app.launch([], self.get_display().get_app_launch_context()):
                    raise ValueError(f"Could not launch {app.get_display_name()}")

            if not focus_existing_window(binding.settings):
                launch()
                self.flash(f"Launch requested for {app.get_display_name()}")
                return None
            available = panel.get_visible if panel is not None else (self.deck_input_guard(view) if deck else None)
            request = self.window_actions.focus_or_launch(app, launch, available=available)
            if wait:
                return request

            def report(error):
                self.flash(error or f"Application requested for {app.get_display_name()}", error is not None)

            if request is not None:
                request.callback = report
            else:
                report(None)
            return None
        if binding.kind == "url" and (browser_id := browser_target(binding.settings)):
            self.open_in_browser(browser_id, website_url(binding.value), "Website")
            return None
        if binding.kind in {"unavailable", "plugin", "key_gestures"}:
            raise ValueError(f"Action unavailable on Linux · {binding.value}")
        if binding.kind == "empty":
            return None
        process = Gio.Subprocess.new(command(binding, direction),
                                     Gio.SubprocessFlags.STDOUT_SILENCE |
                                     Gio.SubprocessFlags.STDERR_SILENCE)
        if wait:
            return process
        name = binding.title or ACTIONS[binding.kind][0]
        process.wait_async(None, self.action_finished, name)
        return None

    def open_in_browser(self, browser_id, url, target):
        browser = desktop_application(browser_id)
        if browser is None or not browser.supports_uris():
            raise ValueError("The chosen browser is unavailable. Edit the binding to select a browser.")
        name = browser.get_display_name()
        if not browser.launch_uris([url], self.get_display().get_app_launch_context()):
            raise ValueError(f"Could not open the {target.lower()} in {name}")
        self.flash(f"{target} requested in {name}")

    def report_home_assistant(self, message, error):
        self.flash(error or message or "Home Assistant action applied", bool(error))

    def open_home_assistant_room(self, binding, view):
        hub = self.home_assistant
        validate_entity(binding.kind, binding.value)
        origin = self.deck_position(view)[1]

        def found(rooms, error):
            if self.app.exiting or self.deck_position(view)[1] is not origin:
                return
            room = matching_room(rooms, binding.value)
            targets = rooms.get(room)
            if error or not targets:
                self.flash(error or "No lights or switches found in that room", True)
                return
            rack = NativeRack(room, lambda layout: build_rack(
                layout, room, room_entries(targets, hub.state_text), dial_controls=True))
            self.set_application_mixer(True, device=view, rack=rack)

        hub.rooms(found)

    def run_claude_action(self, binding, view, *, panel=None):
        kind = binding.kind
        sessions = self.claude_sessions
        if kind == "claude_rack":
            sessions.refresh()
            rack = NativeRack("Claude Code sessions", lambda layout: build_rack(
                layout, "Claude Code sessions", session_entries(sessions.sessions), dial_controls=True), kind=kind)
            self.set_application_mixer(True, device=view, rack=rack)
            return
        if (kind == "claude_session" and not binding.value and binding.settings.get("claude_running_only") is True
                and type(slot := binding.settings.get("claude_slot")) is int and slot > 0):
            session = self.claude_binding_session(binding)
            if session is None:
                raise ValueError("No running Claude Code session on this slot")
            binding = replace(binding, value=session.identity)
        origin_rack = view.mixer if isinstance(view.mixer, NativeRack) and view.mixer.kind == "claude_rack" else None
        origin = self.deck_position(view)[1]
        input_available = panel.get_visible if panel is not None else self.deck_input_guard(view)
        delivery = ClaudeDelivery(lambda error: self.flash(error, True) if error else None)

        def available():
            same_context = view.mixer is origin_rack if origin_rack is not None else self.deck_position(view)[1] is origin
            return (not self.app.exiting and not self.input_paused and same_context
                    and (input_available is None or input_available()))

        def open_selected(snapshot):
            if not available():
                delivery.finish("The Claude Code action was canceled")
                return
            if kind == "claude_usage":
                self.flash(claude_usage_reading(snapshot, binding.value).summary)
                delivery.finish()
                return
            session = self.claude_binding_session(binding)
            if session is None:
                delivery.finish("No matching Claude Code session")
                return
            try:
                request = self.open_claude_session(session, available,
                                                   focus_only=binding.settings.get("claude_running_only") is True)
            except (OSError, ValueError, GLib.Error) as error:
                delivery.finish(str(error))
                return
            if request is None:
                delivery.finish()
            else:
                request.callback = delivery.finish

        sessions.refresh(open_selected)
        return delivery

    def open_claude_session(self, session, available, *, focus_only=False):
        pids = session_pids(session)
        display = self.get_display()
        if "x11" in type(display).__name__.casefold() and focus_claude_x11(display, session, pids):
            return

        def resume():
            if session_pids(session):
                raise ValueError("This Claude Code session is running. Streamlux could not identify its terminal window.")
            if focus_only:
                raise ValueError("That Claude Code session is no longer running.")
            launch = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.NONE)
            if session.directory and Path(session.directory).is_dir():
                launch.set_cwd(session.directory)
            launch.spawnv(resume_command(session.identity))
            self.flash(f"Opened Claude Code session · {session.title}")

        request = self.window_actions.focus_session(session.identity, session.title, resume,
                                                    pids=pids, available=available)
        if request is None:
            resume()
        return request

    def scroll_finished(self, error):
        if error is not None:
            self.flash(error, True)

    def shortcut_finished(self, error):
        self.flash(error or "Keyboard shortcut sent", error is not None)

    def window_placed(self, error):
        self.flash(error or "Window placement requested", error is not None)

    def window_closed(self, error):
        self.flash(error or "Window close requested", error is not None)

    def run_obs(self, binding):
        kind, name = binding.kind, binding.value
        mute_state = OBS_INPUT_MUTE_STATES.get(kind)
        if obs_output_hold(kind, binding.settings):
            raise ValueError("Hold the assigned key for 1 second to run this OBS action")
        if kind in OBS_TARGETS and not name.strip():
            raise ValueError(f"Enter or choose an OBS {OBS_TARGETS[kind]}")

        def done(data, error):
            if error:
                self.flash(error, True)
            elif kind == "obs_scene":
                self.flash(f"OBS switched to {data.get('sceneName', name)}")
            elif kind == "obs_preview_scene":
                self.flash(f"OBS Preview is showing {name}")
            elif kind == "obs_studio_take":
                self.flash(f"OBS took {data['currentProgramSceneName']} live")
            elif kind in OBS_INPUT_MUTE_STATES:
                muted = data["inputMuted"] if mute_state is None else mute_state
                state = "muted" if muted else "unmuted"
                self.flash(f"OBS {state} {name}")
            elif kind == "obs_source":
                state = "showing" if data["sceneItemEnabled"] else "hiding"
                self.flash(f"OBS is {state} {name}")
            elif kind in {"obs_record", "obs_record_start", "obs_record_stop"}:
                state = "started" if data["outputActive"] else "stopped"
                self.flash(f"OBS recording {state}")
            elif kind in {"obs_replay_toggle", "obs_replay_start", "obs_replay_stop"}:
                state = "started" if data["outputActive"] else "stopped"
                self.flash(f"OBS replay buffer {state}")
            elif kind == "obs_replay_save":
                self.flash(f"OBS saved replay to {data['savedReplayPath']}")
            elif kind == "obs_screenshot":
                self.flash(f"OBS saved screenshot to {data['savedScreenshotPath']}")
            elif kind in OBS_STUDIO_MODES:
                state = "enabled" if data["studioModeEnabled"] else "disabled"
                self.flash(f"OBS Studio Mode {state}")
            else:
                state = "active" if data["outputActive"] else "stopped"
                self.flash(f"OBS streaming is {state}")

        if kind == "obs_scene":
            collection = binding.settings.get(OBS_TARGET_COLLECTION, "")
            if target := return_scene_target(name, binding.settings):
                return self.obs.switch_program_scene(self.checked_obs_settings(), name, target, done,
                                                     collection=collection)
            return self.request_obs("SetCurrentProgramScene", {"sceneName": name}, done, collection=collection)
        if kind == "obs_preview_scene":
            return self.request_obs("SetCurrentPreviewScene", {"sceneName": name}, done,
                                    collection=binding.settings.get(OBS_TARGET_COLLECTION, ""))
        if kind == "obs_studio_take":
            return self.obs.take_preview_live(self.checked_obs_settings(), done)
        if kind in OBS_INPUT_MUTE_STATES:
            request = "ToggleInputMute" if mute_state is None else "SetInputMute"
            arguments = {"inputName": name}
            if mute_state is not None:
                arguments["inputMuted"] = mute_state
            return self.request_obs(request, arguments, done,
                                    collection=binding.settings.get(OBS_TARGET_COLLECTION, ""))
        if kind == "obs_source":
            source = ObsSource.from_binding(binding)
            return self.obs.set_source_visibility(self.checked_obs_settings(), source,
                                                  binding.settings.get("obs_visibility", "Toggle"), done)
        if kind == "obs_screenshot":
            return self.obs.save_program_screenshot(self.checked_obs_settings(), done)
        if kind in OBS_STUDIO_MODES:
            return self.obs.set_studio_mode(self.checked_obs_settings(), OBS_STUDIO_MODES[kind], done)
        return self.request_obs(OBS_OUTPUT_ACTIONS[kind], callback=done)

    def report_playback(self, binding, error):
        name = binding.title or ACTIONS[binding.kind][0]
        self.flash(error or f"{name} completed", error is not None)

    def macro_finished(self, error):
        self.flash(error or "Keyboard macro completed", error is not None)

    def action_finished(self, process, result, name):
        process.wait_finish(result)
        if process.get_successful():
            self.flash(f"{name} completed")
        else:
            self.flash(f"{name} could not finish", True)

    def flash(self, message, error=False, timeout=6000):
        if not self.activity or self.activity[-1] != (message, error):
            self.activity.append((message, error))
            del self.activity[:-60]
            self.update_activity()
        self.status.set_text(message)
        self.status.set_tooltip_text(message)
        for panel in self.control_panels():
            panel.report(message, error)
        if error:
            self.status.add_css_class("error")
        else:
            self.status.remove_css_class("error")
        if self.note_source:
            GLib.source_remove(self.note_source)
        self.note_source = GLib.timeout_add(timeout, self.reset_status) if timeout else None

    def reset_status(self):
        self.note_source = None
        self.status.remove_css_class("error")
        text = self.device_status()
        self.status.set_text(text)
        for panel in self.control_panels():
            panel.report(text, False)
        self.status.set_tooltip_text(text)
        return False

    def commit_edit(self, description, before, message=None, *, preserve_inputs=False):
        protected = {p["id"]: p for p in before["profiles"] if (p.get("plugin_source") or {}).get("readonly")}
        if protected:
            for profile in self.workspace.snapshot()["profiles"]:
                previous = protected.get(profile["id"])
                if previous and any(previous[field] != profile[field] for field in ("name", "pages", "application_id")):
                    self.workspace.apply_snapshot(before)
                    self.refresh()
                    self.flash("This bundled profile is read-only", True)
                    return False
        if self.workspace.record(description, before):
            saved = self.save()
            self.refresh(preserve_inputs=preserve_inputs)
            if saved and message:
                self.flash(message)
        return True

    def change_history(self, revert):
        try:
            description = self.workspace.move_history(revert=revert)
        except (KeyError, ValueError, TypeError) as error:
            self.flash(f"Edit history could not be opened. {error}", True)
            return
        if description:
            saved = self.save()
            self.refresh()
            if saved:
                self.flash(("Undid " if revert else "Redid ") + description)

    def save(self):
        if self.dial_selection_save is not None:
            GLib.source_remove(self.dial_selection_save)
            self.dial_selection_save = None
        if self.app.load_error:
            self.flash(self.app.load_error, True, timeout=0)
            return False
        if self.auto_connect and self.workspace.preferred_deck:
            self.workspace.remember_deck(self.hardware.layout)
        try:
            self.store.save(self.workspace)
        except (OSError, TypeError, ValueError) as error:
            self.flash(f"Workspace could not be saved. {error}", True)
            return False
        return True

    def redraw_plugin(self):
        if self.plugin_redraw is None:
            self.plugin_redraw = GLib.idle_add(self.flush_plugin_redraw)

    def refresh_dial_feedback(self, *, only=None):
        for index in self.editor_dial_feedback if only is None else only:
            face, picture = self.editor_dial_feedback[index]
            source = self.profile.dial_source(self.page, index)
            frame = self.dial_feedback(source, index)
            picture.sync(frame)
            face.set_visible_child_name("feedback" if frame is not None else "caption")
            if only is None:
                binding = source.dial_binding(index, "press")
                description = None
                if session := self.claude_binding_session(binding):
                    description = "\n".join(filter(None, (session.status.value, session.question)))
                elif binding and binding.kind in ENTITY_STATE_ACTIONS:
                    name, detail = self.home_assistant.state_text(binding.value)
                    description = f"{binding.title or name} · {detail}"
                picture.set_tooltip_text(description)
        if only is None and self.refresh_dial_hint is not None:
            self.refresh_dial_hint()

    def key_status(self, address, binding, *, device=None):
        if session := self.claude_binding_session(binding):
            return session.status
        if (binding is not None and binding.kind == "app"
                and (status := self.plugins.application_monitor.status(binding.value)) is not None):
            return status
        if (binding is not None and binding.kind == "ha_room" and device is not None
                and (group := device.room_dials) is not None and group.target and not group.status
                and binding.value.casefold() == group.target.casefold()):
            return RoomStatus.SELECTED
        return (self.obs_monitor.status(binding) or self.twitch_modes.status(binding) or self.media.status(binding)
                or self.plugins.key_status(address, binding, view=device.sdk_id if device is not None else None))

    def live_key_alternate(self, binding):
        if binding is not None and binding.plugin_alternate is not None:
            if binding.kind not in TWITCH_MODE_STATES:
                return self.obs_monitor.alternate_face(binding)
            status = self.twitch_modes.status(binding)
            if status.active is not None and int(not status.active) != binding.plugin_initial_state:
                return binding.plugin_alternate

    def display_key(self, address, binding, *, view=None, hardware=False):
        if binding is not None and binding.kind in MEDIA_PLAY_PAUSE:
            title, artist, _ = self.media.track(binding)
            text = "\n".join(filter(None, (title, artist)))
            return replace(binding, title=text)
        if binding is not None and binding.kind == "keep_awake" and self.session_actions.inhibitor:
            return replace(binding, title="Awake")
        if binding is not None and binding.kind in ENTITY_STATE_ACTIONS:
            name, state = self.home_assistant.state_text(binding.value)
            return replace(binding, title=f"{binding.title or name}\n{state}")
        if session := self.claude_binding_session(binding):
            return replace(binding, title=f"{binding.title or session.title}\n{session.question or session.status.name.title()}")
        if face := self.live_key_alternate(binding):
            return replace(binding, title=face.title, image=face.image, show_title=face.show_title,
                           title_style=face.title_style)
        return self.plugins.display("keys", address, binding, view=view, hardware=hardware)

    def key_artwork(self, binding):
        if binding is not None and binding.kind == "media_cover" and not binding.image:
            _, _, artwork = self.media.track(binding)
            return self.media_artwork.cover(artwork)

    def refresh_action_status(self, page):
        displays = [(widget, overlay, self.key_status(address, page.keys.get(address)))
                    for address, (widget, overlay) in self.editor_key_status.items()]
        displays += [(widget, overlay, self.plugins.dial_status(page, index))
                     for index, (widget, overlay) in self.editor_dial_status.items()]
        for widget, overlay, status in displays:
            if status is not overlay.status:
                previous = overlay.status
                overlay.sync(status)
                if isinstance(status, LIVE_STATUSES) or isinstance(previous, LIVE_STATUSES):
                    tooltip = widget.get_tooltip_text()
                    if isinstance(previous, LIVE_STATUSES):
                        tooltip = tooltip.removesuffix(f" · {previous.value}")
                    if isinstance(status, LIVE_STATUSES):
                        tooltip = f"{tooltip} · {status.value}"
                    widget.set_tooltip_text(tooltip)
                if status is None:
                    widget.reset_property(Gtk.AccessibleProperty.DESCRIPTION)
                else:
                    widget.update_property([Gtk.AccessibleProperty.DESCRIPTION], [status.value])

    def redraw_feedback(self):
        if self.editor_infobar is not None:
            self.editor_infobar.sync(self.page_infobar(self.profile, self.page))
        self.refresh_dial_feedback()
        self.refresh_action_status(self.profile.visible_page(self.page))
        self.schedule_sync()

    def flush_plugin_redraw(self):
        self.plugin_redraw = None
        self.build_console()
        self.schedule_sync()
        return False

    def schedule_sync(self):
        for panel in self.control_panels():
            if panel.get_visible():
                panel.queue_sync()
        if self.sync_source is None and any(view.hardware.deck for view in self.active_deck_views()):
            self.sync_source = GLib.idle_add(self.sync_deck)

    def sync_deck(self):
        self.sync_source = None
        for view in self.active_deck_views():
            self.sync_usb_view(view)
        if self.usb_artwork_source is None and self.animated_usb_views():
            self.usb_artwork_source = GLib.timeout_add(USB_ARTWORK_TICK_MS, self.tick_usb_artwork)
        return False

    def animated_usb_views(self):
        if self.app.exiting or self.input_paused:
            return []
        return [view for view in self.active_deck_views() if view.hardware.deck and not view.hardware.sleeping
                and view.hardware.animated_artwork and not self.checking_device(view)]

    def tick_usb_artwork(self):
        views = self.animated_usb_views()
        if not views:
            self.usb_artwork_source = None
            return GLib.SOURCE_REMOVE
        for view in views:
            self.sync_usb_view(view, animated_only=True)
        return GLib.SOURCE_CONTINUE

    def sync_usb_view(self, view, *, animated_only=False):
        if self.system_sleeping:
            return
        transport = view.hardware
        check = self.device_check if self.checking_device(view) else None
        if check is not None and not transport.owns_input(check.session):
            return
        sdk_id = view.sdk_id
        try:
            if check is not None and check.test_pattern:
                transport.sync(check.page, check.test_brightness, self.store.images)
                self.observe_device_frame(transport, check.test_brightness)
                return
            if self.session_locked:
                self.sleep_for_session_lock(view)
            if transport.sleeping:
                self.sync_screensaver(view)
                return
            profile, current = self.deck_position(view)
            page = self.deck_controls(view, profile, current)
            display = replace(page,
                              keys={k: self.display_key(k, b, view=sdk_id, hardware=True)
                                    for k, b in page.keys.items()})
            display_dials = {k: self.plugins.display("dials", k, b, view=sdk_id, hardware=True)
                             for k, b in page.visible_dials().items()}
            brightness = self.deck_brightness(view)
            transport.sync(display, brightness, self.store.images, display_dials=display_dials,
                           timer_frames=self.countdown_frames, audio_frames=self.audio_monitor.readings,
                           viewer_reading=self.twitch.binding_reading,
                           system_reading=self.telemetry_reading,
                           key_artwork=self.key_artwork,
                           power_holds=view.key_gestures.power_holds(),
                           infobar=self.deck_infobar(device=view) if transport.layout.infobar else None,
                           dial_frames={index: self.dial_feedback(page, index, device=view, hardware=True)
                                        for index in range(transport.layout.dials)},
                           key_statuses={address: self.key_status(address, binding, device=view)
                                         for address, binding in page.keys.items()},
                           dial_statuses={index: self.plugins.dial_status(page, index, view=sdk_id)
                                          for index in range(transport.layout.dials)}, animated_only=animated_only)
            if check is not None:
                self.observe_device_frame(transport, brightness)
        except TransportError as error:
            self.stop_screensaver(view)
            transport.close()
            transport.delay_reconnect()
            if check is not None and check.phase not in {"unplug", "reconnect"}:
                self.cancel_device_check("The deck disconnected while Streamlux was updating its display.")
            if view is self.deck_view:
                self.device = IDLE
                self.fill_devices(self.device_options)
                self.refresh(rebuild_editor=False)
            else:
                self.retire_usb_input(view)
                self.refresh_deck()
            self.flash(f"Deck disconnected during an update. {error}", True)
        except (OSError, ValueError) as error:
            if check is not None:
                self.cancel_device_check("Streamlux could not update the deck display.")
            self.flash(f"Deck update failed. {error}", True)

    def observe_device_frame(self, transport, brightness):
        check = self.device_check
        if (transport.last_brightness == brightness and transport.last_strip is not None
                and len(transport.last) == transport.deck.key_count()):
            phase = check.phase
            check.frame_written(transport.session, brightness)
            if not check.active:
                self.device_check_finished()
            elif phase != check.phase:
                self.update_device_check()

    def finish_audio_before(self, close):
        if self.audio_close_pending:
            return True
        if self.closing_audio or (request := self.audio_devices.end_solo()) is None:
            return False
        self.audio_close_pending = True

        def finish():
            request.callback = None
            self.audio_close_pending = False
            self.closing_audio = True
            close()
            return GLib.SOURCE_REMOVE

        limit = GLib.timeout_add_seconds(3, finish)

        def restored(_error):
            GLib.source_remove(limit)
            GLib.idle_add(finish)

        request.callback = restored
        return True

    def close_window(self, _):
        self.stop_usb_input_test()
        if self.checking_device(self.deck_view):
            self.cancel_device_check("The window closed before the check finished.")
            self.sync_usb_view(self.deck_view)
        background = self.workspace.keep_running or getattr(self.app.args, "background", False)
        if (background or any(p.get_visible() or p.opening for p in self.control_panels())) and not self.app.exiting:
            self.set_visible(False)
            return True
        if self.text_paste.finish_before(self.close):
            return True
        if self.finish_audio_before(self.close):
            return True
        for view in (*self.active_deck_views(), *(panel.view for panel in self.control_panels())):
            for strip in self.media_strips(view):
                strip.cancel_scrub()
        if self.panel_shortcut is not None:
            self.panel_shortcut.close()
        for panel in self.control_panels():
            self.destroy_control_panel(panel)
        if self.tutorial_window is not None:
            self.tutorial_window.destroy()
            self.tutorial_window = None
        if self.dial_selection_save is not None:
            self.save()
        self.sequences.stop()
        self.system_sleep_watch.close()
        if self.session_lock_watch is not None:
            self.session_lock_watch.close()
            self.session_lock_watch = None
        self.restore_sleeping_deck()
        self.stop_screensaver(self.deck_view)
        self.close_other_decks()
        self.soundboard.stop()
        if self.countdown_audio is not None:
            self.countdown_audio.cleanup()
        self.audio_devices.clear()
        self.audio_monitor.watch(set())
        self.window_actions.close()
        self.stop_focus_watch()
        self.keyboard.close()
        self.obs_monitor.close()
        self.obs.close()
        self.tipeee.close()
        if self.twitch_login is not None:
            self.twitch_login.close()
        self.twitch_chat.close()
        self.twitch_modes.close()
        self.twitch.close()
        self.media.close()
        self.media_artwork.close()
        self.session_actions.close()
        self.home_assistant.close()
        self.claude_sessions.close()
        if self.claude_timer is not None:
            GLib.source_remove(self.claude_timer)
            self.claude_timer = None
        self.system_monitor.close()
        self.x_settings.close_login()
        self.x_account.close()
        self.deck_view.key_gestures.cancel()
        self.deck_view.folder_return.cancel()
        self.plugins.close()
        for source in (self.tick_source, self.sync_source, self.usb_artwork_source, self.deck_view.deck_idle_source,
                       self.note_source, self.plugin_redraw, self.profile_open_source,
                       self.device_selection_source, self.clock_source, self.countdown_source, self.strip_animation_source,
                       self.power_hold_source):
            if source:
                GLib.source_remove(source)
        self.hardware.close()
        return False
