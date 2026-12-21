//! Nonblocking multi-actions and press classification. Device I/O remains in the editor.
use serde_json::{Value, json};
use std::{
    collections::VecDeque,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    time::{Duration, Instant},
};
use streamlux_core::{BindingEditor, BindingLocation, ControlAddress, DialDirection};

pub type Context = (String, String);
const MAX_STEPS: usize = 32;
const STEP_TIMEOUT: Duration = Duration::from_secs(30);
const DOUBLE_PRESS: Duration = Duration::from_millis(250);
const HOLD: Duration = Duration::from_millis(550);

#[derive(Clone)]
pub struct Reply {
    sender: mpsc::Sender<Result<String, String>>,
    live: Arc<AtomicBool>,
}
impl Reply {
    pub fn active(&self) -> bool {
        self.live.load(Ordering::Acquire)
    }
    pub fn finish(self, result: Result<String, String>) {
        if self.active() {
            let _ = self.sender.send(result);
        }
    }
}
pub fn canceled(reply: &Option<Reply>) -> bool {
    reply.as_ref().is_some_and(|reply| !reply.active())
}
pub fn complete(reply: Option<Reply>, result: Result<String, String>) -> String {
    if let Some(reply) = reply {
        reply.finish(result.clone());
    }
    result.unwrap_or_else(|error| error)
}
pub fn is_container(kind: &str) -> bool {
    matches!(
        kind,
        "sequence" | "sequence_switch" | "random_action" | "hotkey_switch"
    )
}

