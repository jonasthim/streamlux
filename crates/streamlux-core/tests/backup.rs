use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::{Cursor, Read, Write},
    path::Path,
};
use streamlux_core::{
    BindingEditor, ControlAddress, Workspace, export_backup, export_profile_bundle, import_profile,
    restore_backup,
};
use zip::{ZipArchive, ZipWriter, write::SimpleFileOptions};

fn make_art(root: &Path) -> String {
    let mut image = Cursor::new(Vec::new());
    image::DynamicImage::new_rgba8(16, 16)
        .write_to(&mut image, image::ImageFormat::Png)
        .unwrap();
    let bytes = image.into_inner();
    let name = format!("{:x}.png", Sha256::digest(&bytes));
    fs::create_dir_all(root.join("images")).unwrap();
    fs::write(root.join("images").join(&name), bytes).unwrap();
    name
}
fn read_workspace(path: &Path) -> Value {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

#[test]
fn full_backup_restores_history_assets_and_previous_workspace_recovery() {
    let source = tempfile::tempdir().unwrap();
    let destination = tempfile::tempdir().unwrap();
    let path = source.path().join("workspace.json");
    let name = make_art(source.path());
    let mut workspace = Workspace::open(path.clone()).unwrap();
    let address = ControlAddress::Key { column: 0, row: 0 };
    let mut binding = BindingEditor::new("plugin", "Previous icon", "com.example.action");
    binding.image = name.clone();
    workspace.assign(address, &binding).unwrap();
    workspace
        .assign(address, &BindingEditor::new("mute", "Mute", ""))
        .unwrap();
    workspace.save().unwrap();
    let archive = source.path().join("backup.streamlux");
    export_backup(&workspace, &archive, true).unwrap();
    let mut restored = Workspace::open(destination.path().join("workspace.json")).unwrap();
    restored.create_profile("Local profile").unwrap();
    restored.save().unwrap();
    let before = read_workspace(restored.path());
    let report = restore_backup(&mut restored, &archive).unwrap();
    assert!(report.history_included);
    assert!(report.recovery.is_file());
    assert_eq!(read_workspace(restored.path()), before); // explicit save boundary
    assert!(destination.path().join("images").join(&name).is_file());
    restored.move_history(true).unwrap();
    assert_eq!(restored.binding(address).image, name);
    restored.save().unwrap();
    let recovery = report.recovery;
    restore_backup(&mut restored, &recovery).unwrap();
    assert_eq!(restored.profile_name(), "Local profile");
}

#[test]
fn shared_profile_resolves_linked_profile_ids_when_appended_twice() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("workspace.json");
    let mut workspace = Workspace::open(path).unwrap();
    let target = workspace.profiles()[0]["id"].as_str().unwrap().to_owned();
    workspace.create_profile("Linked profile").unwrap();
    let address = ControlAddress::Key { column: 0, row: 0 };
    workspace
        .assign(
            address,
            &BindingEditor::new("switch_profile", "Go", &target),
        )
        .unwrap();
    let archive = temp.path().join("share.streamlux-profiles");
    export_profile_bundle(&workspace, &archive).unwrap();
    for _ in 0..2 {
        let count = workspace.profiles().len();
        import_profile(&mut workspace, &archive).unwrap();
        assert_eq!(workspace.profiles().len(), count + 2);
        assert_eq!(workspace.active_profile(), count);
        assert_eq!(
            workspace.binding(address).value,
            workspace.profiles()[count + 1]["id"]
        );
        let binding = workspace.binding(address);
        workspace.switch_profile(&binding).unwrap();
        assert_eq!(workspace.active_profile(), count + 1);
    }
}

#[test]
fn corrupted_asset_does_not_replace_current_workspace() {
    let temp = tempfile::tempdir().unwrap();
    let name = make_art(temp.path());
    let mut workspace = Workspace::open(temp.path().join("workspace.json")).unwrap();
    let address = ControlAddress::Key { column: 0, row: 0 };
    let mut binding = BindingEditor::new("mute", "Mute", "");
    binding.image = name;
    workspace.assign(address, &binding).unwrap();
    let path = temp.path().join("valid.streamlux");
    export_backup(&workspace, &path, false).unwrap();
    let mut archive = ZipArchive::new(fs::File::open(&path).unwrap()).unwrap();
    let mut out = ZipWriter::new(fs::File::create(temp.path().join("damaged.streamlux")).unwrap());
    for index in 0..archive.len() {
        let mut file = archive.by_index(index).unwrap();
        out.start_file(file.name(), SimpleFileOptions::default())
            .unwrap();
        if file.name() == "workspace.json" {
            let mut bytes = Vec::new();
            file.read_to_end(&mut bytes).unwrap();
            out.write_all(&bytes).unwrap();
        } else {
            out.write_all(b"damaged").unwrap();
        }
    }
    out.finish().unwrap();
    let before = workspace.profiles().to_vec();
    assert!(restore_backup(&mut workspace, &temp.path().join("damaged.streamlux")).is_err());
    assert_eq!(workspace.profiles(), before);
    assert!(!temp.path().join("backups").exists());
}
