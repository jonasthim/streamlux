use serde_json::{Value, json};
use std::fs;
use streamlux_core::{ControlAddress, DialDirection, Workspace, WorkspaceError};

fn fixture() -> Value {
    json!({"version":1,"profile_id":"p","brightness":70,"plugin_settings":{"test":{"nested":{"x":[1,2,3]}}},"future_field":{"preserve":true},"undo":[],"redo":[],"profiles":[{"id":"p","name":"Studio","source_model":"20GBX9901","page_id":"home","pinned":{"keys":{"0,0":{"kind":"plugin","title":"Pinned","value":"vendor.action","settings":{"keep":123}}},"dials":{"1:press":{"kind":"mute"},"1:cw":{"kind":"volume","value":"5"}},"dial_stacks":{}},"pages":[{"id":"home","name":"Home","parent":"","keys":{"1,0":{"kind":"plugin","title":"Original","value":"custom.action","settings":{"opaque":[1,2]},"future_binding":42}},"dials":{},"dial_stacks":{"0":{"selected":1,"layers":[{"press":{"kind":"mute"}},{"cw":{"kind":"volume","value":"7"},"press":{"kind":"set_brightness","value":"50"}}]}}}]}]})
}
#[test]
fn edits_preserve_existing_settings_history_and_unrelated_fields() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    let before = fixture();
    fs::write(&path, serde_json::to_vec(&before).unwrap()).unwrap();
    let mut workspace = Workspace::open(path.clone()).unwrap();
    assert_eq!(workspace.layout().name, "Stream Deck + XL");
    assert_eq!(workspace.layout().dials, 6);
    let address = ControlAddress::Key { column: 1, row: 0 };
    let mut binding = workspace.binding(address);
    binding.title = "Renamed".into();
    workspace.assign(address, &binding).unwrap();
    assert!(workspace.move_history(true).unwrap());
    assert_eq!(workspace.binding(address).title, "Original");
    assert!(workspace.move_history(false).unwrap());
    workspace.save().unwrap();
    let after: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    assert_eq!(after["future_field"], before["future_field"]);
    assert_eq!(after["plugin_settings"], before["plugin_settings"]);
    let saved = &after["profiles"][0]["pages"][0]["keys"]["1,0"];
    assert_eq!(saved["future_binding"], 42);
    assert_eq!(
        saved["settings"],
        before["profiles"][0]["pages"][0]["keys"]["1,0"]["settings"]
    );
    assert_eq!(saved["title"], "Renamed");
}
#[test]
fn dial_stack_editing_selection_persistence_and_inheritance() {
    use streamlux_core::{BindingEditor, DialStackKind};
    let target = tempfile::tempdir().unwrap();
    let path = target.path().join("workspace.json");
    let mut data = fixture();
    data["profiles"][0]["pinned"]["dial_stacks"]["2"] = json!({"selected":0,"layers":[{"press":{"kind":"mute"}},{"cw":{"kind":"volume","value":"3"}}],"unknown":true});
    fs::write(&path, data.to_string()).unwrap();
    let mut workspace = Workspace::open(path.clone()).unwrap();
    let press = |index| ControlAddress::Dial {
        index,
        direction: DialDirection::Press,
    };
    let cw = |index| ControlAddress::Dial {
        index,
        direction: DialDirection::Clockwise,
    };
    let ccw = |index| ControlAddress::Dial {
        index,
        direction: DialDirection::Counterclockwise,
    };
    let initial = workspace.profiles()[0]["pages"][0]["dial_stacks"]["0"].clone();
    let layer = workspace.add_dial_layer(0, DialStackKind::Stack).unwrap();
    assert_eq!(layer, 2);
    workspace
        .assign_dial_layer(cw(0), layer, &BindingEditor::new("volume", "", "12"))
        .unwrap();
    assert_eq!(workspace.binding(cw(0)).value, "7");
    assert_eq!(workspace.dial_layer_binding(cw(0), 2).value, "12");
    workspace.activate_dial_layer(0, 2).unwrap();
    assert_eq!(workspace.runtime_binding(ccw(0)).value, "12");
    workspace.move_dial_layer(0, 2, 1).unwrap();
    assert_eq!(workspace.dial_stack(0).unwrap().selected, 1);
    assert_eq!(workspace.binding(cw(0)).value, "12");
    workspace.remove_dial_layer(0, 1).unwrap();
    assert_eq!(
        workspace.profiles()[0]["pages"][0]["dial_stacks"]["0"]["layers"],
        initial["layers"]
    );
    // Runtime selection on an inherited stack updates the pin without creating a page override.
    workspace.step_dial_layer(2, 1).unwrap();
    assert!(workspace.binding_location(cw(2)).pinned);
    assert_eq!(workspace.binding(cw(2)).value, "3");
    workspace.add_dial_layer(2, DialStackKind::Stack).unwrap();
    assert!(!workspace.binding_location(cw(2)).pinned);
    assert_eq!(
        workspace.profiles()[0]["pinned"]["dial_stacks"]["2"]["layers"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert_eq!(
        workspace.profiles()[0]["pages"][0]["dial_stacks"]["2"]["unknown"],
        true
    );
    assert!(workspace.move_history(true).unwrap());
    assert!(workspace.binding_location(cw(2)).pinned);
    // Action wheels reserve signed turns, preserve independent selection and reverse rotation.
    workspace.add_dial_layer(3, DialStackKind::Wheel).unwrap();
    workspace.add_dial_layer(3, DialStackKind::Wheel).unwrap();
    workspace
        .assign_dial_layer(press(3), 1, &BindingEditor::new("mute", "", " "))
        .unwrap();
    assert!(
        workspace
            .assign_dial_layer(cw(3), 1, &BindingEditor::new("volume", "", "5"))
            .is_err()
    );
    workspace.configure_dial_stack(3, true, true).unwrap();
    workspace.step_dial_layer(3, i32::MIN).unwrap();
    assert_eq!(workspace.dial_stack(3).unwrap().selected, 0);
    workspace.step_dial_layer(3, 1).unwrap();
    assert_eq!(workspace.dial_stack(3).unwrap().selected, 1);
    assert_eq!(workspace.binding(press(3)).kind, "mute");
    workspace.save().unwrap();
    let reopened = Workspace::open(path).unwrap();
    assert_eq!(reopened.dial_stack(3).unwrap().selected, 1);
    assert_eq!(reopened.runtime_binding(cw(3)).kind, "empty");
}

#[test]
fn active_dial_stack_and_pinned_dial_override_are_preserved() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    fs::write(&path, serde_json::to_vec(&fixture()).unwrap()).unwrap();
    let mut workspace = Workspace::open(path.clone()).unwrap();
    let address = ControlAddress::Dial {
        index: 0,
        direction: DialDirection::Clockwise,
    };
    let mut binding = workspace.binding(address);
    assert_eq!(binding.value, "7");
    binding.value = "9".into();
    workspace.assign(address, &binding).unwrap();
    let inherited = ControlAddress::Dial {
        index: 1,
        direction: DialDirection::Clockwise,
    };
    let mut binding = workspace.binding(inherited);
    assert_eq!(binding.value, "5");
    binding.value = "3".into();
    workspace.assign(inherited, &binding).unwrap();
    assert_eq!(
        workspace
            .binding(ControlAddress::Dial {
                index: 1,
                direction: DialDirection::Press
            })
            .kind,
        "mute"
    );
    workspace.save().unwrap();
    let after: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    let profile = &after["profiles"][0];
    assert_eq!(
        profile["pages"][0]["dial_stacks"]["0"]["layers"][1]["cw"]["value"],
        "9"
    );
    assert_eq!(
        profile["pages"][0]["dial_stacks"]["0"]["layers"][0]["press"]["kind"],
        "mute"
    );
    assert_eq!(profile["pinned"]["dials"]["1:cw"]["value"], "5");
    assert_eq!(profile["pages"][0]["dials"]["1:cw"]["value"], "3");
}
#[test]
fn a_modified_workspace_is_not_overwritten() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    fs::write(&path, serde_json::to_vec(&fixture()).unwrap()).unwrap();
    let mut workspace = Workspace::open(path.clone()).unwrap();
    fs::write(&path, b"new external content").unwrap();
    assert!(matches!(
        workspace.save(),
        Err(WorkspaceError::ChangedOnDisk)
    ));
    assert_eq!(fs::read(path).unwrap(), b"new external content");
}

