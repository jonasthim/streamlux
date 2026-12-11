"""Play local soundboard clips through PipeWire with per-control playback state."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from random import choice

import gi
from gi.repository import Gio, GLib

from .sound_assets import EXTENSIONS, SOUND_ID

try:
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
except (ImportError, ValueError):
    Gst = None

MODES = ("Overlap", "Play / stop", "Restart", "Loop / stop")
FADES = ("No fade", "Fade in", "Fade out", "Fade in and out")
START_TIMEOUT = 5
MAX_PLAYING = 24


def bounded(settings, key, upper, default):
    value = settings.get(key)
    return value if type(value) is int and 0 <= value <= upper else default


@dataclass(frozen=True)
class SoundOptions:
    mode: int
    volume: float
    fade: int
    seconds: int
    output: str

    @classmethod
    def from_settings(cls, settings):
        output = settings.get("output")
        return cls(bounded(settings, "actionType", 3, 1),
                   bounded(settings, "volume", 100, 50) / 100,
                   bounded(settings, "fadeType", 3, 0),
                   max(1, bounded(settings, "fadeLen", 5, 2)),
                   output if isinstance(output, str) else "")


def local_sound(value, asset, directory):
    if asset:
        if not isinstance(asset, str) or not SOUND_ID.fullmatch(asset):
            raise ValueError("This sound has an invalid workspace audio reference")
        source = directory / asset
    elif value:
        source = Path(value).expanduser()
        if not source.is_absolute():
            raise ValueError("Choose a local audio file or folder")
    else:
        raise ValueError("Choose a local audio file or folder for this sound")
    if source.is_dir() and not asset:
        clips = [path for path in source.iterdir() if path.suffix.casefold() in EXTENSIONS and path.is_file()]
        if clips:
            return choice(clips)
        raise ValueError("This folder contains no supported audio files")
    if source.suffix.casefold() not in EXTENSIONS or not source.is_file():
        raise ValueError("The audio file is missing or uses an unsupported format")
    return source


def list_outputs(done):
    timeout = None

    def completed(process, result):
        if timeout is not None:
            GLib.source_remove(timeout)
        try:
            _, output, _ = process.communicate_utf8_finish(result)
            if not process.get_successful():
                raise ValueError("Could not list PipeWire audio outputs")
            choices = {}
            for node in json.loads(output):
                props = (node.get("info") or {}).get("props") or {}
                if props.get("media.class") == "Audio/Sink" and (name := props.get("node.name")):
                    choices[name] = props.get("node.description") or props.get("node.nick") or name
        except (GLib.Error, ValueError, TypeError) as error:
            done({}, str(error))
            return
        done(choices, None)

    try:
        process = Gio.Subprocess.new(["pw-dump"], Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE)
    except GLib.Error:
        done({}, "Install the PipeWire utilities to list audio outputs")
        return

    def timed_out():
        nonlocal timeout
        timeout = None
        process.force_exit()
        return False

    timeout = GLib.timeout_add_seconds(5, timed_out)
    process.communicate_utf8_async(None, None, completed)


@dataclass
class SoundDelivery:
    stop: Callable[[], None]
    callback: Callable[[str | None], None] | None = None

    def cancel(self):
        self.callback = None
        self.stop()

    def finish(self, error):
        if self.callback is not None:
            self.callback(error)


class Clip:
    def __init__(self, path, title, slot, options, wait_for_end, board):
        self.path, self.title, self.slot = path, title, slot
        self.options, self.wait_for_end = options, wait_for_end
        self.board = board
        self.playing = False
        self.stopping = None
        self.closed = False
        self.delivery = SoundDelivery(self.close)
        self.player = Gst.ElementFactory.make("playbin")
        sink = Gst.ElementFactory.make("pipewiresink")
        if self.player is None or sink is None:
            raise ValueError("Install the GStreamer playback and PipeWire plug-ins to play soundboard clips")
        sink.set_property("client-name", "Streamlux Soundboard")
        properties = Gst.Structure.new_empty("props")
        properties.set_value("media.name", title)
        if options.output:
            sink.set_property("target-object", options.output)
            properties.set_value("node.dont-fallback", True)
            properties.set_value("node.dont-reconnect", True)
        sink.set_property("stream-properties", properties)
        self.player.set_property("audio-sink", sink)
        self.player.set_property("flags", 0x02 | 0x10)  # Audio and software volume.
        self.player.set_property("uri", path.resolve().as_uri())
        self.player.set_property("volume", 0.0 if options.fade & 1 else options.volume)
        self.bus = self.player.get_bus()
        self.bus.add_signal_watch()
        self.watch = self.bus.connect("message", self.message)
        self.timeout = None
        self.fade_timer = None

    def start(self):
        self.timeout = GLib.timeout_add_seconds(START_TIMEOUT, self.timed_out)
        if self.player.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            self.close()
            raise ValueError(f"{self.title} could not start playback")

    def timed_out(self):
        self.timeout = None
        self.close(f"{self.title} did not start. Check the file, codec and PipeWire output.")
        return False

    def message(self, _bus, message):
        if self.closed:
            return
        if message.type == Gst.MessageType.ERROR:
            error, _ = message.parse_error()
            self.close(f"{self.title} could not play. {error.message}")
        elif message.type == Gst.MessageType.EOS:
            if self.options.mode == 3 and self.stopping is None:
                if not self.player.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT, 0):
                    self.close(f"{self.title} could not loop")
            else:
                self.close()
        elif message.type == Gst.MessageType.STATE_CHANGED and message.src == self.player:
            _, state, _ = message.parse_state_changed()
            if state == Gst.State.PLAYING and not self.playing:
                self.started()

    def notify(self, error=None):
        if self.delivery is not None:
            delivery, self.delivery = self.delivery, None
            delivery.finish(error)
        elif error:
            self.board.report(error, True)

    def started(self):
        if self.player.get_property("n-audio") == 0:
            self.close("The selected file contains no audio stream")
            return
        self.playing = True
        GLib.source_remove(self.timeout)
        self.timeout = None
        if self.options.fade:
            self.fade_timer = GLib.timeout_add(25, self.fade)
        if not self.wait_for_end:
            self.notify()

    def stop(self):
        if not self.playing or not self.options.fade & 2 or self.stopping:
            self.close()
            return
        self.stopping = (GLib.get_monotonic_time(), self.player.get_property("volume"))

    def fade(self):
        if self.stopping:
            started, gain = self.stopping
            progress = (GLib.get_monotonic_time() - started) / (self.options.seconds * 1_000_000)
            if progress >= 1:
                self.fade_timer = None
                self.close()
                return False
            self.player.set_property("volume", gain * (1 - progress))
            return True
        known, position = self.player.query_position(Gst.Format.TIME)
        if known:
            length = self.options.seconds * Gst.SECOND
            factor = min(1.0, position / length) if self.options.fade & 1 else 1.0
            if self.options.fade & 2 and self.options.mode != 3:
                known, duration = self.player.query_duration(Gst.Format.TIME)
                if known:
                    factor = min(factor, max(0.0, (duration - position) / length))
            self.player.set_property("volume", self.options.volume * factor)
        return True

    def close(self, error=None):
        if self.closed:
            return
        self.closed = True
        for source in (self.timeout, self.fade_timer):
            if source is not None:
                GLib.source_remove(source)
        self.bus.disconnect(self.watch)
        self.bus.remove_signal_watch()
        self.player.set_state(Gst.State.NULL)
        self.board.clips.discard(self)
        self.board.changed()
        self.notify(error)


class Soundboard:
    def __init__(self, directory, report, changed):
        self.directory, self.report, self.changed = directory, report, changed
        self.clips = set()

    def play(self, binding, slot, *, wait=False):
        if Gst is None:
            raise ValueError("Install the GStreamer introspection libraries to play soundboard clips")
        options = SoundOptions.from_settings(binding.settings)
        previous = [clip for clip in self.clips if clip.slot == slot]
        if options.mode in {1, 3} and any(clip.stopping is None for clip in previous):
            for clip in previous:
                clip.stop()
            return None
        if len(self.clips) - (len(previous) if options.mode else 0) >= MAX_PLAYING:
            raise ValueError("Too many soundboard clips are playing")
        path = local_sound(binding.value, binding.settings.get("sound_asset"), self.directory)
        Gst.init(None)
        title = binding.title or path.name
        wait_for_end = wait and binding.settings.get("wait_sound") is True
        if wait_for_end and options.mode == 3:
            raise ValueError("Turn off wait for completion when looping a sound")
        clip = Clip(path, title, slot, options, wait_for_end, self)
        if options.mode:
            for current in previous:
                current.close()
        self.clips.add(clip)
        delivery = clip.delivery
        clip.start()
        self.changed()
        return delivery

    def stop(self):
        for clip in tuple(self.clips):
            clip.close()
