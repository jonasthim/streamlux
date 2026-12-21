//! Native local and IANA-zone clock settings and readings.
use crate::BindingEditor;
use jiff::{Timestamp, tz::TimeZone};
use serde_json::{Value, json};

pub const LOCAL: &str = "Local";
pub const CLOCK: &str = "com.elgato.clocks.action";
pub const WORLD_CLOCK: &str = "com.elgato.worldclock.action";
pub const NEO_CLOCK: &str = "com.elgato.streamdeck.system.digitaltime";
pub const NEO_PAGINATION: &str = "com.elgato.streamdeck.system.pagination";

pub fn zones(value: &str) -> Result<Vec<String>, String> {
    let mut zones = Vec::new();
    if value.trim().is_empty() {
        return Ok(vec![LOCAL.into()]);
    }
    for zone in value.split(',').map(str::trim) {
        let zone = if zone.eq_ignore_ascii_case(LOCAL) {
            LOCAL
        } else {
            zone
        };
        if zone != LOCAL && (zone.is_empty() || TimeZone::get(zone).is_err()) {
            return Err(format!(
                "Unknown time zone: {zone}. Use Local or an IANA zone"
            ));
        }
        if !zones.iter().any(|entry| entry == zone) {
            zones.push(zone.to_owned());
        }
        if zones.len() > 64 {
            return Err("A clock can use up to 64 time zones".into());
        }
    }
    Ok(zones)
}
pub fn format(settings: &Value) -> &str {
    match settings["clock_format"].as_str() {
        Some("12h") => "12h",
        Some("analog") => "analog",
        _ => "24h",
    }
}
pub fn selected(settings: &Value, zones: &[String]) -> usize {
    settings["clock_selected"]
        .as_u64()
        .and_then(|index| usize::try_from(index).ok())
        .filter(|index| *index < zones.len())
        .unwrap_or(0)
}

#[derive(Debug, Clone)]
pub struct Reading {
    pub text: String,
    pub caption: String,
    pub analog: Option<(u8, u8)>,
}
pub fn reading(binding: &BindingEditor) -> Reading {
    reading_at(binding, Timestamp::now())
}
fn reading_at(binding: &BindingEditor, timestamp: Timestamp) -> Reading {
    let settings = binding.settings();
    let mode = format(&settings);
    let invalid = || Reading {
        text: "—".into(),
        caption: if binding.title.is_empty() {
            "Unknown time zone".into()
        } else {
            binding.title.clone()
        },
        analog: None,
    };
    let Ok(zones) = zones(&binding.value) else {
        return invalid();
    };
    let zone = &zones[selected(&settings, &zones)];
    let timezone = if zone == LOCAL {
        TimeZone::system()
    } else {
        let Ok(zone) = TimeZone::get(zone) else {
            return invalid();
        };
        zone
    };
    let local = timestamp.to_zoned(timezone);
    let seconds = settings["clock_seconds"].as_bool() == Some(true) && mode != "analog";
    let text = match (mode, seconds) {
        ("12h", true) => local.strftime("%-I:%M:%S %p").to_string(),
        ("12h", false) => local.strftime("%-I:%M %p").to_string(),
        (_, true) => local.strftime("%H:%M:%S").to_string(),
        _ => local.strftime("%H:%M").to_string(),
    };
    let city = settings["customNames"][zone]
        .as_str()
        .map(str::trim)
        .filter(|name| !name.is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| zone.rsplit('/').next().unwrap_or(zone).replace('_', " "));
    let caption = if !binding.title.is_empty() && binding.title != city && zones.len() > 1 {
        format!("{} · {city}", binding.title)
    } else if !binding.title.is_empty() {
        binding.title.clone()
    } else {
        city
    };
    Reading {
        text,
        caption,
        analog: (mode == "analog").then_some((local.hour() as u8, local.minute() as u8)),
    }
}