#[test]
fn new_action_settings_survive_assign_without_carrying_old_plugin_fields() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    fs::write(&path, serde_json::to_vec(&fixture()).unwrap()).unwrap();
    let mut workspace = Workspace::open(path.clone()).unwrap();
    let address = ControlAddress::Key { column: 1, row: 0 };
    let mut binding = workspace.binding(address);
    binding.kind = "media_volume".into();
    assert!(binding.setting("opaque").is_none());
    binding.value = "5".into();
    binding.set_setting("media_player", json!("spotify"));
    workspace.assign(address, &binding).unwrap();
    workspace.save().unwrap();
    let restored = Workspace::open(path).unwrap().binding(address);
    assert_eq!(restored.setting("media_player"), Some(&json!("spotify")));
    assert!(restored.setting("opaque").is_none());
}

#[test]
fn a_single_relative_dial_turn_controls_both_directions_without_overwriting_explicit_bindings() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    fs::write(&path, serde_json::to_vec(&fixture()).unwrap()).unwrap();
    let mut workspace = Workspace::open(path).unwrap();
    let left = ControlAddress::Dial {
        index: 1,
        direction: DialDirection::Counterclockwise,
    };
    assert_eq!(workspace.binding(left).kind, "empty");
    assert_eq!(workspace.runtime_binding(left).kind, "volume");
    assert_eq!(workspace.runtime_binding(left).value, "5");
    workspace
        .assign(
            left,
            &streamlux_core::BindingEditor::new("media_seek", "", "8"),
        )
        .unwrap();
    assert_eq!(workspace.runtime_binding(left).kind, "media_seek");
    assert_eq!(
        workspace
            .runtime_binding(ControlAddress::Dial {
                index: 1,
                direction: DialDirection::Clockwise
            })
            .kind,
        "volume"
    );
}

