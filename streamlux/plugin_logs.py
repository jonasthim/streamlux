"""Bounded SDK diagnostics for the plugin settings view."""

import codecs
import os
import re
import stat
from collections import deque
from contextlib import suppress
from datetime import datetime
from heapq import nlargest

from gi.repository import Gio, GLib

MAX_ENTRIES = 200
MAX_LINE = 1024
READ_SIZE = 8192
MAX_LOG_FILES = 4
MAX_LOG_TAIL = 32 * 1024
OUTPUT_DRAIN_MS = 1000
ANSI_SEQUENCE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def readable(text):
    text = text.encode("utf-8", errors="replace").decode("utf-8")
    text = ANSI_SEQUENCE.sub("", text.replace("\r\n", "\n"))
    return CONTROL_CHARACTERS.sub("", text)


def clip_line(text):
    return text if len(text) <= MAX_LINE else text[:MAX_LINE] + "…"


class PluginLog:
    def __init__(self):
        self.entries = deque(maxlen=MAX_ENTRIES)

    def add(self, source, message, *, version=None):
        if isinstance(message, str) and (text := readable(clip_line(message)).strip()):
            stamp = datetime.now().astimezone().strftime("%H:%M:%S")
            if version:
                version_text = " ".join(readable(version[:64]).splitlines())
                text = f"[{version_text}] {text}"
            self.entries.append(f"{stamp}  {source}  {text}")

    def text(self):
        return "\n".join(self.entries)


class ProcessOutput:
    def __init__(self, process, log, version, finished):
        self.log = log
        self.version = version
        self.finished = finished
        self.cancellable = Gio.Cancellable()
        self.drain_source = None
        self.remaining = 2
        for channel, stream in (("stdout", process.get_stdout_pipe()), ("stderr", process.get_stderr_pipe())):
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            self._read(stream, (channel, decoder, ""))

    def _read(self, stream, state):
        stream.read_bytes_async(READ_SIZE, GLib.PRIORITY_DEFAULT_IDLE, self.cancellable, self._received, state)

    def _received(self, stream, result, state):
        if self.cancellable.is_cancelled():
            return
        channel, decoder, pending = state
        try:
            data = stream.read_bytes_finish(result).get_data()
        except GLib.Error as error:
            self.log.add("Streamlux", f"Could not read {channel}. {error.message}")
            data = b""
        lines = (pending + decoder.decode(data, final=not data)).split("\n")
        pending = lines.pop() if data else ""
        for line in lines[-MAX_ENTRIES:]:
            self.log.add(channel, line, version=self.version)
        if data:
            self._read(stream, (channel, decoder, clip_line(pending)))
        else:
            self.remaining -= 1
            if not self.remaining:
                self.close()

    def process_exited(self):
        if self.drain_source is None:
            self.drain_source = GLib.timeout_add(OUTPUT_DRAIN_MS, self._stop_draining)

    def _stop_draining(self):
        self.drain_source = None
        self.close()
        return GLib.SOURCE_REMOVE

    def close(self):
        if self.drain_source is not None:
            GLib.source_remove(self.drain_source)
            self.drain_source = None
        self.cancellable.cancel()
        self.finished()


def _read_tail(directory, name):
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            return ""
        offset = max(0, info.st_size - MAX_LOG_TAIL)
        handle.seek(max(0, offset - 1))
        partial = offset > 0 and handle.read(1) != b"\n"
        data = handle.read(MAX_LOG_TAIL)
    if partial and b"\n" in data:
        data = data.partition(b"\n")[2]
    return readable(data.decode(errors="replace")).rstrip()


def _regular_logs(entries):
    for entry in entries:
        if entry.name.endswith(".log"):
            with suppress(OSError):
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode):
                    yield info.st_mtime_ns, entry.name


def sdk_log_text(root):
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_DIRECTORY
    try:
        directory = os.open(root / "logs", flags)
    except OSError:
        return ""
    try:
        with os.scandir(directory) as entries:
            files = nlargest(MAX_LOG_FILES, _regular_logs(entries))
        sections = []
        for _, name in reversed(files):
            with suppress(OSError):
                if text := _read_tail(directory, name):
                    sections.append(f"{readable(name)}\n{text}")
        return "\n\n".join(sections)
    finally:
        os.close(directory)
