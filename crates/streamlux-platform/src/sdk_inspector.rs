//! A short-lived loopback HTTP and WebSocket endpoint for a plugin's browser inspector.
use crate::sdk_package::{Package, contained_path, read_bounded};
use percent_encoding::{NON_ALPHANUMERIC, percent_decode_str, utf8_percent_encode};
use serde_json::{Value, json};
use std::{
    io::{ErrorKind, Read, Write},
    net::{TcpListener, TcpStream},
    path::{Path, PathBuf},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};
use tungstenite::{
    Message, WebSocket, accept_hdr_with_config,
    handshake::server::{ErrorResponse, Request, Response},
    http::StatusCode,
    protocol::WebSocketConfig,
};
const MAX_ASSET: u64 = 8 * 1024 * 1024;
const MAX_HEADER: usize = 16 * 1024;
const OPEN_TIMEOUT: Duration = Duration::from_secs(90);
type Result<T> = std::result::Result<T, String>;
fn error(error: impl std::fmt::Display) -> String {
    error.to_string()
}

#[derive(Debug)]
pub enum Event {
    Connected,
    Message(Value),
    Closed,
}
pub fn entry(package: &Package, action: &str) -> Option<PathBuf> {
    let action = package.action(action)?;
    let reference = action.definition["PropertyInspectorPath"]
        .as_str()
        .filter(|value| !value.is_empty())
        .or_else(|| package.manifest["PropertyInspectorPath"].as_str())?;
    let path = contained_path(&package.root, reference).ok()?;
    (path.is_file()
        && path
            .extension()
            .and_then(|ext| ext.to_str())
            .is_some_and(|ext| matches!(ext.to_ascii_lowercase().as_str(), "html" | "htm")))
    .then_some(path)
}
pub struct Inspector {
    pub url: String,
    pub token: String,
    commands: mpsc::SyncSender<Value>,
    events: mpsc::Receiver<Event>,
    stopped: Arc<AtomicBool>,
    running: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}
