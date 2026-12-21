use crate::macro_runner::{Reply, canceled, complete};
use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicU64, Ordering},
        mpsc,
    },
    thread::JoinHandle,
    time::Duration,
};
use streamlux_platform::audio::{AudioRequest, AudioSnapshot, SoloController, execute, snapshot};

pub enum Event {
    Inventory(Option<AudioSnapshot>),
    Solo(Option<String>),
    Status(String),
}
enum Request {
    Control(AudioRequest, Option<Reply>),
    Solo { owner: u64, identity: String },
}

pub struct Worker {
    sender: mpsc::SyncSender<Request>,
    receiver: mpsc::Receiver<Event>,
    stopped: Arc<AtomicBool>,
    rack_owner: Arc<AtomicU64>,
    thread: Option<JoinHandle<()>>,
}

impl Worker {
    pub fn start() -> Self {
        let (sender, commands) = mpsc::sync_channel::<Request>(64);
        let (events, receiver) = mpsc::channel();
        let stopped = Arc::new(AtomicBool::new(false));
        let cancel = Arc::clone(&stopped);
        let rack_owner = Arc::new(AtomicU64::new(0));
        let current_owner = Arc::clone(&rack_owner);
        let thread = std::thread::spawn(move || {
            let mut last = None;
            let mut solo = SoloController::default();
            let mut active_owner = 0;
            let mut last_solo = None;
            while !cancel.load(Ordering::Acquire) {
                let inventory = snapshot().ok();
                let enabled_owner = current_owner.load(Ordering::Acquire);
                let result = if active_owner != enabled_owner || solo.target().is_none() {
                    solo.restore()
                } else if let Some(graph) = inventory.as_ref() {
                    solo.refresh(graph)
                } else {
                    Ok(())
                };
                if let Err(error) = result {
                    let _ = events.send(Event::Status(format!("Solo restore pending: {error}")));
                }
                let target = solo.target().map(str::to_owned);
                if target != last_solo {
                    last_solo = target.clone();
                    let _ = events.send(Event::Solo(target));
                }
                if last.as_ref() != Some(&inventory) {
                    last = Some(inventory.clone());
                    if events.send(Event::Inventory(inventory)).is_err() {
                        break;
                    }
                }
                let interval = if solo.target().is_some() || solo.needs_restore() {
                    Duration::from_millis(350)
                } else {
                    Duration::from_secs(1)
                };
                match commands.recv_timeout(interval) {
                    Ok(request) if !cancel.load(Ordering::Acquire) => {
                        let status = match request {
                            Request::Control(request, reply) => {
                                if canceled(&reply) {
                                    continue;
                                }
                                let result =
                                    execute(&request).map(|_| "Audio control updated".into());
                                Ok(complete(reply, result))
                            }
                            Request::Solo { owner, identity }
                                if owner != 0 && owner == current_owner.load(Ordering::Acquire) =>
                            {
                                // Restore an earlier rack before accepting a new owner.
                                let result = if active_owner != owner || solo.target().is_none() {
                                    solo.restore()
                                } else {
                                    Ok(())
                                };
                                result.and_then(|_| {
                                    active_owner = owner;
                                    solo.toggle(&identity)?;
                                    Ok(if solo.target().is_some() {
                                        "Application soloed"
                                    } else {
                                        "Playback mute states restored"
                                    }
                                    .into())
                                })
                            }
                            Request::Solo { .. } => continue,
                        }
                        .unwrap_or_else(|error| error);
                        if events.send(Event::Status(status)).is_err() {
                            break;
                        }
                    }
                    Ok(_) | Err(mpsc::RecvTimeoutError::Disconnected) => break,
                    Err(mpsc::RecvTimeoutError::Timeout) => {}
                }
            }
            // The GUI joins this worker on exit so saved mutes are restored before
            // the process terminates, even when the last rack closed during an update.
            if let Err(error) = solo.restore() {
                eprintln!("Streamlux audio restore: {error}");
            }
        });
        Self {
            sender,
            receiver,
            stopped,
            rack_owner,
            thread: Some(thread),
        }
    }
    pub fn set_mixer_owner(&self, owner: u64) {
        self.rack_owner.store(owner, Ordering::Release);
    }
    fn request(&self, request: Request) -> Result<(), String> {
        self.sender.try_send(request).map_err(|error| match error {
            mpsc::TrySendError::Full(_) => "Audio action queue is full".into(),
            mpsc::TrySendError::Disconnected(_) => "Audio controller is disconnected".into(),
        })
    }
    pub fn submit(&self, request: AudioRequest) -> Result<(), String> {
        self.submit_with_reply(request, None)
    }
    pub fn submit_with_reply(
        &self,
        request: AudioRequest,
        reply: Option<Reply>,
    ) -> Result<(), String> {
        self.request(Request::Control(request, reply))
    }
    pub fn solo(&self, owner: u64, identity: String) -> Result<(), String> {
        self.request(Request::Solo { owner, identity })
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

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Instant;
    #[test]
    #[ignore = "requires isolated PipeWire fixture"]
    fn private_pipewire_worker_restores_on_owner_change_and_drop() {
        assert_eq!(
            std::env::var("STREAMLUX_PRIVATE_AUDIO_FIXTURE").as_deref(),
            Ok("1")
        );
        let identity = "id:streamlux.fixture";
        let wait_mutes = |expected: bool| {
            let deadline = Instant::now() + Duration::from_secs(8);
            loop {
                let graph = snapshot().unwrap();
                assert!(
                    graph
                        .devices
                        .iter()
                        .all(|device| device.name.starts_with("streamlux_test_sink_"))
                );
                if graph.application(identity).is_some_and(|app| {
                    app.streams.len() == 2
                        && app
                            .streams
                            .iter()
                            .all(|stream| stream.muted == Some(expected))
                }) {
                    break;
                }
                assert!(
                    Instant::now() < deadline,
                    "Expected fixture mute state {expected}"
                );
                std::thread::sleep(Duration::from_millis(50));
            }
        };
        // Original muted playback becomes audible during solo, and should be
        // restored when the owning surface is closed or the executable exits.
        wait_mutes(false);
        execute(&AudioRequest {
            target: streamlux_platform::audio::AudioTarget::Application(identity.into()),
            operation: streamlux_platform::audio::AudioOperation::Mute,
        })
        .unwrap();
        wait_mutes(true);
        let worker = Worker::start();
        worker.set_mixer_owner(1);
        worker.solo(1, identity.into()).unwrap();
        wait_mutes(false);
        worker.set_mixer_owner(0);
        wait_mutes(true);
        worker.set_mixer_owner(2);
        worker.solo(2, identity.into()).unwrap();
        wait_mutes(false);
        drop(worker);
        wait_mutes(true);
        execute(&AudioRequest {
            target: streamlux_platform::audio::AudioTarget::Application(identity.into()),
            operation: streamlux_platform::audio::AudioOperation::Unmute,
        })
        .unwrap();
    }
}
