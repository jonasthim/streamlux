use serde_json::{Value, json};
use std::{
    fs,
    io::{Cursor, Write},
    path::Path,
};
use streamlux_core::{Workspace, import_profile};
use zip::{ZipWriter, write::SimpleFileOptions};

fn archive(path: &Path, entries: &[(&str, Vec<u8>)]) {
    let mut zip = ZipWriter::new(fs::File::create(path).unwrap());
    for (name, data) in entries {
        zip.start_file(*name, SimpleFileOptions::default()).unwrap();
        zip.write_all(data).unwrap();
    }
    zip.finish().unwrap();
}
fn bytes(value: Value) -> Vec<u8> {
    serde_json::to_vec(&value).unwrap()
}

#[test]
fn modern_archive_preserves_pages_encoders_artwork_and_sdk_resources() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("example.streamDeckProfile");
    let mut png = Cursor::new(Vec::new());
    image::DynamicImage::new_rgba8(16, 16)
        .write_to(&mut png, image::ImageFormat::Png)
        .unwrap();
    archive(
        &path,
        &[
            (
                "Profiles/11111111-1111-1111-1111-111111111111.sdProfile/manifest.json",
                bytes(
                    json!({"Name":"Imported","Device":{"Model":"20GBD9901"},"Pages":{"Pages":["aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"],"Current":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"}}),
                ),
            ),
            (
                "Profiles/11111111-1111-1111-1111-111111111111.sdProfile/Profiles/AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA/manifest.json",
                bytes(
                    json!({"Controllers":[{"Type":"Keypad","Actions":{"0,0":{"UUID":"com.elgato.streamdeck.profile.openchild","Settings":{"ProfileUUID":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"},"States":[{"Title":"Folder"}]},"1,0":{"UUID":"com.test.plugin.action","Settings":{"sample":42},"States":[{"Image":"Images/icon.png","Title":"Plugin"}],"Resources":{"attachment":"abc"}}}},{"Type":"Encoder","Actions":{"0,0":{"UUID":"com.elgato.streamdeck.system.multimedia","Settings":{"actionIdx":18}}}}]}),
                ),
            ),
            (
                "Profiles/11111111-1111-1111-1111-111111111111.sdProfile/Profiles/AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA/Images/icon.png",
                png.into_inner(),
            ),
            (
                "Profiles/11111111-1111-1111-1111-111111111111.sdProfile/Profiles/BBBBBBBB-BBBB-BBBB-BBBB-BBBBBBBBBBBB/manifest.json",
                bytes(
                    json!({"Controllers":[{"Type":"Keypad","Actions":{"0,0":{"UUID":"com.elgato.streamdeck.profile.backtoparent"}}}]}),
                ),
            ),
            (
                "Resources/manifest.json",
                bytes(json!({"resources":{"abc":{"file":"test.txt"}}})),
            ),
            ("Resources/test.txt", b"test attachment".to_vec()),
        ],
    );
    let mut workspace = Workspace::open(temp.path().join("workspace.json")).unwrap();
    import_profile(&mut workspace, &path).unwrap();
    let profile = &workspace.profiles()[1];
    let pages = profile["pages"].as_array().unwrap();
    assert_eq!(pages.len(), 2);
    assert_eq!(pages[0]["keys"]["0,0"]["value"], pages[1]["id"]);
    assert_eq!(pages[1]["parent"], pages[0]["id"]);
    assert_eq!(pages[0]["dials"]["0:press"]["kind"], "mute");
    assert_eq!(pages[0]["dials"]["0:cw"]["value"], "5");
    assert_eq!(pages[0]["dials"]["0:ccw"]["value"], "5");
    let plugin = &pages[0]["keys"]["1,0"];
    assert_eq!(plugin["settings"]["sample"], 42);
    assert_eq!(plugin["kind"], "plugin");
    assert!(
        temp.path()
            .join("images")
            .join(plugin["image"].as_str().unwrap())
            .is_file()
    );
    let attachment = temp
        .path()
        .join("plugin-resources")
        .join(plugin["resources"]["attachment"].as_str().unwrap());
    assert_eq!(fs::read(attachment).unwrap(), b"test attachment");
    workspace.save().unwrap();
    assert_eq!(
        Workspace::open(temp.path().join("workspace.json"))
            .unwrap()
            .profiles()
            .len(),
        2
    );
}

#[test]
fn streamcontroller_native_integrations_and_page_links() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("pages.json");
    let control = |id: &str, settings: Value| json!({"states":{"0":{"actions":[{"id":id,"settings":settings}]}}});
    fs::write(&path,bytes(json!({"Main":{"keys":{"0x0":control("com_jonasthim_DeckNavigation::GoToPage",json!({"page":"/pages/Music.json"})),"1x0":control("com_jonasthim_HomeAssistantDeck::RoomKey",json!({"area":"office"}))},"dials":{"0":control("com_jonasthim_HomeAssistantDeck::RoomDial",json!({}))}},"Music":{"keys":{"0x0":control("com_jonasthim_ClaudeCodeDeck::SessionKey",json!({"slot":"2"}))},"dials":{"0":control("com_jonasthim_SpotifyDeck::SpotifyDial",json!({"role":"vol"})),"1":control("com_jonasthim_VolumeStreamDeckPlus::MixerDial",json!({}))}}}))).unwrap();
    let mut workspace = Workspace::open(temp.path().join("workspace.json")).unwrap();
    import_profile(&mut workspace, &path).unwrap();
    let pages = workspace.profiles()[1]["pages"].as_array().unwrap();
    assert_eq!(pages[0]["keys"]["0,0"]["value"], pages[1]["id"]);
    assert_eq!(pages[0]["dials"]["0:press"]["value"], "office");
    assert_eq!(pages[1]["keys"]["0,0"]["settings"]["claude_slot"], 2);
    assert_eq!(
        pages[1]["dials"]["0:press"]["settings"]["media_dial_role"],
        "vol"
    );
    assert_eq!(pages[1]["dials"]["1:press"]["kind"], "audio_mixer_channel");
}

#[test]
fn unsafe_or_invalid_archive_leaves_workspace_unchanged() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("invalid.zip");
    archive(&path, &[("../escape.json", bytes(json!({"keys":{}})))]);
    let mut workspace = Workspace::open(temp.path().join("workspace.json")).unwrap();
    let before = workspace.profiles().to_vec();
    assert!(import_profile(&mut workspace, &path).is_err());
    assert_eq!(workspace.profiles(), before);
    assert!(!temp.path().join("images").exists());
}

#[test]
fn streamcontroller_combined_and_hold_actions_become_native_trees() {
    let temp = tempfile::tempdir().unwrap();
    let source = temp.path().join("gestures.json");
    fs::write(&source,bytes(json!({"Main":{"keys":{"0x0":{"states":{"0":{"actions":[{"id":"com_jonasthim_VolumeStreamDeckPlus::MuteMaster"},{"id":"com_jonasthim_SpotifyDeck::NextTrack","event-assignments":{"Key Up":true}},{"id":"com_jonasthim_DeckNavigation::GoToPage","settings":{"page":"Music.json"},"event-assignments":{"Key Hold Start":true}}]}}},"1x0":{"states":{"0":{"actions":[{"id":"com_jonasthim_SystemDeck::ShutDown","event-assignments":{"Key Hold Start":true}},{"id":"com_jonasthim_VolumeStreamDeckPlus::MuteMaster"}]}}}}},"Music":{"keys":{}}}))).unwrap();
    let mut workspace = Workspace::open(temp.path().join("workspace.json")).unwrap();
    import_profile(&mut workspace, &source).unwrap();
    let pages = workspace.profiles()[1]["pages"].as_array().unwrap();
    let key = &pages[0]["keys"]["0,0"];
    assert_eq!(key["kind"], "key_gestures");
    assert_eq!(key["steps"][0]["kind"], "sequence");
    assert_eq!(key["steps"][0]["steps"][0]["kind"], "mute");
    assert_eq!(key["steps"][0]["steps"][1]["kind"], "next_track");
    assert_eq!(key["steps"][2]["value"], pages[1]["id"]);
    assert_eq!(pages[0]["keys"]["1,0"]["kind"], "unavailable");
}

#[test]
fn bundled_profiles_preserve_base_selection_and_remember_transient_pages() {
    use streamlux_core::{
        BindingEditor, ControlAddress, PluginProfileSource, import_bundled_profile,
    };
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("bundled.streamDeckProfile");
    let root = "Profiles/11111111-1111-1111-1111-111111111111.sdProfile";
    let first = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
    let second = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb";
    archive(
        &path,
        &[
            (
                &format!("{root}/manifest.json"),
                bytes(json!({"Name":"Bundled","Device":{"Model":"20GBD9901"},
            "Pages":{"Pages":[first,second],"Current":first,"Default":first}})),
            ),
            (
                &format!("{root}/Profiles/{first}/manifest.json"),
                bytes(json!({"Name":"One","Controllers":[{"Type":"Keypad","Actions":{}}]})),
            ),
            (
                &format!("{root}/Profiles/{second}/manifest.json"),
                bytes(
                    json!({"Name":"Two","Controllers":[{"Type":"Keypad","Actions":{"0,0":{"UUID":"dev.test.action","Settings":{"n":2}}}}]}),
                ),
            ),
        ],
    );
    let workspace_path = temp.path().join("workspace.json");
    let mut workspace = Workspace::open(workspace_path.clone()).unwrap();
    workspace.create_page("Base page").unwrap();
    let base_id = workspace.profiles()[0]["id"].clone();
    let base_page = workspace.pages()[workspace.active_page()]["id"].clone();
    let source = PluginProfileSource {
        plugin: "dev.test".into(),
        name: "bundled".into(),
        device_type: 7,
        readonly: true,
    };
    assert!(import_bundled_profile(&mut workspace, &path, &source, Some(2)).is_err());
    assert_eq!(workspace.profiles().len(), 1);
    let (index, imported) =
        import_bundled_profile(&mut workspace, &path, &source, Some(1)).unwrap();
    assert!(imported);
    assert_eq!(workspace.profile_name(), "Default");
    assert_eq!(workspace.page_name(), "Base page");
    assert_eq!(
        import_bundled_profile(&mut workspace, &path, &source, None).unwrap(),
        (index, false)
    );
    workspace.activate_bundled_profile(index, Some(1)).unwrap();
    let key = ControlAddress::Key { column: 0, row: 0 };
    assert_eq!(workspace.binding(key).value, "dev.test.action");
    assert!(
        workspace
            .assign(key, &BindingEditor::new("mute", "", ""))
            .is_err()
    );
    assert!(!workspace.return_from_bundled_profile("dev.other"));
    workspace.save().unwrap();
    let saved: Value = serde_json::from_slice(&fs::read(&workspace_path).unwrap()).unwrap();
    assert_eq!(saved["profile_id"], base_id);
    assert_eq!(saved["profiles"][0]["page_id"], base_page);
    let source_two = PluginProfileSource {
        plugin: "dev.other".into(),
        name: "second bundle".into(),
        ..source.clone()
    };
    let (second_index, _) =
        import_bundled_profile(&mut workspace, &path, &source_two, None).unwrap();
    workspace
        .activate_bundled_profile(second_index, Some(0))
        .unwrap();
    assert!(workspace.return_from_bundled_profile("dev.other"));
    assert_eq!(workspace.binding(key).value, "dev.test.action");
    assert!(workspace.return_from_bundled_profile("dev.test"));
    assert_eq!(workspace.page_name(), "Base page");
    workspace.activate_bundled_profile(index, None).unwrap();
    assert_eq!(workspace.binding(key).value, "dev.test.action");
    workspace.clear_bundled_profiles();
    assert_eq!(workspace.page_name(), "Base page");
    let reopened = Workspace::open(workspace_path).unwrap();
    assert_eq!(reopened.page_name(), "Base page");
    assert_eq!(reopened.bundled_profile_index(&source), Some(index));
}

#[test]
fn neo_modern_and_legacy_infobar_profiles_roundtrip_with_resources_and_pins() {
    use std::collections::BTreeMap;
    use streamlux_core::{ControlAddress, PluginExportInfo, prepare_elgato_export};
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("neo.streamDeckProfile");
    let root = "Profiles/11111111-1111-1111-1111-111111111111.sdProfile";
    let first = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
    let second = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb";
    let pinned = "cccccccc-cccc-cccc-cccc-cccccccccccc";
    archive(
        &path,
        &[
            (
                &format!("{root}/manifest.json"),
                bytes(
                    json!({"Name":"Neo","Device":{"Model":"20GBJ9901"},"Pages":{"Pages":[first,second],"Current":first,"Default":pinned}}),
                ),
            ),
            (
                &format!("{root}/Profiles/{first}/manifest.json"),
                bytes(
                    json!({"Name":"First","Controllers":[{"Type":"Neo","Actions":{"1,0":{"UUID":"dev.test.neo","Name":"Weather","Plugin":{"UUID":"dev.test","Name":"Fixture","Version":"1.0"},"Settings":{"city":"Stockholm"},"Resources":{"attachment":"abc"}}}}]}),
                ),
            ),
            (
                &format!("{root}/Profiles/{second}/manifest.json"),
                bytes(
                    json!({"Name":"Second","Controllers":[{"Type":"Neo","Actions":{}},{"Type":"{Invalid}","Actions":{"1,0":{"UUID":"com.elgato.streamdeck.system.digitaltime","Settings":{"24HourFormat":false,"layout":"digital_time_07","location":""}}}}]}),
                ),
            ),
            (
                &format!("{root}/Profiles/{pinned}/manifest.json"),
                bytes(
                    json!({"Name":"Pinned","Controllers":[{"Type":"Neo","Actions":{"1,0":{"UUID":"com.elgato.streamdeck.system.pagination","Settings":{}}}}]}),
                ),
            ),
            (
                "Resources/manifest.json",
                bytes(json!({"resources":{"abc":{"file":"weather.txt"}}})),
            ),
            ("Resources/weather.txt", b"fixture".to_vec()),
        ],
    );
    let mut workspace = Workspace::open(temp.path().join("workspace.json")).unwrap();
    import_profile(&mut workspace, &path).unwrap();
    assert!(workspace.layout().infobar);
    let address = ControlAddress::Infobar;
    assert_eq!(workspace.binding(address).kind, "plugin");
    let original = workspace.binding_location(address);
    let attachment = workspace.binding(address).resources()["attachment"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_eq!(
        fs::read(temp.path().join("plugin-resources").join(attachment)).unwrap(),
        b"fixture"
    );
    workspace.select_page(1);
    assert_eq!(workspace.binding(address).kind, "clock");
    assert_eq!(
        workspace.binding(address).setting("clock_format").unwrap(),
        "12h"
    );
    assert!(workspace.set_plugin_field_at(
        &original,
        "dev.test.neo",
        "settings",
        json!({"city":"Paris"})
    ));
    let plan = prepare_elgato_export(&workspace, &BTreeMap::new()).unwrap();
    assert!(plan.omissions.is_empty(), "{:?}", plan.omissions);
    let exported = temp.path().join("export.streamDeckProfile");
    plan.save(&workspace, &exported, false).unwrap();
    let target = tempfile::tempdir().unwrap();
    let mut reopened = Workspace::open(target.path().join("workspace.json")).unwrap();
    import_profile(&mut reopened, &exported).unwrap();
    assert!(reopened.layout().infobar);
    reopened.select_page(0);
    assert_eq!(reopened.binding(address).settings()["city"], "Paris");
    reopened.select_page(1);
    assert_eq!(reopened.binding(address).kind, "clock");
    reopened.create_page("Third").unwrap();
    assert_eq!(reopened.binding(address).kind, "page_indicator");
    assert!(reopened.binding_location(address).pinned);
    let categories = BTreeMap::from([(
        "dev.test.neo".into(),
        PluginExportInfo {
            owner: json!({"UUID":"dev.test","Name":"Fixture","Version":"1.0"}),
            name: "Weather".into(),
            keypad: true,
            encoder: false,
            neo: false,
        },
    )]);
    let incompatible = prepare_elgato_export(&workspace, &categories).unwrap();
    assert!(
        incompatible
            .omissions
            .iter()
            .any(|message| message.contains("Plugin does not support"))
    );
    assert!(
        incompatible
            .omissions
            .iter()
            .any(|message| message.contains("Pinned Infobar"))
    );
}