#[test]
fn navigation_history_and_pinned_folders_follow_profile_siblings() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    let mut before = fixture();
    before["profiles"][0]["pages"] = json!([
        {"id":"home","name":"Home","parent":"","keys":{},"dials":{}},
        {"id":"folder","name":"Folder","parent":"home","keys":{},"dials":{}},
        {"id":"second","name":"Second","parent":"","keys":{},"dials":{}},
        {"id":"pinned","name":"Pinned","parent":"streamlux-pinned-keys","keys":{},"dials":{}},
    ]);
    fs::write(&path, serde_json::to_vec(&before).unwrap()).unwrap();
    let mut workspace = Workspace::open(path).unwrap();
    assert!(workspace.navigate("next", "").unwrap());
    assert_eq!(workspace.page_name(), "Second");
    assert!(!workspace.navigate("next", "").unwrap());
    assert!(workspace.navigate("page", "pinned").unwrap());
    assert_eq!(workspace.page_name(), "Pinned");
    assert!(workspace.navigate("back", "").unwrap());
    assert_eq!(workspace.page_name(), "Second");
    assert!(workspace.navigate("page_history", "").unwrap());
    assert_eq!(workspace.page_name(), "Pinned");
    assert!(workspace.navigate("page_history", "").unwrap());
    assert_eq!(workspace.page_name(), "Second");
    assert!(workspace.navigate("page_history", "").unwrap());
    assert_eq!(workspace.page_name(), "Home");
    assert!(!workspace.navigate("page_history", "").unwrap());
}

