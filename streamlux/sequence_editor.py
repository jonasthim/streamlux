import json
from copy import deepcopy
from dataclasses import replace

from gi.repository import Gtk

from .action_picker import ActionPicker, action_choice
from .actions import (
    ACTIONS,
    APPLICATION_ACTIONS,
    MEDIA_PLAYER_ACTIONS,
    TEXT_ACTIONS,
    brightness_percent,
    signed_step,
)
from .applications import ApplicationField, ApplicationFocusField
from .audio_devices import AUDIO_KINDS
from .audio_editor import AudioField
from .browser_editor import BrowserField
from .home_assistant import HA_CONTROL_ACTIONS, ROOM_ACTIONS, validate_entity
from .key_macro import KEY_MACRO
from .key_macro_editor import MacroField
from .keyboard import parse as parse_shortcut
from .layout_editor import WindowLayoutPicker
from .media_editor import MediaPlayerField
from .media_players import media_step
from .model import KEY_GESTURES, MAX_STEPS, Binding
from .obs import OBS_TARGETS
from .obs_editor import ClassicObsTargetField, ObsSceneReturnField, ObsSourceField
from .panel_target_editor import PanelTargetField
from .profile_switch_editor import ProfileSwitchField
from .scroll_editor import ScrollField
from .sequence import SEQUENCE_KINDS, delay_ms
from .sleep_target_editor import SleepTargetField
from .sound_editor import SoundField
from .text_editor import TextField
from .tipeee import TIPEEE_TRIGGER
from .tipeee_editor import TipeeeElementField
from .twitch_chat import TWITCH_CHAT_ACTIONS
from .twitch_chat_editor import TwitchChatField
from .tutorial_editor import TutorialField
from .tutorials import TUTORIALS
from .web_links import website_url
from .x_post import X_COMPOSE, X_POST_ACTIONS
from .x_post_editor import XPostField


