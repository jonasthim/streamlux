//! Release-bound Windows dial acceptance profiles, generated and verified by the native exporter.
use serde_json::{Value, json};
use std::{collections::BTreeMap, fs, path::Path};
use streamlux_core::{Workspace, import_profile, prepare_elgato_export};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
#[derive(Clone, Copy)]
pub enum Variant {
    Standard,
    Fitted,
    Volume,
}
impl Variant {
    pub fn parse(name: &str) -> Result<Self> {
        match name {
            "standard" => Ok(Self::Standard),
            "fitted" => Ok(Self::Fitted),
            "volume" => Ok(Self::Volume),
            _ => Err("Choose standard, fitted or volume".into()),
        }
    }
}
fn model(target: &str) -> Result<(&'static str, u8, u8, u8)> {
    match target {
        "plus" => Ok(("Stream Deck +", 4, 2, 4)),
        "plus-xl" => Ok(("Stream Deck + XL", 9, 4, 6)),
        _ => Err("Choose plus or plus-xl".into()),
    }
}
pub fn source() -> &'static str {
    option_env!("STREAMLUX_SOURCE_COMMIT").unwrap_or("development")
}
fn marker() -> String {
    format!("[source {}]", source())
}
fn bind(kind: &str, title: &str, value: &str) -> Value {
    json!({"kind":kind,"title":title,"value":value,"settings":{}})
}
fn audio(title: &str, operation: &str, value: &str) -> Value {
    json!({"kind":"audio_device","title":title,"value":value,"settings":{"audio_kind":"output","audio_target":"","audio_operation":operation}})
}
fn page(id: &str, name: &str, parent: &str) -> Value {
    json!({"id":id,"name":name,"parent":parent,"keys":{},"dials":{},"dial_stacks":{}})
}
fn fixture(target: &str, variant: Variant) -> Result<Value> {
    let (layout, cols, rows, dials) = model(target)?;
    let last = dials - 1;
    let mut pinned = json!({"keys":{},"dials":{},"dial_stacks":{}});
    let pages = match variant {
        Variant::Standard => {
            let mut home = page("home", "Dial check", "");
            home["keys"]["0,0"] =
                bind("paste_text", "Test key", &format!("[test key]{}", marker()));
            home["keys"]["1,0"] = bind("next", "Next page", "");
            for (mode, value) in [("ccw", "1"), ("cw", "2"), ("press", "3")] {
                home["dials"][format!("0:{mode}")] = bind("hotkey", "Test digits", value);
            }
            home["dials"]["1:press"] = bind("mute", "System volume", "");
            for mode in ["cw", "ccw"] {
                home["dials"][format!("1:{mode}")] = bind("volume", "System volume", "5");
            }
            for (mode, title, value) in [
                ("ccw", "Left", "[dial left]"),
                ("cw", "Right", "[dial right]"),
                ("press", "Press", "[dial press]"),
            ] {
                home["dials"][format!("{last}:{mode}")] = bind("paste_text", title, value);
            }
            let mut second = page("second", "Second page", "");
            second["keys"]["0,0"] = bind("previous", "Previous page", "");
            second["dials"][format!("{last}:press")] = bind("paste_text", "Page two", "[page two]");
            vec![home, second]
        }
        Variant::Volume => {
            let mut home = page("home", "Volume preset check", "");
            home["keys"]["0,0"] = bind(
                "paste_text",
                "Source marker",
                &format!("[volume check]{}", marker()),
            );
            home["keys"]["1,0"] = audio("Reset to 50%", "set", "50");
            for mode in ["cw", "ccw"] {
                home["dials"][format!("0:{mode}")] = audio("Volume step", "adjust", "9");
            }
            home["dials"]["0:press"] = audio("Set 45%", "set", "45");
            vec![home]
        }
        Variant::Fitted => {
            // Fixed destination layout for testing Windows round-trips. The general
            // profile fitter is a separate editor feature.
            let slots: Vec<_> = (0..rows)
                .flat_map(|row| (0..cols).map(move |col| format!("{col},{row}")))
                .collect();
            let last = slots.last().expect("deck keys");
            let opener = &slots[slots.len() - 3];
            let door = &slots[slots.len() - 2];
            let mut home = page("home", "Fitting check", "");
            let mut utilities = page("utilities", "Utilities", "home");
            let mut cue = page("cue", "Cue bank", "utilities");
            let mut more = page("more", "More", "utilities");
            for slot in &slots[1..slots.len() - 1] {
                home["keys"][slot] = bind("paste_text", "Home key", &format!("[home {slot}]"));
                utilities["keys"][slot] =
                    bind("paste_text", "Utility key", &format!("[utility {slot}]"));
            }
            home["keys"]["0,0"] = bind("page", "Utilities", "utilities");
            more["keys"]["0,0"] = bind("back", "Back", "");
            more["keys"][&slots[1]] = utilities["keys"][door].clone();
            more["keys"][&slots[2]] = utilities["keys"][opener].clone();
            utilities["keys"][opener] = bind("page", "Cue bank", "cue");
            utilities["keys"][door] = bind("page", "More", "more");
            utilities["keys"]["0,0"] = bind("back", "Back", "");
            utilities["keys"][last] = bind("paste_text", "Local cue", "[local cue]");
            pinned["keys"][last] = bind(
                "paste_text",
                "Global cue",
                &format!("[global cue]{}", marker()),
            );
            cue["keys"]["0,0"] = bind("back", "Back", "");
            cue["keys"]["1,0"] = bind("paste_text", "Nested cue", "[nested cue]");
            for dial in 0..dials {
                utilities["dials"][format!("{dial}:press")] = bind(
                    "paste_text",
                    "Utility dial",
                    &format!("[utility dial {}]", dial + 1),
                );
            }
            for (mode, title, value) in [
                ("ccw", "Left", "[fitted left]"),
                ("cw", "Right", "[fitted right]"),
                ("press", "Press", "[fitted press]"),
            ] {
                more["dials"][format!("0:{mode}")] = bind("paste_text", title, value);
            }
            vec![home, utilities, cue, more]
        }
    };
    Ok(
        json!({"version":1,"profile_id":"check","brightness":70,"profiles":[{"id":"check","name":format!("Streamlux {layout} dial check"),"preview_model":layout,"page_id":"home","pinned":pinned,"pages":pages}]}),
    )
}
fn wanted_workspace(target: &str, variant: Variant, temp: &Path) -> Result<Workspace> {
    let path = temp.join("workspace.json");
    fs::write(&path, serde_json::to_vec(&fixture(target, variant)?)?)?;
    Ok(Workspace::open(path)?)
}
pub fn create(target: &str, variant: Variant, path: &Path) -> Result<()> {
    if path.exists() {
        return Err("Choose an unused Windows dial check filename".into());
    }
    let temp = tempfile::tempdir()?;
    let workspace = wanted_workspace(target, variant, temp.path())?;
    let export = prepare_elgato_export(&workspace, &BTreeMap::new())?;
    if !export.omissions.is_empty() {
        return Err(export.omissions.join("\n").into());
    }
    export.save(&workspace, path, false)?;
    verify(target, variant, path)
}
fn signature(binding: &Value, links: &BTreeMap<String, String>) -> Result<Value> {
    let kind = binding["kind"].as_str().unwrap_or_default();
    let mut value = binding["value"].as_str().unwrap_or_default().to_owned();
    if kind == "page" {
        value = links
            .get(&value)
            .ok_or("Missing linked page in Windows check")?
            .clone();
    }
    if kind == "audio_device" {
        let settings = &binding["settings"];
        let portable = settings["audio_target"]
            .as_str()
            .unwrap_or_default()
            .is_empty()
            && settings["audio_reassign"] != true
            && matches!(settings["deviceId"].as_str(), None | Some("" | "default"));
        if !portable || settings["audio_kind"] != "output" {
            return Err("Windows dial check audio device must be the default output".into());
        }
        return Ok(json!([kind, value, settings["audio_operation"]]));
    }
    // Older exports may represent the built-in system volume controls directly.
    if kind == "volume" {
        return Ok(json!(["audio_device", value, "adjust"]));
    }
    if kind == "mute" {
        return Ok(json!(["audio_device", "", "toggle"]));
    }
    Ok(json!([kind, value]))
}
fn compare_page(expected: &Value, actual: &Value, links: &BTreeMap<String, String>) -> Result<()> {
    if actual["dial_stacks"]
        .as_object()
        .is_some_and(|map| !map.is_empty())
        || actual["infobar"].is_object()
    {
        return Err("Unexpected stack or Infobar in Windows check".into());
    }
    for group in ["keys", "dials"] {
        let map = |page: &Value,
                   ids: &BTreeMap<String, String>|
         -> Result<BTreeMap<String, Value>> {
            page[group]
                .as_object()
                .into_iter()
                .flatten()
                .filter(|(_, binding)| binding["kind"].as_str().is_some_and(|kind| kind != "empty"))
                .map(|(key, value)| Ok((key.clone(), signature(value, ids)?)))
                .collect()
        };
        let identity = links.values().map(|id| (id.clone(), id.clone())).collect();
        let want = map(expected, links)?;
        let got = map(actual, &identity)?;
        if want != got {
            return Err(format!("{} · {group} differs from the release fixture. Expected {want:?}; received {got:?}",expected["name"]).into());
        }
    }
    Ok(())
}
pub fn verify(target: &str, variant: Variant, path: &Path) -> Result<()> {
    let (layout, ..) = model(target)?;
    let temp = tempfile::tempdir()?;
    let expected = wanted_workspace(target, variant, temp.path())?;
    let mut imported = Workspace::open(temp.path().join("imported.json"))?;
    import_profile(&mut imported, path)?;
    if imported.profiles().len() != 2 || imported.layout().name != layout {
        return Err("Expected one Windows check profile with the specified deck model".into());
    }
    let original = &expected.profiles()[expected.active_profile()];
    let actual = &imported.profiles()[imported.active_profile()];
    let pages = actual["pages"]
        .as_array()
        .ok_or("Missing Windows check pages")?;
    let wanted = original["pages"].as_array().expect("fixture pages");
    if pages.len() != wanted.len() {
        return Err("Windows check page count changed".into());
    }
    let mut links = BTreeMap::new();
    for page in wanted {
        let mut matches = pages
            .iter()
            .filter(|candidate| candidate["name"] == page["name"]);
        let found = matches
            .next()
            .ok_or("Expected Windows check page missing")?;
        if matches.next().is_some() {
            return Err("Duplicate Windows check page name".into());
        }
        links.insert(
            page["id"].as_str().expect("fixture id").to_owned(),
            found["id"]
                .as_str()
                .ok_or("Invalid Windows page identity")?
                .to_owned(),
        );
    }
    for page in wanted {
        let found = pages
            .iter()
            .find(|candidate| candidate["id"] == links[page["id"].as_str().expect("fixture id")])
            .expect("mapped page");
        let parent = page["parent"].as_str().unwrap_or_default();
        let expected_parent = links.get(parent).map_or("", String::as_str);
        if found["parent"].as_str().unwrap_or_default() != expected_parent {
            return Err("Windows folder parent changed".into());
        }
        compare_page(page, found, &links)?;
    }
    compare_page(&original["pinned"], &actual["pinned"], &links)?;
    println!(
        "{} preserved the {layout} model, all test actions and {}.",
        path.display(),
        marker()
    );
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn release_windows_checks_roundtrip_both_models() {
        let temp = tempfile::tempdir().unwrap();
        for model in ["plus", "plus-xl"] {
            for (name, variant) in [
                ("standard", Variant::Standard),
                ("fitted", Variant::Fitted),
                ("volume", Variant::Volume),
            ] {
                create(
                    model,
                    variant,
                    &temp
                        .path()
                        .join(format!("{model}-{name}.streamDeckProfile")),
                )
                .unwrap();
            }
        }
    }
}
