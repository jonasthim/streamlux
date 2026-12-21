//! Clipboard portal transfers are confined to the consented RemoteDesktop session.
use super::{
    Edge, PORTAL_CALL_TIMEOUT, Result,
    portal::{DESKTOP, DEST, Options, Session, bounded, err},
};
use futures_lite::{StreamExt, future};
use std::{
    collections::BTreeMap,
    fs::File,
    io::{Read, Write},
    os::fd::{AsRawFd, OwnedFd},
    time::{Duration, Instant},
};
use zbus::{
    Connection, MatchRule, Message, MessageStream, Proxy,
    message::Type,
    zvariant::{OwnedObjectPath, OwnedValue, Value},
};

const CLIPBOARD: &str = "org.freedesktop.portal.Clipboard";
const TEXT_FORMATS: [&str; 3] = ["text/plain;charset=utf-8", "text/plain", "UTF8_STRING"];
const FILE_TRANSFER: &str = "application/vnd.portal.filetransfer";
const MAX_BYTES: usize = 32 * 1024 * 1024;
const MAX_FORMATS: usize = 128;
const SNAPSHOT_TIMEOUT: Duration = Duration::from_millis(2500);
const TRANSFER_TIMEOUT: Duration = Duration::from_millis(2500);
const SETTLE: Duration = Duration::from_millis(400);
type Contents = BTreeMap<String, Vec<u8>>;

