"""Device geometry for virtual decks, imported profiles and archive exports."""

from dataclasses import replace

from .model import PEDAL_MODEL, Layout

GALLEON_100_NAME = "Galleon 100 SD"
GALLEON_100_MODEL = "GRETSCH"
CLASSIC_USB_MODELS = {0x0060: "Stream Deck (2017)", 0x006D: "Stream Deck (2019)"}
CUSTOM_GRID_NAME = "Custom key grid"

PREVIEWS = [
    Layout("Stream Deck +", 2, 4, 4),
    Layout("Stream Deck MK.2", 3, 5),
    Layout("Stream Deck Mini", 2, 3),
    Layout("Stream Deck XL", 4, 8),
    Layout("Stream Deck Neo", 2, 4, infobar=True),
    Layout("Stream Deck + XL", 4, 9, 6),
    Layout("Stream Deck Studio", 2, 16, 2),
    Layout("Stream Deck (2019)", 3, 5),
    Layout("Stream Deck (2017)", 3, 5),
    Layout(PEDAL_MODEL, 1, 3),
    Layout(GALLEON_100_NAME, 4, 3, 2),
    Layout("Galleon PRO 80 SD", 3, 2),
    Layout("Vanguard 96", 6, 1, model_name="Corsair GKeys"),
    Layout("Vanguard 96 Wireless", 6, 1, model_name="Corsair GKeys"),
    Layout("Vanguard Pro 96", 6, 1, model_name="Corsair GKeys"),
    Layout("Vanguard Pro 96 Gumayusi", 6, 1, model_name="Corsair GKeys"),
    Layout("Vanguard Air 99", 7, 1, model_name="Corsair GKeys"),
    Layout("Nightsword v2 Wireless SD", 1, 1, model_name="Virtual Stream Deck", key_row_offset=7),
]
PREVIEW_MODELS = {layout.name: layout for layout in PREVIEWS}
DEVICE_MODELS = {
    "Stream Deck +": "20GBD9901",
    "Stream Deck MK.2": "20GBA9901",
    "Stream Deck (2019)": "20GAA9902",
    "Stream Deck (2017)": "20GAA9901",
    "Stream Deck Mini": "20GAI9901",
    "Stream Deck XL": "20GAT9902",
    "Stream Deck Neo": "20GBJ9901",
    "Stream Deck + XL": "20GBX9901",
    PEDAL_MODEL: "20GBF9901",
    GALLEON_100_NAME: GALLEON_100_MODEL,
    "Galleon PRO 80 SD": "MARSHALL",
    "Vanguard 96": "CORSAIR_NORD_KBD",
    "Vanguard 96 Wireless": "CORSAIR_NUMARK_KBD",
    "Vanguard Pro 96": "CORSAIR_NOVATION_KBD",
    "Vanguard Pro 96 Gumayusi": "CORSAIR_NOVATION_GUMA_KBD",
    "Vanguard Air 99": "CORSAIR_ROLAND_KBD",
    "Nightsword v2 Wireless SD": "CORSAIR_ANCIENT_MICE",
}
ELGATO_LAYOUTS = {model: PREVIEW_MODELS[name] for name, model in DEVICE_MODELS.items()}
ELGATO_LAYOUTS.update({
    "20GAI9902": PREVIEW_MODELS["Stream Deck Mini"],
    "20GAT9901": PREVIEW_MODELS["Stream Deck XL"],
    "20GBD9901LL": PREVIEW_MODELS["Stream Deck +"],
    "20GBL9901": PREVIEW_MODELS["Stream Deck MK.2"],
    "20GBO9901": PREVIEW_MODELS["Stream Deck Studio"],
})


def has_infobar(profile):
    return any(page.infobar is not None for page in (*profile.pages, profile.pinned))


def fit_profile(base, profile):
    """Keep the editor and virtual deck grids stable across pages."""
    columns, dials = base.columns, base.dials
    first_row = base.key_row_offset
    last_row = first_row + base.rows - 1
    infobar = base.infobar or has_infobar(profile)
    max_rows, max_columns, max_dials = max(last_row + 1, 8), max(columns, 16), max(dials, 6)
    for page in (*profile.pages, profile.pinned):
        for address, binding in page.keys.items():
            if base.name == CUSTOM_GRID_NAME and binding.kind == "empty":
                continue
            x, _, y = address.partition(",")
            if x.isdecimal() and y.isdecimal() and len(x) <= 2 and len(y) <= 2:
                col, row = int(x), int(y)
                if col < max_columns and row < max_rows:
                    columns = max(columns, col + 1)
                    first_row, last_row = min(first_row, row), max(last_row, row)
        for address in (*page.dials, *page.dial_stacks):
            index = address.partition(":")[0]
            if index.isdecimal() and len(index) <= 2 and int(index) < max_dials:
                dials = max(dials, int(index) + 1)
    rows = last_row - first_row + 1
    if (rows, columns, dials, infobar, first_row) == (base.rows, base.columns, base.dials, base.infobar, base.key_row_offset):
        return base
    return Layout("Expanded profile", rows, columns, dials, infobar, base.model_name or base.name, first_row)


def custom_key_layout(base, grid):
    return replace(base, name=CUSTOM_GRID_NAME, rows=grid.rows, columns=grid.columns,
                   model_name=base.model_name or base.name, key_row_offset=0)


def profile_preview(profile, fallback):
    base = default_preview(profile, fallback)
    return custom_key_layout(base, profile.preview_grid) if profile.preview_grid else base


def default_preview(profile, fallback):
    if profile.preview_model in PREVIEW_MODELS:
        return PREVIEW_MODELS[profile.preview_model]
    if model := ELGATO_LAYOUTS.get(profile.source_model.upper()):
        return model
    if profile.source_model and any(page.keys or page.dials or page.dial_stacks or page.infobar
                                    for page in (*profile.pages, profile.pinned)):
        base = Layout("Imported layout", 1, 1, model_name="Virtual Stream Deck")
        return replace(fit_profile(base, profile), name=base.name)
    if has_infobar(profile):
        return PREVIEW_MODELS["Stream Deck Neo"]
    return fallback
