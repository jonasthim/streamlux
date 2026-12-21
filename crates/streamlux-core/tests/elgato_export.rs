use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{collections::BTreeMap, fs, io::Cursor};
use streamlux_core::{Workspace, import_profile, prepare_elgato_export};

fn fixture() -> Value {
    json!({"version":1,"profile_id":"p","brightness":70,"profiles":[{"id":"p","name":"Export proof","preview_model":"Stream Deck +","page_id":"home","pinned":{"keys":{"3,0":{"kind":"mute"}}},"pages":[{"id":"home","name":"Home","parent":"","keys":{"0,0":{"kind":"page","title":"Folder","value":"folder"},"1,0":{"kind":"page","value":"second"},"2,0":{"kind":"plugin","value":"com.example.plugin.action","title":"Plugin","plugin_source":{"UUID":"com.example.plugin","Name":"Example","Version":"1.0"},"settings":{"message":"saved"}}},"dials":{"0:press":{"kind":"mute"},"0:cw":{"kind":"volume","value":"5"},"1:cw":{"kind":"volume","value":"7"},"2:press":{"kind":"audio_device","settings":{"audio_kind":"input","audio_target":"","audio_operation":"toggle"}},"2:cw":{"kind":"audio_device","value":"3","settings":{"audio_kind":"input","audio_target":"","audio_operation":"adjust"}}},"dial_stacks":{"3":{"selected":1,"layers":[{"press":{"kind":"play"}},{"cw":{"kind":"brightness","value":"5"}}]}}},{"id":"second","name":"Second","parent":"","keys":{"0,0":{"kind":"page","value":"home"}}},{"id":"folder","name":"Folder","parent":"home","keys":{"0,0":{"kind":"back"},"1,0":{"kind":"url","value":"https://example.com"}}}]}]})
}
#[test]
fn routed_dial_set_and_empty_wheel_layers_roundtrip() {
    let source = tempfile::tempdir().unwrap();
    let target = tempfile::tempdir().unwrap();
    let path = source.path().join("workspace.json");
    let mut data = fixture();
    data["profiles"][0]["preview_model"] = json!("Galleon 100 SD");
    data["profiles"][0]["pinned"] = json!({});
    data["profiles"][0]["pages"][0]["dials"] = json!({});
    data["profiles"][0]["pages"][0]["dial_stacks"] = json!({"0":{"routed":true,"selected":1,"layers":[{}, {"cw":{"kind":"volume","value":"4"}}]},"1":{"wheel":true,"selected":1,"inverted":true,"layers":[{"press":{"kind":"mute"}},{}]}});
    fs::write(&path, data.to_string()).unwrap();
    let workspace = Workspace::open(path).unwrap();
    let plan = prepare_elgato_export(&workspace, &BTreeMap::new()).unwrap();
    assert!(plan.omissions.is_empty(), "{:?}", plan.omissions);
    let file = source.path().join("sets.streamDeckProfile");
    plan.save(&workspace, &file, false).unwrap();
    let mut imported = Workspace::open(target.path().join("workspace.json")).unwrap();
    import_profile(&mut imported, &file).unwrap();
    let stacks = &imported.profiles()[1]["pages"][0]["dial_stacks"];
    assert_eq!(stacks["0"]["routed"], true);
    assert_eq!(stacks["0"]["selected"], 1);
    assert_eq!(stacks["0"]["layers"][0], json!({}));
    assert_eq!(stacks["0"]["layers"][1]["ccw"]["value"], "4");
    assert_eq!(stacks["1"]["wheel"], true);
    assert_eq!(stacks["1"]["inverted"], true);
    assert_eq!(stacks["1"]["layers"][1], json!({}));
}

