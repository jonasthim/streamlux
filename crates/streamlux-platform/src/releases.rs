//! Read published release metadata over HTTPS without downloading software.
use semver::Version;
use serde_json::Value;
use std::{io::Read, time::Duration};

const API: &str = "https://api.github.com/repos/jonasthim/streamlux/releases";
pub const RELEASES: &str = "https://github.com/jonasthim/streamlux/releases";
const MAX_RESPONSE: u64 = 8 * 1024 * 1024;
const PAGE_SIZE: usize = 100;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Release {
    pub version: Version,
}
impl Release {
    pub fn url(&self) -> String {
        format!("{RELEASES}/tag/v{}", self.version)
    }
    pub fn message(&self, current: &str) -> String {
        match Version::parse(current).map(|version| self.version.cmp(&version)) {
            Ok(std::cmp::Ordering::Greater) => format!("Streamlux {} is available.", self.version),
            Ok(std::cmp::Ordering::Equal) => "Streamlux is up to date.".into(),
            Ok(std::cmp::Ordering::Less) => format!(
                "This build is newer than the latest selected release ({}).",
                self.version
            ),
            Err(_) => format!("Latest release: Streamlux {}", self.version),
        }
    }
}
fn published(value: &Value) -> Option<Release> {
    if value.get("draft")?.as_bool()? {
        return None;
    }
    let tag = value.get("tag_name")?.as_str()?;
    let version = Version::parse(tag.strip_prefix('v')?).ok()?;
    if tag != format!("v{version}")
        || !version.build.is_empty()
        || value.get("prerelease")?.as_bool()? != !version.pre.is_empty()
    {
        return None;
    }
    if !version.pre.is_empty() {
        let (channel, number) = version.pre.as_str().split_once('.')?;
        if !matches!(channel, "alpha" | "beta" | "rc") || number.parse::<u64>().is_err() {
            return None;
        }
    }
    // A published release must contain the Linux AppImage used by the desktop package managers.
    let appimage = format!("Streamlux-{version}-x86_64.AppImage");
    value
        .get("assets")?
        .as_array()?
        .iter()
        .any(|asset| {
            asset.get("name").and_then(Value::as_str) == Some(&appimage)
                && asset.get("state").and_then(Value::as_str) == Some("uploaded")
        })
        .then_some(Release { version })
}
fn read(agent: &ureq::Agent, url: &str) -> Result<Value, String> {
    let mut response = agent
        .get(url)
        .header("Accept", "application/vnd.github+json")
        .header("User-Agent", "Streamlux")
        .call()
        .map_err(|error| error.to_string())?;
    let mut bytes = Vec::new();
    response
        .body_mut()
        .as_reader()
        .take(MAX_RESPONSE + 1)
        .read_to_end(&mut bytes)
        .map_err(|error| error.to_string())?;
    if bytes.len() as u64 > MAX_RESPONSE {
        return Err("Release response is too large".into());
    }
    serde_json::from_slice(&bytes).map_err(|error| error.to_string())
}
fn select(
    include_previews: bool,
    mut read: impl FnMut(&str) -> Result<Value, String>,
) -> Result<Release, String> {
    let mut latest = published(&read(&format!("{API}/latest"))?)
        .filter(|release| release.version.pre.is_empty())
        .ok_or("The latest stable release metadata is invalid or has no AppImage")?;
    if include_previews {
        for page in 1..=20 {
            let response = read(&format!("{API}?per_page={PAGE_SIZE}&page={page}"))?;
            let releases = response
                .as_array()
                .filter(|releases| releases.len() <= PAGE_SIZE)
                .ok_or("Invalid release list")?;
            for release in releases.iter().filter_map(published) {
                if release.version > latest.version {
                    latest = release;
                }
            }
            if releases.len() < PAGE_SIZE {
                return Ok(latest);
            }
        }
        return Err("The release list exceeded the check limit".into());
    }
    Ok(latest)
}
pub fn check(include_previews: bool) -> Result<Release, String> {
    crate::init_tls();
    let agent: ureq::Agent = ureq::Agent::config_builder()
        .max_redirects(0)
        .timeout_global(Some(Duration::from_secs(8)))
        .build()
        .into();
    select(include_previews, |url| read(&agent, url))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn release(version: &str, prerelease: bool) -> Value {
        json!({"tag_name":format!("v{version}"),"draft":false,"prerelease":prerelease,"assets":[{"name":format!("Streamlux-{version}-x86_64.AppImage"),"state":"uploaded"}]})
    }
    #[test]
    fn stable_and_preview_selection_requires_a_published_linux_asset() {
        let stable = release("1.1.0", false);
        let mut draft = release("9.0.0", false);
        draft["draft"] = json!(true);
        let mut missing = release("9.1.0", false);
        missing["assets"] = json!([]);
        let pages = json!([
            release("2.0.0-alpha.11", true),
            release("2.0.0-alpha.2", true),
            release("2.0.0-rc.3", true),
            draft,
            missing,
            release("8.0.0", true)
        ]);
        let get = |url: &str| {
            Ok(if url.ends_with("/latest") {
                stable.clone()
            } else {
                pages.clone()
            })
        };
        assert_eq!(select(false, get).unwrap().version.to_string(), "1.1.0");
        let preview = select(true, get).unwrap();
        assert_eq!(preview.version.to_string(), "2.0.0-rc.3");
        assert_eq!(preview.url(), format!("{RELEASES}/tag/v2.0.0-rc.3"));
        assert_eq!(preview.message("2.0.0-rc.3"), "Streamlux is up to date.");
        assert!(preview.message("2.0.0").contains("newer"));
        assert!(preview.message("2.0.0-beta.4").contains("available"));
    }
    #[test]
    fn paginates_and_rejects_malformed_metadata() {
        let stable = release("1.1.0", false);
        let mut page = 0;
        let selected = select(true, |url| {
            if url.ends_with("/latest") {
                return Ok(stable.clone());
            }
            page += 1;
            Ok(if page == 1 {
                json!(vec![stable.clone(); PAGE_SIZE])
            } else {
                json!([release("2.0.0-alpha.1", true)])
            })
        })
        .unwrap();
        assert_eq!(page, 2);
        assert_eq!(selected.version.to_string(), "2.0.0-alpha.1");
        assert!(select(false, |_| Ok(json!({}))).is_err());
        assert!(
            select(true, |url| Ok(if url.ends_with("/latest") {
                stable.clone()
            } else {
                json!({})
            }))
            .is_err()
        );
    }
}