class SequenceEditor(Gtk.Dialog):
    def __init__(self, owner, steps, update, *, gestures=False, choices=False, title=None, focus_step=None):
        if title is None:
            title = "Edit random choices" if choices else ("Edit key gestures" if gestures else "Edit action sequence")
        super().__init__(transient_for=owner, title=title, modal=True,
                         default_width=630, default_height=460)
        self.add_css_class("streamlux")
        self.owner = owner
        self.steps = deepcopy(steps)
        self.update = update
        self.gestures = gestures
        self.choices = choices
        self.kinds = (("empty", *(kind for kind in SEQUENCE_KINDS if kind != "delay"))
                      if gestures or choices else SEQUENCE_KINDS)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        confirm = "Use choices" if choices else ("Use gestures" if gestures else "Use steps")
        self.add_button(confirm, Gtk.ResponseType.OK).add_css_class("accent")
        self.connect("response", self.response_action)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        content.add_css_class("dialog-body")
        self.get_content_area().append(content)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scroll.set_child(self.rows)
        content.append(scroll)
        if not gestures:
            add = Gtk.Button(label="Add choice" if choices else "Add step")
            add.connect("clicked", self.add_step)
            add.set_halign(Gtk.Align.START)
            content.append(add)
        self.error = Gtk.Label(xalign=0, wrap=True)
        self.error.add_css_class("event-error")
        self.error.set_visible(False)
        content.append(self.error)
        self.fields = []
        self.render()
        if focus_step is not None and 0 <= focus_step < len(self.fields):
            self.set_focus(self.fields[focus_step][2].menu)

    def render(self):
        while child := self.rows.get_first_child():
            self.rows.remove(child)
        self.fields.clear()
        if not self.steps:
            hint = "Add an action to the list." if self.choices else "Add an action or a wait."
            self.rows.append(Gtk.Label(label=hint, xalign=0))
        plugins = self.owner.plugins.choices("gestures" if self.gestures else "multi")
        for index, binding in enumerate(self.steps):
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            row.add_css_class("settings-card")
            header = Gtk.Box(spacing=5)
            row.append(header)
            caption = Gtk.Label(label=KEY_GESTURES[index] if self.gestures else str(index + 1), xalign=0)
            caption.add_css_class("field-label")
            header.append(caption)
            actions = [(kind, "", ACTIONS[kind][0]) for kind in self.kinds]
            actions.extend(("plugin", action, name) for action, name in plugins)
            current = (binding.kind, binding.value if binding.kind == "plugin" else "")
            selection = next((i for i, item in enumerate(actions) if item[:2] == current), len(actions))
            if selection == len(actions):
                plugin_name = self.owner.plugins.action_name(binding.value) if binding.kind == "plugin" else None
                actions.append((*current, plugin_name or binding.title or ACTIONS.get(binding.kind, ("Imported action",))[0]))
            choices = [action_choice(kind, action, name, self.owner.plugins) for kind, action, name in actions]
            pick = ActionPicker(choices, selection)
            pick.set_hexpand(True)
            header.append(pick)
            if not self.gestures:
                item = "choice" if self.choices else "step"
                for icon, tooltip, offset in (("go-up-symbolic", f"Move {item} up", -1),
                                              ("go-down-symbolic", f"Move {item} down", 1),
                                              ("edit-delete-symbolic", f"Remove {item}", 0)):
                    control = Gtk.Button(icon_name=icon, tooltip_text=tooltip)
                    header.append(control)
                    control.set_sensitive(offset == 0 or 0 <= index + offset < len(self.steps))
                    control.connect("clicked", lambda _, i=index, amount=offset: self.reorder(i, amount))
            value = Gtk.Entry(text=binding.value, hexpand=True)
            row.append(value)
            browser = BrowserField(binding.settings if binding.kind in {"url", X_COMPOSE} else {})
            row.append(browser)
            tutorial = TutorialField(binding.value)
            row.append(tutorial)
            path_buttons = self.owner.path_buttons(value)
            row.append(path_buttons)
            text = TextField(binding.value, binding.settings) if binding.kind in TEXT_ACTIONS else TextField()
            row.append(text)
            macro = MacroField(self.owner, binding)
            row.append(macro)
            scroll = ScrollField(binding.value, binding.settings if binding.kind == "scroll" else {})
            row.append(scroll)
            sound = SoundField(self.owner.store.sounds, binding.value if binding.kind == "sound" else "",
                               binding.settings if binding.kind == "sound" else None, sequence=not self.gestures)
            row.append(sound)
            audio = (AudioField(binding.value, binding.settings, application=binding.kind == "audio_app")
                     if binding.kind in AUDIO_KINDS else AudioField())
            row.append(audio)
            media = MediaPlayerField(self.owner.media, binding.settings)
            row.append(media)
            home_target = Gtk.Button(css_classes=["quiet"], halign=Gtk.Align.START)
            home_target.connect("clicked", lambda _, entry=value, combo=pick, available=actions:
                                self.owner.choose_home_assistant_target(entry, available[combo.get_selected()][0]))
            row.append(home_target)
            ha_brightness = Gtk.Box(spacing=8)
            ha_brightness.append(Gtk.Label(label="Brightness step (%)", xalign=0))
            ha_step = Gtk.SpinButton.new_with_range(1, 100, 1)
            ha_step.update_property([Gtk.AccessibleProperty.LABEL], ["Brightness step (%)"])
            amount = binding.settings.get("ha_step")
            ha_step.set_value(amount if type(amount) is int and 1 <= amount <= 100 else 10)
            ha_brightness.append(ha_step)
            row.append(ha_brightness)
            layout = WindowLayoutPicker(binding.value)
            row.append(layout)
            obs_source = ObsSourceField(self.owner, binding)
            row.append(obs_source)
            obs_original = ClassicObsTargetField(self.owner, binding, value, obs_source)
            obs = Gtk.Button()
            obs.add_css_class("quiet")
            obs.connect("clicked", lambda _, entry=value, combo=pick, available=actions, original=obs_original:
                        self.owner.choose_obs_target(entry, OBS_TARGETS[available[combo.get_selected()][0]],
                                                     on_selected=original.clear_collection))
            row.append(obs)
            row.append(obs_original)
            scene_return = ObsSceneReturnField(self.owner, binding)
            row.append(scene_return)
            tipeee = TipeeeElementField(self.owner, binding)
            row.append(tipeee)
            twitch = TwitchChatField(binding)
            row.append(twitch)
            x_post = XPostField(self.owner.x_account, binding)
            row.append(x_post)
            record = Gtk.Button(label="Record shortcut")
            record.add_css_class("quiet")
            record.connect("clicked", lambda _, entry=value: self.owner.record_shortcut(entry))
            row.append(record)
            application = ApplicationField(self, binding.value if binding.kind in APPLICATION_ACTIONS else "",
                                           suggested_name=binding.settings.get("app_name", ""))
            row.append(application)
            focus = ApplicationFocusField(binding)
            row.append(focus)
            original_target = (binding.settings.get("path") if binding.settings.get("elgato_open") is True
                               or binding.settings.get("elgato_close") is True else "")
            original_caption = Gtk.Label(label="Imported target", xalign=0)
            original_caption.add_css_class("field-label")
            original = Gtk.Entry(text=original_target if isinstance(original_target, str) else "", editable=False)
            row.append(original_caption)
            row.append(original)
            plugin_fields = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            plugin_fields.append(Gtk.Label(label="Plugin settings (JSON)", xalign=0, css_classes=["field-label"]))
            plugin_settings = Gtk.Entry()
            plugin_fields.append(plugin_settings)
            state_caption = Gtk.Label(label="Plugin state", xalign=0, css_classes=["field-label"])
            plugin_fields.append(state_caption)
            state_picker = Gtk.DropDown()
            plugin_fields.append(state_picker)
            row.append(plugin_fields)
            destinations = self.owner.profile.pages
            page_ids = [page.id for page in destinations]
            target = Gtk.DropDown.new_from_strings([page.name for page in destinations])
            target.set_selected(page_ids.index(binding.value) if binding.value in page_ids
                                else Gtk.INVALID_LIST_POSITION)
            row.append(target)
            profile_switch = ProfileSwitchField(self.owner, binding)
            row.append(profile_switch)
            sleep_deck = SleepTargetField(self.owner, binding)
            row.append(sleep_deck)
            toggle_panel = PanelTargetField(self.owner, binding)
            row.append(toggle_panel)
            wait_label = "Wait for the program to exit" if self.choices else "Wait for the program to exit before continuing"
            wait = Gtk.CheckButton(label=wait_label,
                                   active=binding.settings.get("wait", True))
            row.append(wait)

            def visibility(*_, combo=pick, entry=value, obs_picker=obs, source_picker=obs_source,
                           original_obs_field=obs_original, return_picker=scene_return,
                           recorder=record, tipeee_field=tipeee, twitch_field=twitch, post_field=x_post,
                           app=application, focus_field=focus, destination=target, checkbox=wait, available=actions,
                           text_field=text, macro_field=macro,
                           browser_field=browser, tutorial_field=tutorial,
                           scroll_field=scroll, sound_field=sound, audio_field=audio, media_field=media,
                           layout_field=layout, files=path_buttons, home_picker=home_target, home_step=ha_brightness,
                           source_caption=original_caption, source=original, switch=profile_switch, sleep=sleep_deck,
                           panel=toggle_panel,
                           plugin_box=plugin_fields, plugin_input=plugin_settings, previous=binding,
                           state_title=state_caption, state_control=state_picker):
                kind, action, _ = available[combo.get_selected()]
                caption = ACTIONS.get(kind, ("", "", "", ""))[3]
                entry.set_placeholder_text("Ctrl+Shift+S" if kind == "hotkey" else caption)
                entry.set_visible(bool(caption)
                                  and kind not in APPLICATION_ACTIONS | TEXT_ACTIONS | {"page", "sound", "window_layout"})
                browser_field.show_for_website(kind in {"url", X_COMPOSE})
                tutorial_field.set_visible(kind == "tutorial")
                files.set_visible(kind == "file")
                show_original = kind in APPLICATION_ACTIONS | {"file"} and bool(source.get_text())
                source_caption.set_visible(show_original)
                source.set_visible(show_original)
                text_field.set_visible(kind in TEXT_ACTIONS)
                if kind in TEXT_ACTIONS:
                    text_field.show_mode(kind == "type_text")
                macro_field.set_visible(kind == KEY_MACRO)
                scroll_field.set_visible(kind == "scroll")
                sound_field.set_visible(kind == "sound")
                audio_field.set_visible(kind in AUDIO_KINDS)
                if kind in AUDIO_KINDS:
                    audio_field.set_application(kind == "audio_app")
                media_field.set_visible(kind in MEDIA_PLAYER_ACTIONS)
                home_picker.set_visible(kind in HA_CONTROL_ACTIONS)
                home_picker.set_label("Choose room" if kind in ROOM_ACTIONS else "Choose entity")
                home_step.set_visible(kind == "ha_brightness")
                layout_field.set_visible(kind == "window_layout")
                source_picker.set_visible(kind == "obs_source")
                obs_picker.set_visible(kind in OBS_TARGETS)
                if kind in OBS_TARGETS:
                    obs_picker.set_label(f"Choose OBS {OBS_TARGETS[kind]}")
                original_obs_field.show_kind(kind)
                return_picker.set_visible(kind == "obs_scene")
                tipeee_field.set_visible(kind == TIPEEE_TRIGGER)
                twitch_field.show_kind(kind)
                post_field.show_kind(kind)
                recorder.set_visible(kind == "hotkey")
                app.set_visible(kind in APPLICATION_ACTIONS)
                focus_field.set_visible(kind == "app")
                destination.set_visible(kind == "page")
                switch.set_visible(kind == "switch_profile")
                sleep.set_visible(kind == "sleep_deck")
                panel.set_visible(kind == "toggle_panel")
                checkbox.set_visible(kind == "command" and not self.gestures)
                plugin_box.set_visible(kind == "plugin")
                if kind == "plugin":
                    plugin_input.set_text(json.dumps(previous.settings if action == previous.value else {}))
                    names = self.owner.plugins.state_names(action) if not self.gestures else []
                    state_title.set_visible(len(names) > 1)
                    state_control.set_visible(len(names) > 1)
                    if len(names) > 1:
                        state_control.set_model(Gtk.StringList.new(names))
                        state_control.set_selected(previous.multi_state if action == previous.value else 0)

            pick.connect("notify::selected", visibility)
            visibility()
            self.fields.append((binding, actions, pick, value, application, target, page_ids, wait, text, macro, sound, audio,
                                media, scroll, layout, obs_source, obs_original, scene_return, tipeee, twitch, x_post,
                                profile_switch, browser, tutorial, focus,
                                sleep_deck, toggle_panel, state_picker, plugin_settings, ha_step))
            self.rows.append(row)

    def read_steps(self, *, validate=False):
        steps = []
        for (binding, actions, pick, value, application, target, page_ids, wait, text, macro, sound, audio, media, scroll, layout,
             obs_source, obs_original, scene_return, tipeee, twitch, x_post, profile_switch, browser, tutorial, focus, sleep_deck,
             toggle_panel, state_picker, plugin_settings, ha_step) in self.fields:
            kind, action, name = actions[pick.get_selected()]
            argument = value.get_text()
            action_settings = {}
            if kind == "plugin":
                try:
                    settings = json.loads(plugin_settings.get_text())
                    if not isinstance(settings, dict):
                        raise TypeError
                except (TypeError, ValueError) as error:
                    raise ValueError("Plugin settings must be a JSON object") from error
                base = binding if action == binding.value and binding.kind == "plugin" else Binding("plugin", name)
                state = state_picker.get_selected() if state_picker.get_visible() else base.multi_state
                steps.append(replace(base, value=action, settings=settings, multi_state=state))
                continue
            if kind == "url":
                if validate:
                    argument = website_url(argument)
                action_settings = browser.read(validate=validate)
            elif kind in X_POST_ACTIONS:
                argument, action_settings = x_post.read(kind, validate=validate)
                if kind == X_COMPOSE:
                    action_settings.update(browser.read(validate=validate))
            elif kind == "tutorial":
                argument = tutorial.read()
            elif kind in TEXT_ACTIONS:
                argument, action_settings = text.read(validate=validate)
            elif kind == KEY_MACRO:
                argument, action_settings = "", macro.read(validate=validate)
            elif kind == "scroll":
                argument, action_settings = scroll.read()
            elif kind == "sound":
                argument, action_settings = sound.read(validate=validate)
            elif kind in AUDIO_KINDS:
                argument, action_settings = audio.read(validate=validate)
            elif kind in MEDIA_PLAYER_ACTIONS:
                action_settings = media.read()
                if kind in {"media_seek", "media_volume"}:
                    if validate:
                        argument = str(media_step(kind, argument))
                else:
                    argument = ""
            elif kind in HA_CONTROL_ACTIONS:
                argument = argument.strip()
                if validate:
                    validate_entity(kind, argument)
                if kind == "ha_brightness":
                    ha_step.update()
                    action_settings = {"ha_step": ha_step.get_value_as_int()}
            elif kind == "window_layout":
                argument = layout.read(validate=validate)
            elif kind == "obs_source":
                argument, action_settings = obs_source.read(validate=validate)
            elif kind == TIPEEE_TRIGGER:
                argument, action_settings = tipeee.read(validate=validate)
            elif kind in TWITCH_CHAT_ACTIONS:
                argument, action_settings = twitch.read(kind, validate=validate)
            elif kind in APPLICATION_ACTIONS:
                argument = application.application_id
                if validate and not argument:
                    raise ValueError("Choose an installed application")
                if kind == "app":
                    action_settings = focus.changes()
            elif kind == "file" and validate and not argument.strip():
                raise ValueError("Choose a local file or folder")
            elif kind == "page":
                index = target.get_selected()
                if validate and index >= len(page_ids):
                    raise ValueError("Choose a destination page for each page step")
                argument = page_ids[index] if index < len(page_ids) else ""
            elif kind == "switch_profile":
                argument, action_settings = profile_switch.read(validate=validate)
            elif kind == "sleep_deck":
                argument, action_settings = "", sleep_deck.read()
            elif kind == "toggle_panel":
                argument, action_settings = "", toggle_panel.read()
            elif validate and kind == "delay":
                argument = str(delay_ms(argument))
            elif validate and kind in OBS_TARGETS and not argument.strip():
                raise ValueError(f"Enter or choose an OBS {OBS_TARGETS[kind]}")
            elif validate and kind == "hotkey":
                parse_shortcut(argument)
            elif validate and kind in {"brightness", "volume"}:
                argument = str(signed_step(argument))
            elif validate and kind == "set_brightness":
                argument = str(brightness_percent(argument))
            if kind == "empty":
                steps.append(Binding())
            elif kind not in self.kinds:
                steps.append(deepcopy(binding))
            else:
                base = binding if kind == binding.kind else Binding(kind)
                settings = {**base.settings, **action_settings}
                settings = obs_original.read(kind, settings)
                if kind == "obs_scene":
                    settings = scene_return.read(argument, settings, validate=validate)
                if kind in {"file", "app"} and binding.settings.get("elgato_open") is True:
                    settings = {**binding.settings, **settings}
                if kind == "close_app" and binding.settings.get("elgato_close") is True:
                    settings = {**binding.settings, **settings}
                if kind == "command" and not self.gestures:
                    settings["wait"] = wait.get_active()
                title = base.title
                if not title and kind in APPLICATION_ACTIONS:
                    title = application.application_name
                if not title and kind == "audio_app":
                    title = action_settings["audio_label"]
                if not title and kind in {"obs_source", TIPEEE_TRIGGER}:
                    title = argument
                if kind == "tutorial" and (not title or title == TUTORIALS.get(base.value, ("", ""))[0]):
                    title = TUTORIALS[argument][0]
                steps.append(replace(base, title=title, value=argument, settings=settings))
        return steps

    def add_step(self, _):
        if len(self.steps) >= MAX_STEPS:
            message = (f"A random action can contain up to {MAX_STEPS} choices" if self.choices
                       else f"A sequence can contain up to {MAX_STEPS} steps")
            self.error.set_text(message)
            self.error.set_visible(True)
            return
        self.steps = self.read_steps()
        self.steps.append(Binding() if self.choices else Binding("delay", value="500"))
        self.render()

    def reorder(self, index, offset):
        self.steps = self.read_steps()
        step_binding = self.steps.pop(index)
        if offset:
            self.steps.insert(index + offset, step_binding)
        self.render()

    def response_action(self, _, response):
        if response == Gtk.ResponseType.OK:
            try:
                steps = self.read_steps(validate=True)
                if self.choices and any(step.kind == "empty" for step in steps):
                    raise ValueError("Choose an action for each item")
                self.update(steps)
            except (OSError, ValueError) as error:
                self.error.set_text(str(error))
                self.error.set_visible(True)
                return
        self.destroy()
