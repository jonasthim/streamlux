"""Verify the Soundboard and capture its output on a private PipeWire server."""

import argparse
import math
import os
import struct
import subprocess
import sys
import tempfile
import time
import wave
from contextlib import contextmanager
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


def create_sink(name, label):
    properties = ("{ factory.name=support.null-audio-sink media.class=Audio/Sink object.linger=true "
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))

    with tempfile.TemporaryDirectory(prefix="streamlux-sound-") as directory:
        work = Path(directory)
        runtime = work / "run"
        config = work / "config"
        runtime.mkdir(mode=0o700)
        config.mkdir()
        os.environ.update(XDG_RUNTIME_DIR=str(runtime), PIPEWIRE_RUNTIME_DIR=str(runtime),
                          PIPEWIRE_REMOTE="pipewire-0", XDG_CONFIG_HOME=str(config))
        help_text = subprocess.check_output(["wireplumber", "--help"], text=True)
        policy = ["--profile=policy"] if "--profile" in help_text else ["-c", "policy.conf"]
        with process(["pipewire"], work / "pipewire.log"), process(["wireplumber", *policy], work / "wireplumber.log"):
            try:
                exercise(work, runtime)
            except Exception:
                for log in sorted(work.glob("*.log")):
                    print(log.name, log.read_text(errors="replace")[-2800:], file=sys.stderr)
                raise


def exercise(work, runtime):
    from streamlux.model import Binding, Store
    from streamlux.sound_editor import SoundField
    from streamlux.soundboard import Gst, list_outputs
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
    create_sink(TARGET, "FixtureCapture")
    create_sink(OTHER, "FixtureOther")
    outputs = []
    list_outputs(lambda choices, error: outputs.append((choices, error)))
    wait_until(lambda: bool(outputs))
    assert outputs == [({TARGET: "FixtureCapture", OTHER: "FixtureOther"}, None)], outputs
    medium = tone(work / "Clip with spaces.wav", 1.65)
    short = tone(work / "Short.wav", .28)
    workspace = work / "workspace.json"
    app = Application(SimpleNamespace(config=workspace, preview=True, background=False))
    app.register(None)
    app.activate()
    win = app.window
    wait_until(win.get_mapped)
    win.pick("keys", "0,0")

    def children(widget, kind):
        item = widget.get_first_child()
        while item:
            if isinstance(item, kind):
                yield item
            item = item.get_next_sibling()

    kind = next(children(win.editor, Gtk.DropDown))
    labels = kind.get_model()
    kind.set_selected([labels.get_string(i) for i in range(labels.get_n_items())].index("Play sound"))
    field = next(children(win.editor, SoundField))
    field.path.set_text(str(medium))
    field.volume.set_value(40)
    field.output_button.emit("clicked")
    dialog = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Choose audio output")
    controls = dialog.get_content_area().get_first_child()
    picker = next(children(controls, Gtk.DropDown))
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
    print("Selected output and gain verified from recorded samples", recorded)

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
    app.close_application()
    print("Soundboard editor, overlap, restart, fade, loop, stop, sequence completion and missing output passed")


if __name__ == "__main__":
    main()
