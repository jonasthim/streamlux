use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    time::Duration,
};
use streamlux_platform::system::{Action, Controller};

pub struct Event {
    pub status: String,
    pub awake: bool,
}
pub struct Worker {
    sender: mpsc::SyncSender<(Action, bool)>,
    receiver: mpsc::Receiver<Event>,
    stopped: Arc<AtomicBool>,
}
impl Worker {
    pub fn start() -> Self {
        let (sender, commands) = mpsc::sync_channel::<(Action, bool)>(16);
        let (events, receiver) = mpsc::channel();
        let stopped = Arc::new(AtomicBool::new(false));
        let cancel = Arc::clone(&stopped);
        std::thread::spawn(move || {
            let mut controller = Controller::default();
            while !cancel.load(Ordering::Acquire) {
                match commands.recv_timeout(Duration::from_millis(250)) {
                    Ok((action, confirmed)) if !cancel.load(Ordering::Acquire) => {
                        let status = controller
                            .execute(action, confirmed)
                            .unwrap_or_else(|error| error);
                        if events
                            .send(Event {
                                status,
                                awake: controller.awake(),
                            })
                            .is_err()
                        {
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
    pub fn submit(&self, action: Action, confirmed: bool) -> Result<(), String> {
        self.sender
            .try_send((action, confirmed))
            .map_err(|error| match error {
                mpsc::TrySendError::Full(_) => "System action queue is full".into(),
                mpsc::TrySendError::Disconnected(_) => {
                    "System action controller disconnected".into()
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
    }
}