#[test]
fn linked_page_creation_is_one_undoable_edit_and_back_uses_history() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    let mut workspace = Workspace::open(path).unwrap();
    let address = ControlAddress::Key { column: 1, row: 0 };
    let mut binding = streamlux_core::BindingEditor::new("page", "", "");
    workspace
        .create_linked_page(address, "Tools", &mut binding)
        .unwrap();
    assert_eq!(workspace.pages().len(), 2);
    assert_eq!(workspace.binding(address).value, binding.value);
    assert!(workspace.navigate("page", &binding.value).unwrap());
    assert_eq!(
        workspace
            .binding(ControlAddress::Key { column: 0, row: 0 })
            .kind,
        "page_history"
    );
    assert!(workspace.navigate("page_history", "").unwrap());
    assert_eq!(workspace.page_name(), "Home");
    assert!(workspace.move_history(true).unwrap());
    assert_eq!(workspace.pages().len(), 1);
    assert_eq!(workspace.binding(address).kind, "empty");
    assert!(workspace.move_history(false).unwrap());
    assert_eq!(workspace.pages().len(), 2);
    assert_eq!(workspace.binding(address).value, binding.value);
    workspace.create_profile("New profile").unwrap();
    assert_eq!(workspace.profiles().len(), 2);
    let id = workspace.profiles()[1]["id"].as_str().unwrap().to_owned();
    workspace.create_page("Extra").unwrap();
    let page = workspace.pages()[1]["id"].as_str().unwrap().to_owned();
    workspace.select_profile(0);
    let mut switch = streamlux_core::BindingEditor::new("switch_profile", "", &id);
    switch.set_setting("target_page", json!(page));
    workspace.switch_profile(&switch).unwrap();
    assert_eq!(workspace.page_name(), "Extra");
}

#[test]
fn page_mixer_binding_and_shared_settings_are_one_undoable_change() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    fs::write(&path, serde_json::to_vec(&fixture()).unwrap()).unwrap();
    let mut workspace = Workspace::open(path.clone()).unwrap();
    let address = ControlAddress::Dial {
        index: 3,
        direction: DialDirection::Press,
    };
    let binding = streamlux_core::BindingEditor::new("audio_mixer_channel", "", "");
    let settings =
        json!({"mixer_step":9,"mixer_include_system":false,"future_setting":{"keep":true}});
    workspace
        .assign_mixer_channel(address, &binding, settings.clone())
        .unwrap();
    assert_eq!(workspace.page_mixer_settings(), settings);
    assert_eq!(workspace.binding(address).kind, "audio_mixer_channel");
    assert!(workspace.move_history(true).unwrap());
    assert_eq!(workspace.page_mixer_settings(), json!({}));
    assert_eq!(workspace.binding(address).kind, "empty");
    assert!(workspace.move_history(false).unwrap());
    assert_eq!(workspace.page_mixer_settings(), settings);
    workspace.save().unwrap();
    assert_eq!(
        Workspace::open(path).unwrap().page_mixer_settings(),
        settings
    );
}

#[test]
fn sdk_settings_update_pinned_and_stacked_slots_without_undo() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    let mut value = fixture();
    value["profiles"][0]["pages"][0]["dial_stacks"]["0"]["layers"][1]["press"] =
        json!({"kind":"plugin","value":"dev.test.encoder","settings":{"old":true},"future":9});
    fs::write(&path, serde_json::to_vec(&value).unwrap()).unwrap();
    let mut workspace = Workspace::open(path.clone()).unwrap();
    let key = ControlAddress::Key { column: 0, row: 0 };
    let dial = ControlAddress::Dial {
        index: 0,
        direction: DialDirection::Press,
    };
    assert!(workspace.set_plugin_settings(key, "vendor.action", json!({"count":1})));
    assert!(workspace.set_plugin_settings(dial, "dev.test.encoder", json!({"ticks":-2})));
    assert!(!workspace.set_plugin_settings(dial, "wrong.action", json!({"ticks":1})));
    assert!(workspace.set_plugin_globals("dev.test", json!({"global":7})));
    assert!(!workspace.move_history(true).unwrap());
    workspace.save().unwrap();
    let saved: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    assert_eq!(
        saved["profiles"][0]["pinned"]["keys"]["0,0"]["settings"],
        json!({"count":1})
    );
    assert!(
        saved["profiles"][0]["pages"][0]["keys"]
            .get("0,0")
            .is_none()
    );
    let saved_dial = &saved["profiles"][0]["pages"][0]["dial_stacks"]["0"]["layers"][1]["press"];
    assert_eq!(saved_dial["settings"], json!({"ticks":-2}));
    assert_eq!(saved_dial["future"], 9);
    assert_eq!(saved["plugin_settings"]["dev.test"], json!({"global":7}));
}

