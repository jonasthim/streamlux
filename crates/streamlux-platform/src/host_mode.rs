//! Timing for the Galleon 100's separate USB Stream Deck interface.
use std::time::Duration;

const OPEN_SETTLE: Duration = Duration::from_millis(200);
const PING_INTERVAL: Duration = Duration::from_millis(500);
const DISPLAY_SETTLE: Duration = Duration::from_secs(1);
const HOST_TIMEOUT: Duration = Duration::from_secs(2);

#[derive(Debug)]
pub struct HostMode {
    opened: Option<Duration>,
    last_ping: Option<Duration>,
    ready_at: Option<Duration>,
    ready: bool,
}
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct HostStep {
    pub ping: bool,
    pub ready: bool,
    pub redraw: bool,
}
impl HostMode {
    pub fn new() -> Self {
        Self {
            opened: None,
            last_ping: None,
            ready_at: None,
            ready: false,
        }
    }
    pub fn update(&mut self, now: Duration) -> HostStep {
        let opened = *self.opened.get_or_insert(now);
        if now.saturating_sub(opened) < OPEN_SETTLE {
            return HostStep {
                ping: false,
                ready: false,
                redraw: false,
            };
        }
        let elapsed = self.last_ping.map(|previous| now.saturating_sub(previous));
        let ping = elapsed.is_none_or(|value| value >= PING_INTERVAL);
        if ping {
            if elapsed.is_none_or(|value| value >= HOST_TIMEOUT) {
                self.ready = false;
                self.ready_at = Some(now + DISPLAY_SETTLE);
            }
            self.last_ping = Some(now);
        }
        let was_ready = self.ready;
        self.ready = self.ready_at.is_some_and(|deadline| now >= deadline);
        HostStep {
            ping,
            ready: self.ready,
            redraw: self.ready && !was_ready,
        }
    }
}
impl Default for HostMode {
    fn default() -> Self {
        Self::new()
    }
}