#[test]
fn modern_export_roundtrip_retains_links_signed_dials_and_sdk_attachments() {
    let source = tempfile::tempdir().unwrap();
    let target = tempfile::tempdir().unwrap();
    let path = source.path().join("workspace.json");
    let mut data = fixture();
    let mut image = Cursor::new(Vec::new());
    image::DynamicImage::new_rgba8(16, 16)
        .write_to(&mut image, image::ImageFormat::Png)
        .unwrap();
    let bytes = image.into_inner();
    let name = format!("{:x}.png", Sha256::digest(&bytes));
    fs::create_dir_all(source.path().join("images")).unwrap();
    fs::write(source.path().join("images").join(&name), bytes).unwrap();
    let attachment = b"resource bytes";
    let hash = format!("{:x}", Sha256::digest(attachment));
    let directory = source.path().join("plugin-resources").join(&hash);
    fs::create_dir_all(&directory).unwrap();
    fs::write(directory.join("sample.txt"), attachment).unwrap();
    data["profiles"][0]["pages"][0]["keys"]["2,0"]["image"] = json!(name);
    data["profiles"][0]["pages"][0]["keys"]["2,0"]["resources"] =
        json!({"file":format!("{hash}/sample.txt")});
    fs::write(&path, serde_json::to_vec(&data).unwrap()).unwrap();
    let workspace = Workspace::open(path).unwrap();
    let plan = prepare_elgato_export(&workspace, &BTreeMap::new()).unwrap();
    assert!(plan.omissions.is_empty(), "{:?}", plan.omissions);
    let archive = source.path().join("profile.streamDeckProfile");
    plan.save(&workspace, &archive, false).unwrap();
    let mut imported = Workspace::open(target.path().join("workspace.json")).unwrap();
    import_profile(&mut imported, &archive).unwrap();
    let profile = &imported.profiles()[1];
    let pages = profile["pages"].as_array().unwrap();
    let home = &pages[0];
    let second = &pages[1];
    let folder = &pages[2];
    assert_eq!(home["keys"]["0,0"]["value"], folder["id"]);
    assert_eq!(folder["parent"], home["id"]);
    assert_eq!(home["keys"]["1,0"]["value"], second["id"]);
    assert_eq!(second["parent"], "");
    assert_eq!(second["keys"]["0,0"]["value"], home["id"]);
    assert_eq!(profile["pinned"]["keys"]["3,0"]["kind"], "mute");
    assert_eq!(home["dials"]["0:press"]["kind"], "mute");
    assert_eq!(home["dials"]["0:ccw"]["value"], "5");
    assert_eq!(home["dials"]["1:ccw"]["value"], "7");
    assert_eq!(home["dials"]["1:cw"]["value"], "7");
    assert_eq!(
        home["dials"]["2:press"]["settings"]["audio_operation"],
        "toggle"
    );
    assert_eq!(home["dials"]["2:ccw"]["value"], "3");
    assert_eq!(home["dial_stacks"]["3"]["selected"], 1);
    assert_eq!(home["dial_stacks"]["3"]["layers"][1]["ccw"]["value"], "5");
    let plugin = &home["keys"]["2,0"];
    assert_eq!(plugin["settings"]["message"], "saved");
    assert!(
        target
            .path()
            .join("images")
            .join(plugin["image"].as_str().unwrap())
            .is_file()
    );
    assert_eq!(
        fs::read(
            target
                .path()
                .join("plugin-resources")
                .join(plugin["resources"]["file"].as_str().unwrap())
        )
        .unwrap(),
        attachment
    );
}
#[test]
fn incompatible_export_requires_explicit_review_and_suppresses_unsafe_pinned_fallback() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("workspace.json");
    let mut data = fixture();
    data["profiles"][0]["pages"][0]["keys"]["3,0"] =
        json!({"kind":"ha_toggle","value":"light.office"});
    fs::write(&path, serde_json::to_vec(&data).unwrap()).unwrap();
    let workspace = Workspace::open(path).unwrap();
    let plan = prepare_elgato_export(&workspace, &BTreeMap::new()).unwrap();
    assert_eq!(plan.omissions.len(), 2, "{:?}", plan.omissions);
    let archive = temp.path().join("partial.streamDeckProfile");
    assert!(plan.save(&workspace, &archive, false).is_err());
    assert!(!archive.exists());
    plan.save(&workspace, &archive, true).unwrap();
    let mut imported = Workspace::open(temp.path().join("new.json")).unwrap();
    import_profile(&mut imported, &archive).unwrap();
    assert!(
        imported.profiles()[1]["pinned"]["keys"]
            .get("3,0")
            .is_none()
    );
}

