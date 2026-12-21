use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs,
    io::{Cursor, Read},
    path::Path,
};
use streamlux_core::{
    ActionClip, ControlAddress, ControlScope, DialDirection, ScopeChange, Workspace, export_action,
    import_action, prepare_elgato_action,
};

fn key(column: u8, row: u8) -> ControlAddress {
    ControlAddress::Key { column, row }
}
fn dial(index: u8) -> ControlAddress {
    ControlAddress::Dial {
        index,
        direction: DialDirection::Press,
    }
}
fn workspace(path: &Path, data: Value) -> Workspace {
    fs::write(path, data.to_string()).unwrap();
    Workspace::open(path.to_path_buf()).unwrap()
}
fn data(pages: Value, pinned: Value) -> Value {
    json!({"version":1,"profile_id":"p","brightness":70,"plugin_settings":{"secret":{"token":"do not share"}},"profiles":[{"id":"p","name":"Source","preview_model":"Stream Deck +","page_id":"home","pinned":pinned,"pages":pages}]})
}
fn archive_json(path: &Path, name: &str) -> Value {
    let mut zip = zip::ZipArchive::new(fs::File::open(path).unwrap()).unwrap();
    let mut bytes = Vec::new();
    zip.by_name(name).unwrap().read_to_end(&mut bytes).unwrap();
    serde_json::from_slice(&bytes).unwrap()
}
#[test]
fn native_share_copies_only_reachable_folders_assets_and_remaps_repeated_links() {
    let src = tempfile::tempdir().unwrap();
    let dst = tempfile::tempdir().unwrap();
    let mut png = Cursor::new(Vec::new());
    image::DynamicImage::new_rgba8(8, 8)
        .write_to(&mut png, image::ImageFormat::Png)
        .unwrap();
    let png = png.into_inner();
    let image = format!("{:x}.png", Sha256::digest(&png));
    fs::create_dir(src.path().join("images")).unwrap();
    fs::write(src.path().join("images").join(&image), png).unwrap();
    let content = b"plugin attachment";
    let digest = format!("{:x}", Sha256::digest(content));
    let resource = format!("{digest}/data.txt");
    fs::create_dir_all(src.path().join("plugin-resources").join(digest)).unwrap();
    fs::write(src.path().join("plugin-resources").join(&resource), content).unwrap();
    let audio = src.path().join("clip.wav");
    fs::write(&audio, b"RIFF-test-audio").unwrap();
    let source = workspace(
        &src.path().join("workspace.json"),
        data(
            json!([
                {"id":"home","name":"Home","keys":{"1,0":{"kind":"command","value":"unshared"}},"dials":{}},
                {"id":"folder","name":"Folder","parent":"streamlux-pinned-keys","keys":{"0,0":{"kind":"page","value":"home"},"1,0":{"kind":"sequence","steps":[{"kind":"page","value":"child"},{"kind":"page","value":"child"}]},"2,0":{"kind":"plugin","value":"vendor.action","image":image,"resources":{"attachment":resource},"plugin_alternate":{"image":image},"elgato_source":{"UUID":"vendor.action","opaque":true},"future_binding":42},"3,0":{"kind":"sound","value":audio}},"dials":{}},
                {"id":"child","name":"Child","parent":"folder","keys":{"0,0":{"kind":"page","value":"folder"}},"dials":{}},
                {"id":"unrelated","name":"Other root","keys":{},"dials":{}}
            ]),
            json!({"keys":{"0,0":{"kind":"page","value":"folder","title":"Folder"}}}),
        ),
    );
    let share = src.path().join("action.streamlux-action");
    export_action(&source, key(0, 0), &share).unwrap();
    let manifest = archive_json(&share, "workspace.json");
    assert_eq!(manifest["format"], "streamlux-action");
    assert_eq!(manifest["workspace"]["plugin_settings"], json!({}));
    let portable_binding = &manifest["workspace"]["profiles"][0]["pages"][1]["keys"]["2,0"];
    assert!(portable_binding.get("elgato_source").is_none());
    assert!(portable_binding.get("future_binding").is_none());
    assert!(portable_binding.get("steps").is_none());
    assert!(
        manifest["workspace"]["streamlux_action_fields"]
            .as_object()
            .is_some_and(|fields| !fields.is_empty())
    );
    assert_eq!(
        manifest["workspace"]["profiles"][0]["pages"]
            .as_array()
            .unwrap()
            .len(),
        3
    );
    let mut target = workspace(
        &dst.path().join("workspace.json"),
        data(
            json!([{"id":"home","name":"Home","keys":{"2,1":{"kind":"mute"}},"dials":{}}]),
            json!({}),
        ),
    );
    assert!(import_action(&mut target, dial(0), &share).is_err());
    assert!(!dst.path().join("images").exists());
    assert_eq!(import_action(&mut target, key(2, 1), &share).unwrap(), 2);
    let pages = target.pages();
    let folder = &pages[1];
    let child = &pages[2];
    assert_ne!(folder["id"], "folder");
    assert_eq!(pages[0]["keys"]["2,1"]["value"], folder["id"]);
    assert_eq!(folder["parent"], "home");
    assert_eq!(folder["keys"]["0,0"]["value"], "home");
    assert_eq!(folder["keys"]["1,0"]["steps"][0]["value"], child["id"]);
    assert_eq!(folder["keys"]["1,0"]["steps"][1]["value"], child["id"]);
    assert_eq!(child["keys"]["0,0"]["value"], folder["id"]);
    assert_eq!(folder["keys"]["2,0"]["elgato_source"]["opaque"], true);
    assert_eq!(folder["keys"]["2,0"]["future_binding"], 42);
    assert!(dst.path().join("images").join(&image).exists());
    assert_eq!(
        fs::read(dst.path().join("plugin-resources").join(&resource)).unwrap(),
        content
    );
    let sound = &folder["keys"]["3,0"];
    assert_eq!(sound["value"], "");
    assert_eq!(
        fs::read(
            dst.path()
                .join("sounds")
                .join(sound["settings"]["sound_asset"].as_str().unwrap())
        )
        .unwrap(),
        b"RIFF-test-audio"
    );
    assert!(target.move_history(true).unwrap());
    assert_eq!(target.pages().len(), 1);
    assert_eq!(target.binding(key(2, 1)).kind, "mute");
    assert!(target.move_history(false).unwrap());
    assert_eq!(target.pages().len(), 3);
}

