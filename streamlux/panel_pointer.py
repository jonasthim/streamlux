"""Read the cursor once when the controls are summoned on KDE Wayland."""

import json

from gi.repository import Gio, GLib

from .window_layout import WindowRequest, request_kwin

POINTER_SCRIPT = """
function locate(ready) {
    if (!ready) return;
    let result = "";
    try {
        const pointer = workspace.cursorPos;
        const screen = workspace.screenAt(pointer);
        const area = workspace.clientArea(KWin.PlacementArea, screen, workspace.currentDesktop);
        result = JSON.stringify([screen.name, pointer.x, pointer.y, area.x, area.y, area.width, area.height]);
    } finally {
        callDBus(@BUS@, @PATH@, "dev.streamlux.WindowPlacement", "Result", result);
    }
}
callDBus(@BUS@, @PATH@, "dev.streamlux.WindowPlacement", "Ready", locate);
"""


def near_pointer(point, bounds, size, gap):
    def axis(p, start, span, used):
        end = start + span
        before, after = p - start, end - p
        desired = p - gap - used if after < gap + used and before > after else p + gap
        return min(max(start, desired), start + max(0, span - used))

    x, y, width, height = bounds
    return axis(point[0], x, width, size[0]), axis(point[1], y, height, size[1])


def read_pointer(display, callback):
    request = WindowRequest(lambda _: None, timeout_ms=500)

    def received(value):
        try:
            output, x, y, left, top, width, height = json.loads(value or "null")
            point = (output, (int(x), int(y)), (int(left), int(top), int(width), int(height)))
        except (ValueError, TypeError, OverflowError):
            point = None
        callback(point)

    request.callback = received
    try:
        request_kwin(Gio.bus_get_sync(Gio.BusType.SESSION), display, POINTER_SCRIPT, request)
    except (OSError, ValueError, GLib.Error):
        request.cancel()
        return None
    return request