#[test]
fn sequence_switch_and_key_logic_roundtrip_their_native_action_trees() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("workspace.json");
    let mut data = fixture();
    let home = &mut data["profiles"][0]["pages"][0];
    home["keys"]["0,1"] = json!({"kind":"sequence_switch","settings":{"sequence_next":1},"steps":[{"kind":"sequence","title":"Start","steps":[{"kind":"play"},{"kind":"delay","value":"500"}]},{"kind":"sequence","title":"Stop","steps":[{"kind":"media_stop"}]}]});
    home["keys"]["1,1"] = json!({"kind":"key_gestures","steps":[{"kind":"mute"},{"kind":"empty"},{"kind":"page_home"}]});
    fs::write(&path, serde_json::to_vec(&data).unwrap()).unwrap();
    let workspace = Workspace::open(path).unwrap();
    let plan = prepare_elgato_export(&workspace, &BTreeMap::new()).unwrap();
    assert!(plan.omissions.is_empty(), "{:?}", plan.omissions);
    let archive = temp.path().join("nested.streamDeckProfile");
    plan.save(&workspace, &archive, false).unwrap();
    let mut imported = Workspace::open(temp.path().join("new.json")).unwrap();
    import_profile(&mut imported, &archive).unwrap();
    let home = &imported.profiles()[1]["pages"][0];
    let sequence = &home["keys"]["0,1"];
    let gesture = &home["keys"]["1,1"];
    assert_eq!(sequence["kind"], "sequence_switch");
    assert_eq!(sequence["settings"]["sequence_next"], 1);
    assert_eq!(sequence["steps"][0]["title"], "Start");
    assert_eq!(sequence["steps"][0]["steps"][1]["value"], "500");
    assert_eq!(sequence["steps"][1]["steps"][0]["kind"], "media_stop");
    assert_eq!(gesture["kind"], "key_gestures");
    assert_eq!(gesture["steps"][0]["kind"], "mute");
    assert_eq!(gesture["steps"][1]["kind"], "empty");
    assert_eq!(gesture["steps"][2]["value"], home["id"]);
}

#[test]
fn shortcut_switch_and_encoder_slots_roundtrip() {
    let temp = tempfile::tempdir().unwrap();
    let source = temp.path().join("workspace.json");
    let mut data = fixture();
    let page = &mut data["profiles"][0]["pages"][0];
    page["keys"]["0,1"] = json!({"kind":"hotkey_switch","settings":{"shortcut_next":1},"steps":[{"kind":"hotkey","value":"Ctrl+a","title":"First"},{"kind":"hotkey","value":"RightCtrl+F2","title":"Second"}]});
    page["dials"]["1:ccw"] = json!({"kind":"hotkey","value":"Ctrl+Left"});
    page["dials"]["1:cw"] = json!({"kind":"hotkey","value":"Ctrl+Right"});
    page["dials"]["1:press"] = json!({"kind":"hotkey","value":"Return"});
    fs::write(&source, serde_json::to_vec(&data).unwrap()).unwrap();
    let workspace = Workspace::open(source).unwrap();
    let plan = prepare_elgato_export(&workspace, &BTreeMap::new()).unwrap();
    assert!(plan.omissions.is_empty(), "{:?}", plan.omissions);
    let output = temp.path().join("shortcuts.streamDeckProfile");
    plan.save(&workspace, &output, false).unwrap();
    let mut imported = Workspace::open(temp.path().join("imported.json")).unwrap();
    import_profile(&mut imported, &output).unwrap();
    let page = &imported.profiles()[1]["pages"][0];
    assert_eq!(page["keys"]["0,1"]["settings"]["shortcut_next"], 1);
    assert_eq!(page["keys"]["0,1"]["steps"][1]["value"], "RightCtrl+F2");
    assert_eq!(page["dials"]["1:ccw"]["value"], "Ctrl+Left");
    assert_eq!(page["dials"]["1:cw"]["value"], "Ctrl+Right");
    assert_eq!(page["dials"]["1:press"]["value"], "Return");
}
