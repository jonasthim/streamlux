use crate::macro_runner::{Reply, canceled, complete};
use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    time::Duration,
};
use streamlux_platform::media::{MediaAction, MediaController, MediaPlayer};

pub enum Event {
    Inventory(Vec<MediaPlayer>),
    Status(String),
}

pub struct Worker {
    sender: mpsc::SyncSender<(String, MediaAction, Option<Reply>)>,
    receiver: mpsc::Receiver<Event>,
    stopped: Arc<AtomicBool>,
}

impl Worker {
    pub fn start() -> Self {
        let (sender, commands) = mpsc::sync_channel::<(String, MediaAction, Option<Reply>)>(64);
        let (events, receiver) = mpsc::channel();
        let stopped = Arc::new(AtomicBool::new(false));
        let cancel = Arc::clone(&stopped);
        std::thread::spawn(move || {
            let mut controller = None;
            let mut inventory = Vec::new();
            while !cancel.load(Ordering::Acquire) {
                if controller.is_none() {
                    controller = MediaController::connect().ok();
                }
                if let Some(media) = controller.as_ref() {
                    match media.players() {
                        Ok(players) if players != inventory => {
                            inventory = players;
                            if events.send(Event::Inventory(inventory.clone())).is_err() {
                                break;
                            }
                        }
                        Ok(_) => {}
                        Err(_) => {
                            controller = None;
                            if !inventory.is_empty() {
                                inventory.clear();
                                let _ = events.send(Event::Inventory(Vec::new()));
                            }
                        }
                    }
                }
                match commands.recv_timeout(Duration::from_secs(1)) {
                    Ok((preference, action, reply)) if !cancel.load(Ordering::Acquire) => {
                        if canceled(&reply) {
                            continue;
                        }
                        let result = controller
                            .as_mut()
                            .ok_or_else(|| "Media session bus unavailable".to_owned())
                            .and_then(|media| media.execute(&preference, action))
                            .map(|player| format!("{} · media action complete", player.family));
                        if events.send(Event::Status(complete(reply, result))).is_err() {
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

    pub fn submit(&self, preference: String, action: MediaAction) -> Result<(), String> {
        self.submit_with_reply(preference, action, None)
    }
    pub fn submit_with_reply(
        &self,
        preference: String,
        action: MediaAction,
        reply: Option<Reply>,
    ) -> Result<(), String> {
        self.sender
            .try_send((preference, action, reply))
            .map_err(|error| match error {
                mpsc::TrySendError::Full(_) => "Media action queue is full".into(),
                mpsc::TrySendError::Disconnected(_) => "Media control is disconnected".into(),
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
