"""Define the Windows dial check profiles and verify their saved assignments."""

from zipfile import BadZipFile

from .device_check import release_source
from .volume_controller import ELGATO_VOLUME_ACTION, VOLUME_OUTPUT

TARGETS = {"plus": "Stream Deck +", "plus-xl": "Stream Deck + XL"}


def build_marker():
    source = release_source()
    return f"[source {source}]" if source is not None else ""


def fixture(target, *, marker=""):
    from .audio_devices import volume_dial_bindings
    from .layouts import PREVIEW_MODELS
    from .model import Binding, Page, Profile

    last = PREVIEW_MODELS[TARGETS[target]].dials - 1
    volume = volume_dial_bindings(Binding("volume", "System volume", "5"))
    home = Page("Dial check", keys={
        "0,0": Binding("paste_text", "Test key", f"[test key]{marker}"),
        "1,0": Binding("next", "Next page"),
    }, dials={
        "0:ccw": Binding("hotkey", "Test digits", "1"),
        "0:cw": Binding("hotkey", "Test digits", "2"),
        "0:press": Binding("hotkey", "Test digits", "3"),
        **{f"1:{mode}": binding for mode, binding in volume.items()},
        f"{last}:ccw": Binding("paste_text", "Left", "[dial left]"),
        f"{last}:cw": Binding("paste_text", "Right", "[dial right]"),
        f"{last}:press": Binding("paste_text", "Press", "[dial press]"),
    })
    second = Page("Second page", keys={"0,0": Binding("previous", "Previous page")}, dials={
        f"{last}:press": Binding("paste_text", "Page two", "[page two]"),
    })
    name = "Streamlux Plus dial check" if target == "plus" else "Streamlux Plus XL dial check"
    return Profile(name, pages=[home, second])


def volume_fixture(target, *, expected=False, marker=""):
    from .model import Binding, Page, Profile

    output = {"audio_kind": "output", "audio_target": ""}
    if expected:
        output.update({"deviceId": "default", ELGATO_VOLUME_ACTION: VOLUME_OUTPUT})
        turn = Binding("audio_device", "Volume step", "9", settings={**output, "audio_operation": "adjust"})
    else:
        turn = Binding("volume", "Volume step", "9")
    preset = {**output, "audio_operation": "set"}
    page = Page("Volume preset check", keys={
        "0,0": Binding("paste_text", "Source marker", f"[volume check]{marker}"),
        "1,0": Binding("audio_device", "Reset to 50%", "50", settings=preset),
    }, dials={
        "0:cw": turn,
        "0:ccw": turn,
        "0:press": Binding("audio_device", "Set 45%", "45", settings=preset),
    })
    return Profile(f"Streamlux {TARGETS[target]} volume preset check", pages=[page])


def fitted_fixture(target, *, expected=False, marker=""):
    from .layouts import PREVIEW_MODELS
    from .model import Binding, Page, Profile
    from .profile_fitting import key_slots

    layout = PREVIEW_MODELS[TARGETS[target]]
    slots = key_slots(layout)
    last = slots[-1]
    pin = f"{layout.columns},0"
    dial = layout.dials
    home, utilities, cue = (Page(name) for name in ("Fitting check", "Utilities", "Cue bank"))
    utilities.parent, cue.parent = home.id, utilities.id
    home.keys = {slot: Binding("paste_text", "Home key", f"[home {slot}]") for slot in slots[1:-1]}
    utilities.keys = {slot: Binding("paste_text", "Utility key", f"[utility {slot}]") for slot in slots[1:-1]}
    home.keys["0,0"] = Binding("page", "Utilities", utilities.id)
    utilities.keys["0,0"] = Binding("page", "Cue bank", cue.id)
    utilities.keys[pin] = Binding("paste_text", "Local cue", "[local cue]")
    cue.keys["0,0"] = Binding("back", "Back")
    cue.keys["1,0"] = Binding("paste_text", "Nested cue", "[nested cue]")
    for index in range(dial):
        utilities.dials[f"{index}:press"] = Binding("paste_text", "Utility dial", f"[utility dial {index + 1}]")
    rotations = {"ccw": ("Left", "[fitted left]"), "cw": ("Right", "[fitted right]"),
                 "press": ("Press", "[fitted press]")}
    for mode, (title, text) in rotations.items():
        utilities.dials[f"{dial}:{mode}"] = Binding("paste_text", title, text)
    profile = Profile(f"Streamlux {TARGETS[target]} fitting check", pages=[home, utilities, cue])
    profile.pinned.keys[pin] = Binding("paste_text", "Global cue", f"[global cue]{marker}")
    if expected:
        # Describe the expected archive positions independently of the fitter.
        opener, door = slots[-3:-1]
        more = Page("More", parent=utilities.id, keys={"0,0": Binding("back", "Back")})
        more.keys[slots[1]] = utilities.keys.pop(door)
        more.keys[slots[2]] = utilities.keys.pop(opener)
        more.dials = {f"0:{mode}": utilities.dials.pop(f"{dial}:{mode}") for mode in rotations}
        utilities.keys[opener] = utilities.keys.pop("0,0")
        utilities.keys[door] = Binding("page", "More", more.id)
        utilities.keys["0,0"] = Binding("back", "Back")
        utilities.keys[last] = utilities.keys.pop(pin)
        profile.pinned.keys[last] = profile.pinned.keys.pop(pin)
        profile.pages.append(more)
    return profile