#[test]
fn runtime_macro_state_updates_nested_pinned_binding_after_navigation() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    let mut data = fixture();
    data["profiles"][0]["pinned"]["keys"]["0,0"] = json!({"kind":"key_gestures","steps":[{"kind":"sequence_switch","settings":{"sequence_next":0},"steps":[{"kind":"sequence","steps":[{"kind":"mute"}]},{"kind":"sequence","steps":[{"kind":"play"}]}]},{"kind":"empty"},{"kind":"empty"}]});
    fs::write(&path, serde_json::to_vec(&data).unwrap()).unwrap();
    let mut workspace = Workspace::open(path.clone()).unwrap();
    let address = ControlAddress::Key { column: 0, row: 0 };
    let original = workspace.binding(address).steps()[0].clone();
    workspace.create_page("Other").unwrap();
    assert_ne!(workspace.page_name(), "Home");
    assert!(workspace.update_macro_state(
        &("p".into(), "home".into()),
        address,
        &[0],
        &original,
        "sequence_next",
        json!(1)
    ));
    assert_eq!(
        workspace.binding(address).steps()[0].setting("sequence_next"),
        Some(&json!(1))
    );
    assert!(!workspace.update_macro_state(
        &("p".into(), "home".into()),
        address,
        &[0],
        &original,
        "sequence_next",
        json!(0)
    ));
    workspace.save().unwrap();
    assert_eq!(
        Workspace::open(path).unwrap().binding(address).steps()[0].setting("sequence_next"),
        Some(&json!(1))
    );
}

#[test]
fn nested_sdk_updates_keep_the_original_page_and_dial_layer() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    let mut data = fixture();
    let action = json!({"kind":"plugin","value":"dev.test.key","settings":{"old":true}});
    data["profiles"][0]["pages"][0]["dial_stacks"]["0"]["layers"][1]["press"] =
        json!({"kind":"sequence","steps":[action.clone(),action.clone()]});
    data["profiles"][0]["pinned"]["keys"]["0,0"] =
        json!({"kind":"key_gestures","steps":[action.clone()]});
    fs::write(&path, data.to_string()).unwrap();
    let mut workspace = Workspace::open(path.clone()).unwrap();
    let dial = ControlAddress::Dial {
        index: 0,
        direction: DialDirection::Press,
    };
    let original = workspace.binding_location(dial);
    let pinned = workspace
        .binding_location(ControlAddress::Key { column: 0, row: 0 })
        .child(0);
    assert_eq!(original.layer, Some(1));
    assert!(pinned.pinned);
    workspace.create_page("Other").unwrap();
    assert!(workspace.set_plugin_field_at(
        &original.child(1),
        "dev.test.key",
        "settings",
        json!({"changed":true})
    ));
    assert!(workspace.set_plugin_field_at(
        &pinned,
        "dev.test.key",
        "resources",
        json!({"attachment":"file.png"})
    ));
    assert!(!workspace.set_plugin_field_at(
        &original.child(0),
        "wrong.action",
        "settings",
        json!({})
    ));
    assert_eq!(
        workspace.binding_at(&original.child(0)).unwrap().settings(),
        json!({"old":true})
    );
    assert_eq!(
        workspace.binding_at(&original.child(1)).unwrap().settings(),
        json!({"changed":true})
    );
    workspace.save().unwrap();
    let reopened = Workspace::open(path).unwrap();
    assert_eq!(
        reopened.binding_at(&pinned).unwrap().resources(),
        json!({"attachment":"file.png"})
    );
}

