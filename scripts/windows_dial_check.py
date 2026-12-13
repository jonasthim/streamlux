#!/usr/bin/env python3
"""Generate a Stream Deck Plus test profile and check a Windows re-export."""

import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

TARGETS = {"plus": "Stream Deck +", "plus-xl": "Stream Deck + XL"}


def fixture(target):
    from streamlux.layouts import PREVIEW_MODELS
    from streamlux.model import Binding, Page, Profile

    last = PREVIEW_MODELS[TARGETS[target]].dials - 1
    home = Page("Dial check", keys={
        "0,0": Binding("paste_text", "Test key", "[test key]"),
        "1,0": Binding("next", "Next page"),
    }, dials={
        "0:ccw": Binding("hotkey", "Test digits", "1"),
        "0:cw": Binding("hotkey", "Test digits", "2"),
        "0:press": Binding("hotkey", "Test digits", "3"),
        f"{last}:ccw": Binding("paste_text", "Left", "[dial left]"),
        f"{last}:cw": Binding("paste_text", "Right", "[dial right]"),
        f"{last}:press": Binding("paste_text", "Press", "[dial press]"),
    })
    second = Page("Second page", keys={"0,0": Binding("previous", "Previous page")}, dials={
        f"{last}:press": Binding("paste_text", "Page two", "[page two]"),
    })
    name = "Streamlux Plus dial check" if target == "plus" else "Streamlux Plus XL dial check"
    return Profile(name, pages=[home, second])


def fitted_fixture(target, *, expected=False):
    from streamlux.layouts import PREVIEW_MODELS
    from streamlux.model import Binding, Page, Profile
    from streamlux.profile_fitting import key_slots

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
    for mode, (title, marker) in rotations.items():
        utilities.dials[f"{dial}:{mode}"] = Binding("paste_text", title, marker)
    profile = Profile(f"Streamlux {TARGETS[target]} fitting check", pages=[home, utilities, cue])
    profile.pinned.keys[pin] = Binding("paste_text", "Global cue", "[global cue]")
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
    from streamlux.layouts import PREVIEW_MODELS
    from streamlux.profile_fitting import key_slots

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


def verify(path, target, *, fitted=False):
    from streamlux.importer import read_profiles
    from streamlux.layouts import ELGATO_LAYOUTS, PREVIEW_MODELS

    expected = fitted_fixture(target, expected=True) if fitted else fixture(target)
    profiles = read_profiles(path)
    if len(profiles) != 1 or profiles[0].name != expected.name:
        raise ValueError(f"Expected one profile named {expected.name}.")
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
            expected_actions = {slot: (binding.kind, ids[binding.value] if binding.kind == "page" else binding.value)
                                for slot, binding in getattr(wanted, field).items()}
            actions = {slot: (binding.kind, binding.value) for slot, binding in getattr(actual, field).items()
                       if binding.kind != "empty"}
            for slot in sorted(expected_actions.keys() | actions.keys()):
                if actions.get(slot) != expected_actions.get(slot):
                    raise ValueError(f"{wanted.name} · {field} · {slot} differs from the test profile.")
    scope = "the folder links, Back keys, pin, override, and fitted dial" if fitted else "both pages and all test bindings"
    print(f"{path.name} preserved the {TARGETS[target]} model, {scope}.")


def create(path, target, *, fitted=False):
    from streamlux import __version__
    from streamlux.elgato_export import prepare_elgato_profile
    from streamlux.model import Store

    if path.exists():
        raise ValueError(f"{path} already exists. Choose a new output file.")
    with TemporaryDirectory(prefix="streamlux-windows-dials-") as directory:
        store = Store(Path(directory) / "workspace.json")
        source = fitted_fixture(target) if fitted else fixture(target)
        prepare_elgato_profile(store, source, TARGETS[target], fit_keys=fitted, fit_dials=fitted).save(path)
    verify(path, target, fitted=fitted)
    print(f"Generated by Streamlux {__version__}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, default=Path(__file__).resolve().parents[1],
                        help="Directory containing the Streamlux Python package. Defaults to this source tree.")
    parser.add_argument("--fitted", action="store_true", help="Check overflow fitting, pins, and folder navigation.")
    parser.add_argument("command", choices=("create", "verify"))
    parser.add_argument("target", choices=TARGETS)
    parser.add_argument("profile", type=Path, help="Path to a .streamDeckProfile file.")
    args = parser.parse_args()
    payload = args.payload.resolve()
    if not (payload / "streamlux" / "__init__.py").is_file():
        parser.error(f"No Streamlux package found in {payload}.")
    sys.path.insert(0, str(payload))
    try:
        if args.command == "create":
            create(args.profile, args.target, fitted=args.fitted)
        else:
            verify(args.profile, args.target, fitted=args.fitted)
    except (BadZipFile, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
