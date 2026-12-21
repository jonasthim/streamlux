use crate::macro_runner::{Reply, canceled, complete};
use std::{
    collections::BTreeSet,
    path::Path,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    time::{Duration, Instant},
};
use streamlux_platform::{
    application_windows,
    applications::{self, Catalog},
};

pub struct Request {
    pub id: String,
    pub focus: bool,
    pub close: bool,
}
pub enum Event {
    Catalog(Catalog),
    Running(BTreeSet<String>),
    Status(String),
}
pub struct Worker {
    sender: mpsc::SyncSender<(Request, Option<Reply>)>,
    receiver: mpsc::Receiver<Event>,
    stopped: Arc<AtomicBool>,
    watched: Arc<AtomicBool>,
}
impl Worker {
    pub fn start() -> Self {
        let (sender, commands) = mpsc::sync_channel::<(Request, Option<Reply>)>(16);
        let (events, receiver) = mpsc::channel();
        let stopped = Arc::new(AtomicBool::new(false));
        let watched = Arc::new(AtomicBool::new(false));
        let cancel = Arc::clone(&stopped);
        let watch = Arc::clone(&watched);
        std::thread::spawn(move || {
            let mut catalog = Catalog::default();
            let mut refresh = Instant::now();
            let mut poll = Instant::now();
            let mut running = BTreeSet::new();
            while !cancel.load(Ordering::Acquire) {
                let now = Instant::now();
                if now >= refresh {
                    let updated = Catalog::discover();
                    if catalog != updated {
                        catalog = updated;
                        if events.send(Event::Catalog(catalog.clone())).is_err() {
                            break;
                        }
                    }
                    refresh = now + Duration::from_secs(30);
                }
                if watch.load(Ordering::Acquire) && now >= poll {
                    if let Some(snapshot) = applications::process_snapshot(Path::new("/proc")) {
                        let updated = catalog.running(&snapshot);
                        if updated != running {
                            running = updated;
                            if events.send(Event::Running(running.clone())).is_err() {
                                break;
                            }
                        }
                    }
                    poll = now + Duration::from_secs(1);
                }
                match commands.recv_timeout(Duration::from_millis(250)) {
                    Ok((request, reply)) if !cancel.load(Ordering::Acquire) => {
                        if canceled(&reply) {
                            continue;
                        }
                        let latest = Catalog::discover();
                        let result = perform(&latest, request, &cancel);
                        if events.send(Event::Status(complete(reply, result))).is_err() {
                            break;
                        }
                        refresh = Instant::now();
                        poll = Instant::now();
                    }
                    Ok(_) | Err(mpsc::RecvTimeoutError::Disconnected) => break,
                    Err(mpsc::RecvTimeoutError::Timeout) => {}
                }
            }
        });
        Self {
            sender,
            receiver,
            stopped,
            watched,
        }
    }
    pub fn watch(&self, watched: bool) {
        self.watched.store(watched, Ordering::Release);
    }
    pub fn submit(&self, request: Request) -> Result<(), String> {
        self.submit_with_reply(request, None)
    }
    pub fn submit_with_reply(&self, request: Request, reply: Option<Reply>) -> Result<(), String> {
        self.sender
            .try_send((request, reply))
            .map_err(|error| match error {
                mpsc::TrySendError::Full(_) => "Application action queue is full".into(),
                mpsc::TrySendError::Disconnected(_) => "Application controller disconnected".into(),
            })
    }
    pub fn events(&self) -> impl Iterator<Item = Event> + '_ {
        self.receiver.try_iter()
    }
}
impl Drop for Worker {
    fn drop(&mut self) {
        self.stopped.store(true, Ordering::Release);
    }
}
fn perform(
    catalog: &Catalog,
    request: Request,
    stopped: &Arc<AtomicBool>,
) -> Result<String, String> {
    let app = catalog
        .get(&request.id)
        .ok_or("Choose an installed application")?;
    if request.close || request.focus {
        match application_windows::control(catalog, app, request.close, stopped)? {
            true => {
                return Ok(format!(
                    "{} {}",
                    app.name,
                    if request.close {
                        "close requested"
                    } else {
                        "focused"
                    }
                ));
            }
            false if request.close => return Err(format!("No open windows for {}", app.name)),
            false => {}
        }
    }
    if stopped.load(Ordering::Acquire) {
        return Err("Application request canceled".into());
    }
    applications::launch(app)?;
    Ok(format!("{} launched", app.name))
}
