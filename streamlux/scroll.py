ELGATO_WHEEL = "com.elgato.streamdeck.system.mouse-wheel"
ELGATO_WHEEL_TURNS = {"cw": ("up", "right"), "ccw": ("down", "left")}
WHEEL_DIRECTIONS = {"up": (0, -1), "down": (0, 1), "left": (1, -1), "right": (1, 1)}
MAX_WHEEL_STEPS = 20


def wheel_steps(settings):
    steps = settings.get("wheel_steps", 1)
    if type(steps) is not int or not 1 <= steps <= MAX_WHEEL_STEPS:
        raise ValueError(f"Choose between 1 and {MAX_WHEEL_STEPS} wheel steps")
    return steps


def wheel_event(binding, direction):
    try:
        axis, sign = WHEEL_DIRECTIONS[binding.value]
    except KeyError as error:
        raise ValueError("Choose a mouse wheel direction") from error
    return axis, sign * wheel_steps(binding.settings) * abs(direction)
