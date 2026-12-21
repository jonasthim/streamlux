//! RemoteDesktop portal consent and ordered keyboard/pointer delivery.
use super::{Edge, PORTAL_CALL_TIMEOUT, Result, portal_clipboard::Clipboard};
use futures_lite::{StreamExt, future};
use std::{collections::HashMap, future::Future, time::Duration};
use zbus::{
    Connection, MatchRule, MessageStream, Proxy,
    message::Type,
    zvariant::{OwnedObjectPath, OwnedValue, Value},
};

pub(super) const DEST: &str = "org.freedesktop.portal.Desktop";
pub(super) const DESKTOP: &str = "/org/freedesktop/portal/desktop";
const REMOTE: &str = "org.freedesktop.portal.RemoteDesktop";
const REQUEST: &str = "org.freedesktop.portal.Request";
const SESSION: &str = "org.freedesktop.portal.Session";
pub(super) type Options<'a> = HashMap<&'a str, Value<'a>>;
type Response = (u32, HashMap<String, OwnedValue>);
pub(super) fn err(error: impl std::fmt::Display) -> String {
    error.to_string()
}
pub(super) async fn bounded<T>(
    work: impl Future<Output = Result<T>>,
    canceled: &dyn Fn() -> bool,
    timeout: Duration,
) -> Result<T> {
    if canceled() {
        return Err("Desktop input canceled".into());
    }
    future::race(
        work,
        future::race(
            async {
                while !canceled() {
                    async_io::Timer::after(Duration::from_millis(20)).await;
                }
                Err("Desktop input canceled".into())
            },
            async {
                async_io::Timer::after(timeout).await;
                Err("Desktop input request timed out".into())
            },
        ),
    )
    .await
}
async fn close(proxy: &Proxy<'_>) {
    let _ = bounded(
        async { proxy.call::<_, _, ()>("Close", &()).await.map_err(err) },
        &|| false,
        Duration::from_millis(750),
    )
    .await;
}
enum Operation<'a> {
    Create(&'a str),
    Select(&'a OwnedObjectPath, u32),
    Start(&'a OwnedObjectPath),
}
impl Operation<'_> {
    async fn call(self, remote: &Proxy<'_>, token: &str) -> Result<OwnedObjectPath> {
        let mut options = Options::from([("handle_token", Value::from(token))]);
        match self {
            Self::Create(session) => {
                options.insert("session_handle_token", Value::from(session));
                remote.call("CreateSession", &(options,)).await.map_err(err)
            }
            Self::Select(session, devices) => {
                options.insert("types", Value::from(devices));
                options.insert("persist_mode", Value::from(0u32));
                remote
                    .call("SelectDevices", &(session, options))
                    .await
                    .map_err(err)
            }
            Self::Start(session) => remote
                .call("Start", &(session, "", options))
                .await
                .map_err(err),
        }
    }
}
async fn request(
    bus: &Connection,
    remote: &Proxy<'_>,
    operation: Operation<'_>,
    canceled: &dyn Fn() -> bool,
) -> Result<HashMap<String, OwnedValue>> {
    let token = format!("streamlux_{}", uuid::Uuid::new_v4().simple());
    let sender = bus
        .unique_name()
        .ok_or("Missing portal bus identity")?
        .as_str()
        .trim_start_matches(':')
        .replace('.', "_");
    let path = format!("{DESKTOP}/request/{sender}/{token}");
    let proxy = bounded(
        async {
            Proxy::new(bus, DEST, path.as_str(), REQUEST)
                .await
                .map_err(err)
        },
        canceled,
        PORTAL_CALL_TIMEOUT,
    )
    .await?;
    let mut signals = bounded(
        async { proxy.receive_signal("Response").await.map_err(err) },
        canceled,
        PORTAL_CALL_TIMEOUT,
    )
    .await?;
    let consent = matches!(operation, Operation::Start(_));
    let result = async {
        let actual = bounded(
            operation.call(remote, &token),
            canceled,
            PORTAL_CALL_TIMEOUT,
        )
        .await?;
        if actual.as_str() != path {
            return Err("RemoteDesktop returned an unexpected request path".into());
        }
        let response: Response = bounded(
            async {
                signals
                    .next()
                    .await
                    .ok_or("Portal request ended without a response")?
                    .body()
                    .deserialize()
                    .map_err(err)
            },
            canceled,
            if consent {
                Duration::from_secs(60)
            } else {
                PORTAL_CALL_TIMEOUT
            },
        )
        .await?;
        match response.0 {
            0 => Ok(response.1),
            1 => Err("Desktop input permission canceled".into()),
            _ => Err("Desktop input permission denied".into()),
        }
    }
    .await;
    if result.is_err() {
        close(&proxy).await;
    }
    result
}
pub(super) struct Session {
    bus: Connection,
    path: OwnedObjectPath,
    devices: u32,
    clipboard: Option<Clipboard>,
    closed: Option<MessageStream>,
}
impl Session {
    pub async fn open(required: u32, clipboard: bool, canceled: &dyn Fn() -> bool) -> Result<Self> {
        let bus = bounded(
            async { Connection::session().await.map_err(err) },
            canceled,
            PORTAL_CALL_TIMEOUT,
        )
        .await?;
        let remote = bounded(
            async { Proxy::new(&bus, DEST, DESKTOP, REMOTE).await.map_err(err) },
            canceled,
            PORTAL_CALL_TIMEOUT,
        )
        .await?;
        let available: u32 = bounded(
            async {
                remote
                    .get_property("AvailableDeviceTypes")
                    .await
                    .map_err(err)
            },
            canceled,
            PORTAL_CALL_TIMEOUT,
        )
        .await?;
        if available & required != required {
            return Err("The desktop portal does not support this input device".into());
        }
        let token = format!("streamlux_session_{}", uuid::Uuid::new_v4().simple());
        let mut response = request(&bus, &remote, Operation::Create(&token), canceled).await?;
        let sender = bus
            .unique_name()
            .ok_or("Missing portal bus identity")?
            .as_str()
            .trim_start_matches(':')
            .replace('.', "_");
        let expected = format!("{DESKTOP}/session/{sender}/{token}");
        let handle = response
            .remove("session_handle")
            .ok_or("Portal returned no session")?;
        let actual = String::try_from(handle.try_clone().map_err(err)?)
            .ok()
            .or_else(|| {
                OwnedObjectPath::try_from(handle)
                    .ok()
                    .map(|path| path.to_string())
            })
            .ok_or("Invalid portal session handle")?;
        if actual != expected {
            return Err("RemoteDesktop returned an unexpected session path".into());
        }
        let path = OwnedObjectPath::try_from(actual).map_err(err)?;
        let mut session = Self {
            bus: bus.clone(),
            path,
            devices: 0,
            clipboard: None,
            closed: None,
        };
        let rule = MatchRule::builder()
            .msg_type(Type::Signal)
            .sender(DEST)
            .map_err(err)?
            .interface(SESSION)
            .map_err(err)?
            .member("Closed")
            .map_err(err)?
            .path(session.path.as_str())
            .map_err(err)?
            .build();
        session.closed = Some(
            bounded(
                async {
                    MessageStream::for_match_rule(rule, &bus, Some(4))
                        .await
                        .map_err(err)
                },
                canceled,
                PORTAL_CALL_TIMEOUT,
            )
            .await?,
        );
        // Request only keyboard and pointer access; no screen capture is requested.
        request(
            &bus,
            &remote,
            Operation::Select(&session.path, available & 3),
            canceled,
        )
        .await?;
        if clipboard {
            session.clipboard = Some(Clipboard::request(&bus, &session.path, canceled).await?);
        }
        let mut started = request(&bus, &remote, Operation::Start(&session.path), canceled).await?;
        if clipboard
            && started
                .remove("clipboard_enabled")
                .and_then(|value| bool::try_from(value).ok())
                != Some(true)
        {
            return Err("The desktop did not grant clipboard access".into());
        }
        session.devices = u32::try_from(
            started
                .remove("devices")
                .ok_or("Portal did not grant input devices")?,
        )
        .map_err(err)?;
        if !session.supports(required) {
            return Err("The requested input device was not granted".into());
        }
        Ok(session)
    }
    pub fn supports(&self, devices: u32) -> bool {
        self.devices & devices == devices
    }
    pub(super) fn path(&self) -> &OwnedObjectPath {
        &self.path
    }
    pub(super) fn bus(&self) -> &Connection {
        &self.bus
    }
    pub fn poll(&mut self) -> Result<()> {
        future::block_on(async {
            if let Some(closed) = self.closed.as_mut()
                && future::poll_once(closed.next()).await.is_some()
            {
                return Err("Desktop input session closed".into());
            }
            if let Some(clipboard) = self.clipboard.as_mut() {
                clipboard.poll(&self.bus, &self.path).await?;
            }
            Ok(())
        })
    }
    pub fn paste(
        &mut self,
        text: &str,
        keys: &[u32],
        enter: bool,
        canceled: &dyn Fn() -> bool,
    ) -> Result<String> {
        let mut clipboard = self
            .clipboard
            .take()
            .ok_or("Clipboard access was not granted")?;
        let result = future::block_on(clipboard.paste(self, text, keys, enter, canceled));
        self.clipboard = Some(clipboard);
        result
    }
    pub fn deliver(&self, events: &[Edge], canceled: &dyn Fn() -> bool) -> Result<()> {
        future::block_on(self.deliver_async(events, canceled))
    }
    pub(super) async fn deliver_async(
        &self,
        events: &[Edge],
        canceled: &dyn Fn() -> bool,
    ) -> Result<()> {
        let proxy = bounded(
            async {
                Proxy::new(&self.bus, DEST, DESKTOP, REMOTE)
                    .await
                    .map_err(err)
            },
            canceled,
            PORTAL_CALL_TIMEOUT,
        )
        .await?;
        let mut held = Vec::new();
        let result = async {
            for event in events {
                match *event {
                    Edge::Key(key, down) => {
                        if !self.supports(1) {
                            return Err("Keyboard input permission was not granted".into());
                        }
                        if down && !held.contains(&key) {
                            held.push(key);
                        }
                        self.key(&proxy, key, down, canceled).await?;
                        if !down {
                            held.retain(|held| *held != key);
                        }
                    }
                    Edge::Scroll(axis, steps) => {
                        if !self.supports(2) {
                            return Err("Pointer input permission was not granted".into());
                        }
                        bounded(
                            async {
                                proxy
                                    .call::<_, _, ()>(
                                        "NotifyPointerAxisDiscrete",
                                        &(&self.path, Options::new(), axis, steps),
                                    )
                                    .await
                                    .map_err(err)
                            },
                            canceled,
                            PORTAL_CALL_TIMEOUT,
                        )
                        .await?;
                    }
                }
            }
            Ok(())
        }
        .await;
        let _ = bounded(
            async {
                for key in held.into_iter().rev() {
                    let _ = self.key(&proxy, key, false, &|| false).await;
                }
                Ok(())
            },
            &|| false,
            Duration::from_secs(2),
        )
        .await;
        result
    }
    async fn key(
        &self,
        proxy: &Proxy<'_>,
        key: u32,
        down: bool,
        canceled: &dyn Fn() -> bool,
    ) -> Result<()> {
        bounded(
            async {
                proxy
                    .call::<_, _, ()>(
                        "NotifyKeyboardKeysym",
                        &(&self.path, Options::new(), key as i32, u32::from(down)),
                    )
                    .await
                    .map_err(err)
            },
            canceled,
            PORTAL_CALL_TIMEOUT,
        )
        .await
    }
}
impl Drop for Session {
    fn drop(&mut self) {
        futures_lite::future::block_on(async {
            let result = bounded(
                async {
                    Proxy::new(&self.bus, DEST, self.path.as_str(), SESSION)
                        .await
                        .map_err(err)
                },
                &|| false,
                Duration::from_millis(750),
            )
            .await;
            if let Ok(proxy) = result {
                close(&proxy).await;
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    };
    use std::{
        collections::BTreeMap,
        io::{Read, Write},
        os::{fd::OwnedFd, unix::net::UnixStream},
        thread::{self, JoinHandle},
    };
    use zbus::{fdo, message::Header};
    const CLIPBOARD: &str = "org.freedesktop.portal.Clipboard";
    const INITIAL: [&str; 2] = ["text/plain;charset=utf-8", "text/html"];
    const PLAIN: &[u8] = b"original text";
    const HTML: &[u8] = b"<b>original</b>";
    #[derive(Default)]
    struct State {
        events: Mutex<Vec<Edge>>,
        closed: AtomicUsize,
        fail: AtomicBool,
        created: AtomicUsize,
        clipboard_requested: AtomicBool,
        clipboard_sets: AtomicUsize,
        external_after_install: AtomicBool,
        initial_formats: Mutex<Option<Vec<String>>>,
        offered: Mutex<Vec<String>>,
        readers: Mutex<BTreeMap<u32, JoinHandle<Vec<u8>>>>,
        transfers: Mutex<BTreeMap<u32, Vec<u8>>>,
    }
    struct FakeClipboard(Arc<State>);
    struct FakePortal(Arc<State>);
    struct FakeSession(Arc<State>);
    #[zbus::interface(name = "org.freedesktop.portal.Session")]
    impl FakeSession {
        fn close(&self) {
            self.0.closed.fetch_add(1, Ordering::Relaxed);
        }
    }
    fn error(error: impl std::fmt::Display) -> fdo::Error {
        fdo::Error::Failed(error.to_string())
    }
    fn sender(header: &Header<'_>) -> fdo::Result<String> {
        Ok(header
            .sender()
            .ok_or_else(|| error("Missing sender"))?
            .as_str()
            .trim_start_matches(':')
            .replace('.', "_"))
    }
    async fn respond(
        connection: &Connection,
        header: &Header<'_>,
        mut options: HashMap<String, OwnedValue>,
        values: HashMap<String, OwnedValue>,
    ) -> fdo::Result<OwnedObjectPath> {
        let token = String::try_from(
            options
                .remove("handle_token")
                .ok_or_else(|| error("Missing token"))?,
        )
        .map_err(error)?;
        let path =
            OwnedObjectPath::try_from(format!("{DESKTOP}/request/{}/{token}", sender(header)?))
                .map_err(error)?;
        connection
            .emit_signal(
                None::<&str>,
                path.as_str(),
                REQUEST,
                "Response",
                &(0u32, values),
            )
            .await
            .map_err(error)?;
        Ok(path)
    }
    async fn emit_owner(
        connection: &Connection,
        session: &OwnedObjectPath,
        owned: bool,
        types: Vec<String>,
    ) -> fdo::Result<()> {
        let values = HashMap::from([
            ("session_is_owner", OwnedValue::from(owned)),
            (
                "mime_types",
                OwnedValue::try_from(Value::from(types)).map_err(error)?,
            ),
        ]);
        connection
            .emit_signal(
                None::<&str>,
                DESKTOP,
                CLIPBOARD,
                "SelectionOwnerChanged",
                &(session, values),
            )
            .await
            .map_err(error)
    }
    async fn emit_transfer(
        connection: &Connection,
        session: &OwnedObjectPath,
        mime: &str,
        serial: u32,
    ) -> fdo::Result<()> {
        connection
            .emit_signal(
                None::<&str>,
                DESKTOP,
                CLIPBOARD,
                "SelectionTransfer",
                &(session, mime, serial),
            )
            .await
            .map_err(error)
    }
    #[zbus::interface(name = "org.freedesktop.portal.Clipboard")]
    impl FakeClipboard {
        fn request_clipboard(
            &self,
            _session: OwnedObjectPath,
            _options: HashMap<String, OwnedValue>,
        ) {
            self.0.clipboard_requested.store(true, Ordering::Release);
        }
        async fn set_selection(
            &self,
            session: OwnedObjectPath,
            mut options: HashMap<String, OwnedValue>,
            #[zbus(connection)] connection: &Connection,
        ) -> fdo::Result<()> {
            let types = Vec::<String>::try_from(
                options
                    .remove("mime_types")
                    .ok_or_else(|| error("Missing formats"))?,
            )
            .map_err(error)?;
            *self.0.offered.lock().unwrap() = types.clone();
            let count = self.0.clipboard_sets.fetch_add(1, Ordering::AcqRel) + 1;
            emit_owner(connection, &session, !types.is_empty(), types).await?;
            if count == 1 && self.0.external_after_install.load(Ordering::Acquire) {
                emit_owner(connection, &session, false, vec!["text/plain".into()]).await?;
            }
            // Read the restored data through the same FD transfer protocol.
            if count == 2 {
                emit_transfer(connection, &session, INITIAL[0], 2).await?;
                emit_transfer(connection, &session, INITIAL[1], 3).await?;
            }
            Ok(())
        }
        fn selection_read(
            &self,
            _session: OwnedObjectPath,
            mime: String,
        ) -> fdo::Result<zbus::zvariant::OwnedFd> {
            let bytes = match mime.as_str() {
                "text/plain;charset=utf-8" => PLAIN,
                "text/html" => HTML,
                _ => return Err(error("Unexpected MIME type")),
            };
            let (mut writer, reader) = UnixStream::pair().map_err(error)?;
            thread::spawn(move || {
                writer.write_all(bytes).unwrap();
            });
            Ok(zbus::zvariant::OwnedFd::from(OwnedFd::from(reader)))
        }
        fn selection_write(
            &self,
            _session: OwnedObjectPath,
            serial: u32,
        ) -> fdo::Result<zbus::zvariant::OwnedFd> {
            let (mut reader, writer) = UnixStream::pair().map_err(error)?;
            let thread = thread::spawn(move || {
                let mut bytes = Vec::new();
                reader.read_to_end(&mut bytes).unwrap();
                bytes
            });
            self.0.readers.lock().unwrap().insert(serial, thread);
            Ok(zbus::zvariant::OwnedFd::from(OwnedFd::from(writer)))
        }
        fn selection_write_done(&self, _session: OwnedObjectPath, serial: u32, success: bool) {
            if let Some(thread) = self.0.readers.lock().unwrap().remove(&serial) {
                let bytes = thread.join().unwrap();
                if success {
                    self.0.transfers.lock().unwrap().insert(serial, bytes);
                }
            }
        }
    }
    #[zbus::interface(name = "org.freedesktop.portal.RemoteDesktop")]
    impl FakePortal {
        #[zbus(property)]
        fn available_device_types(&self) -> u32 {
            3
        }
        async fn create_session(
            &self,
            options: HashMap<String, OwnedValue>,
            #[zbus(header)] header: Header<'_>,
            #[zbus(connection)] connection: &Connection,
        ) -> fdo::Result<OwnedObjectPath> {
            let token = String::try_from(
                options
                    .get("session_handle_token")
                    .ok_or_else(|| error("Missing session token"))?
                    .try_clone()
                    .map_err(error)?,
            )
            .map_err(error)?;
            let path = format!("{DESKTOP}/session/{}/{token}", sender(&header)?);
            connection
                .object_server()
                .at(path.as_str(), FakeSession(Arc::clone(&self.0)))
                .await
                .map_err(error)?;
            self.0.created.fetch_add(1, Ordering::Relaxed);
            let values = HashMap::from([(
                "session_handle".into(),
                OwnedValue::try_from(Value::from(path)).map_err(error)?,
            )]);
            respond(connection, &header, options, values).await
        }
        async fn select_devices(
            &self,
            _session: OwnedObjectPath,
            options: HashMap<String, OwnedValue>,
            #[zbus(header)] header: Header<'_>,
            #[zbus(connection)] connection: &Connection,
        ) -> fdo::Result<OwnedObjectPath> {
            assert_eq!(u32::try_from(options.get("types").unwrap()).unwrap(), 3);
            assert_eq!(
                u32::try_from(options.get("persist_mode").unwrap()).unwrap(),
                0
            );
            respond(connection, &header, options, HashMap::new()).await
        }
        async fn start(
            &self,
            session: OwnedObjectPath,
            _parent: String,
            options: HashMap<String, OwnedValue>,
            #[zbus(header)] header: Header<'_>,
            #[zbus(connection)] connection: &Connection,
        ) -> fdo::Result<OwnedObjectPath> {
            let clipboard = self.0.clipboard_requested.load(Ordering::Acquire);
            if clipboard {
                let formats = self
                    .0
                    .initial_formats
                    .lock()
                    .unwrap()
                    .clone()
                    .unwrap_or_else(|| INITIAL.iter().map(|mime| (*mime).to_owned()).collect());
                emit_owner(connection, &session, false, formats).await?;
            }
            respond(
                connection,
                &header,
                options,
                HashMap::from([
                    ("devices".into(), OwnedValue::from(3u32)),
                    ("clipboard_enabled".into(), OwnedValue::from(clipboard)),
                ]),
            )
            .await
        }
        async fn notify_keyboard_keysym(
            &self,
            session: OwnedObjectPath,
            _options: HashMap<String, OwnedValue>,
            key: i32,
            state: u32,
            #[zbus(connection)] connection: &Connection,
        ) -> fdo::Result<()> {
            self.0
                .events
                .lock()
                .unwrap()
                .push(Edge::Key(key as u32, state == 1));
            if key == 0x61 && state == 1 && self.0.fail.load(Ordering::Acquire) {
                return Err(error("fixture keyboard failure"));
            }
            if key == 0x76 && state == 1 && self.0.clipboard_requested.load(Ordering::Acquire) {
                emit_transfer(connection, &session, INITIAL[0], 1).await?;
            }
            Ok(())
        }
        fn notify_pointer_axis_discrete(
            &self,
            _session: OwnedObjectPath,
            _options: HashMap<String, OwnedValue>,
            axis: u32,
            steps: i32,
        ) {
            self.0
                .events
                .lock()
                .unwrap()
                .push(Edge::Scroll(axis, steps));
        }
    }
    #[test]
    #[ignore = "requires private session D-Bus, never run against the user's live portal"]
    fn private_wayland_portal_grants_routes_and_releases_keys_after_failure() {
        let state = Arc::new(State::default());
        let _service = zbus::blocking::connection::Builder::session()
            .unwrap()
            .name(DEST)
            .unwrap()
            .serve_at(DESKTOP, FakePortal(Arc::clone(&state)))
            .unwrap()
            .build()
            .unwrap();
        let session = future::block_on(Session::open(1, false, &|| false)).unwrap();
        assert!(session.supports(3));
        let events = vec![
            Edge::Key(0xffe3, true),
            Edge::Key(0x61, true),
            Edge::Key(0x61, false),
            Edge::Key(0xffe3, false),
            Edge::Scroll(1, -2),
        ];
        session.deliver(&events, &|| false).unwrap();
        assert_eq!(*state.events.lock().unwrap(), events);
        state.events.lock().unwrap().clear();
        state.fail.store(true, Ordering::Release);
        assert!(session.deliver(&events, &|| false).is_err());
        assert_eq!(
            *state.events.lock().unwrap(),
            vec![
                Edge::Key(0xffe3, true),
                Edge::Key(0x61, true),
                Edge::Key(0x61, false),
                Edge::Key(0xffe3, false)
            ]
        );
        drop(session);
        assert_eq!(state.closed.load(Ordering::Relaxed), 1);
        assert_eq!(state.created.load(Ordering::Relaxed), 1);
    }
    fn clipboard_service(state: &Arc<State>) -> zbus::blocking::Connection {
        zbus::blocking::connection::Builder::session()
            .unwrap()
            .name(DEST)
            .unwrap()
            .serve_at(DESKTOP, FakePortal(Arc::clone(state)))
            .unwrap()
            .serve_at(DESKTOP, FakeClipboard(Arc::clone(state)))
            .unwrap()
            .build()
            .unwrap()
    }
    #[test]
    #[ignore = "requires private session D-Bus"]
    fn private_wayland_clipboard_restores_original_mime_formats() {
        let state = Arc::new(State::default());
        let _service = clipboard_service(&state);
        let mut session = future::block_on(Session::open(1, true, &|| false)).unwrap();
        assert!(session.clipboard.is_some());
        session
            .paste("Hej åäö 🦀", &[0xffe3, 0x76], true, &|| false)
            .unwrap();
        for _ in 0..20 {
            session.poll().unwrap();
            if state.transfers.lock().unwrap().len() == 3 {
                break;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        let transfers = state.transfers.lock().unwrap();
        assert_eq!(
            transfers.get(&1).map(Vec::as_slice),
            Some("Hej åäö 🦀".as_bytes())
        );
        assert_eq!(transfers.get(&2).map(Vec::as_slice), Some(PLAIN));
        assert_eq!(transfers.get(&3).map(Vec::as_slice), Some(HTML));
        drop(transfers);
        assert_eq!(state.clipboard_sets.load(Ordering::Acquire), 2);
        assert_eq!(
            *state.events.lock().unwrap(),
            vec![
                Edge::Key(0xffe3, true),
                Edge::Key(0x76, true),
                Edge::Key(0x76, false),
                Edge::Key(0xffe3, false),
                Edge::Key(0xff0d, true),
                Edge::Key(0xff0d, false)
            ]
        );
    }
    #[test]
    #[ignore = "requires private session D-Bus"]
    fn private_wayland_clipboard_cancellation_restores_and_owner_change_prevents_paste() {
        {
            let state = Arc::new(State::default());
            let _service = clipboard_service(&state);
            let mut session = future::block_on(Session::open(1, true, &|| false)).unwrap();
            assert!(
                session
                    .paste("cancel", &[0xffe3, 0x76], false, &|| state
                        .clipboard_sets
                        .load(Ordering::Acquire)
                        == 1)
                    .is_err()
            );
            assert_eq!(state.clipboard_sets.load(Ordering::Acquire), 2);
            assert!(state.events.lock().unwrap().is_empty());
        }
        {
            let state = Arc::new(State::default());
            state.external_after_install.store(true, Ordering::Release);
            let _service = clipboard_service(&state);
            let mut session = future::block_on(Session::open(1, true, &|| false)).unwrap();
            assert!(
                session
                    .paste("race", &[0xffe3, 0x76], false, &|| false)
                    .is_err()
            );
            assert_eq!(state.clipboard_sets.load(Ordering::Acquire), 1);
            assert!(state.events.lock().unwrap().is_empty());
        }
    }
    #[test]
    #[ignore = "requires private session D-Bus"]
    fn private_wayland_clipboard_refuses_file_transfer_and_observes_session_close() {
        let state = Arc::new(State::default());
        *state.initial_formats.lock().unwrap() =
            Some(vec!["application/vnd.portal.filetransfer".into()]);
        let service = clipboard_service(&state);
        let mut session = future::block_on(Session::open(1, true, &|| false)).unwrap();
        assert!(
            session
                .paste("file transfer", &[0xffe3, 0x76], false, &|| false)
                .unwrap_err()
                .contains("file transfer")
        );
        assert_eq!(state.clipboard_sets.load(Ordering::Acquire), 0);
        assert!(state.events.lock().unwrap().is_empty());
        service
            .emit_signal(
                None::<&str>,
                session.path.as_str(),
                SESSION,
                "Closed",
                &(HashMap::<String, OwnedValue>::new(),),
            )
            .unwrap();
        let limit = std::time::Instant::now() + Duration::from_secs(2);
        let mut closed = false;
        while std::time::Instant::now() < limit {
            if session.poll().is_err() {
                closed = true;
                break;
            }
            std::thread::sleep(Duration::from_millis(5));
        }
        assert!(closed);
    }
}
