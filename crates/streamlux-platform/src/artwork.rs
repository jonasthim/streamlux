//! Bounded retrieval of artwork from the MPRIS player's local file or Spotify CDN.
use std::{fs::OpenOptions, io::Read, os::unix::fs::OpenOptionsExt, time::Duration};
use url::Url;

const LIMIT: u64 = 4 * 1024 * 1024;
enum Source {
    Local(std::path::PathBuf),
    Spotify(Url),
}
fn source(value: &str) -> Option<Source> {
    if value.len() > 2048 {
        return None;
    }
    let url = Url::parse(value).ok()?;
    match url.scheme() {
        "file" if url.host_str().is_none() => {
            let path = url.to_file_path().ok()?;
            path.is_absolute().then_some(Source::Local(path))
        }
        "https"
            if url.host_str() == Some("i.scdn.co")
                && url.username().is_empty()
                && url.password().is_none()
                && url.port_or_known_default() == Some(443) =>
        {
            Some(Source::Spotify(url))
        }
        _ => None,
    }
}
pub fn load(value: &str) -> Option<Vec<u8>> {
    let mut bytes = Vec::new();
    match source(value)? {
        Source::Local(path) => {
            let file = OpenOptions::new()
                .read(true)
                .custom_flags(libc::O_NONBLOCK)
                .open(path)
                .ok()?;
            let metadata = file.metadata().ok()?;
            if !metadata.is_file() || metadata.len() > LIMIT {
                return None;
            }
            file.take(LIMIT + 1).read_to_end(&mut bytes).ok()?;
        }
        Source::Spotify(url) => {
            crate::init_tls();
            let agent: ureq::Agent = ureq::Agent::config_builder()
                .max_redirects(0)
                .timeout_global(Some(Duration::from_secs(4)))
                .build()
                .into();
            let mut response = agent.get(url.as_str()).call().ok()?;
            if !response.status().is_success() {
                return None;
            }
            response
                .body_mut()
                .as_reader()
                .take(LIMIT + 1)
                .read_to_end(&mut bytes)
                .ok()?;
        }
    }
    (bytes.len() as u64 <= LIMIT && !bytes.is_empty()).then_some(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn restricts_sources_and_bounds_local_reads() {
        assert!(source("https://i.scdn.co/image/abc").is_some());
        for url in [
            "https://i.scdn.co.evil.example/a",
            "https://i.scdn.co:444/a",
            "https://user@i.scdn.co/a",
            "http://i.scdn.co/a",
            "file://remote/a",
            "https://127.0.0.1/a",
            "data:image/png;base64,abc",
        ] {
            assert!(source(url).is_none(), "{url}");
        }
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("art name");
        std::fs::write(&path, b"fixture").unwrap();
        let url = Url::from_file_path(&path).unwrap();
        assert_eq!(load(url.as_str()).unwrap(), b"fixture");
        let file = OpenOptions::new().write(true).open(path).unwrap();
        file.set_len(LIMIT + 1).unwrap();
        assert!(load(url.as_str()).is_none());
    }
    #[test]
    fn initializes_a_rustls_crypto_provider() {
        crate::init_tls();
        let _ = rustls::ClientConfig::builder_with_provider(
            rustls::crypto::CryptoProvider::get_default()
                .unwrap()
                .clone(),
        )
        .with_safe_default_protocol_versions()
        .unwrap()
        .with_root_certificates(rustls::RootCertStore::empty())
        .with_no_client_auth();
    }
}
