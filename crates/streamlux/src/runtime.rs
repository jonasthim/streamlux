use std::{
    collections::BTreeMap,
    sync::mpsc::{self, Receiver, Sender, TryRecvError},
    thread,
    time::Duration,
};
use streamlux_platform::{DeckError, DeckInfo, DeckSession, DeviceManager, HidTransport};
use streamlux_protocol::InputEvent;

pub struct Frame {
    pub brightness: u8,
    pub keys: Vec<(u8, Vec<u8>)>,
    pub window: Option<Vec<u8>>,
}

#[derive(Default)]
struct OutputCache {
    brightness: Option<u8>,
    keys: BTreeMap<u8, Vec<u8>>,
    window: Option<Vec<u8>>,
}
impl OutputCache {
    fn apply<T: HidTransport>(
        &mut self,
        deck: &mut DeckSession<T>,
        frame: &Frame,
        has_display: bool,
    ) -> Result<(), DeckError> {
        if has_display && self.brightness != Some(frame.brightness) {
            deck.set_brightness(frame.brightness)?;
            self.brightness = Some(frame.brightness);
        }
        for (key, image) in &frame.keys {
            if self.keys.get(key) != Some(image) {
                deck.write_key_image(*key, image)?;
                self.keys.insert(*key, image.clone());
            }
        }
        if let Some(image) = &frame.window
            && self.window.as_ref() != Some(image)
        {
            deck.write_window_image(image)?;
            self.window = Some(image.clone());
        }
        Ok(())
    }
}

enum Request {
    Frame(Frame),
    Window(Vec<u8>),
    Stop,
}
pub enum Event {
    Ready,
    Input(InputEvent),
    Failed(String),
}

pub struct Runtime {
    requests: Sender<Request>,
    events: Receiver<Event>,
}
impl Runtime {
    pub fn connect(info: DeckInfo) -> Self {
        let (requests, receive) = mpsc::channel();
        let (send, events) = mpsc::channel();
        thread::spawn(move || {
            let result = (|| -> Result<(), DeckError> {
                let has_display = info.spec().key_image.is_some();
                let manager = DeviceManager::new()?;
                let mut deck = manager.open(&info)?;
                let mut announced = false;
                let mut desired: Option<Frame> = None;
                let mut cache = OutputCache::default();
                loop {
                    loop {
                        match receive.try_recv() {
                            Ok(Request::Frame(frame)) => desired = Some(frame),
                            Ok(Request::Window(window)) => {
                                if let Some(frame) = &mut desired {
                                    frame.window = Some(window);
                                }
                            }
                            Ok(Request::Stop) | Err(TryRecvError::Disconnected) => return Ok(()),
                            Err(TryRecvError::Empty) => break,
                        }
                    }
                    let step = deck.prepare_display()?;
                    if step.redraw {
                        cache = OutputCache::default();
                    }
                    if !step.ready {
                        thread::sleep(Duration::from_millis(25));
                        continue;
                    }
                    if !announced {
                        if send.send(Event::Ready).is_err() {
                            return Ok(());
                        }
                        announced = true;
                    }
                    if let Some(frame) = &desired {
                        match cache.apply(&mut deck, frame, has_display) {
                            Ok(()) => {}
                            Err(DeckError::HostSettling) => {
                                cache = OutputCache::default();
                                continue;
                            }
                            Err(error) => return Err(error),
                        }
                    }
                    for event in deck.read_events(Duration::from_millis(50))? {
                        if send.send(Event::Input(event)).is_err() {
                            return Ok(());
                        }
                    }
                }
            })();
            if let Err(error) = result {
                let _ = send.send(Event::Failed(error.to_string()));
            }
        });
        Self { requests, events }
    }
    pub fn frame(&self, frame: Frame) -> bool {
        self.requests.send(Request::Frame(frame)).is_ok()
    }
    pub fn window(&self, window: Vec<u8>) -> bool {
        self.requests.send(Request::Window(window)).is_ok()
    }
    pub fn events(&self) -> Vec<Event> {
        self.events.try_iter().collect()
    }
}
impl Drop for Runtime {
    fn drop(&mut self) {
        let _ = self.requests.send(Request::Stop);
    }
}