pub struct Origin {
    pub location: BindingLocation,
    pub binding: BindingEditor,
}
impl Origin {
    pub fn root(location: BindingLocation, binding: BindingEditor) -> Self {
        Self { location, binding }
    }
}
struct Run {
    id: u64,
    origin: Origin,
    context: Context,
    name: String,
    steps: VecDeque<(BindingLocation, BindingEditor)>,
    direction: DialDirection,
    ticks: i32,
    position: usize,
    total: usize,
    waiting: Wait,
    live: Arc<AtomicBool>,
    state: Option<(&'static str, Value)>,
}
enum Wait {
    Ready(Instant),
    Reply(mpsc::Receiver<Result<String, String>>, Instant),
}
pub enum Event {
    Dispatch {
        id: u64,
        context: Context,
        location: BindingLocation,
        binding: BindingEditor,
        direction: DialDirection,
        ticks: i32,
        reply: Reply,
    },
    Finished {
        origin: Origin,
        state: Option<(&'static str, Value)>,
        message: String,
    },
    Status(String),
}
#[derive(Default)]
pub struct Runner {
    runs: Vec<Run>,
    next: u64,
}
impl Runner {
    pub fn start(
        &mut self,
        origin: Origin,
        direction: DialDirection,
        ticks: i32,
        now: Instant,
    ) -> Result<String, String> {
        if self
            .runs
            .iter()
            .any(|run| run.origin.location.address == origin.location.address)
        {
            return Err("This control already has a running sequence".into());
        }
        if self.runs.len() >= 32 {
            return Err("Too many concurrent sequences".into());
        }
        let binding = &origin.binding;
        let mut steps: Vec<_> = binding
            .steps()
            .into_iter()
            .enumerate()
            .map(|(index, binding)| (origin.location.child(index), binding))
            .collect();
        if steps.is_empty() || steps.len() > MAX_STEPS {
            return Err("Assign between one and 32 actions".into());
        }
        let mut state = None;
        match binding.kind.as_str() {
            "hotkey_switch" => {
                if steps.len() != 2 {
                    return Err("A shortcut switch needs two shortcuts".into());
                }
                let index = usize::from(
                    binding.setting("shortcut_next").and_then(Value::as_u64) == Some(1),
                );
                steps = vec![steps.remove(index)];
                state = Some(("shortcut_next", json!(1 - index)));
            }
            "sequence_switch" => {
                if steps.len() != 2 {
                    return Err("A sequence switch needs two branches".into());
                }
                let index = usize::from(
                    binding.setting("sequence_next").and_then(Value::as_u64) == Some(1),
                );
                let (location, branch) = steps.remove(index);
                steps = branch
                    .steps()
                    .into_iter()
                    .enumerate()
                    .map(|(index, binding)| (location.child(index), binding))
                    .collect();
                state = Some(("sequence_next", json!(1 - index)));
            }
            "random_action" => {
                let last = binding
                    .setting("random_last")
                    .and_then(Value::as_u64)
                    .map(|value| value as usize);
                let avoid = binding.setting("avoid_repeat").and_then(Value::as_bool) == Some(true);
                let choices: Vec<_> = (0..steps.len())
                    .filter(|index| !avoid || steps.len() == 1 || Some(*index) != last)
                    .collect();
                let index =
                    choices[(uuid::Uuid::new_v4().as_u128() % (choices.len() as u128)) as usize];
                steps = vec![steps.remove(index)];
                state = Some(("random_last", json!(index)));
            }
            "sequence" => {}
            _ => return Err("Unsupported sequence kind".into()),
        }
        if steps.is_empty() || steps.len() > MAX_STEPS {
            return Err("Assign between one and 32 actions to the active branch".into());
        }
        if steps.iter().any(|(_, step)| {
            step.kind == "empty" || is_container(&step.kind) || step.kind == "key_gestures"
        }) {
            return Err("Assign each sequence step; nested sequences and gestures require a separate control".into());
        }
        let name = if binding.title.is_empty() {
            match binding.kind.as_str() {
                "random_action" => "Random action",
                "sequence_switch" => "Multi-action switch",
                "hotkey_switch" => "Shortcut switch",
                _ => "Multi-action",
            }
            .into()
        } else {
            binding.title.clone()
        };
        self.next = self.next.wrapping_add(1);
        self.runs.push(Run {
            id: self.next,
            context: origin.location.context.clone(),
            origin,
            name: name.clone(),
            total: steps.len(),
            steps: steps.into(),
            direction,
            ticks,
            position: 0,
            waiting: Wait::Ready(now),
            live: Arc::new(AtomicBool::new(true)),
            state,
        });
        Ok(format!("{name} started"))
    }
    pub fn origins(&self) -> impl Iterator<Item = &Origin> {
        self.runs.iter().map(|run| &run.origin)
    }
    pub fn active(&self) -> bool {
        !self.runs.is_empty()
    }
    pub fn progress(&self, context: &Context, address: ControlAddress) -> Option<(usize, usize)> {
        self.runs
            .iter()
            .find(|run| {
                run.origin.location.context == *context && run.origin.location.address == address
            })
            .map(|run| (run.position, run.total))
    }
    pub fn cancel_key(&mut self, address: ControlAddress) {
        self.runs.retain(|run| {
            if run.origin.location.address == address {
                run.live.store(false, Ordering::Release);
                false
            } else {
                true
            }
        });
    }
    pub fn adopt_context(&mut self, id: u64, context: Context) {
        if let Some(run) = self.runs.iter_mut().find(|run| run.id == id) {
            run.context = context;
        }
    }
    pub fn cancel(&mut self) {
        for run in self.runs.drain(..) {
            run.live.store(false, Ordering::Release);
        }
    }
    pub fn tick(&mut self, context: &Context, now: Instant) -> Vec<Event> {
        let mut events = Vec::new();
        let mut retained = Vec::new();
        for mut run in self.runs.drain(..) {
            let fail = if &run.context != context {
                Some("Control context changed".into())
            } else {
                match &run.waiting {
                    Wait::Ready(_) => None,
                    Wait::Reply(receiver, deadline) => match receiver.try_recv() {
                        Ok(Ok(_)) => {
                            run.waiting = Wait::Ready(now);
                            None
                        }
                        Ok(Err(error)) => Some(error),
                        Err(mpsc::TryRecvError::Disconnected) => {
                            Some("Action delivery disconnected".into())
                        }
                        Err(mpsc::TryRecvError::Empty) if now >= *deadline => {
                            Some("Action timed out".into())
                        }
                        Err(mpsc::TryRecvError::Empty) => None,
                    },
                }
            };
            if let Some(error) = fail {
                run.live.store(false, Ordering::Release);
                events.push(Event::Status(format!(
                    "{} stopped at step {}. {error}",
                    run.name, run.position
                )));
                continue;
            }
            if !matches!(run.waiting,Wait::Ready(at) if now>=at) {
                retained.push(run);
                continue;
            }
            let Some((location, binding)) = run.steps.pop_front() else {
                run.live.store(false, Ordering::Release);
                events.push(Event::Finished {
                    origin: run.origin,
                    state: run.state,
                    message: format!("{} completed", run.name),
                });
                continue;
            };
            run.position += 1;
            if binding.kind == "delay" {
                let Some(ms) = binding.value.parse::<u64>().ok().filter(|ms| *ms <= 60_000) else {
                    run.live.store(false, Ordering::Release);
                    events.push(Event::Status(format!(
                        "{} stopped at step {}. Delay must be 0–60000 ms",
                        run.name, run.position
                    )));
                    continue;
                };
                run.waiting = Wait::Ready(now + Duration::from_millis(ms));
                events.push(Event::Status(format!("{} · delay {ms} ms", run.name)));
            } else {
                let (sender, receiver) = mpsc::channel();
                run.waiting = Wait::Reply(receiver, now + STEP_TIMEOUT);
                events.push(Event::Dispatch {
                    id: run.id,
                    context: run.context.clone(),
                    location,
                    binding,
                    direction: run.direction,
                    ticks: run.ticks,
                    reply: Reply {
                        sender,
                        live: Arc::clone(&run.live),
                    },
                });
            }
            retained.push(run);
        }
        self.runs = retained;
        events
    }
}
impl Drop for Runner {
    fn drop(&mut self) {
        self.cancel();
    }
}

#[derive(Clone, Copy)]
enum Phase {
    First(Instant),
    Between(Instant),
    Second(Instant),
    Held,
}
struct Pending {
    address: ControlAddress,
    context: Context,
    binding: BindingEditor,
    phase: Phase,
}
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Delivery {
    Tap,
    Down,
    Up,
}
pub struct Fired {
    pub delivery: Delivery,
    pub address: ControlAddress,
    pub context: Context,
    pub source: BindingEditor,
    pub index: usize,
    pub binding: BindingEditor,
}
#[derive(Default)]
pub struct Gestures {
    pending: Vec<Pending>,
}
impl Gestures {
    fn slot(binding: &BindingEditor, index: usize) -> Option<BindingEditor> {
        binding
            .steps()
            .get(index)
            .filter(|child| child.kind != "empty")
            .cloned()
    }
    fn fired(pending: &Pending, index: usize) -> Option<Fired> {
        Some(Fired {
            delivery: Delivery::Tap,
            address: pending.address,
            context: pending.context.clone(),
            source: pending.binding.clone(),
            index,
            binding: Self::slot(&pending.binding, index)?,
        })
    }
    pub fn cancel(&mut self) {
        self.pending.clear();
    }
    pub fn cancel_key(&mut self, address: ControlAddress) {
        self.pending.retain(|pending| pending.address != address);
    }
    pub fn active(&self) -> bool {
        !self.pending.is_empty()
    }
    pub fn handles(&self, address: ControlAddress) -> bool {
        self.pending
            .iter()
            .any(|pending| pending.address == address)
    }
    pub fn event(
        &mut self,
        address: ControlAddress,
        binding: BindingEditor,
        context: Context,
        down: bool,
        now: Instant,
    ) -> Vec<Fired> {
        self.pending.retain(|pending| {
            pending.context == context
                && (pending.address != address || pending.binding.same_action_tree(&binding))
        });
        let mut fired = self.tick(&context, now);
        let position = self
            .pending
            .iter()
            .position(|pending| pending.address == address);
        if down {
            if let Some(position) = position {
                if matches!(self.pending[position].phase, Phase::Between(_)) {
                    self.pending[position].phase = Phase::Second(now);
                }
            } else if binding.kind == "key_gestures" {
                self.pending.push(Pending {
                    address,
                    context,
                    binding,
                    phase: Phase::First(now),
                });
            }
        } else if let Some(position) = position {
            let pending = &mut self.pending[position];
            match pending.phase {
                Phase::Held => {
                    let pending = self.pending.remove(position);
                    if let Some(mut action) = Self::fired(&pending, 2)
                        && action.binding.kind == "plugin"
                    {
                        action.delivery = Delivery::Up;
                        fired.push(action);
                    }
                }
                Phase::Second(_) => {
                    let pending = self.pending.remove(position);
                    fired.extend(Self::fired(&pending, 1));
                }
                Phase::First(_) => {
                    if Self::slot(&pending.binding, 1).is_some() {
                        pending.phase = Phase::Between(now + DOUBLE_PRESS);
                    } else {
                        let pending = self.pending.remove(position);
                        fired.extend(Self::fired(&pending, 0));
                    }
                }
                Phase::Between(_) => {}
            }
        }
        fired
    }
    pub fn tick(&mut self, context: &Context, now: Instant) -> Vec<Fired> {
        let mut fired = Vec::new();
        let mut retained = Vec::new();
        for mut pending in self.pending.drain(..) {
            if &pending.context != context {
                continue;
            }
            match pending.phase {
                Phase::First(start) | Phase::Second(start)
                    if now.saturating_duration_since(start) >= HOLD
                        && Self::slot(&pending.binding, 2).is_some() =>
                {
                    if let Some(mut action) = Self::fired(&pending, 2) {
                        if action.binding.kind == "plugin" {
                            action.delivery = Delivery::Down;
                        }
                        fired.push(action);
                    }
                    pending.phase = Phase::Held;
                }
                Phase::Between(deadline) if now >= deadline => {
                    fired.extend(Self::fired(&pending, 0));
                    continue;
                }
                _ => {}
            }
            retained.push(pending);
        }
        self.pending = retained;
        fired
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn context() -> Context {
        ("profile".into(), "page".into())
    }
    fn address() -> ControlAddress {
        ControlAddress::Key { column: 0, row: 0 }
    }
    fn action(kind: &str, value: &str) -> BindingEditor {
        BindingEditor::new(kind, "", value)
    }
    fn root(kind: &str, steps: Vec<BindingEditor>) -> Origin {
        let mut b = action(kind, "");
        b.replace_steps(steps);
        Origin::root(
            BindingLocation {
                context: context(),
                address: address(),
                pinned: false,
                layer: None,
                path: Vec::new(),
            },
            b,
        )
    }
    fn dispatch(events: Vec<Event>) -> (BindingEditor, Reply) {
        let mut events = events.into_iter();
        match events.next().unwrap() {
            Event::Dispatch { binding, reply, .. } => {
                assert!(events.next().is_none());
                (binding, reply)
            }
            _ => panic!("expected action delivery"),
        }
    }
    #[test]
    fn sequences_wait_for_completion_then_delay_and_abort_on_failure() {
        let now = Instant::now();
        let mut runner = Runner::default();
        runner
            .start(
                root(
                    "sequence",
                    vec![
                        action("volume", "5"),
                        action("delay", "100"),
                        action("mute", ""),
                        action("play", ""),
                    ],
                ),
                DialDirection::Press,
                1,
                now,
            )
            .unwrap();
        let (first, reply) = dispatch(runner.tick(&context(), now));
        assert_eq!(first.kind, "volume");
        assert!(
            runner
                .tick(&context(), now + Duration::from_secs(1))
                .is_empty()
        );
        reply.finish(Ok("done".into()));
        assert!(matches!(
            runner
                .tick(&context(), now + Duration::from_secs(1))
                .as_slice(),
            [Event::Status(_)]
        ));
        assert!(
            runner
                .tick(&context(), now + Duration::from_millis(1099))
                .is_empty()
        );
        let (third, reply) = dispatch(runner.tick(&context(), now + Duration::from_millis(1100)));
        assert_eq!(third.kind, "mute");
        reply.finish(Err("fixture failure".into()));
        assert!(
            matches!(runner.tick(&context(),now+Duration::from_millis(1101)).as_slice(),[Event::Status(message)] if message.contains("fixture failure"))
        );
        assert!(!runner.active());
    }
    #[test]
    fn context_changes_cancel_pending_replies_and_switch_state_only_follows_success() {
        let now = Instant::now();
        let mut first = action("sequence", "");
        first.replace_steps(vec![action("mute", "")]);
        let mut second = action("sequence", "");
        second.replace_steps(vec![action("play", "")]);
        let mut runner = Runner::default();
        let mut origin = root("sequence_switch", vec![first, second]);
        origin.binding.set_setting("sequence_next", json!(1));
        runner.start(origin, DialDirection::Press, 1, now).unwrap();
        let (step, reply) = dispatch(runner.tick(&context(), now));
        assert_eq!(step.kind, "play");
        reply.finish(Ok("done".into()));
        assert!(
            matches!(runner.tick(&context(),now).as_slice(),[Event::Finished{state:Some(("sequence_next",value)),..}] if value==0)
        );
        runner
            .start(
                root("sequence", vec![action("mute", "")]),
                DialDirection::Press,
                1,
                now,
            )
            .unwrap();
        let (_, reply) = dispatch(runner.tick(&context(), now));
        runner.tick(&("profile".into(), "other".into()), now);
        assert!(!reply.active());
        assert!(!runner.active());
    }
    #[test]
    fn random_action_respects_previous_choice() {
        let now = Instant::now();
        let mut origin = root(
            "random_action",
            vec![action("mute", ""), action("play", "")],
        );
        origin.binding.set_setting("avoid_repeat", json!(true));
        origin.binding.set_setting("random_last", json!(0));
        let mut runner = Runner::default();
        runner.start(origin, DialDirection::Press, 1, now).unwrap();
        let (step, reply) = dispatch(runner.tick(&context(), now));
        assert_eq!(step.kind, "play");
        reply.finish(Ok("done".into()));
        assert!(
            matches!(runner.tick(&context(),now).as_slice(),[Event::Finished{state:Some(("random_last",value)),..}] if value==1)
        );
    }
    #[test]
    fn gestures_choose_press_double_and_hold_without_duplicate_delivery() {
        let now = Instant::now();
        let mut binding = action("key_gestures", "");
        binding.replace_steps(vec![
            action("play", ""),
            action("mute", ""),
            action("next_track", ""),
        ]);
        let mut gestures = Gestures::default();
        let event = |gestures: &mut Gestures, down, ms| {
            gestures.event(
                address(),
                binding.clone(),
                context(),
                down,
                now + Duration::from_millis(ms),
            )
        };
        assert!(event(&mut gestures, true, 0).is_empty());
        assert!(event(&mut gestures, false, 10).is_empty());
        assert!(
            gestures
                .tick(&context(), now + Duration::from_millis(259))
                .is_empty()
        );
        assert_eq!(
            gestures.tick(&context(), now + Duration::from_millis(260))[0]
                .binding
                .kind,
            "play"
        );
        event(&mut gestures, true, 300);
        event(&mut gestures, false, 310);
        event(&mut gestures, true, 400);
        assert_eq!(event(&mut gestures, false, 410)[0].binding.kind, "mute");
        event(&mut gestures, true, 600);
        assert_eq!(
            gestures.tick(&context(), now + Duration::from_millis(1150))[0]
                .binding
                .kind,
            "next_track"
        );
        assert!(event(&mut gestures, false, 1200).is_empty());
        event(&mut gestures, true, 1300);
        assert!(
            gestures
                .tick(
                    &("p".into(), "other".into()),
                    now + Duration::from_millis(2000)
                )
                .is_empty()
        );
        assert!(!gestures.active());
    }
}
