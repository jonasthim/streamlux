"""Labels and grouping for a dial's displayed actions."""

from .actions import ACTIONS, dial_artwork_face, signed_step, switch_face_title
from .audio_devices import AUDIO_KINDS, volume_dial_bindings
from .audio_monitor import audio_title

DIAL_TRIGGER_MARKS = {"ccw": "‹", "press": "●", "cw": "›"}


def independent_dial_actions(bindings, stack=None):
    """Return left, press, and right actions when the dial needs separate labels."""
    if stack and stack.wheel:
        return {}
    slots = {mode: binding for mode in DIAL_TRIGGER_MARKS
             if (binding := bindings.get(mode)) and binding.kind != "empty"}
    press = slots.get("press")
    if len(slots) < 2 or (press and press.kind == "plugin" and not press.dial_keypad):
        return {}
    first = next(iter(slots.values()))
    if all(binding == first for binding in slots.values()):
        return {}
    if (clockwise := slots.get("cw")) and volume_dial_bindings(clockwise) == slots:
        return {}
    if slots.keys() == {"ccw", "cw"} and all(
            binding.kind == "scroll" and binding.settings.get("wheel_held_direction")
            for binding in slots.values()):
        return {}
    return slots


def dial_trigger_label(binding, mode):
    face = dial_artwork_face(binding)
    if face is not None and face is not binding:
        return " ".join(switch_face_title(face).split())
    if title := " ".join(binding.title.split()):
        return title
    if binding.kind == "mute":
        return "Mute"
    if binding.kind in AUDIO_KINDS or binding.kind == "volume":
        operation = binding.settings.get("audio_operation")
        try:
            if binding.kind == "volume" or operation == "adjust":
                amount = signed_step(binding.value) if binding.kind == "volume" else int(binding.value)
                step = -amount if mode == "ccw" else amount
                sign = "−" if step < 0 else "+"
                return f"{sign}{abs(step)}% · {audio_title(binding)}"
            if operation == "set":
                return f"Set {int(binding.value)}% · {audio_title(binding)}"
        except ValueError:
            return audio_title(binding)
        if operation in ("toggle", "mute", "unmute"):
            return f"{'Unmute' if operation == 'unmute' else 'Mute'} · {audio_title(binding)}"
    return ACTIONS[binding.kind][0]