#[test]
fn pin_and_customize_full_dial_and_folder_key_without_losing_state() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("workspace.json");
    let mut ws = workspace(
        &path,
        data(
            json!([
                {"id":"home","name":"Home","keys":{"0,0":{"kind":"page","value":"folder"}},"dials":{},"dial_stacks":{"0":{"selected":1,"layers":[{"press":{"kind":"mute"}},{"cw":{"kind":"volume","value":"8"}}],"future":true}}},
                {"id":"other","name":"Other","keys":{},"dials":{"1:press":{"kind":"play"},"1:cw":{"kind":"brightness","value":"10"}}},
                {"id":"folder","name":"Folder","parent":"home","keys":{"0,0":{"kind":"back"}},"dials":{}}
            ]),
            json!({}),
        ),
    );
    ws.change_control_scope(key(0, 0), ScopeChange::Pin)
        .unwrap();
    assert_eq!(ws.pages()[2]["parent"], "streamlux-pinned-keys");
    ws.change_control_scope(dial(0), ScopeChange::Pin).unwrap();
    assert_eq!(ws.control_scope(dial(0)), ControlScope::Inherited);
    ws.select_page(1);
    assert_eq!(ws.binding(key(0, 0)).value, "folder");
    assert!(ws.navigate("page", "folder").unwrap());
    assert!(ws.navigate("back", "").unwrap());
    assert_eq!(ws.page_name(), "Other");
    assert_eq!(ws.dial_stack(0).unwrap().selected, 1);
    ws.change_control_scope(dial(0), ScopeChange::Customize)
        .unwrap();
    ws.activate_dial_layer(0, 0).unwrap();
    assert_eq!(ws.control_scope(dial(0)), ControlScope::Override);
    assert_eq!(
        ws.profiles()[0]["pinned"]["dial_stacks"]["0"]["selected"],
        1
    );
    ws.change_control_scope(dial(0), ScopeChange::Restore)
        .unwrap();
    assert_eq!(ws.dial_stack(0).unwrap().selected, 1);
    let clip = ActionClip::capture(&ws, dial(0)).unwrap();
    clip.paste(&mut ws, dial(1)).unwrap();
    assert!(ws.pages()[1]["dials"].get("1:press").is_none());
    assert_eq!(ws.pages()[1]["dial_stacks"]["1"]["future"], true);
    assert_eq!(ws.dial_stack(1).unwrap().selected, 1);
    ws.change_control_scope(key(0, 0), ScopeChange::Unpin)
        .unwrap();
    assert_eq!(ws.pages()[2]["parent"], "other");
    assert_eq!(ws.control_scope(key(0, 0)), ControlScope::Page);
    ws.select_page(0);
    assert_eq!(ws.binding(key(0, 0)).kind, "empty");
    assert_eq!(ws.control_scope(dial(0)), ControlScope::Inherited);
    ws.save().unwrap();
    let read = Workspace::open(path).unwrap();
    assert_eq!(read.pages()[2]["parent"], "other");
}

