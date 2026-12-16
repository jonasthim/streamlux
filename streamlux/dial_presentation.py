"""Labels and grouping for a dial's displayed actions."""

from .actions import ACTIONS, dial_artwork_face, is_elgato_brightness_turn, signed_step, switch_face_title
from .audio_devices import AUDIO_KINDS, shared_volume_turn
from .audio_monitor import audio_title
from .media_players import MEDIA_DIAL_ROLES, MEDIA_LEGEND, media_dial_role

DIAL_TRIGGER_MARKS = {"ccw": "‹", "press": "●", "cw": "›"}


def shared_brightness_turn(bindings):
    clockwise = bindings.get("cw")
    if clockwise is not None and clockwise.kind == "brightness" and clockwise == bindings.get("ccw"):
        return clockwise
    return None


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
    if shared_volume_turn(slots) is not None:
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
    if binding.kind == "media_dial":
        return MEDIA_LEGEND[MEDIA_DIAL_ROLES.index(media_dial_role(binding.settings))]
    if binding.kind == "mute":
        return "Mute"
    if mode != "press" and is_elgato_brightness_turn(binding):
        return "Previous 5% increment" if mode == "ccw" else "Next 5% increment"
    uses_signed_step = binding.kind in {"volume", "brightness"}
    if uses_signed_step or binding.kind in AUDIO_KINDS:
        title = "Brightness" if binding.kind == "brightness" else audio_title(binding)
        operation = binding.settings.get("audio_operation")
        try:
            if uses_signed_step or operation == "adjust":
                amount = signed_step(binding.value) if uses_signed_step else int(binding.value)
                step = -amount if mode == "ccw" else amount
                sign = "−" if step < 0 else "+"
                return f"{sign}{abs(step)}% · {title}"
            if operation == "set":
                return f"Set {int(binding.value)}% · {title}"
        except ValueError:
            return title
        if operation in ("toggle", "mute", "unmute"):
            return f"{'Unmute' if operation == 'unmute' else 'Mute'} · {title}"
    return ACTIONS[binding.kind][0]
