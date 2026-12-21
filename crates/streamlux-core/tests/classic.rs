use serde_json::{Value, json};
use std::fs;
use streamlux_core::{ControlAddress, Workspace, import_classic};

fn text(value: &str) -> Vec<u8> {
    let encoded: Vec<_> = value.encode_utf16().flat_map(u16::to_be_bytes).collect();
    let mut bytes = (encoded.len() as u32).to_be_bytes().to_vec();
    bytes.extend(encoded);
    bytes
}

fn map(value: &Value) -> Vec<u8> {
    let entries = value.as_object().unwrap();
    let mut bytes = (entries.len() as u32).to_be_bytes().to_vec();
    for (key, value) in entries {
        bytes.extend(text(key));
        let (kind, payload) = if let Some(value) = value.as_i64() {
            (2_u32, (value as i32).to_be_bytes().to_vec())
        } else if let Some(value) = value.as_str() {
            (10_u32, text(value))
        } else {
            (8_u32, map(value))
        };
        bytes.extend(kind.to_be_bytes());
        bytes.push(0);
        bytes.extend(payload);
    }
    bytes
}

fn layout() -> Vec<u8> {
    let mut settings = json!({
        "SettingsVersion":"1.0.0.708",
        "KeyItemModel": {
            "KeyCnt":15,
            "keyMap_0":{"keyIdx":7,"cfIdx":1,"actionTypeString":"KAT_OPEN_WEBSITE","keyRenderMap_1":{"text":"Öppna"},"keyActionMap_1":{"path":"https://example.test/"}},
            "keyMap_1":{"keyIdx":14,"cfIdx":1,"actionTypeString":"KAT_FOLDER","keyRenderMap_1":{"text":"Media"},"keyActionMap_1":{"childMap_0":{"keyIdx":0,"cfIdx":1,"actionTypeString":"KAT_LINK_BUTTON"},"childMap_1":{"keyIdx":6,"cfIdx":1,"actionTypeString":"KAT_MULTIMEDIA","keyActionMap_1":{"actionIdx":6}}}},
            "keyMap_2":{"keyIdx":2,"cfIdx":1,"actionTypeString":"KAT_FUTURE","keyActionMap_1":{"extra":"preserved"}}
        }
    });
    let checksum = map(&settings)
        .into_iter()
        .map(|byte| i32::from(byte as i8))
        .fold(0xbb, |sum, byte| sum ^ byte);
    settings["CHKSUM_TAG"] = json!(checksum);
    map(&settings)
}

#[test]
fn imports_original_coordinates_folders_actions_and_history() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    let mut workspace = Workspace::open(path.clone()).unwrap();
    let source = dir.path().join("Legacy.iic");
    fs::write(&source, layout()).unwrap();
    import_classic(&mut workspace, &source).unwrap();
    assert_eq!(workspace.profile_name(), "Legacy");
    assert_eq!(workspace.layout().columns, 5);
    let website = workspace.binding(ControlAddress::Key { column: 2, row: 1 });
    assert_eq!(website.title, "Öppna");
    assert_eq!(website.kind, "url");
    assert_eq!(website.value, "https://example.test/");
    let folder = workspace.binding(ControlAddress::Key { column: 4, row: 2 });
    assert_eq!(folder.kind, "page");
    assert_eq!(workspace.pages()[1]["id"], folder.value);
    assert_eq!(
        workspace.pages()[0]["keys"]["2,0"]["settings"]["classic_record"]["keyActionMap_1"]["extra"],
        "preserved"
    );
    workspace.select_page(1);
    assert_eq!(
        workspace
            .binding(ControlAddress::Key { column: 0, row: 0 })
            .kind,
        "back"
    );
    assert_eq!(
        workspace
            .binding(ControlAddress::Key { column: 1, row: 1 })
            .value,
        "-5"
    );
    assert!(workspace.move_history(true).unwrap());
    assert_eq!(workspace.profiles().len(), 1);
    assert!(workspace.move_history(false).unwrap());
    workspace.save().unwrap();
    assert_eq!(Workspace::open(path).unwrap().profile_name(), "Legacy");
}

#[test]
fn invalid_original_layout_does_not_change_workspace() {
    let dir = tempfile::tempdir().unwrap();
    let mut workspace = Workspace::open(dir.path().join("workspace.json")).unwrap();
    let source = dir.path().join("invalid.iic");
    let mut bytes = layout();
    let index = bytes.len() - 1;
    bytes[index] ^= 1;
    fs::write(&source, bytes).unwrap();
    assert!(import_classic(&mut workspace, &source).is_err());
    assert_eq!(workspace.profiles().len(), 1);
    assert!(!workspace.move_history(true).unwrap());
}
