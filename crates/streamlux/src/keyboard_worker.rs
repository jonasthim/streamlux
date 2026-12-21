//! The desktop input session lives on one worker and serializes key delivery.
use crate::macro_runner::{Reply, canceled, complete};
use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicU64, Ordering},
        mpsc,
    },
    time::Duration,
};
use streamlux_platform::keyboard::{Controller, Request};

pub struct Event {
    pub status: String,
    pub enabled: bool,
}
pub struct Worker {
    sender: mpsc::SyncSender<(Request, Option<Reply>, u64)>,
    receiver: mpsc::Receiver<Event>,
    stopped: Arc<AtomicBool>,
    generation: Arc<AtomicU64>,
    thread: Option<std::thread::JoinHandle<()>>,
}
impl Worker {
    pub fn start() -> Self {
        let (sender, commands) = mpsc::sync_channel::<(Request, Option<Reply>, u64)>(32);
        let (events, receiver) = mpsc::channel();
        let stopped = Arc::new(AtomicBool::new(false));
        let cancelled = Arc::clone(&stopped);
        let generation = Arc::new(AtomicU64::new(0));
        let current = Arc::clone(&generation);
        let thread = std::thread::spawn(move || {
            let mut input = Controller::default();
            let _ = events.send(Event {
                status: String::new(),
                enabled: input.enabled(),
            });
            let mut observed = current.load(Ordering::Acquire);
            while !cancelled.load(Ordering::Acquire) {
                let epoch = current.load(Ordering::Acquire);
                if epoch != observed {
                    observed = epoch;
                    let status = input
                        .execute(Request::Disable, &|| false)
                        .unwrap_or_else(|error| error);
                    let _ = events.send(Event {
                        status,
                        enabled: input.enabled(),
                    });
                }
                let was_enabled = input.enabled();
                input.poll();
                if was_enabled && !input.enabled() {
                    let _ = events.send(Event {
                        status: "Desktop input session closed".into(),
                        enabled: false,
                    });
                }
                match commands.recv_timeout(Duration::from_millis(20)) {
                    Ok((request, reply, epoch)) => {
                        let interrupted = || {
                            cancelled.load(Ordering::Acquire)
                                || current.load(Ordering::Acquire) != epoch
                                || canceled(&reply)
                        };
                        if interrupted() {
                            continue;
                        }
                        let result = input.execute(request, &interrupted);
                        if interrupted() {
                            continue;
                        }
                        if events
                            .send(Event {
                                status: complete(reply, result),
                                enabled: input.enabled(),
                            })
                            .is_err()
                        {
                            break;
                        }
                    }
                    Err(mpsc::RecvTimeoutError::Disconnected) => break,
                    Err(mpsc::RecvTimeoutError::Timeout) => {}
                }
            }
        });
        Self {
            sender,
            receiver,
            stopped,
            generation,
            thread: Some(thread),
        }
    }
    pub fn submit(&self, request: Request, reply: Option<Reply>) -> Result<(), String> {
        let generation = if matches!(request, Request::Disable) {
            self.generation
                .fetch_add(1, Ordering::AcqRel)
                .wrapping_add(1)
        } else {
            self.generation.load(Ordering::Acquire)
        };
        self.sender
            .try_send((request, reply, generation))
            .map_err(|error| match error {
                mpsc::TrySendError::Full(_) => "Keyboard action queue is full".into(),
                mpsc::TrySendError::Disconnected(_) => {
                    "Desktop input controller disconnected".into()
                }
            })
    }
    pub fn events(&self) -> impl Iterator<Item = Event> + '_ {
        self.receiver.try_iter()
    }
}
impl Drop for Worker {
    fn drop(&mut self) {
        self.stopped.store(true, Ordering::Release);
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}
