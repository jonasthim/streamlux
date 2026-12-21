use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    time::Duration,
};
use streamlux_platform::audio::{AudioRequest, AudioSnapshot, execute, snapshot};

pub enum Event {
    Inventory(Option<AudioSnapshot>),
    Status(String),
}

pub struct Worker {
    sender: mpsc::SyncSender<AudioRequest>,
    receiver: mpsc::Receiver<Event>,
    stopped: Arc<AtomicBool>,
}

impl Worker {
    pub fn start() -> Self {
        let (sender, commands) = mpsc::sync_channel::<AudioRequest>(64);
        let (events, receiver) = mpsc::channel();
        let stopped = Arc::new(AtomicBool::new(false));
        let cancel = Arc::clone(&stopped);
        std::thread::spawn(move || {
            let mut last = None;
            while !cancel.load(Ordering::Acquire) {
                let inventory = snapshot().ok();
                if last.as_ref() != Some(&inventory) {
                    last = Some(inventory.clone());
                    if events.send(Event::Inventory(inventory)).is_err() {
                        break;
                    }
                }
                match commands.recv_timeout(Duration::from_secs(1)) {
                    Ok(request) if !cancel.load(Ordering::Acquire) => {
                        let status = match execute(&request) {
                            Ok(()) => "Audio control updated".into(),
                            Err(error) => error,
                        };
                        if events.send(Event::Status(status)).is_err() {
                            break;
                        }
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
        }
    }

    pub fn submit(&self, request: AudioRequest) -> Result<(), String> {
        self.sender.try_send(request).map_err(|error| match error {
            mpsc::TrySendError::Full(_) => "Audio action queue is full".into(),
            mpsc::TrySendError::Disconnected(_) => "Audio controller is disconnected".into(),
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
