use crate::macro_runner::{Reply, canceled, complete};
use std::{
    path::Path,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    time::{Duration, Instant, SystemTime},
};
use streamlux_platform::{
    claude::{Inventory, home, scan_sessions, usage},
    claude_focus,
};

#[derive(Debug, Clone)]
pub enum Request {
    Open {
        identity: String,
        waiting: bool,
        slot: Option<usize>,
        running_only: bool,
    },
    Usage(String),
    Refresh,
}
pub enum Event {
    Inventory(Inventory),
    Status(String),
}
pub struct Worker {
    sender: mpsc::SyncSender<(Request, Option<Reply>)>,
    receiver: mpsc::Receiver<Event>,
    stopped: Arc<AtomicBool>,
    watching: Arc<AtomicBool>,
}

impl Worker {
    pub fn start() -> Self {
        let (sender, commands) = mpsc::sync_channel::<(Request, Option<Reply>)>(32);
        let (events, receiver) = mpsc::channel();
        let stopped = Arc::new(AtomicBool::new(false));
        let cancel = Arc::clone(&stopped);
        let watching = Arc::new(AtomicBool::new(false));
        let watch = Arc::clone(&watching);
        std::thread::spawn(move || {
            let home = home();
            let mut inventory = Inventory::default();
            let mut previous = Inventory::default();
            let mut refresh_at = Instant::now();
            let mut was_watching = false;
            while !cancel.load(Ordering::Acquire) {
                let request = match commands.recv_timeout(Duration::from_millis(250)) {
                    Ok(request) => Some(request),
                    Err(mpsc::RecvTimeoutError::Disconnected) => break,
                    Err(mpsc::RecvTimeoutError::Timeout) => None,
                };
                if cancel.load(Ordering::Acquire) {
                    break;
                }
                let watching = watch.load(Ordering::Acquire);
                if request.is_some()
                    || (watching && (!was_watching || Instant::now() >= refresh_at))
                {
                    inventory.update(scan_sessions(&home, Path::new("/proc"), SystemTime::now()));
                    refresh_at = Instant::now() + Duration::from_secs(3);
                    if inventory != previous {
                        previous = inventory.clone();
                        if events.send(Event::Inventory(inventory.clone())).is_err() {
                            break;
                        }
                    }
                }
                was_watching = watching;
                if let Some((request, reply)) = request {
                    if canceled(&reply) {
                        continue;
                    }
                    if cancel.load(Ordering::Acquire) {
                        break;
                    }
                    let result = match request {
                        Request::Open {
                            identity,
                            waiting,
                            slot,
                            running_only,
                        } => match inventory.select(&identity, waiting, slot, running_only) {
                            Some(session) => claude_focus::open(session, running_only, &cancel),
                            None => {
                                if waiting {
                                    Err("No waiting Claude Code session found".into())
                                } else {
                                    Err("No matching Claude Code session found".into())
                                }
                            }
                        },
                        Request::Usage(identity) => {
                            Ok(usage(&inventory.sessions, &identity).summary)
                        }
                        Request::Refresh => Ok("Claude Code sessions refreshed".into()),
                    };
                    if events.send(Event::Status(complete(reply, result))).is_err() {
                        break;
                    }
                }
            }
        });
        Self {
            sender,
            receiver,
            stopped,
            watching,
        }
    }
    pub fn watch(&self, enabled: bool) {
        self.watching.store(enabled, Ordering::Release);
    }
    pub fn request(&self, request: Request) -> Result<(), String> {
        self.request_with_reply(request, None)
    }
    pub fn request_with_reply(&self, request: Request, reply: Option<Reply>) -> Result<(), String> {
        self.sender
            .try_send((request, reply))
            .map_err(|error| match error {
                mpsc::TrySendError::Full(_) => "Claude Code action queue is full".into(),
                mpsc::TrySendError::Disconnected(_) => "Claude Code controller disconnected".into(),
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