impl Inspector {
    pub fn start(
        root: &Path,
        entry: &Path,
        registration: Value,
        action_info: Value,
    ) -> Result<Self> {
        let root = root.canonicalize().map_err(error)?;
        let entry = entry.canonicalize().map_err(error)?;
        let relative = entry
            .strip_prefix(&root)
            .map_err(|_| "Inspector is outside its plugin package")?;
        if !entry.is_file()
            || !entry
                .extension()
                .and_then(|ext| ext.to_str())
                .is_some_and(|ext| matches!(ext.to_ascii_lowercase().as_str(), "html" | "htm"))
        {
            return Err("Inspector must be a bundled HTML page".into());
        }
        let listener = TcpListener::bind(("127.0.0.1", 0)).map_err(error)?;
        listener.set_nonblocking(true).map_err(error)?;
        let port = listener.local_addr().map_err(error)?.port();
        let host = format!("127.0.0.1:{port}");
        let origin = format!("http://{host}");
        let prefix = format!("/inspector/{}/", uuid::Uuid::new_v4().simple());
        let token = uuid::Uuid::new_v4().simple().to_string();
        let relative = relative
            .iter()
            .map(|component| {
                utf8_percent_encode(&component.to_string_lossy(), NON_ALPHANUMERIC).to_string()
            })
            .collect::<Vec<_>>()
            .join("/");
        let url = format!("{origin}{prefix}{relative}");
        let arguments = json!([
            port.to_string(),
            token,
            "registerPropertyInspector",
            registration.to_string(),
            action_info.to_string()
        ]);
        let (commands, receive) = mpsc::sync_channel(64);
        let (send, events) = mpsc::sync_channel(128);
        let stopped = Arc::new(AtomicBool::new(false));
        let running = Arc::new(AtomicBool::new(true));
        let cancel = Arc::clone(&stopped);
        let live = Arc::clone(&running);
        let context = Server {
            root,
            entry,
            host,
            origin,
            prefix,
            token: token.clone(),
            arguments,
        };
        let thread = thread::spawn(move || {
            run(listener, context, &receive, &send, &cancel);
            live.store(false, Ordering::Release);
            let _ = send.try_send(Event::Closed);
        });
        Ok(Self {
            url,
            token,
            commands,
            events,
            stopped,
            running,
            thread: Some(thread),
        })
    }
    pub fn send(&self, message: Value) -> Result<()> {
        self.commands
            .try_send(message)
            .map_err(|_| "Property inspector is unavailable or its queue is full".into())
    }
    pub fn events(&self) -> impl Iterator<Item = Event> + '_ {
        self.events.try_iter()
    }
    pub fn running(&self) -> bool {
        self.running.load(Ordering::Acquire)
    }
}
impl Drop for Inspector {
    fn drop(&mut self) {
        self.stopped.store(true, Ordering::Release);
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}
struct Server {
    root: PathBuf,
    entry: PathBuf,
    host: String,
    origin: String,
    prefix: String,
    token: String,
    arguments: Value,
}
fn bootstrap(document: &str, arguments: &Value) -> String {
    let args = arguments
        .to_string()
        .replace('<', "\\u003c")
        .replace('\u{2028}', "\\u2028")
        .replace('\u{2029}', "\\u2029");
    let script = format!(
        r#"<script>
window.addEventListener("load",()=>{{
    const args={args};
    let attempts=0;
    function connect(){{
        if(typeof window.connectElgatoStreamDeckSocket==="function"){{
            window.connectElgatoStreamDeckSocket(...args);
        }}else if(++attempts<100){{setTimeout(connect,100);}}
    }}
    connect();
}},{{once:true}});
</script>"#
    );
    if let Some(index) = document.to_ascii_lowercase().rfind("</body") {
        format!("{}{script}{}", &document[..index], &document[index..])
    } else {
        format!("{document}{script}")
    }
}
fn mime(path: &Path) -> Option<&'static str> {
    match path.extension()?.to_str()?.to_ascii_lowercase().as_str() {
        "css" => Some("text/css; charset=utf-8"),
        "js" | "mjs" => Some("text/javascript; charset=utf-8"),
        "json" => Some("application/json"),
        "svg" => Some("image/svg+xml"),
        "png" => Some("image/png"),
        "jpg" | "jpeg" => Some("image/jpeg"),
        "gif" => Some("image/gif"),
        "webp" => Some("image/webp"),
        "ico" => Some("image/x-icon"),
        "ttf" => Some("font/ttf"),
        "woff" => Some("font/woff"),
        "woff2" => Some("font/woff2"),
        "wasm" => Some("application/wasm"),
        _ => None,
    }
}
fn respond(
    stream: &mut TcpStream,
    status: &str,
    content_type: &str,
    data: &[u8],
) -> std::io::Result<()> {
    write!(
        stream,
        "HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n",
        data.len()
    )?;
    stream.write_all(data)
}
fn missing(stream: &mut TcpStream) {
    let _ = respond(stream, "404 Not Found", "text/plain", b"Not found");
}
fn assets(server: &Server, stream: &mut TcpStream, path: &str) {
    let path = path.split('?').next().unwrap_or_default();
    let Some(relative) = path.strip_prefix(&server.prefix) else {
        missing(stream);
        return;
    };
    let Ok(relative) = percent_decode_str(relative).decode_utf8() else {
        missing(stream);
        return;
    };
    let Ok(target) = contained_path(&server.root, &relative) else {
        missing(stream);
        return;
    };
    let entry = target == server.entry;
    let content = if entry {
        Some("text/html; charset=utf-8")
    } else {
        mime(&target)
    };
    let Some(content) = content else {
        missing(stream);
        return;
    };
    let Ok(mut bytes) = read_bounded(&target, MAX_ASSET) else {
        missing(stream);
        return;
    };
    if entry {
        let Ok(document) = std::str::from_utf8(&bytes) else {
            missing(stream);
            return;
        };
        bytes = bootstrap(document.trim_start_matches('\u{feff}'), &server.arguments).into_bytes();
    }
    let _ = respond(stream, "200 OK", content, &bytes);
}
fn header<'a>(headers: &'a [httparse::Header<'a>], key: &str) -> Option<&'a [u8]> {
    let mut matching = headers
        .iter()
        .filter(|header| header.name.eq_ignore_ascii_case(key));
    let value = matching.next()?.value;
    if matching.next().is_some() {
        None
    } else {
        Some(value)
    }
}
fn read_header(stream: &TcpStream) -> Option<Vec<u8>> {
    let deadline = Instant::now() + Duration::from_millis(750);
    let mut bytes = vec![0; MAX_HEADER];
    while Instant::now() < deadline {
        match stream.peek(&mut bytes) {
            Ok(0) => return None,
            Ok(count) => {
                if let Some(end) = bytes[..count]
                    .windows(4)
                    .position(|bytes| bytes == b"\r\n\r\n")
                {
                    bytes.truncate(end + 4);
                    return Some(bytes);
                }
                if count == bytes.len() {
                    return None;
                }
                thread::sleep(Duration::from_millis(5));
            }
            Err(error) if matches!(error.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {}
            Err(_) => return None,
        }
    }
    None
}
fn denied(mut response: ErrorResponse) -> ErrorResponse {
    *response.status_mut() = StatusCode::FORBIDDEN;
    response
}
fn accept_connection(
    server: &Server,
    mut stream: TcpStream,
    connected: bool,
) -> Option<WebSocket<TcpStream>> {
    stream
        .set_read_timeout(Some(Duration::from_millis(150)))
        .ok()?;
    stream
        .set_write_timeout(Some(Duration::from_millis(750)))
        .ok()?;
    let bytes = read_header(&stream)?;
    let mut headers = [httparse::EMPTY_HEADER; 64];
    let mut request = httparse::Request::new(&mut headers);
    if !request.parse(&bytes).ok()?.is_complete()
        || request.method != Some("GET")
        || header(request.headers, "host") != Some(server.host.as_bytes())
    {
        let mut discarded = vec![0; bytes.len()];
        stream.read_exact(&mut discarded).ok()?;
        missing(&mut stream);
        return None;
    }
    let path = request.path?;
    if header(request.headers, "upgrade")
        .is_some_and(|value| value.eq_ignore_ascii_case(b"websocket"))
    {
        if connected
            || path != "/"
            || header(request.headers, "origin") != Some(server.origin.as_bytes())
        {
            let mut discarded = vec![0; bytes.len()];
            stream.read_exact(&mut discarded).ok()?;
            let _ = respond(
                &mut stream,
                "403 Forbidden",
                "text/plain",
                b"Inspector origin required",
            );
            return None;
        }
        stream
            .set_read_timeout(Some(Duration::from_millis(750)))
            .ok()?;
        let config = WebSocketConfig::default()
            .max_message_size(Some(MAX_ASSET as usize))
            .max_frame_size(Some(MAX_ASSET as usize))
            .max_write_buffer_size(MAX_ASSET as usize * 2);
        let mut socket = accept_hdr_with_config(
            stream,
            |req: &Request, response: Response| {
                let valid = req.uri().path() == "/"
                    && req.uri().query().is_none()
                    && req
                        .headers()
                        .get("origin")
                        .is_some_and(|value| value.as_bytes() == server.origin.as_bytes())
                    && req
                        .headers()
                        .get("host")
                        .is_some_and(|value| value.as_bytes() == server.host.as_bytes());
                if valid {
                    Ok(response)
                } else {
                    Err(denied(ErrorResponse::new(None)))
                }
            },
            Some(config),
        )
        .ok()?;
        let verified = match socket.read() {
            Ok(Message::Text(text)) => {
                serde_json::from_str::<Value>(&text)
                    .ok()
                    .is_some_and(|value| {
                        value["event"] == "registerPropertyInspector"
                            && value["uuid"].as_str() == Some(&server.token)
                    })
            }
            _ => false,
        };
        if !verified {
            let _ = socket.close(None);
            return None;
        }
        socket
            .get_mut()
            .set_read_timeout(Some(Duration::from_millis(20)))
            .ok()?;
        return Some(socket);
    }
    // Consume the headers before closing the ordinary HTTP request.
    let mut consumed = vec![0; bytes.len()];
    stream.read_exact(&mut consumed).ok()?;
    assets(server, &mut stream, path);
    None
}
fn run(
    listener: TcpListener,
    server: Server,
    commands: &mpsc::Receiver<Value>,
    events: &mpsc::SyncSender<Event>,
    stopped: &AtomicBool,
) {
    let start = Instant::now();
    let mut socket: Option<WebSocket<TcpStream>> = None;
    while !stopped.load(Ordering::Acquire) {
        if socket.is_none() && start.elapsed() >= OPEN_TIMEOUT {
            break;
        }
        match listener.accept() {
            Ok((stream, peer)) if peer.ip().is_loopback() => {
                if let Some(registered) = accept_connection(&server, stream, socket.is_some()) {
                    socket = Some(registered);
                    if events.try_send(Event::Connected).is_err() {
                        break;
                    }
                }
            }
            Ok(_) => {}
            Err(error) if error.kind() == ErrorKind::WouldBlock => {}
            Err(_) => break,
        }
        if let Some(connection) = socket.as_mut() {
            let mut failed = false;
            for command in commands.try_iter().take(64) {
                if connection
                    .send(Message::Text(command.to_string().into()))
                    .is_err()
                {
                    failed = true;
                    break;
                }
            }
            if failed {
                break;
            }
            match connection.read() {
                Ok(Message::Text(text)) => {
                    if let Ok(body) = serde_json::from_str::<Value>(&text)
                        && body.is_object()
                        && events.try_send(Event::Message(body)).is_err()
                    {
                        break;
                    }
                }
                Ok(Message::Ping(_)) => {
                    if connection.flush().is_err() {
                        break;
                    }
                }
                Ok(Message::Close(_)) => break,
                Ok(_) => {}
                Err(tungstenite::Error::Io(error))
                    if matches!(error.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {}
                Err(_) => break,
            }
        } else {
            thread::sleep(Duration::from_millis(10));
        }
    }
    if let Some(mut connection) = socket {
        let _ = connection.close(None);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tungstenite::client::IntoClientRequest;
    fn get(url: &url::Url, path: &str, host: &str) -> String {
        let mut stream =
            TcpStream::connect((url.host_str().unwrap(), url.port().unwrap())).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        write!(
            stream,
            "GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n"
        )
        .unwrap();
        let mut response = String::new();
        stream.read_to_string(&mut response).unwrap();
        response
    }
    #[test]
    fn loopback_assets_registration_and_origin_are_confined() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("plugin");
        std::fs::create_dir_all(root.join("ui")).unwrap();
        let entry = root.join("ui/main page.html");
        std::fs::write(
            &entry,
            "<html><body><script src='panel.js'></script></body></html>",
        )
        .unwrap();
        std::fs::write(root.join("ui/panel.js"), "window.fixture = true;").unwrap();
        std::fs::write(root.join("private.txt"), "private").unwrap();
        std::fs::write(temp.path().join("escape.js"), "outside").unwrap();
        let inspector = Inspector::start(
            &root,
            &entry,
            json!({"name":"<test>"}),
            json!({"context":"fixture"}),
        )
        .unwrap();
        let url = url::Url::parse(&inspector.url).unwrap();
        let host = format!("127.0.0.1:{}", url.port().unwrap());
        let page = get(&url, url.path(), &host);
        assert!(page.starts_with("HTTP/1.1 200"));
        assert!(page.contains("connectElgatoStreamDeckSocket"));
        assert!(page.contains(&inspector.token));
        assert!(page.contains("\\u003ctest>"));
        let prefix = url.path().rsplit_once('/').unwrap().0;
        assert!(
            get(&url, &format!("{prefix}/panel.js?cache=1"), &host)
                .contains("window.fixture = true")
        );
        assert!(get(&url, url.path(), "wrong-host").starts_with("HTTP/1.1 404"));
        assert!(
            get(&url, &format!("{prefix}/%2e%2e/%2e%2e/escape.js"), &host)
                .starts_with("HTTP/1.1 404")
        );
        assert!(
            get(&url, &format!("{prefix}/%2e%2e/private.txt"), &host).starts_with("HTTP/1.1 404")
        );
        let mut bad = format!("ws://{host}/").into_client_request().unwrap();
        bad.headers_mut()
            .insert("Origin", "https://unrelated.example".parse().unwrap());
        assert!(
            matches!(tungstenite::connect(bad),Err(tungstenite::Error::Http(response)) if response.status()==StatusCode::FORBIDDEN)
        );
        let origin = format!("http://{host}");
        let mut imposter = format!("ws://{host}/").into_client_request().unwrap();
        imposter
            .headers_mut()
            .insert("Origin", origin.parse().unwrap());
        let (mut imposter, _) = tungstenite::connect(imposter).unwrap();
        imposter
            .send(Message::Text(
                json!({"event":"registerPropertyInspector","uuid":"wrong-token"})
                    .to_string()
                    .into(),
            ))
            .unwrap();
        assert!(matches!(imposter.read(), Ok(Message::Close(_)) | Err(_)));
        assert!(inspector.events().next().is_none());
        let mut request = format!("ws://{host}/").into_client_request().unwrap();
        request
            .headers_mut()
            .insert("Origin", origin.parse().unwrap());
        let (mut socket, _) = tungstenite::connect(request).unwrap();
        socket
            .send(Message::Text(
                json!({"event":"registerPropertyInspector","uuid":inspector.token})
                    .to_string()
                    .into(),
            ))
            .unwrap();
        socket
            .send(Message::Text(
                json!({"event":"getSettings","context":"fixture"})
                    .to_string()
                    .into(),
            ))
            .unwrap();
        let deadline = Instant::now() + Duration::from_secs(3);
        let mut registered = false;
        loop {
            for event in inspector.events() {
                match event {
                    Event::Connected => registered = true,
                    Event::Message(value) => {
                        assert!(registered);
                        assert_eq!(value["event"], "getSettings");
                        inspector.send(json!({"event":"didReceiveSettings","payload":{"settings":{"hello":true}}})).unwrap();
                        let response = socket.read().unwrap().into_text().unwrap();
                        assert!(response.contains("\"hello\":true"));
                        socket.close(None).unwrap();
                        return;
                    }
                    Event::Closed => panic!("Inspector closed unexpectedly"),
                }
            }
            assert!(Instant::now() < deadline);
            thread::sleep(Duration::from_millis(10));
        }
    }
}