def folder_at(profile, page, address):
    binding = page.keys.get(address)
    if binding and binding.kind == "page":
        for folder in profile.pages:
            if folder.id == binding.value and folder.parent == page.id:
                return folder
    raise ValueError(f"{page.name} · Key {address} does not open the expected folder.")


def ordered_fitted_pages(profile, target):
    from .layouts import PREVIEW_MODELS
    from .profile_fitting import key_slots

    roots = [page for page in profile.pages if not page.parent and page.name == "Fitting check"]
    if len(roots) != 1:
        raise ValueError("The fitting check needs one top-level page named Fitting check.")
    home, = roots
    utilities = folder_at(profile, home, "0,0")
    opener, door = key_slots(PREVIEW_MODELS[TARGETS[target]])[-3:-1]
    cue = folder_at(profile, utilities, opener)
    more = folder_at(profile, utilities, door)
    pages = [home, utilities, cue, more]
    if len(profile.pages) != 4 or len({page.id for page in pages}) != 4:
        raise ValueError("The fitting check needs distinct Utilities, Cue bank, and More folders.")
    return pages


def action_signature(binding, value):
    signature = (binding.kind, value)
    if binding.kind == "audio_device":
        settings = binding.settings
        signature += tuple(settings.get(field) for field in (
            "audio_kind", "audio_operation", "audio_target", "deviceId", ELGATO_VOLUME_ACTION,
        ))
    return signature


def verify(path, target, *, fitted=False, volume=False, marker=None):
    from .importer import read_profiles
    from .layouts import ELGATO_LAYOUTS, PREVIEW_MODELS

    if target not in TARGETS:
        raise ValueError("Choose plus or plus-xl for the deck model.")
    marker = build_marker() if marker is None else marker
    if fitted:
        expected = fitted_fixture(target, expected=True, marker=marker)
        scope = "the folder links, Back keys, pin, override, and fitted dial"
    elif volume:
        expected = volume_fixture(target, expected=True, marker=marker)
        scope = "the default output, both nine-point turns, the 45% press preset, and the 50% reset key"
    else:
        expected = fixture(target, marker=marker)
        scope = "both pages and all test bindings"
    profiles = read_profiles(path)
    if len(profiles) != 1:
        raise ValueError(f"Expected one test profile for {TARGETS[target]}.")
    profile, = profiles
    if ELGATO_LAYOUTS.get(profile.source_model.upper()) != PREVIEW_MODELS[TARGETS[target]]:
        raise ValueError(f"Expected {TARGETS[target]}. The archive records {profile.source_model or 'no device model'}.")
    if fitted:
        pages = ordered_fitted_pages(profile, target)
    else:
        pages = profile.pages
        if [page.name for page in pages] != [page.name for page in expected.pages]:
            raise ValueError("The test pages or their order changed.")

    ids = {wanted.id: actual.id for wanted, actual in zip(expected.pages, pages, strict=True)}
    for wanted, actual in zip([expected.pinned, *expected.pages], [profile.pinned, *pages], strict=True):
        if actual.dial_stacks:
            raise ValueError(f"{wanted.name} has an unexpected dial stack.")
        for field in ("keys", "dials"):
            expected_actions = {
                slot: action_signature(binding, ids[binding.value] if binding.kind == "page" else binding.value)
                for slot, binding in getattr(wanted, field).items()
            }
            actions = {slot: action_signature(binding, binding.value) for slot, binding in getattr(actual, field).items()
                       if binding.kind != "empty"}
            for slot in sorted(expected_actions.keys() | actions.keys()):
                expected_action = expected_actions.get(slot)
                if actions.get(slot) == expected_action:
                    continue
                location = f"{wanted.name} · {field} · {slot}"
                if marker and expected_action and expected_action[1].endswith(marker):
                    raise ValueError(f"{location} needs the test action with {marker}. Use the Windows dial check ZIP "
                                     "from this build.")
                raise ValueError(f"{location} differs from the test profile.")
    report = f"{path.name} preserved the {TARGETS[target]} model, {scope}."
    return f"{report} Verified {marker}." if marker else report


def verify_exports(target, standard, fitted):
    if target not in TARGETS:
        raise ValueError("Choose plus or plus-xl for the deck model.")
    marker = build_marker()
    results = []
    for path, is_fitted in ((standard, False), (fitted, True)):
        try:
            results.append(verify(path, target, fitted=is_fitted, marker=marker))
        except (BadZipFile, OSError, TypeError, ValueError) as error:
            raise ValueError(f"{path.name} · {error}") from error
    return results
