//! Portable shortcut names and original Windows key records.
use serde_json::{Value, json};
use std::collections::BTreeSet;

const MODIFIERS: [(&str, &str, u32, &str); 4] = [
    ("Shift", "Shift", 1, "KeyShift"),
    ("Ctrl", "Control", 2, "KeyCtrl"),
    ("Alt", "Alt", 4, "KeyOption"),
    ("Super", "Super", 8, "KeyCmd"),
];
const SPECIAL: &[(&str, u32, u32, u32)] = &[
    ("Escape", 0x01000000, 0x1b, 0x40000),
    ("Tab", 0x01000001, 0x09, 0x40000),
    ("BackSpace", 0x01000003, 0x08, 0x40000),
    ("Return", 0x01000004, 0x0d, 0x40000),
    ("Insert", 0x01000006, 0x2d, 0x60000),
    ("Delete", 0x01000007, 0x2e, 0x60000),
    ("Pause", 0x01000008, 0x13, 0),
    ("Print", 0x01000009, 0x2c, 0x40000),
    ("Clear", 0x0100000b, 0xfe, 0),
    ("Home", 0x01000010, 0x24, 0x60000),
    ("End", 0x01000011, 0x23, 0x60000),
    ("Left", 0x01000012, 0x25, 0x60000),
    ("Up", 0x01000013, 0x26, 0x60000),
    ("Right", 0x01000014, 0x27, 0x60000),
    ("Down", 0x01000015, 0x28, 0x60000),
    ("Page_Up", 0x01000016, 0x21, 0x60000),
    ("Page_Down", 0x01000017, 0x22, 0x60000),
    ("Menu", 0x01000055, 0x5d, 0),
    ("Help", 0x01000058, 0x2f, 0x40000),
    ("Sleep", 0x01020004, 0x5f, 0),
];
const OEM: &[(&str, char, u32, u32)] = &[
    ("space", ' ', 0x20, 0x40000),
    ("semicolon", ';', 0xba, 0x40000000),
    ("equal", '=', 0xbb, 0x80000000),
    ("comma", ',', 0xbc, 0x80000000),
    ("minus", '-', 0xbd, 0x80000000),
    ("period", '.', 0xbe, 0x80000000),
    ("slash", '/', 0xbf, 0x40000),
    ("grave", '`', 0xc0, 0x40000),
    ("bracketleft", '[', 0xdb, 0x40000),
    ("backslash", '\\', 0xdc, 0x40000),
    ("bracketright", ']', 0xdd, 0x40000),
    ("apostrophe", '\'', 0xde, 0x40000),
];
const KEYPAD: &[(&str, u32, u32)] = &[
    ("KP_Multiply", b'*' as u32, 0x6a),
    ("KP_Add", b'+' as u32, 0x6b),
    ("KP_Subtract", b'-' as u32, 0x6d),
    ("KP_Decimal", b'.' as u32, 0x6e),
    ("KP_Divide", b'/' as u32, 0x6f),
    ("KP_Begin", 0x0100000b, 0x0c),
    ("KP_Enter", 0x01000005, u32::MAX),
    ("KP_Separator", b',' as u32, 0x6c),
    ("KP_Equal", b'=' as u32, u32::MAX),
];
fn modifier(name: &str) -> Option<(&'static str, &'static str, u32, u32)> {
    let lower = name.to_ascii_lowercase();
    let (side, label) = if let Some(label) = lower.strip_prefix("left") {
        (4, label)
    } else if let Some(label) = lower.strip_prefix("right") {
        (8, label)
    } else {
        (0, lower.as_str())
    };
    MODIFIERS
        .iter()
        .find(|(canonical, _, _, _)| canonical.eq_ignore_ascii_case(label))
        .map(|(canonical, keysym, bit, _)| (*canonical, *keysym, *bit, side))
}
fn punctuation(ch: char) -> Option<&'static str> {
    Some(match ch {
        ' ' => "space",
        '!' => "exclam",
        '"' => "quotedbl",
        '#' => "numbersign",
        '$' => "dollar",
        '%' => "percent",
        '&' => "ampersand",
        '\'' => "apostrophe",
        '(' => "parenleft",
        ')' => "parenright",
        '*' => "asterisk",
        '+' => "plus",
        ',' => "comma",
        '-' => "minus",
        '.' => "period",
        '/' => "slash",
        ':' => "colon",
        ';' => "semicolon",
        '<' => "less",
        '=' => "equal",
        '>' => "greater",
        '?' => "question",
        '@' => "at",
        '[' => "bracketleft",
        '\\' => "backslash",
        ']' => "bracketright",
        '^' => "asciicircum",
        '_' => "underscore",
        '`' => "grave",
        '{' => "braceleft",
        '|' => "bar",
        '}' => "braceright",
        '~' => "asciitilde",
        _ => return None,
    })
}
fn canonical_key(name: &str) -> String {
    if name.chars().count() == 1 {
        return punctuation(name.chars().next().unwrap())
            .map(str::to_owned)
            .unwrap_or_else(|| name.to_lowercase());
    }
    match name.to_ascii_lowercase().as_str() {
        "enter" => "Return",
        "esc" => "Escape",
        "backspace" => "BackSpace",
        "pageup" => "Page_Up",
        "pagedown" => "Page_Down",
        "printscreen" => "Print",
        "quoteleft" => "grave",
        _ => name,
    }
    .into()
}
/// Parse the stable shortcut format into XKB keysym names, retaining side-specific modifiers.
pub fn shortcut_keys(value: &str) -> Result<Vec<String>, String> {
    let parts: Vec<_> = value.split('+').map(str::trim).collect();
    if parts.is_empty() || parts.len() > 9 || parts.iter().any(|part| part.is_empty()) {
        return Err("Enter a shortcut such as Ctrl+Shift+S; use plus for the + key".into());
    }
    let modifier_only = modifier(parts[parts.len() - 1]).is_some();
    let mut result = Vec::new();
    let mut seen = BTreeSet::new();
    let count = if modifier_only {
        parts.len()
    } else {
        parts.len() - 1
    };
    for name in &parts[..count] {
        let (_, keysym, _, side) =
            modifier(name).ok_or_else(|| format!("Unknown shortcut modifier {name}"))?;
        let key = format!("{keysym}_{}", if side == 8 { "R" } else { "L" });
        if !seen.insert(key.clone()) {
            return Err("Enter each shortcut modifier once".into());
        }
        result.push(key);
    }
    if !modifier_only {
        let key = canonical_key(parts[parts.len() - 1]);
        if key.len() > 48 || key.chars().any(char::is_control) {
            return Err("Invalid shortcut key".into());
        }
        result.push(key);
    }
    Ok(result)
}
fn qt_name(code: u32, keypad: bool) -> Option<String> {
    if keypad {
        if (b'0' as u32..=b'9' as u32).contains(&code) {
            return Some(format!("KP_{}", char::from_u32(code)?));
        }
        if let Some((name, _, _)) = KEYPAD.iter().find(|(_, qt, _)| *qt == code) {
            return Some((*name).into());
        }
    }
    if code == 0x01000005 {
        return Some("KP_Enter".into());
    }
    if (0x01000030..=0x01000047).contains(&code) {
        return Some(format!("F{}", code - 0x0100002f));
    }
    if let Some((name, _, _, _)) = SPECIAL.iter().find(|(_, qt, _, _)| *qt == code) {
        return Some((*name).into());
    }
    if (32..127).contains(&code) {
        return Some(canonical_key(&char::from_u32(code)?.to_string()));
    }
    None
}
fn vk_name(vk: u32, qt: Option<u32>) -> Option<String> {
    if let Some((name, _, _, _)) = SPECIAL.iter().find(|(_, _, key, _)| *key == vk) {
        return Some((*name).into());
    }
    if let Some((name, _, _, _)) = OEM.iter().find(|(_, _, key, _)| *key == vk) {
        return Some((*name).into());
    }
    if let Some((name, _, _)) = KEYPAD.iter().find(|(_, _, key)| *key == vk) {
        return Some((*name).into());
    }
    Some(match vk {
        0x10 | 0xa0 => "Shift_L".into(),
        0xa1 => "Shift_R".into(),
        0x11 | 0xa2 => "Control_L".into(),
        0xa3 => "Control_R".into(),
        0x12 | 0xa4 => "Alt_L".into(),
        0xa5 => "Alt_R".into(),
        0x14 => "Caps_Lock".into(),
        0x5b => "Super_L".into(),
        0x5c => "Super_R".into(),
        0x90 => "Num_Lock".into(),
        0x91 => "Scroll_Lock".into(),
        0x60..=0x69 => format!("KP_{}", vk - 0x60),
        0x70..=0x87 => format!("F{}", vk - 0x6f),
        0x30..=0x39 | 0x41..=0x5a => char::from_u32(vk)?.to_ascii_lowercase().to_string(),
        _ => return qt.and_then(|code| qt_name(code, false)),
    })
}
fn named_modifier(label: &str) -> Option<String> {
    let (prefix, label) = if let Some(label) = label.strip_prefix('L') {
        ("Left", label)
    } else if let Some(label) = label.strip_prefix('R') {
        ("Right", label)
    } else {
        ("", label)
    };
    let name = match label {
        "Ctrl" => "Ctrl",
        "Shift" => "Shift",
        "Opt" | "Alt" => "Alt",
        "Win" | "Cmd" => "Super",
        _ => return None,
    };
    Some(format!("{prefix}{name}"))
}
fn legacy_shortcut(slot: &Value) -> Option<String> {
    let code = u32::try_from(slot["QTKeyCode"].as_u64()?).ok()?;
    let flags = u32::try_from(slot["KeyModifiers"].as_u64().unwrap_or(0)).ok()?;
    let sided = flags & 0x10000 != 0;
    let key_flags = flags & !(if sided { 0x10fff } else { 0xf });
    if !matches!(key_flags, 0 | 0x4000) {
        let expected = SPECIAL
            .iter()
            .find(|(_, qt, _, flag)| *qt == code && *flag == key_flags)
            .map(|(_, _, vk, _)| *vk)
            .or_else(|| {
                OEM.iter()
                    .find(|(_, ch, _, flag)| *ch as u32 == code && *flag == key_flags)
                    .map(|(_, _, vk, _)| *vk)
            })
            .or_else(|| (code == b'/' as u32 && key_flags == 0x24000).then_some(0x6f))?;
        if ["NativeCode", "VKeyCode"].iter().any(|field| {
            slot[*field]
                .as_i64()
                .is_some_and(|value| value != -1 && value != i64::from(expected))
        }) {
            return None;
        }
    }
    let mut parts = Vec::new();
    if sided {
        for (prefix, shift) in [("Left", 4), ("Right", 8)] {
            for (name, _, bit, _) in MODIFIERS {
                if flags & (bit << shift) != 0 {
                    parts.push(format!("{prefix}{name}"));
                }
            }
        }
    } else {
        for (name, _, bit, field) in MODIFIERS {
            if flags & bit != 0 || slot[field].as_bool() == Some(true) {
                parts.push(name.into());
            }
        }
    }
    if code != 0x1ffffff || slot["VKeyCode"].as_i64().unwrap_or(-1) != -1 {
        parts.push(qt_name(code, flags & 0x4000 != 0)?);
    }
    Some(parts.join("+"))
}
pub fn elgato_shortcut(settings: &Value, mode: &str, dial: bool) -> Option<String> {
    if let Some(named) = settings.get(mode) {
        let mut parts = Vec::new();
        for label in named["modifiers"].as_array().into_iter().flatten() {
            parts.push(named_modifier(label.as_str()?)?);
        }
        if let Some(key) = named.get("key") {
            let key = key.as_str()?;
            let value = if key == "Enter" {
                "KP_Enter".into()
            } else if let Some(part) = key.strip_prefix("Numpad") {
                match part {
                    "Minus" => "KP_Subtract".into(),
                    "Plus" => "KP_Add".into(),
                    "Equal" => "KP_Equal".into(),
                    "Period" => "KP_Decimal".into(),
                    "Slash" => "KP_Divide".into(),
                    "Asterisk" => "KP_Multiply".into(),
                    "Clear" => "KP_Begin".into(),
                    _ if part.len() == 1 && part.as_bytes()[0].is_ascii_digit() => {
                        format!("KP_{part}")
                    }
                    _ => return None,
                }
            } else {
                canonical_key(key)
            };
            parts.push(value);
        }
        return Some(parts.join("+"));
    }
    let index = match mode {
        "press" if dial => 2,
        "press" | "rotate_left" | "state1" => 0,
        "rotate_right" | "state2" => 1,
        _ => return None,
    };
    legacy_shortcut(settings["Hotkeys"].get(index)?)
}
pub fn classic_shortcut(config: &Value) -> Option<String> {
    let key = config["qtKeyCode"].as_u64()?;
    let native = config["nativeCode"].as_u64().unwrap_or(0);
    let mut slot =
        json!({"QTKeyCode":key,"KeyModifiers":if (0x60..=0x6f).contains(&native){0x4000}else{0}});
    for (_, _, _, field) in MODIFIERS {
        let name = format!("{}{}", field[..1].to_lowercase(), &field[1..]);
        slot[field] = json!(config[&name].as_bool() == Some(true));
    }
    legacy_shortcut(&slot)
}
pub fn classic_macro(config: &Value) -> Option<Value> {
    let count = config["MarcoKeyItemCnt"]
        .as_u64()
        .filter(|count| *count <= 1023)?;
    let mut events = Vec::new();
    let mut held = BTreeSet::new();
    for index in 0..count {
        let item = &config[format!("MarcoKeyItem_{index}")];
        let vk = u32::try_from(item["nativeKeyCode"].as_u64()?).ok()?;
        if !(1..=255).contains(&vk) {
            return None;
        }
        let key = vk_name(
            vk,
            item["qtKeyCode"]
                .as_u64()
                .and_then(|code| u32::try_from(code).ok()),
        )?;
        let down = item["isPress"].as_bool()?;
        if down {
            held.insert(key.clone());
        } else if !held.remove(&key) {
            return None;
        }
        events.push(json!([key, down]));
    }
    held.is_empty().then_some(json!(events))
}
pub fn windows_hotkey(value: &str) -> Option<Value> {
    let mut result = json!({"KeyCmd":false,"KeyCtrl":false,"KeyModifiers":0,"KeyOption":false,"KeyShift":false,"NativeCode":146,"QTKeyCode":0x1ffffff,"VKeyCode":-1});
    if value.is_empty() {
        return Some(result);
    }
    shortcut_keys(value).ok()?;
    let parts: Vec<_> = value.split('+').map(str::trim).collect();
    let only = modifier(parts[parts.len() - 1]).is_some();
    let count = if only { parts.len() } else { parts.len() - 1 };
    let bits: Vec<_> = parts[..count]
        .iter()
        .map(|name| modifier(name))
        .collect::<Option<_>>()?;
    let sided = bits.iter().any(|(_, _, _, side)| *side != 0);
    let mut flags = 0;
    for (_, _, bit, side) in bits {
        flags |= bit;
        if sided {
            flags |= 0x10000 | (bit << if side == 0 { 4 } else { side });
        }
    }
    for (_, _, bit, field) in MODIFIERS {
        result[field] = json!(flags & bit != 0);
    }
    if !only {
        let name = canonical_key(parts[parts.len() - 1]);
        let lower = name.to_ascii_lowercase();
        let (qt, vk) = if let Some((_, qt, vk, _)) = SPECIAL
            .iter()
            .find(|(key, _, _, _)| key.eq_ignore_ascii_case(&name))
        {
            (*qt, *vk)
        } else if name.len() == 1 && name.as_bytes()[0].is_ascii_alphanumeric() {
            let ch = name.as_bytes()[0].to_ascii_uppercase() as u32;
            (ch, ch)
        } else if let Some(number) = lower
            .strip_prefix('f')
            .and_then(|number| number.parse::<u32>().ok())
            .filter(|n| (1..=24).contains(n))
        {
            (0x0100002f + number, 0x6f + number)
        } else if let Some((_, ch, vk, _)) = OEM
            .iter()
            .find(|(key, _, _, _)| key.eq_ignore_ascii_case(&name))
        {
            (*ch as u32, *vk)
        } else if let Some(digit) = lower
            .strip_prefix("kp_")
            .filter(|digit| digit.len() == 1 && digit.as_bytes()[0].is_ascii_digit())
        {
            flags |= 0x4000;
            (
                digit.as_bytes()[0] as u32,
                0x60 + digit.parse::<u32>().ok()?,
            )
        } else if let Some((_, qt, vk)) = KEYPAD
            .iter()
            .find(|(key, _, _)| key.eq_ignore_ascii_case(&name))
        {
            flags |= if lower == "kp_divide" {
                0x24000
            } else {
                0x4000
            };
            (*qt, *vk)
        } else {
            return None;
        };
        result["NativeCode"] = json!(if vk == u32::MAX { -1 } else { i64::from(vk) });
        result["QTKeyCode"] = json!(qt);
        result["VKeyCode"] = json!(if flags & 0x4000 != 0 || vk == u32::MAX {
            -1
        } else {
            i64::from(vk)
        });
    }
    result["KeyModifiers"] = json!(flags);
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn original_and_modern_shortcuts_roundtrip_sided_modifiers_and_keypad() {
        for value in [
            "Ctrl+Shift+s",
            "LeftCtrl+RightShift+F12",
            "Alt+KP_Enter",
            "Super+Page_Up",
            "RightCtrl+KP_Divide",
            "Shift+Ctrl",
            "Ctrl+semicolon",
        ] {
            let slot = windows_hotkey(value).unwrap();
            let restored = elgato_shortcut(&json!({"Hotkeys":[slot]}), "press", false).unwrap();
            let mut expected = shortcut_keys(value).unwrap();
            let mut actual = shortcut_keys(&restored).unwrap();
            expected.sort();
            actual.sort();
            assert_eq!(actual, expected, "{value}: {restored}");
        }
        assert_eq!(
            elgato_shortcut(
                &json!({"rotate_left":{"modifiers":["RCtrl"],"key":"NumpadPlus"}}),
                "rotate_left",
                true
            )
            .as_deref(),
            Some("RightCtrl+KP_Add")
        );
        assert_eq!(
            classic_shortcut(&json!({"qtKeyCode":65,"keyCtrl":true})).as_deref(),
            Some("Ctrl+a")
        );
        assert!(shortcut_keys("Ctrl+LeftCtrl+a").is_err());
    }
    #[test]
    fn classic_macros_preserve_order_and_reject_unmatched_releases() {
        let data = json!({"MarcoKeyItemCnt":4,"MarcoKeyItem_0":{"nativeKeyCode":0xa3,"isPress":true},"MarcoKeyItem_1":{"nativeKeyCode":0x41,"isPress":true},"MarcoKeyItem_2":{"nativeKeyCode":0x41,"isPress":false},"MarcoKeyItem_3":{"nativeKeyCode":0xa3,"isPress":false}});
        assert_eq!(
            classic_macro(&data),
            Some(json!([
                ["Control_R", true],
                ["a", true],
                ["a", false],
                ["Control_R", false]
            ]))
        );
        let mut bad = data;
        bad["MarcoKeyItem_0"]["isPress"] = json!(false);
        assert!(classic_macro(&bad).is_none());
    }
}