#[test]
fn plugin_appearance_survives_initial_state_changes_and_workspace_save() {
    use streamlux_core::{Appearance, BindingEditor, TitleStyle};
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("workspace.json");
    let mut workspace = Workspace::open(path.clone()).unwrap();
    let key = ControlAddress::Key { column: 0, row: 0 };
    let mut binding = BindingEditor::new("plugin", "First", "dev.test.key");
    let primary = TitleStyle::from_elgato(
        &json!({"FontFamily":"DejaVu Sans","TitleColor":"FF0000","FontSize":15,"TitleAlignment":"top","FontUnderline":true}),
    );
    binding.set_title_style(&primary);
    let secondary = Appearance {
        title: "Second".into(),
        image: "saved.png".into(),
        show_title: false,
        style: TitleStyle::from_saved(
            &json!({"size":18,"position":"bottom","outline":2,"color":"#0000ff"}),
        ),
    };
    binding.set_plugin_alternate(Some(secondary.clone()));
    let first = binding.plugin_appearance(0);
    binding.set_plugin_state(1);
    assert_eq!(binding.plugin_appearance(0), first);
    assert_eq!(binding.plugin_appearance(1), secondary);
    workspace.assign(key, &binding).unwrap();
    workspace.save().unwrap();
    let actual = Workspace::open(path).unwrap().binding(key);
    assert_eq!(actual.plugin_state(), 1);
    assert_eq!(actual.plugin_appearance(0).style.rgb(), [255, 0, 0]);
    assert_eq!(actual.plugin_appearance(1), secondary);
    assert_eq!(
        TitleStyle::from_saved(
            &json!({"position":"invalid","size":1000,"color":"#zzzzzz","font_style":"unknown","outline":9})
        ),
        TitleStyle::default()
    );
}

#[test]
fn neo_infobar_scope_and_clock_selection_preserve_runtime_state() {
    use streamlux_core::BindingEditor;
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("workspace.json");
    let mut workspace = Workspace::open(path.clone()).unwrap();
    workspace.set_preview_model("Stream Deck Neo").unwrap();
    let address = ControlAddress::Infobar;
    assert!(workspace.layout().infobar);
    let plugin = BindingEditor::new("plugin", "", "dev.test.neo");
    workspace.assign_infobar(&plugin, true).unwrap();
    let original = workspace.binding_location(address);
    assert!(original.pinned);
    workspace.create_page("Other").unwrap();
    assert!(workspace.binding_location(address).pinned);
    let clock = BindingEditor::new("clock", "", "Europe/Stockholm");
    workspace.assign_infobar(&clock, false).unwrap();
    assert!(!workspace.binding_location(address).pinned);
    assert!(workspace.set_plugin_field_at(
        &original,
        "dev.test.neo",
        "settings",
        json!({"sample":9})
    ));
    workspace
        .assign_infobar(&BindingEditor::new("empty", "", ""), false)
        .unwrap();
    assert_eq!(workspace.binding(address).settings()["sample"], 9);
    assert!(
        workspace
            .assign_infobar(&BindingEditor::new("mute", "", ""), false)
            .is_err()
    );
    let key = ControlAddress::Key { column: 0, row: 0 };
    let world = BindingEditor::new("clock", "", "Local, Europe/Stockholm, America/New_York");
    workspace.assign(key, &world).unwrap();
    let location = workspace.binding_location(key);
    let (reading, changed) = workspace.cycle_clock(&location, &world, -1).unwrap();
    assert!(changed);
    assert_eq!(reading.setting("clock_selected"), Some(&json!(2)));
    let (reading, changed) = workspace.cycle_clock(&location, &world, 2).unwrap();
    assert!(changed);
    assert_eq!(reading.setting("clock_selected"), Some(&json!(1)));
    workspace.save().unwrap();
    let reopened = Workspace::open(path).unwrap();
    assert_eq!(
        reopened.binding(key).setting("clock_selected"),
        Some(&json!(1))
    );
    assert_eq!(reopened.binding(address).settings()["sample"], 9);
}
