"""Verify the Soundboard and capture its output on a private PipeWire server."""

import argparse
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import time
import wave
import zipfile
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace

TARGET = "streamlux-test-capture"
OTHER = "streamlux-test-other"


@contextmanager
def process(args, log):
    with log.open("wb") as stream, subprocess.Popen(args, stdout=stream, stderr=stream) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=4)


def create_sink(name, label, media_class="Audio/Sink"):
    properties = (f"{{ factory.name=support.null-audio-sink media.class={media_class} object.linger=true "
                  f"node.name={name} node.description={label} audio.position=[FL FR] }}")
    subprocess.run(["pw-cli", "create-node", "adapter", properties],
                   check=True, capture_output=True, timeout=5)


def tone(path, seconds):
    with wave.open(str(path), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(48000)
        output.writeframes(b"".join(struct.pack("<hh", *(int(math.sin(2 * math.pi * 550 * n / 48000) * 9000),) * 2)
                                    for n in range(round(48000 * seconds))))
    return path


def peak(path):
    with wave.open(str(path), "rb") as capture:
        samples = capture.readframes(capture.getnframes())
    return max(map(abs, struct.unpack(f"<{len(samples) // 2}h", samples)), default=0)


def encode(Gst, source, destination, encoder):
    pipeline = Gst.parse_launch(f"filesrc name=source ! wavparse ! audioconvert ! {encoder} ! filesink name=destination")
    pipeline.get_by_name("source").set_property("location", str(source))
    pipeline.get_by_name("destination").set_property("location", str(destination))
    try:
        pipeline.set_state(Gst.State.PLAYING)
        message = pipeline.get_bus().timed_pop_filtered(5 * Gst.SECOND, Gst.MessageType.ERROR | Gst.MessageType.EOS)
        assert message is not None, f"Could not encode {destination.suffix} fixture in time"
        assert message.type == Gst.MessageType.EOS, message.parse_error()
    finally:
        pipeline.set_state(Gst.State.NULL)
    return destination


def wireplumber_policy(config):
    help_text = subprocess.check_output(["wireplumber", "--help"], text=True)
    if "--profile" in help_text:
        return ["--profile=policy"]
    # WirePlumber 0.4 separates default-device metadata from its linking policy.
    policy = Path("/usr/share/wireplumber/policy.conf").read_text()
    components = "wireplumber.components = ["
    assert policy.count(components) == 1
    directory = config / "wireplumber"
    directory.mkdir()
    (directory / "streamlux-policy.conf").write_text(policy.replace(components, f"""{components}
      {{ name = libwireplumber-module-metadata, type = module }}
      {{ name = libwireplumber-module-default-nodes, type = module }}"""))
    return ["-c", "streamlux-policy.conf"]


@contextmanager
def isolated_pipewire(work, desktop):
    if desktop == "wayland":
        # GTK still needs the compositor's socket after PipeWire is isolated below.
        socket = Path(os.environ["XDG_RUNTIME_DIR"]) / os.environ["WAYLAND_DISPLAY"]
        os.environ["WAYLAND_DISPLAY"] = str(socket)
    runtime = work / "run"
    config = work / "config"
    state = work / "state"
    runtime.mkdir(mode=0o700)
    config.mkdir()
    state.mkdir()
    os.environ.update(XDG_RUNTIME_DIR=str(runtime), PIPEWIRE_RUNTIME_DIR=str(runtime),
                      PIPEWIRE_REMOTE="pipewire-0", XDG_CONFIG_HOME=str(config), XDG_STATE_HOME=str(state))
    policy = wireplumber_policy(config)
    with process(["pipewire"], work / "pipewire.log"), process(["wireplumber", *policy], work / "wireplumber.log"):
        try:
            yield runtime
        except Exception:
            for log in sorted(work.glob("*.log")):
                print(log.name, log.read_text(errors="replace")[-2800:], file=sys.stderr)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", default="x11", choices=["x11", "wayland"])
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-sound-") as directory:
        work = Path(directory)
        with isolated_pipewire(work, args.desktop) as runtime:
            exercise(work, runtime, args.desktop, args.compact)


def exercise(work, runtime, desktop, compact):
    from streamlux.audio_devices import list_devices
    from streamlux.action_picker import ActionPicker
    from streamlux.model import Binding, Store
    from streamlux.sound_editor import SoundField
    from streamlux.soundboard import Gst
    from streamlux.ui import Application, GLib, Gtk

    context = GLib.MainContext.default()
    win = None

    def wait_until(predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.015)
        raise RuntimeError(f"Soundboard acceptance timed out. {win.activity[-6:] if win else ''}")

    wait_until(lambda: (runtime / "pipewire-0").is_socket())
    create_sink(OTHER, "FixtureOther")
    outputs = []
    list_devices("output", lambda choices, error: outputs.append(({name: node.label for name, node in choices.items()}, error)))
    wait_until(lambda: bool(outputs))
    assert outputs == [({OTHER: "FixtureOther"}, None)], outputs
    medium = tone(work / "Clip with spaces.wav", 1.65)
    short = tone(work / "Short.wav", .28)
    workspace = work / "workspace.json"
    app = Application(SimpleNamespace(config=workspace, preview=True, background=False))
    app.register(None)
    app.activate()
    win = app.window
    assert desktop in type(win.get_display()).__name__.casefold()
    if compact:
        win.set_default_size(960, 660)
    wait_until(win.get_mapped)
    win.pick("keys", "0,0")

    def children(widget, kind):
        item = widget.get_first_child()
        while item:
            if isinstance(item, kind):
                yield item
            item = item.get_next_sibling()

    kind = next(children(win.editor, ActionPicker))
    kind.set_selected([choice.name for choice in kind.choices].index("Play sound"))
    field = next(children(win.editor, SoundField))
    field.path.set_text(str(medium))
    field.volume.set_value(40)
    field.output_button.emit("clicked")
    dialog = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Choose audio output")
    controls = dialog.get_content_area().get_first_child()
    picker = next(children(controls, Gtk.DropDown))
    wait_until(lambda: picker.get_model().get_n_items() == 2)
    create_sink(TARGET, "FixtureCapture")
    wait_until(lambda: picker.get_model().get_n_items() == 3)
    choices = picker.get_model()
    picker.set_selected([choices.get_string(i) for i in range(3)].index("FixtureCapture"))
    dialog.response(Gtk.ResponseType.OK)
    save = next(item for item in children(win.editor, Gtk.Button) if item.get_label() == "Save binding")
    save.emit("clicked")
    binding = Store(workspace).load().profile.page.keys["0,0"]
    assert (binding.kind, binding.value, binding.settings["output"]) == ("sound", str(medium), TARGET)

    captures = (work / "selected.wav", work / "other.wav")

    def record(node, path):
        return process(["pw-record", "--target", node, "--rate", "48000", "--channels", "2", "--format", "s16",
                        "-P", "{ stream.capture.sink=true }", str(path)], path.with_suffix(".log"))

    with record(TARGET, captures[0]), record(OTHER, captures[1]):
        wait_until(lambda: all(path.is_file() for path in captures))
        win.on_hardware("keys", 0, "press", True)
        wait_until(lambda: any(clip.playing for clip in win.soundboard.clips))
        assert win.stop_sounds.get_visible()
        wait_until(lambda: not win.soundboard.clips)
    recorded = [peak(path) for path in captures]
    assert recorded[0] in range(3400, 3801) and recorded[1] == 0, recorded
    print("The open soundboard picker listed the newly connected output.")
    print("Selected output and gain verified from recorded samples", recorded)

    from streamlux.importer import read_profiles

    original_output = "Studio Headphones (Windows)"
    imported_path = work / "Windows Soundboard.streamDeckProfile"
    with zipfile.ZipFile(imported_path, "w") as archive:
        archive.writestr("profile.sdProfile/manifest.json", json.dumps({"Actions": {"0,0": {
            "UUID": "com.elgato.streamdeck.soundboard.playaudio", "Resources": {"file": "ding"},
            "Settings": {"outputType": original_output, "volume": 40},
        }}}))
        archive.writestr("Resources/manifest.json", json.dumps({"resources": {"ding": {"file": "Ding.wav"}}}))
        archive.write(short, "Resources/Ding.wav")
    imported, = read_profiles(imported_path, sound_dir=win.store.sounds)
    imported_sound = imported.page.keys["0,0"]
    win.page.keys["2,0"] = imported_sound
    win.trigger(imported_sound, 1)
    assert not win.soundboard.clips, "The imported clip started before a Linux output was chosen"
    assert any("Choose a Linux audio output" in message and error for message, error in win.activity[-3:])
    win.pick("keys", "2,0")
    sound_field = next(children(win.editor, SoundField))
    assert sound_field.output_button.get_label() == "Choose a Linux audio device"
    assert any(original_output in text.get_text() for text in children(sound_field, Gtk.Label))

    def select_sound_output(name):
        sound_field.output_button.emit("clicked")
        window = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Choose audio output")
        picker = next(children(window.get_content_area().get_first_child(), Gtk.DropDown))
        wait_until(lambda: picker.get_model().get_n_items() == 3)
        picker.set_selected([item.get_string() for item in picker.get_model()].index(name))
        window.response(Gtk.ResponseType.OK)
        next(item for item in children(win.editor, Gtk.Button) if item.get_label() == "Save binding").emit("clicked")
        win.pick("keys", "2,0")
        return Store(workspace).load().profile.page.keys["2,0"]

    saved = select_sound_output("FixtureCapture")
    assert saved.settings["output"] == TARGET and saved.settings["output_label"] == "FixtureCapture"
    assert saved.settings["outputType"] == original_output
    sound_field = next(children(win.editor, SoundField))
    assert sound_field.output_button.get_label() == "FixtureCapture"

    nodes = []
    list_devices("output", lambda choices, _: nodes.append(choices))
    wait_until(lambda: bool(nodes))
    subprocess.run(["wpctl", "set-default", str(nodes[0][OTHER].id)], check=True, timeout=5)

    def captured_sound(sound, label):
        primary, alternate = (work / f"{label}-{name}.wav" for name in ("selected", "other"))
        with record(TARGET, primary), record(OTHER, alternate):
            wait_until(lambda: primary.is_file() and alternate.is_file())
            win.trigger(sound, 1)
            wait_until(lambda: any(clip.playing for clip in win.soundboard.clips))
            wait_until(lambda: not win.soundboard.clips)
        return peak(primary), peak(alternate)

    selected, other = captured_sound(saved, "imported")
    assert selected in range(3400, 3801) and other == 0, (selected, other)
    default = select_sound_output("System default")
    assert default.settings["output"] == default.settings["output_label"] == ""
    assert default.settings["outputType"] == original_output
    assert next(children(win.editor, SoundField)).output_button.get_label() == "System default"
    selected, other = captured_sound(default, "imported-default")
    assert selected == 0 and other in range(3400, 3801), (selected, other)
    print("Imported sound required a Linux output, honored both explicit routes, and retained its Windows output.")

    countdown = Binding("countdown", "Tea", "1")
    win.page.keys["1,0"] = countdown
    alarms = [work / "Alarm.wav", work / "Alarm-other.wav"]
    with record(TARGET, alarms[0]), record(OTHER, alarms[1]):
        wait_until(lambda: all(path.is_file() for path in alarms))
        win.trigger(countdown, 1)
        wait_until(lambda: any(clip.playing for clip in win.soundboard.clips))
        wait_until(lambda: not win.soundboard.clips)
    assert max(map(peak, alarms)) > 2500
    assert win.activity.count(("Tea finished", False)) == 1
    print("Countdown chime produced audio on the private PipeWire server")

    for extension, encoder in (("flac", "flacenc"), ("mp3", "lamemp3enc"), ("m4a", "avenc_aac ! mp4mux")):
        source = encode(Gst, medium, work / f"Clip.{extension}", encoder)
        capture = work / f"Capture-{extension}.wav"
        with record(TARGET, capture):
            wait_until(capture.is_file)
            win.trigger(Binding("sound", f"{extension} fixture", str(source), settings={"output": TARGET}), 1)
            wait_until(lambda: any(clip.playing for clip in win.soundboard.clips))
            wait_until(lambda: not win.soundboard.clips)
        assert peak(capture) > 2500, extension
    print("WAV, FLAC, MP3 and AAC in M4A produced audio")

    def play(mode, path=medium, **settings):
        win.trigger(Binding("sound", "Mode fixture", str(path),
                            settings={"actionType": mode, "output": TARGET, **settings}), 1)

    play(0)
    wait_until(lambda: any(clip.playing for clip in win.soundboard.clips))
    play(0)
    wait_until(lambda: sum(clip.playing for clip in win.soundboard.clips) == 2)
    win.stop_sounds.emit("clicked")
    assert not win.soundboard.clips

    play(2)
    wait_until(lambda: any(clip.playing for clip in win.soundboard.clips))
    original, = win.soundboard.clips
    play(2)
    assert original.closed
    wait_until(lambda: any(clip.playing for clip in win.soundboard.clips))
    win.trigger(Binding("stop_sound"), 1)
    assert not win.soundboard.clips

    play(1, fadeType=3, fadeLen=1)
    wait_until(lambda: any(clip.playing for clip in win.soundboard.clips))
    fading, = win.soundboard.clips
    assert fading.player.get_property("volume") < .2
    wait_until(lambda: fading.player.get_property("volume") >= .2)
    play(1, fadeType=3, fadeLen=1)
    assert fading.stopping is not None
    wait_until(lambda: not win.soundboard.clips)

    play(3, short)
    wait_until(lambda: any(clip.playing for clip in win.soundboard.clips))
    start = time.monotonic()
    wait_until(lambda: time.monotonic() - start > .85)
    assert len(win.soundboard.clips) == 1
    play(3, short)
    assert not win.soundboard.clips

    sound = Binding("sound", "Sequence clip", str(short), settings={"wait_sound": True, "output": TARGET})
    sequence = Binding("sequence", "Audio sequence", steps=[sound, Binding("brightness", value="-10")])
    win.trigger(sequence, 1)
    wait_until(lambda: any(clip.playing for clip in win.soundboard.clips))
    assert win.workspace.brightness == 70 and win.sequences.active
    wait_until(lambda: not win.sequences.active)
    assert win.workspace.brightness == 60 and ("Audio sequence completed", False) in win.activity

    win.trigger(Binding("sound", "Unavailable route", str(short),
                        settings={"output": "missing-streamlux-fixture"}), 1)
    wait_until(lambda: not win.soundboard.clips)
    assert any(error and "Unavailable route" in message for message, error in win.activity), win.activity[-4:]
    print("Soundboard editor, overlap, restart, fade, loop, stop, sequence completion and missing output passed")
    exercise_devices(win, wait_until, children)
    exercise_applications(work, win, wait_until, children)
    exercise_mixer(work, win, wait_until)
    app.close_application()


def exercise_devices(win, wait_until, children):
    from streamlux.audio_devices import list_devices
    from streamlux.audio_editor import AudioField
    from streamlux.action_picker import ActionPicker
    from streamlux.model import Binding, Store
    from streamlux.ui import Gtk

    mic = "streamlux-test-mic"
    create_sink(mic, "FixtureMic", "Audio/Source")

    def list_nodes(kind):
        found = []
        list_devices(kind, lambda devices, error: found.append((devices, error)))
        wait_until(lambda: bool(found))
        nodes, error = found[0]
        assert error is None, error
        return {name: str(node.id) for name, node in nodes.items()}

    def wpctl(*args):
        return subprocess.check_output(["wpctl", *args], text=True, timeout=5).strip()

    ids = {**list_nodes("output"), **list_nodes("input")}
    assert set(ids) == {TARGET, OTHER, mic}, ids
    wpctl("set-default", ids[OTHER])
    wpctl("set-default", ids[mic])
    for name, percent in ((TARGET, "35%"), (OTHER, "80%"), (mic, "55%")):
        wpctl("set-volume", ids[name], percent)
        wpctl("set-mute", ids[name], "0")

    def value(name):
        return wpctl("get-volume", ids[name])

    def output_picker(audio):
        audio.target.emit("clicked")
        dialog = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Choose audio output")
        picker = next(children(dialog.get_content_area().get_first_child(), Gtk.DropDown))
        wait_until(lambda: picker.get_model().get_n_items() == 3)
        return dialog, picker

    def choose_output(audio, label):
        dialog, picker = output_picker(audio)
        choices = [item.get_string() for item in picker.get_model()]
        picker.set_selected(choices.index(label))
        dialog.response(Gtk.ResponseType.OK)

    def editor_button(title):
        return next(w for w in children(win.editor, Gtk.Button) if w.get_label() == title)

    def save_device_key():
        editor_button("Save binding").emit("clicked")
        win.pick("keys", "0,0")
        return Store(win.store.path).load().profile.page.keys["0,0"]

    win.pick("keys", "0,0")
    combo = next(children(win.editor, ActionPicker))
    combo.set_selected([choice.name for choice in combo.choices].index("Control audio device"))
    audio = next(children(win.editor, AudioField))
    dialog, picker = output_picker(audio)
    picker.set_selected([item.get_string() for item in picker.get_model()].index("FixtureCapture"))
    duplicate = "streamlux-test-a-duplicate"
    create_sink(duplicate, "FixtureCapture")
    wait_until(lambda: picker.get_model().get_n_items() == 4)
    assert picker.get_selected_item().get_string() == f"FixtureCapture · {TARGET}"
    duplicate_id = list_nodes("output")[duplicate]
    subprocess.run(["pw-cli", "destroy", duplicate_id], check=True, capture_output=True, timeout=5)
    wait_until(lambda: picker.get_model().get_n_items() == 3)
    assert picker.get_selected_item().get_string() == "FixtureCapture"
    dialog.response(Gtk.ResponseType.OK)
    audio.operation.set_selected(1)
    audio.amount.set_value(32)
    saved = save_device_key()
    assert saved.kind == "audio_device" and saved.settings["audio_target"] == TARGET and saved.value == "32"
    assert saved.settings.get("audio_label") == "FixtureCapture", saved.settings
    audio = next(children(win.editor, AudioField))
    assert audio.target.get_label() == "FixtureCapture"
    keys = win.console.get_first_child()
    assert any("Set FixtureCapture" in (key.get_tooltip_text() or "") for key in children(keys, Gtk.Button))

    def settled():
        return (win.audio_devices.active is None and not win.audio_devices.queue
                and win.audio_devices.source is None)

    win.on_hardware("keys", 0, "press", True)
    wait_until(settled)
    assert value(TARGET) == "Volume: 0.32" and value(OTHER) == "Volume: 0.80"
    choose_output(audio, "System default")
    saved = save_device_key()
    assert saved.settings["audio_target"] == "" and saved.settings["audio_label"] == "", saved.settings
    audio = next(children(win.editor, AudioField))
    assert audio.target.get_label() == "System default"
    choose_output(audio, "FixtureCapture")
    saved = save_device_key()
    assert saved.settings["audio_label"] == "FixtureCapture", saved.settings

    def binding(operation, kind="output", target=TARGET, amount=""):
        return Binding("audio_device", value=amount, settings={"audio_operation": operation,
                       "audio_kind": kind, "audio_target": target})

    win.choose_dial(0, "press")
    editor_button("Set up volume dial").emit("clicked")
    target = next(children(win.editor, Gtk.DropDown))
    target.set_selected(1)
    assert target.get_selected_item().get_string() == "Audio device"
    audio = next(children(win.editor, AudioField))
    assert audio.operations == ("adjust",) and not audio.operation.get_visible()
    choose_output(audio, "FixtureCapture")
    editor_button("Save binding").emit("clicked")
    dial = Store(win.store.path).load().profile.page
    assert dial.dial_binding(0, "cw") == dial.dial_binding(0, "ccw")
    assert dial.dial_binding(0, "cw").settings["audio_target"] == TARGET
    assert dial.dial_binding(0, "press").settings["audio_target"] == TARGET
    for ticks in (3, -1, 2):
        win.on_hardware("dials", 0, "turn", ticks)
    wait_until(settled)
    assert value(TARGET) == "Volume: 0.52"
    win.on_hardware("dials", 0, "turn", 25)
    wait_until(settled)
    assert value(TARGET) == "Volume: 1.00"

    sequence = Binding("sequence", "Mute input fixture", steps=[
        binding("toggle", kind="input", target=""), binding("adjust", kind="input", target="", amount="-10")])
    win.trigger(sequence, 1)
    wait_until(lambda: settled() and not win.sequences.active)
    assert ("Mute input fixture completed", False) in win.activity
    assert value(mic) == "Volume: 0.45 [MUTED]"
    assert value(TARGET) == "Volume: 1.00" and value(OTHER) == "Volume: 0.80"

    win.audio_devices.control(binding("unmute", kind="input", target=mic), 1).cancel()
    wait_until(settled)
    assert value(mic) == "Volume: 0.45 [MUTED]"

    subprocess.run(["pw-cli", "destroy", ids[TARGET]], check=True, capture_output=True, timeout=5)
    dialog, picker = output_picker(next(children(win.editor, AudioField)))
    assert picker.get_selected_item().get_string() == "FixtureCapture (unavailable)"
    win.trigger(binding("mute"), 1)
    wait_until(settled)
    assert any(error and f"Audio device {TARGET} is unavailable" in message
               for message, error in win.activity), win.activity[-4:]
    assert value(OTHER) == "Volume: 0.80" and value(mic) == "Volume: 0.45 [MUTED]"
    create_sink(TARGET, "FixtureCapture")
    wait_until(lambda: picker.get_selected_item().get_string() == "FixtureCapture")
    dialog.response(Gtk.ResponseType.CANCEL)
    ids.update(list_nodes("output"))
    win.trigger(binding("set", amount="27"), 1)
    wait_until(settled)
    assert value(TARGET).startswith("Volume: 0.27"), value(TARGET)
    win.deck_page.clear_dial(0)
    print("Volume dial setup selected a named output and saved both turns and mute for that output.")
    print("The named device survived save and reopen, fallback to default, and temporary unavailability.")
    print("The open device picker followed connections, disambiguated duplicate names, and kept its selection.")
    print("Audio device editor, counted dial turns, microphone isolation, missing device, and reconnection passed")


def exercise_applications(work, win, wait_until, children):
    from test_hardware import Deck

    from streamlux.audio_devices import list_applications
    from streamlux.audio_editor import AudioField
    from streamlux.action_picker import ActionPicker
    from streamlux.model import Binding, Store
    from streamlux.ui import Gtk

    app_id, other_id = "org.streamlux.Fixture", "org.streamlux.Other"
    target, other = f"id:{app_id}", f"id:{other_id}"
    clip = work / "Silent playback.wav"
    with wave.open(str(clip), "wb") as writer:
        writer.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\0" * (30 * 48000 * 4))

    def player(identity, name):
        props = f'{{ application.id = {identity} application.name = "Fixture Player" node.name = {name} }}'
        return process(["pw-play", "--target", OTHER, "-P", props, str(clip)], work / f"{name}.log")

    def applications():
        results = []
        list_applications(lambda values, error: results.append((values, error)))
        wait_until(lambda: bool(results))
        values, error = results[0]
        assert error is None, error
        return values

    def wpctl(*args):
        return subprocess.check_output(["wpctl", *args], text=True, timeout=5).strip()

    def settled():
        return (win.audio_devices.active is None and not win.audio_devices.queue
                and win.audio_devices.source is None)

    def feedback(text):
        key = panel.buttons[("keys", 0)]
        dial = panel.buttons[("dials", 0)]
        lines = text.replace(" · ", "\n")
        return (text in key.get_tooltip_text() and dial.get_child().caption.get_label().startswith(lines)
                and any(face.get_text() == lines for _, face in win.audio_widgets))

    win.pick("keys", "0,0")
    combo = next(children(win.editor, ActionPicker))
    combo.set_selected([choice.name for choice in combo.choices].index("Control application audio"))
    audio = next(children(win.editor, AudioField))
    assert not audio.kind.get_visible()
    def editor_button(title):
        return next(w for w in children(win.editor, Gtk.Button) if w.get_label() == title)

    save = editor_button("Save binding")
    save.emit("clicked")
    assert win.page.keys["0,0"].kind != "audio_app"
    audio.target.emit("clicked")
    chooser = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Choose playback application")
    controls = chooser.get_content_area().get_first_child()
    picker = next(children(controls, Gtk.DropDown))
    status = next(children(controls, Gtk.Label))
    wait_until(lambda: status.get_text() == "Start playing audio in an application. It will appear here.")
    assert not chooser.get_widget_for_response(Gtk.ResponseType.OK).get_sensitive()

    with player(other_id, "fixture-other-player"):
        wait_until(lambda: picker.get_sensitive() and picker.get_model().get_n_items() == 1)
        picker.set_selected(0)
        with player(app_id, "fixture-main-player"), player(app_id, "fixture-second-player"):
            wait_until(lambda: (values := applications()).get(target) is not None
                       and len(values[target].streams) == 2 and other in values)
            wait_until(lambda: picker.get_model().get_n_items() == 2)
            assert picker.get_selected_item().get_string() == f"Fixture Player · {other_id}"
            with player("org.streamlux.Temporary", "fixture-temporary-player"):
                wait_until(lambda: picker.get_model().get_n_items() == 3)
            wait_until(lambda: picker.get_model().get_n_items() == 2)
            assert picker.get_selected_item().get_string() == f"Fixture Player · {other_id}"
            expected = f"Fixture Player · {app_id}"
            picker.set_selected(next(i for i in range(2) if picker.get_model().get_string(i) == expected))
            chooser.response(Gtk.ResponseType.OK)
            audio.operation.set_selected(1)
            audio.amount.set_value(30)
            save.emit("clicked")
            saved = Store(win.store.path).load().profile.page.keys["0,0"]
            assert (saved.kind, saved.settings["audio_target"], saved.value) == ("audio_app", target, "30")

            def app_binding(operation, amount=""):
                settings = {**saved.settings, "audio_operation": operation}
                return Binding("audio_app", value=amount, settings=settings)

            deck = Deck("audio-fixture", "audio-fixture-plus")
            win.hardware.manager = SimpleNamespace(enumerate=lambda: [deck])
            win.hardware.identify = lambda item: item.identity
            win.hardware.scan()
            win.hardware.open(deck.id())
            win.choose_dial(0, "press")
            editor_button("Set up volume dial").emit("clicked")
            volume_target = next(children(win.editor, Gtk.DropDown))
            volume_target.set_selected(2)
            assert volume_target.get_selected_item().get_string() == "Playback application"
            audio = next(children(win.editor, AudioField))
            assert audio.operations == ("adjust",) and not audio.operation.get_visible()
            audio.amount.set_value(4)

            def choose_playback(identity):
                audio = next(children(win.editor, AudioField))
                audio.target.emit("clicked")
                chooser = next(window for window in Gtk.Window.list_toplevels()
                               if window.get_title() == "Choose playback application")
                picker = next(children(chooser.get_content_area().get_first_child(), Gtk.DropDown))
                wait_until(lambda: picker.get_sensitive() and picker.get_model().get_n_items() == 2)
                title = f"Fixture Player · {identity}"
                picker.set_selected(next(i for i, item in enumerate(picker.get_model()) if item.get_string() == title))
                chooser.response(Gtk.ResponseType.OK)

            choose_playback(app_id)
            editor_button("Save binding").emit("clicked")

            def assert_volume_target(target_id):
                dial = Store(win.store.path).load().profile.page
                for mode in ("cw", "ccw", "press"):
                    saved = dial.dial_binding(0, mode)
                    assert saved.kind == "audio_app" and saved.settings["audio_target"] == target_id
                    assert (saved.settings["audio_operation"], saved.value) == (
                        ("toggle", "") if mode == "press" else ("adjust", "4"))

            assert_volume_target(target)
            win.choose_dial(0, "ccw")
            choose_playback(other_id)
            editor_button("Save binding").emit("clicked")
            assert_volume_target(other)
            win.change_history(True)
            assert_volume_target(target)
            print("Volume dial setup and retargeting kept both turns and mute on the selected playback application.")
            win.open_control_panel()
            panel = win.panel
            wait_until(lambda: panel.get_mapped() and panel.buttons.get(("keys", 0)) is not None)
            wait_until(lambda: win.audio_monitor.ready and deck.strip is not None)

            values = applications()
            ids = [str(stream.id) for stream in values[target].streams]
            unrelated = str(values[other].streams[0].id)
            wpctl("set-volume", unrelated, "76%")
            wpctl("set-mute", unrelated, "0")
            output = "@DEFAULT_AUDIO_SINK@"
            output_before = wpctl("get-volume", output)
            win.on_hardware("keys", 0, "press", True)
            wait_until(settled)
            assert [wpctl("get-volume", stream) for stream in ids] == ["Volume: 0.30"] * 2
            wait_until(lambda: feedback("30%"))
            key_face, strip_face = deck.key_images[0], deck.strip
            for ticks in (3, -1, 2):
                win.on_hardware("dials", 0, "turn", ticks)
            wait_until(settled)
            assert [wpctl("get-volume", stream) for stream in ids] == ["Volume: 0.46"] * 2
            wait_until(lambda: feedback("46%") and deck.key_images[0] != key_face and deck.strip != strip_face)

            strip_button, _ = panel.dial_feedback[0]
            assert strip_button.get_visible() and strip_button.get_label() == "Mute"
            strip_button.emit("clicked")
            wait_until(lambda: feedback("Muted · 46%") and strip_button.get_label() == "Unmute")
            strip_button.emit("clicked")
            wait_until(lambda: feedback("46%") and strip_button.get_label() == "Mute")
            assert wpctl("get-volume", unrelated) == "Volume: 0.76"

            wpctl("set-volume", ids[0], "23%")
            wpctl("set-mute", ids[0], "1")
            wait_until(lambda: feedback("Some muted · 23–46%"))
            win.trigger(app_binding("toggle"), 1)
            wait_until(settled)
            assert [wpctl("get-volume", stream) for stream in ids] == ["Volume: 0.23 [MUTED]", "Volume: 0.46 [MUTED]"]
            wait_until(lambda: feedback("Muted · 23–46%"))
            old_monitor = win.audio_monitor.process
            old_monitor.force_exit()
            wait_until(lambda: feedback("Audio unavailable"))
            wait_until(lambda: win.audio_monitor.process is not old_monitor and feedback("Muted · 23–46%"))
            win.trigger(Binding("sequence", "Unmute playback group", steps=[app_binding("toggle"),
                                                                            app_binding("set", "37")]), 1)
            wait_until(lambda: settled() and not win.sequences.active)
            assert [wpctl("get-volume", stream) for stream in ids] == ["Volume: 0.37"] * 2
            assert ("Unmute playback group completed", False) in win.activity
            wait_until(lambda: feedback("37%"))

        wait_until(lambda: feedback("No playback"))
        win.trigger(app_binding("set", "38"), 1)
        wait_until(settled)
        assert any(error and "has no active playback" in message for message, error in win.activity)
        with player(app_id, "fixture-restarted-player"):
            wait_until(lambda: target in applications())
            restarted = str(applications()[target].streams[0].id)
            win.trigger(Store(win.store.path).load().profile.page.keys["0,0"], 1)
            wait_until(settled)
            assert wpctl("get-volume", restarted).startswith("Volume: 0.30")
            wait_until(lambda: feedback("30%"))
        assert wpctl("get-volume", unrelated) == "Volume: 0.76"
        assert wpctl("get-volume", output) == output_before
    wait_until(lambda: feedback("No playback"))
    panel.close()
    win.set_deck_sleep(True)
    win.pick("keys", "0,0")
    audio = next(children(win.editor, AudioField))
    audio.target.emit("clicked")
    chooser = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Choose playback application")
    wait_until(chooser.get_mapped)
    win.set_visible(False)
    assert not chooser.get_mapped()
    assert win.audio_monitor.process is None and win.audio_monitor.retry_source is None
    win.present()
    wait_until(lambda: win.audio_monitor.ready)
    print("Application volume and mute redrew the editor, controls, USB key and strip and recovered after monitor loss")
    print("Live application picker, grouped turns, virtual strip mute, sequence completion, restart and mixer isolation passed")


def exercise_mixer(work, win, wait_until):
    from streamlux.audio_devices import list_applications, playback_applications
    from streamlux.hardware import PREVIEWS
    from streamlux.model import Binding

    deck = win.hardware.deck
    win.set_deck_sleep(False)
    home = win.page
    home.keys["3,1"] = Binding("audio_mixer")
    win.save()
    win.refresh()
    workspace = win.store.path.read_bytes()
    clip = work / "Silent playback.wav"

    def player(tag):
        props = f'{{ application.id = org.streamlux.{tag} application.name = "Player {tag}" node.name = mixer-{tag} }}'
        return process(["pw-play", "--target", OTHER, "-P", props, str(clip)], work / f"mixer-{tag}.log")

    def press(index):
        deck.key_callback(deck, index, True)
        deck.key_callback(deck, index, False)

    def wpctl(*args):
        return subprocess.check_output(["wpctl", *args], text=True, timeout=5).strip()

    def stream_id(target):
        results = []
        list_applications(lambda values, error: results.append((values, error)))
        wait_until(lambda: bool(results))
        applications, error = results[0]
        assert error is None, error
        return str(applications[target].streams[0].id)

    def feedback(text):
        return text in panel.buttons[("keys", 0)].get_tooltip_text()

    press(7)
    wait_until(lambda: win.mixer is not None and win.deck_page.name == "No apps playing audio")
    assert win.page is home and win.panel is None
    win.open_control_panel()
    panel = win.panel
    wait_until(lambda: panel.get_mapped() and panel.buttons[("keys", 0)].get_tooltip_text().endswith("Play audio"))
    assert not panel.buttons[("keys", 0)].get_sensitive()

    with ExitStack() as playback:
        first = playback.enter_context(player("First"))
        first_target = "id:org.streamlux.First"
        wait_until(lambda: first_target in win.audio_monitor.applications and "0:press" in win.deck_page.dials)
        assert win.deck_page.dials["0:press"].settings["audio_target"] == first_target
        first_id = stream_id(first_target)
        wpctl("set-volume", first_id, "40%")
        wpctl("set-mute", first_id, "0")
        deck.dial_callback(deck, 0, SimpleNamespace(name="TURN"), 2)
        wait_until(lambda: feedback("50%"))
        volume_button, volume_preview = panel.dial_feedback[0]
        wait_until(lambda: volume_preview.frame is not None and "50%" in volume_button.get_tooltip_text())
        unmuted_frame = volume_preview.frame
        unmuted_strip = deck.strip
        deck.touch_callback(deck, SimpleNamespace(name="SHORT"), {"x": 75, "y": 20})
        wait_until(lambda: feedback("Muted · 50%")
                   and panel.buttons[("dials", 0)].get_child().caption.get_label() == "Unmute")
        wait_until(lambda: "Muted · 50%" in volume_button.get_tooltip_text()
                   and volume_preview.frame != unmuted_frame and deck.strip != unmuted_strip)
        assert wpctl("get-volume", first_id) == "Volume: 0.50 [MUTED]"

        for tag in ("Apple", "Blue", "Cyan", "Gold"):
            playback.enter_context(player(tag))
        wait_until(lambda: win.deck_page.name == "1 of 2" and panel.pages["next"].get_sensitive())
        assert win.deck_page.dials["0:press"].settings["audio_target"] == first_target
        page_offset = 88 * 200 * 3
        wait_until(lambda: "Mixer page 1 of 2" in volume_button.get_tooltip_text())
        first_page = volume_preview.frame[page_offset:]
        deck.touch_callback(deck, SimpleNamespace(name="DRAG"), {"x": 686, "y": 91, "x_out": 94, "y_out": 91})
        wait_until(lambda: win.deck_page.name == "2 of 2" and panel.title_text.get_label().endswith("2 of 2"))
        assert "Mixer page 2 of 2" in volume_button.get_tooltip_text()
        assert volume_preview.frame[page_offset:] != first_page
        second_target = win.deck_page.dials["0:press"].settings["audio_target"]
        assert second_target != first_target
        second_id = stream_id(second_target)
        wpctl("set-volume", second_id, "60%")
        panel.buttons[("ccw", 0)].emit("clicked")
        wait_until(lambda: feedback("55%"))
        assert wpctl("get-volume", first_id) == "Volume: 0.50 [MUTED]"

        panel.pages["previous"].emit("clicked")
        wait_until(lambda: panel.title_text.get_label().endswith("1 of 2"))
        assert volume_preview.frame[page_offset:] == first_page
        apple = stream_id("id:org.streamlux.Apple")
        blue = stream_id("id:org.streamlux.Blue")
        wpctl("set-mute", apple, "0")
        wpctl("set-mute", blue, "1")
        deck.touch_callback(deck, SimpleNamespace(name="LONG"), {"x": 75, "y": 20})
        wait_until(lambda: feedback("Solo · Player First") and "[MUTED]" in wpctl("get-volume", apple))
        assert wpctl("get-volume", first_id) == "Volume: 0.50"
        with player("Late"):
            wait_until(lambda: "id:org.streamlux.Late" in win.audio_monitor.applications)
            late = stream_id("id:org.streamlux.Late")
            wait_until(lambda: "[MUTED]" in wpctl("get-volume", late))
            panel.dial_touch(0, (75, 20), hold=True)
            wait_until(lambda: not win.audio_devices.solo_target and "[MUTED]" not in wpctl("get-volume", late))
            assert "[MUTED]" not in wpctl("get-volume", apple)
            assert "[MUTED]" in wpctl("get-volume", blue)
            assert wpctl("get-volume", first_id) == "Volume: 0.50 [MUTED]"

        deck.touch_callback(deck, SimpleNamespace(name="LONG"), {"x": 75, "y": 20})
        wait_until(lambda: feedback("Solo · Player First") and "[MUTED]" in wpctl("get-volume", apple))
        first.terminate()
        first.wait(timeout=5)
        wait_until(lambda: feedback("No playback") and not win.audio_devices.solo_target)
        assert "[MUTED]" not in wpctl("get-volume", apple)
        assert "[MUTED]" in wpctl("get-volume", blue)
        assert win.deck_page.dials["0:press"].settings["audio_target"] == first_target
        playback.enter_context(player("First"))
        wait_until(lambda: first_target in win.audio_monitor.applications)
        renewed = stream_id(first_target)
        wpctl("set-volume", renewed, "43%")
        wpctl("set-mute", renewed, "0")
        wait_until(lambda: feedback("43%"))
        deck.touch_callback(deck, SimpleNamespace(name="LONG"), {"x": 75, "y": 20})
        wait_until(lambda: win.audio_devices.solo_target == first_target and "[MUTED]" in wpctl("get-volume", apple))
        press(6)
        wait_until(lambda: win.mixer is None and win.deck_page is home and not panel.pages["back"].get_sensitive())
        wait_until(lambda: not win.audio_devices.solo_target)
        assert "[MUTED]" not in wpctl("get-volume", apple)
        assert "[MUTED]" in wpctl("get-volume", blue)
        assert win.store.path.read_bytes() == workspace

    win.hardware.close()
    win.preview = PREVIEWS[2]
    win.refresh()
    wait_until(lambda: win.audio_monitor.ready and not playback_applications(win.audio_monitor.entries.values()))
    with player("Virtual"):
        win.mixer_button.emit("clicked")
        target = "id:org.streamlux.Virtual"
        wait_until(lambda: win.mixer is not None and target in win.audio_monitor.applications
                   and panel.layout.columns == 3 and panel.pages["back"].get_sensitive())
        assert win.deck_page.keys["1,0"].settings["audio_target"] == target
        node = stream_id(target)
        wpctl("set-volume", node, "30%")
        wait_until(lambda: "30%" in panel.buttons[("keys", 1)].get_tooltip_text())
        panel.buttons[("keys", 2)].emit("clicked")
        wait_until(lambda: "35%" in panel.buttons[("keys", 1)].get_tooltip_text())
        assert wpctl("get-volume", node).startswith("Volume: 0.35")
        panel.pages["back"].emit("clicked")
        wait_until(lambda: win.mixer is None and panel.title_text.get_label().endswith(home.name))
    assert win.store.path.read_bytes() == workspace
    panel.close()
    print("Application mixer discovered and paged playback apps, retained slots, routed USB and virtual input, and restored the profile")
    print("Solo followed new playback streams and restored original mute states on hold, app exit, and mixer close")


if __name__ == "__main__":
    main()