struct Snapshot {
    revision: u64,
    data: Contents,
}
pub(super) struct Clipboard {
    signals: MessageStream,
    formats: Option<Vec<String>>,
    contents: Contents,
    owned: bool,
    revision: u64,
    transferred: u64,
}
impl Clipboard {
    /// Request access and subscribe before the session is started.
    pub async fn request(
        bus: &Connection,
        path: &OwnedObjectPath,
        canceled: &dyn Fn() -> bool,
    ) -> Result<Self> {
        let rule = MatchRule::builder()
            .msg_type(Type::Signal)
            .sender(DEST)
            .map_err(err)?
            .interface(CLIPBOARD)
            .map_err(err)?
            .path(DESKTOP)
            .map_err(err)?
            .build();
        let signals = bounded(
            async {
                MessageStream::for_match_rule(rule, bus, Some(256))
                    .await
                    .map_err(err)
            },
            canceled,
            PORTAL_CALL_TIMEOUT,
        )
        .await?;
        let proxy = Self::proxy(bus, canceled).await?;
        bounded(
            async {
                proxy
                    .call::<_, _, ()>("RequestClipboard", &(path, Options::new()))
                    .await
                    .map_err(err)
            },
            canceled,
            PORTAL_CALL_TIMEOUT,
        )
        .await?;
        Ok(Self {
            signals,
            formats: None,
            contents: Contents::new(),
            owned: false,
            revision: 0,
            transferred: 0,
        })
    }
    async fn proxy<'a>(bus: &'a Connection, canceled: &dyn Fn() -> bool) -> Result<Proxy<'a>> {
        bounded(
            async { Proxy::new(bus, DEST, DESKTOP, CLIPBOARD).await.map_err(err) },
            canceled,
            PORTAL_CALL_TIMEOUT,
        )
        .await
    }
    async fn handle(
        &mut self,
        proxy: &Proxy<'_>,
        path: &OwnedObjectPath,
        message: Message,
    ) -> Result<()> {
        let header = message.header();
        match header.member().map(|member| member.as_str()) {
            Some("SelectionOwnerChanged") => {
                let (session, mut options): (OwnedObjectPath, BTreeMap<String, OwnedValue>) =
                    message.body().deserialize().map_err(err)?;
                if &session != path {
                    return Ok(());
                }
                self.owned = options
                    .remove("session_is_owner")
                    .and_then(|value| bool::try_from(value).ok())
                    .unwrap_or(false);
                if !self.owned {
                    self.revision = self.revision.wrapping_add(1);
                    self.formats = Some(match options.remove("mime_types") {
                        Some(value) => Vec::<String>::try_from(value).map_err(err)?,
                        None => Vec::new(),
                    });
                    self.contents.clear();
                }
            }
            Some("SelectionTransfer") => {
                let (session, mime, serial): (OwnedObjectPath, String, u32) =
                    message.body().deserialize().map_err(err)?;
                if &session != path {
                    return Ok(());
                }
                let transfer = async {
                    let data = self
                        .contents
                        .get(&mime)
                        .filter(|_| self.owned)
                        .ok_or("Clipboard format is no longer available")?;
                    let fd: zbus::zvariant::OwnedFd = bounded(
                        async {
                            proxy
                                .call("SelectionWrite", &(path, serial))
                                .await
                                .map_err(err)
                        },
                        &|| false,
                        TRANSFER_TIMEOUT,
                    )
                    .await?;
                    write_fd(fd, data).await
                }
                .await;
                // A failed or unsupported request must still be acknowledged to the portal.
                bounded(
                    async {
                        proxy
                            .call::<_, _, ()>(
                                "SelectionWriteDone",
                                &(path, serial, transfer.is_ok()),
                            )
                            .await
                            .map_err(err)
                    },
                    &|| false,
                    PORTAL_CALL_TIMEOUT,
                )
                .await?;
                if transfer.is_ok() {
                    self.transferred = self.transferred.wrapping_add(1);
                }
            }
            _ => {}
        }
        Ok(())
    }
    async fn drain(&mut self, proxy: &Proxy<'_>, path: &OwnedObjectPath) -> Result<()> {
        for _ in 0..256 {
            match future::poll_once(self.signals.next()).await {
                Some(Some(message)) => self.handle(proxy, path, message.map_err(err)?).await?,
                Some(None) => return Err("Clipboard portal session ended".into()),
                None => return Ok(()),
            }
        }
        Err("Clipboard changed too frequently".into())
    }
    pub async fn poll(&mut self, bus: &Connection, path: &OwnedObjectPath) -> Result<()> {
        // Avoid round trips on every worker tick when there are no pending signals.
        match future::poll_once(self.signals.next()).await {
            Some(Some(message)) => {
                let proxy = Self::proxy(bus, &|| false).await?;
                self.handle(&proxy, path, message.map_err(err)?).await?;
                self.drain(&proxy, path).await
            }
            Some(None) => Err("Clipboard portal session ended".into()),
            None => Ok(()),
        }
    }
    async fn snapshot(
        &mut self,
        proxy: &Proxy<'_>,
        path: &OwnedObjectPath,
        canceled: &dyn Fn() -> bool,
    ) -> Result<Snapshot> {
        self.drain(proxy, path).await?;
        let deadline = Instant::now() + SNAPSHOT_TIMEOUT;
        while !self.owned && self.formats.is_none() {
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return Err(
                    "The desktop has not reported its clipboard. Copy or clear it, then retry"
                        .into(),
                );
            }
            let message = bounded(
                async {
                    self.signals
                        .next()
                        .await
                        .ok_or("Clipboard portal session ended")?
                        .map_err(err)
                },
                canceled,
                remaining,
            )
            .await
            .map_err(|error| {
                if canceled() {
                    error
                } else {
                    "The desktop has not reported its clipboard. Copy or clear it, then retry"
                        .into()
                }
            })?;
            self.handle(proxy, path, message).await?;
        }
        let revision = self.revision;
        if self.owned {
            return Ok(Snapshot {
                revision,
                data: self.contents.clone(),
            });
        }
        let formats = self
            .formats
            .clone()
            .ok_or("Clipboard format list unavailable")?;
        if formats.iter().any(|mime| mime == FILE_TRANSFER) {
            return Err("The clipboard contains an active file transfer".into());
        }
        if formats.len() > MAX_FORMATS
            || formats.iter().any(|mime| {
                mime.is_empty() || mime.len() > 255 || mime.chars().any(char::is_control)
            })
        {
            return Err("The clipboard advertises unsupported formats".into());
        }
        let mut data = Contents::new();
        let mut remaining = MAX_BYTES;
        for mime in formats {
            if data.contains_key(&mime) {
                continue;
            }
            if canceled() {
                return Err("Paste canceled".into());
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Err("Timed out while preserving the previous clipboard".into());
            }
            let fd: zbus::zvariant::OwnedFd = bounded(
                async {
                    proxy
                        .call("SelectionRead", &(path, mime.as_str()))
                        .await
                        .map_err(err)
                },
                canceled,
                left,
            )
            .await?;
            let bytes = bounded(
                read_fd(fd, remaining),
                canceled,
                deadline.saturating_duration_since(Instant::now()),
            )
            .await?;
            remaining -= bytes.len();
            data.insert(mime, bytes);
            self.drain(proxy, path).await?;
            if self.revision != revision {
                return Err("The clipboard changed while preserving it".into());
            }
        }
        Ok(Snapshot { revision, data })
    }
    async fn set_selection(
        &mut self,
        proxy: &Proxy<'_>,
        path: &OwnedObjectPath,
        data: Contents,
    ) -> Result<()> {
        let revision = self.revision;
        let types: Vec<_> = data.keys().cloned().collect();
        let empty = types.is_empty();
        let previous_owned = self.owned;
        let previous = std::mem::replace(&mut self.contents, data);
        let result = bounded(
            async {
                proxy
                    .call::<_, _, ()>(
                        "SetSelection",
                        &(path, Options::from([("mime_types", Value::from(types))])),
                    )
                    .await
                    .map_err(err)
            },
            &|| false,
            PORTAL_CALL_TIMEOUT,
        )
        .await;
        if result.is_ok() {
            self.owned = !empty;
        }
        self.drain(proxy, path).await?;
        if result.is_err() && self.revision == revision && self.owned == previous_owned {
            self.contents = previous;
        }
        result?;
        // Clearing an originally empty clipboard may itself produce an external-owner notification.
        if self.revision != revision && !empty {
            return Err("The clipboard changed during text delivery".into());
        }
        Ok(())
    }
    async fn wait_transfer(
        &mut self,
        proxy: &Proxy<'_>,
        path: &OwnedObjectPath,
        revision: u64,
        baseline: u64,
        canceled: &dyn Fn() -> bool,
    ) -> Result<()> {
        let deadline = Instant::now() + TRANSFER_TIMEOUT;
        loop {
            self.drain(proxy, path).await?;
            if !self.owned || self.revision != revision {
                return Err("The clipboard owner changed during paste".into());
            }
            if canceled() {
                return Err("Paste canceled".into());
            }
            if self.transferred != baseline {
                break;
            }
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return Err("Timed out waiting for the destination to read the paste".into());
            }
            let message = bounded(
                async {
                    self.signals
                        .next()
                        .await
                        .ok_or("Clipboard portal session ended")?
                        .map_err(err)
                },
                canceled,
                remaining,
            )
            .await
            .map_err(|error| {
                if canceled() {
                    error
                } else {
                    "Timed out waiting for the destination to read the paste".into()
                }
            })?;
            self.handle(proxy, path, message).await?;
        }
        let until = Instant::now() + SETTLE;
        while Instant::now() < until {
            self.drain(proxy, path).await?;
            if !self.owned || self.revision != revision {
                return Err("The clipboard owner changed during paste".into());
            }
            if canceled() {
                return Err("Paste canceled".into());
            }
            async_io::Timer::after(Duration::from_millis(20)).await;
        }
        Ok(())
    }
    pub async fn paste(
        &mut self,
        session: &Session,
        text: &str,
        keys: &[u32],
        enter: bool,
        canceled: &dyn Fn() -> bool,
    ) -> Result<String> {
        let path = session.path();
        let proxy = Self::proxy(session.bus(), canceled).await?;
        let snapshot = self.snapshot(&proxy, path, canceled).await?;
        self.drain(&proxy, path).await?;
        if self.revision != snapshot.revision {
            return Err("The clipboard changed before the text could be pasted".into());
        }
        if canceled() {
            return Err("Paste canceled".into());
        }
        let revision = snapshot.revision;
        let baseline = self.transferred;
        let data = TEXT_FORMATS
            .into_iter()
            .map(|mime| (mime.to_owned(), text.as_bytes().to_vec()))
            .collect();
        let installed = self.set_selection(&proxy, path, data).await;
        let delivery = async {
            installed?;
            if !self.owned || self.revision != revision {
                return Err("The clipboard changed before the paste shortcut".into());
            }
            if canceled() {
                return Err("Paste canceled".into());
            }
            let events = keys
                .iter()
                .map(|key| Edge::Key(*key, true))
                .chain(keys.iter().rev().map(|key| Edge::Key(*key, false)))
                .collect::<Vec<_>>();
            session.deliver_async(&events, canceled).await?;
            self.wait_transfer(&proxy, path, revision, baseline, canceled)
                .await
        }
        .await;
        // Restoration is attempted on cancellation, error and timeout as well as success.
        // Another owner is authoritative once it has replaced our temporary selection.
        self.drain(&proxy, path).await?;
        let restored = self.owned && self.revision == revision;
        if restored {
            self.set_selection(&proxy, path, snapshot.data).await?;
        }
        delivery?;
        if !restored {
            return Err("The clipboard changed during paste".into());
        }
        if enter && !canceled() {
            session
                .deliver_async(
                    &[Edge::Key(0xff0d, true), Edge::Key(0xff0d, false)],
                    canceled,
                )
                .await?;
        }
        Ok("Text pasted; clipboard restored".into())
    }
}
fn nonblocking(fd: zbus::zvariant::OwnedFd) -> Result<File> {
    let fd = OwnedFd::from(fd);
    let file = File::from(fd);
    // The portal supplies the pipe or file descriptor. Nonblocking I/O keeps transfer deadlines bounded.
    let descriptor = file.as_raw_fd();
    let flags = unsafe { libc::fcntl(descriptor, libc::F_GETFL) };
    if flags < 0 || unsafe { libc::fcntl(descriptor, libc::F_SETFL, flags | libc::O_NONBLOCK) } < 0
    {
        return Err(std::io::Error::last_os_error().to_string());
    }
    Ok(file)
}
async fn read_fd(fd: zbus::zvariant::OwnedFd, limit: usize) -> Result<Vec<u8>> {
    let mut file = nonblocking(fd)?;
    let mut data = Vec::new();
    let mut buffer = [0; 65536];
    loop {
        let length = buffer.len().min(limit.saturating_sub(data.len()) + 1);
        match file.read(&mut buffer[..length]) {
            Ok(0) => return Ok(data),
            Ok(count) => {
                if data.len() + count > limit {
                    return Err("The previous clipboard selection is too large to preserve".into());
                }
                data.extend_from_slice(&buffer[..count]);
            }
            Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                async_io::Timer::after(Duration::from_millis(5)).await;
            }
            Err(error) if error.kind() == std::io::ErrorKind::Interrupted => {}
            Err(error) => return Err(err(error)),
        }
    }
}
async fn write_fd(fd: zbus::zvariant::OwnedFd, data: &[u8]) -> Result<()> {
    bounded(
        async {
            let mut file = nonblocking(fd)?;
            let mut offset = 0;
            while offset < data.len() {
                match file.write(&data[offset..]) {
                    Ok(0) => return Err("Clipboard destination closed".into()),
                    Ok(count) => offset += count,
                    Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                        async_io::Timer::after(Duration::from_millis(5)).await;
                    }
                    Err(error) if error.kind() == std::io::ErrorKind::Interrupted => {}
                    Err(error) => return Err(err(error)),
                }
            }
            Ok(())
        },
        &|| false,
        TRANSFER_TIMEOUT,
    )
    .await
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{os::unix::net::UnixStream, thread};
    #[test]
    fn descriptor_reader_limits_total_bytes_and_closes_on_timeout() {
        let (mut writer, reader) = UnixStream::pair().unwrap();
        writer.write_all(b"12345").unwrap();
        drop(writer);
        let fd = zbus::zvariant::OwnedFd::from(OwnedFd::from(reader));
        assert!(
            future::block_on(read_fd(fd, 4))
                .unwrap_err()
                .contains("too large")
        );
        let (writer, reader) = UnixStream::pair().unwrap();
        let fd = zbus::zvariant::OwnedFd::from(OwnedFd::from(reader));
        let result = future::block_on(bounded(
            read_fd(fd, 32),
            &|| false,
            Duration::from_millis(30),
        ));
        assert!(result.is_err());
        drop(writer);
        let (mut writer, reader) = UnixStream::pair().unwrap();
        let fd = zbus::zvariant::OwnedFd::from(OwnedFd::from(reader));
        let work = thread::spawn(move || {
            writer.write_all(b"ok").unwrap();
        });
        assert_eq!(future::block_on(read_fd(fd, 2)).unwrap(), b"ok");
        work.join().unwrap();
    }
}