#[test]
fn windows_action_archive_is_device_independent_and_requires_complete_export() {
    let source = tempfile::tempdir().unwrap();
    let target = tempfile::tempdir().unwrap();
    let ws = workspace(
        &source.path().join("workspace.json"),
        data(
            json!([
                {"id":"home","name":"Home","keys":{"0,0":{"kind":"page","value":"folder"},"1,0":{"kind":"command","value":"/bin/true"}},"dials":{"0:cw":{"kind":"volume","value":"4"}}},
                {"id":"folder","name":"Folder","parent":"home","keys":{"0,0":{"kind":"back"},"1,0":{"kind":"hotkey","value":"Ctrl+A"}},"dials":{}}
            ]),
            json!({}),
        ),
    );
    let plan = prepare_elgato_action(&ws, key(0, 0), &BTreeMap::new()).unwrap();
    assert!(plan.omissions.is_empty(), "{:?}", plan.omissions);
    let share = source.path().join("folder.streamDeckAction");
    plan.save(&ws, &share, false).unwrap();
    assert_eq!(
        archive_json(&share, "package.json")["DeviceModel"],
        "Fake/Storage"
    );
    let mut dst = Workspace::open(target.path().join("workspace.json")).unwrap();
    assert_eq!(import_action(&mut dst, key(3, 1), &share).unwrap(), 1);
    assert_eq!(dst.profiles().len(), 1);
    assert_eq!(
        dst.binding(key(3, 1)).value,
        dst.pages()[1]["id"].as_str().unwrap()
    );
    assert_eq!(dst.pages()[1]["keys"]["1,0"]["kind"], "hotkey");
    let invalid = prepare_elgato_action(&ws, key(1, 0), &BTreeMap::new()).unwrap();
    assert!(!invalid.omissions.is_empty());
    assert!(
        invalid
            .save(&ws, &source.path().join("invalid.streamDeckAction"), true)
            .is_err()
    );
    let dial_share = source.path().join("dial.streamDeckAction");
    prepare_elgato_action(&ws, dial(0), &BTreeMap::new())
        .unwrap()
        .save(&ws, &dial_share, false)
        .unwrap();
    assert_eq!(import_action(&mut dst, dial(3), &dial_share).unwrap(), 0);
    assert_eq!(
        dst.binding(ControlAddress::Dial {
            index: 3,
            direction: DialDirection::Counterclockwise
        })
        .value,
        "4"
    );
}
