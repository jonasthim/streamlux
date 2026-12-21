//! Content-addressed copies of files attached to individual SDK actions.
use crate::sdk_package::{contained_path, read_bounded};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeSet,
    fs,
    io::Write,
    path::{Path, PathBuf},
};
type Result<T> = std::result::Result<T, String>;
const FILE_LIMIT: u64 = 32 * 1024 * 1024;
const ACTION_LIMIT: u64 = 64 * 1024 * 1024;
const COUNT_LIMIT: usize = 32;
fn err(error: impl std::fmt::Display) -> String {
    error.to_string()
}
fn valid_key(key: &str) -> bool {
    !key.is_empty() && key.len() <= 255 && !key.chars().any(|ch| ch.is_control())
}
fn valid_name(name: &str) -> bool {
    valid_key(name) && name != "." && name != ".." && !name.contains(['/', '\\', ':'])
}
fn reference(value: &str) -> Option<(&str, &str)> {
    let (digest, name) = value.split_once('/')?;
    (digest.len() == 64
        && digest
            .bytes()
            .all(|byte| byte.is_ascii_digit() || matches!(byte, b'a'..=b'f'))
        && valid_name(name))
    .then_some((digest, name))
}
fn local_dir(path: &Path) -> Result<()> {
    fs::create_dir_all(path).map_err(err)?;
    if path.symlink_metadata().map_err(err)?.is_symlink() || !path.is_dir() {
        return Err("Expected a local plugin resource directory".into());
    }
    Ok(())
}
fn stored_path(directory: &Path, value: &str) -> Option<PathBuf> {
    let (digest, name) = reference(value)?;
    let root = directory.canonicalize().ok()?;
    let folder = root.join(digest);
    if folder.symlink_metadata().ok()?.is_symlink() || !folder.is_dir() {
        return None;
    }
    let path = folder.join(name);
    let meta = path.symlink_metadata().ok()?;
    if meta.is_symlink() || !meta.is_file() || meta.len() > FILE_LIMIT {
        return None;
    }
    Some(path)
}
pub fn paths(directory: &Path, resources: &Value) -> Value {
    let mut result = json!({});
    if let Some(resources) = resources.as_object() {
        for (key, value) in resources.iter().take(COUNT_LIMIT) {
            if valid_key(key)
                && let Some(path) = value
                    .as_str()
                    .and_then(|value| stored_path(directory, value))
            {
                result[key] = json!(path);
            }
        }
    }
    result
}
pub fn attached_image(paths: &Value, reference: &str) -> Option<Vec<u8>> {
    if !paths
        .as_object()?
        .values()
        .any(|path| path.as_str() == Some(reference))
    {
        return None;
    }
    read_bounded(Path::new(reference), 8 * 1024 * 1024).ok()
}
fn store(directory: &Path, name: &str, data: &[u8]) -> Result<String> {
    if !valid_name(name) || data.len() as u64 > FILE_LIMIT {
        return Err("Invalid plugin resource name or size".into());
    }
    local_dir(directory)?;
    let digest = format!("{:x}", Sha256::digest(data));
    let folder = directory.join(&digest);
    local_dir(&folder)?;
    let path = folder.join(name);
    if path
        .symlink_metadata()
        .is_ok_and(|info| !info.is_file() || info.is_symlink())
    {
        return Err("Invalid plugin resource destination".into());
    }
    if read_bounded(&path, FILE_LIMIT).is_ok_and(|existing| existing == data) {
        return Ok(format!("{digest}/{name}"));
    }
    let mut temp = tempfile::NamedTempFile::new_in(&folder).map_err(err)?;
    temp.write_all(data).map_err(err)?;
    temp.as_file().sync_all().map_err(err)?;
    temp.persist(&path).map_err(err)?;
    Ok(format!("{digest}/{name}"))
}
/// The native plugin may supply arbitrary regular files from its own runtime.
/// A browser inspector can reference its package or previously attached files only.
pub fn replace(
    directory: &Path,
    package_root: &Path,
    current: &Value,
    requested: &Value,
    inspector: bool,
) -> Result<Value> {
    let items = requested
        .as_object()
        .filter(|items| items.len() <= COUNT_LIMIT)
        .ok_or("Expected up to 32 named plugin resources")?;
    let managed: BTreeSet<_> = paths(directory, current)
        .as_object()
        .into_iter()
        .flat_map(|items| items.values())
        .filter_map(Value::as_str)
        .map(PathBuf::from)
        .collect();
    let mut files = Vec::new();
    let mut remaining = ACTION_LIMIT;
    for (key, value) in items {
        if !valid_key(key) {
            return Err("Invalid plugin resource key".into());
        }
        let value = value
            .as_str()
            .filter(|value| !value.is_empty())
            .ok_or("Plugin resource must be a file path")?;
        let path = Path::new(value);
        let source = if path.is_absolute() {
            let canonical = path.canonicalize().map_err(err)?;
            if inspector && !managed.contains(&canonical) {
                return Err("Inspector can only access bundled or attached files".into());
            }
            canonical
        } else {
            contained_path(package_root, value)?
        };
        let name = path
            .file_name()
            .and_then(|name| name.to_str())
            .filter(|name| valid_name(name))
            .ok_or("Invalid plugin resource file name")?;
        let data = read_bounded(&source, remaining.min(FILE_LIMIT))?;
        remaining -= data.len() as u64;
        files.push((key, name.to_owned(), data));
    }
    let mut updated = json!({});
    for (key, name, data) in files {
        updated[key] = json!(store(directory, &name, &data)?);
    }
    Ok(updated)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn resources_are_content_addressed_and_inspector_paths_are_confined() {
        let temp = tempfile::tempdir().unwrap();
        let package = temp.path().join("package");
        let directory = temp.path().join("plugin-resources");
        fs::create_dir(&package).unwrap();
        fs::write(package.join("demo.txt"), b"fixture").unwrap();
        let outside = temp.path().join("outside.txt");
        fs::write(&outside, b"outside").unwrap();
        let empty = json!({});
        let current = replace(
            &directory,
            &package,
            &empty,
            &json!({"demo":"demo.txt"}),
            true,
        )
        .unwrap();
        let stored = paths(&directory, &current);
        let path = PathBuf::from(stored["demo"].as_str().unwrap());
        assert_eq!(fs::read(&path).unwrap(), b"fixture");
        assert!(current["demo"].as_str().unwrap().ends_with("/demo.txt"));
        assert!(
            replace(
                &directory,
                &package,
                &current,
                &json!({"outside":outside}),
                true
            )
            .is_err()
        );
        assert_eq!(
            replace(&directory, &package, &current, &stored, true).unwrap(),
            current
        );
        assert!(
            replace(
                &directory,
                &package,
                &empty,
                &json!({"outside":"../outside.txt"}),
                true
            )
            .is_err()
        );
        assert!(
            replace(
                &directory,
                &package,
                &empty,
                &json!({"outside":outside}),
                false
            )
            .is_ok()
        );
    }
}
