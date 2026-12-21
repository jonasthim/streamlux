//! Confirmation for irreversible desktop session actions.
use std::time::{Duration, Instant};
use streamlux_core::{BindingEditor, ControlAddress};
use streamlux_platform::system::Action;

pub const HOLD_DURATION: Duration = Duration::from_millis(1600);
#[derive(Debug)]
pub struct Hold {
    pub address: ControlAddress,
    pub binding: BindingEditor,
    context: (String, String),
    started: Instant,
    action: Action,
}
impl Hold {
    pub fn begin(
        address: ControlAddress,
        binding: BindingEditor,
        context: (String, String),
        now: Instant,
    ) -> Option<Self> {
        let action = Action::from_kind(&binding.kind).filter(|action| action.requires_hold())?;
        Some(Self {
            address,
            binding,
            context,
            started: now,
            action,
        })
    }
    pub fn percent(&self, now: Instant) -> u8 {
        (now.saturating_duration_since(self.started).as_millis() * 100 / HOLD_DURATION.as_millis())
            .min(100) as u8
    }
    pub fn confirm(
        self,
        current: &BindingEditor,
        context: &(String, String),
        now: Instant,
    ) -> Option<Action> {
        (self.binding == *current
            && self.context == *context
            && now.saturating_duration_since(self.started) >= HOLD_DURATION)
            .then_some(self.action)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn shutdown_requires_a_long_release_on_the_original_page_and_binding() {
        let now = Instant::now();
        let context = ("profile".into(), "page".into());
        let address = ControlAddress::Key { column: 0, row: 0 };
        let shutdown = BindingEditor::new("session_shutdown", "Shutdown", "");
        let begin = || Hold::begin(address, shutdown.clone(), context.clone(), now).unwrap();
        assert_eq!(begin().percent(now + Duration::from_millis(800)), 50);
        assert_eq!(begin().percent(now + HOLD_DURATION), 100);
        assert_eq!(
            begin().confirm(&shutdown, &context, now + Duration::from_millis(1599)),
            None
        );
        assert_eq!(
            begin().confirm(
                &BindingEditor::new("session_restart", "Restart", ""),
                &context,
                now + HOLD_DURATION
            ),
            None
        );
        assert_eq!(
            begin().confirm(
                &shutdown,
                &("profile".into(), "other".into()),
                now + HOLD_DURATION
            ),
            None
        );
        assert_eq!(
            begin().confirm(&shutdown, &context, now + HOLD_DURATION),
            Some(Action::Shutdown)
        );
    }
}
