//! RemoteDesktop portal consent and ordered keyboard/pointer delivery.
use super::{Edge, PORTAL_CALL_TIMEOUT, Result};
use futures_lite::{StreamExt, future};
use std::{collections::HashMap, future::Future, time::Duration};
use zbus::{
    Connection, Proxy,
    zvariant::{OwnedObjectPath, OwnedValue, Value},
};

const DEST: &str = "org.freedesktop.portal.Desktop";
const DESKTOP: &str = "/org/freedesktop/portal/desktop";
const REMOTE: &str = "org.freedesktop.portal.RemoteDesktop";
const REQUEST: &str = "org.freedesktop.portal.Request";
const SESSION: &str = "org.freedesktop.portal.Session";
type Options<'a> = HashMap<&'a str, Value<'a>>;
type Response = (u32, HashMap<String, OwnedValue>);
fn err(error: impl std::fmt::Display) -> String {
    error.to_string()
}
async fn bounded<T>(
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
}
impl Session {
    pub async fn open(required: u32, canceled: &dyn Fn() -> bool) -> Result<Self> {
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
        };
        // Request only keyboard and pointer access; no screen capture is requested.
        request(
            &bus,
            &remote,
            Operation::Select(&session.path, available & 3),
            canceled,
        )
        .await?;
        let mut started = request(&bus, &remote, Operation::Start(&session.path), canceled).await?;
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
    pub fn deliver(&self, events: &[Edge], canceled: &dyn Fn() -> bool) -> Result<()> {
        futures_lite::future::block_on(async {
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
        })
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
    use zbus::{fdo, message::Header};
    #[derive(Default)]
    struct State {
        events: Mutex<Vec<Edge>>,
        closed: AtomicUsize,
        fail: AtomicBool,
        created: AtomicUsize,
    }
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
            _session: OwnedObjectPath,
            _parent: String,
            options: HashMap<String, OwnedValue>,
            #[zbus(header)] header: Header<'_>,
            #[zbus(connection)] connection: &Connection,
        ) -> fdo::Result<OwnedObjectPath> {
            respond(
                connection,
                &header,
                options,
                HashMap::from([("devices".into(), OwnedValue::from(3u32))]),
            )
            .await
        }
        fn notify_keyboard_keysym(
            &self,
            _session: OwnedObjectPath,
            _options: HashMap<String, OwnedValue>,
            key: i32,
            state: u32,
        ) -> fdo::Result<()> {
            self.0
                .events
                .lock()
                .unwrap()
                .push(Edge::Key(key as u32, state == 1));
            if key == 0x61 && state == 1 && self.0.fail.load(Ordering::Acquire) {
                return Err(error("fixture keyboard failure"));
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
        let session = future::block_on(Session::open(1, &|| false)).unwrap();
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
}