pub fn import_elgato(uuid: &str, settings: &Value) -> Option<(String, Value)> {
    if !matches!(uuid, CLOCK | WORLD_CLOCK) {
        return None;
    }
    let locations = settings["locations"].as_array()?;
    let names: Option<Vec<_>> = locations
        .iter()
        .map(|value| value.as_str().filter(|name| !name.contains(',')))
        .collect();
    let zones = zones(&names?.join(", ")).ok()?;
    let mut config = settings.clone();
    if uuid == WORLD_CLOCK {
        let current = settings["$timezone"].as_str().unwrap_or_default();
        config["clock_format"] = json!(if settings["hour12"].as_bool() == Some(true) {
            "12h"
        } else {
            "24h"
        });
        config["elgato_world_clock"] = json!(true);
        config["clock_selected"] =
            json!(zones.iter().position(|zone| zone == current).unwrap_or(0));
    } else {
        let style = settings["clock_style"].as_object()?;
        let analog = style.get("id").is_some_and(|id| id == "clock")
            && style
                .get("template")
                .is_some_and(|value| value == "clock_flex");
        config["clock_format"] = json!(if analog {
            "analog"
        } else if settings["time"]["hour12"].as_bool() == Some(true) {
            "12h"
        } else {
            "24h"
        });
    }
    Some((zones.join(", "), config))
}
pub fn export_elgato(value: &str, settings: &Value) -> Result<(&'static str, Value), String> {
    let zones = zones(value)?;
    if zones.len() > 1 && zones.iter().any(|zone| zone == LOCAL) {
        return Err("Use Local by itself or choose named time zones".into());
    }
    let mode = format(settings);
    let index = selected(settings, &zones);
    let aliases: serde_json::Map<String, Value> = zones
        .iter()
        .filter_map(|zone| {
            settings["customNames"][zone]
                .as_str()
                .map(|name| (zone.clone(), json!(name)))
        })
        .collect();
    let local = zones.len() == 1 && zones[0] == LOCAL;
    if settings["elgato_world_clock"].as_bool() == Some(true) && mode != "analog" {
        let mut source = json!(settings.as_object().cloned().unwrap_or_default());
        for key in ["clock_format", "clock_selected", "elgato_world_clock"] {
            source.as_object_mut().unwrap().remove(key);
        }
        source["locations"] = if local { json!([]) } else { json!(zones) };
        source["$timezone"] = json!(if local { "" } else { zones[index].as_str() });
        source["hour12"] = json!(mode == "12h");
        source["customNames"] = json!(aliases);
        Ok((WORLD_CLOCK, source))
    } else {
        let style = if mode == "analog" {
            json!({"id":"clock","template":"clock_flex","type":"presets"})
        } else {
            json!({"id":"firamono","template":"clock_font","type":"fontStyles"})
        };
        let ordered: Vec<_> = zones[index..].iter().chain(zones[..index].iter()).collect();
        Ok((
            CLOCK,
            json!({"clock_style":style,"locations":if local{json!([])}else{json!(ordered)},
            "time":{"hour12":mode=="12h"},"$timezone":"","customNames":aliases}),
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn named_time_zones_and_original_clock_formats_roundtrip() {
        let mut binding =
            BindingEditor::new("clock", "Office", "Europe/Stockholm, America/New_York");
        binding.set_setting("clock_selected", json!(1));
        binding.set_setting("clock_format", json!("12h"));
        binding.set_setting("clock_seconds", json!(true));
        let reading = reading_at(&binding, "2026-07-01T12:34:56Z".parse().unwrap());
        assert_eq!(reading.text, "8:34:56 AM");
        assert_eq!(reading.caption, "Office · New York");
        let (uuid, settings) = export_elgato(&binding.value, &binding.settings()).unwrap();
        let (zones, settings) = import_elgato(uuid, &settings).unwrap();
        assert_eq!(zones, "America/New_York, Europe/Stockholm");
        assert_eq!(format(&settings), "12h");
        assert!(super::zones("Local,").is_err());
    }
}
