use std::{
    cell::{Cell, RefCell},
    collections::VecDeque,
    time::Duration,
};
use streamlux_platform::{DeckError, DeckSession, HidTransport};
use streamlux_protocol::{DeviceModel, InputEvent};

#[derive(Default)]
struct FakeHid {
    input: RefCell<VecDeque<Vec<u8>>>,
    output: RefCell<Vec<Vec<u8>>>,
    feature: RefCell<Vec<Vec<u8>>>,
    short: Cell<bool>,
}
impl HidTransport for &FakeHid {
    fn read_report(&self, buffer: &mut [u8], _timeout: Duration) -> Result<usize, DeckError> {
        let Some(report) = self.input.borrow_mut().pop_front() else {
            return Ok(0);
        };
        buffer[..report.len()].copy_from_slice(&report);
        Ok(report.len())
    }
    fn write_report(&self, report: &[u8]) -> Result<usize, DeckError> {
        self.output.borrow_mut().push(report.to_vec());
        Ok(if self.short.get() {
            report.len() - 1
        } else {
            report.len()
        })
    }
    fn read_feature(&self, report: &mut [u8]) -> Result<usize, DeckError> {
        let expected = [6, 4, b'T', b'E', b'S', b'T'];
        report[..expected.len()].copy_from_slice(&expected);
        Ok(expected.len())
    }
    fn write_feature(&self, report: &[u8]) -> Result<(), DeckError> {
        self.feature.borrow_mut().push(report.to_vec());
        Ok(())
    }
}
#[test]
fn production_session_uses_wire_packets_and_stops_on_short_write() {
    let hid = FakeHid::default();
    hid.input
        .borrow_mut()
        .push_back(vec![1, 3, 5, 0, 1, 5, 0xff, 0, 0]);
    let mut deck = DeckSession::new(DeviceModel::Plus.spec(), &hid);
    assert_eq!(
        deck.read_events(Duration::from_millis(50)).unwrap(),
        [
            InputEvent::EncoderTurn {
                index: 0,
                ticks: 5,
                held: false
            },
            InputEvent::EncoderTurn {
                index: 1,
                ticks: -1,
                held: false
            }
        ]
    );
    assert!(
        deck.read_events(Duration::from_millis(50))
            .unwrap()
            .is_empty()
    );
    assert_eq!(
        deck.query_identity(streamlux_protocol::IdentityQuery::SerialNumber)
            .unwrap(),
        "TEST"
    );
    deck.set_brightness(65).unwrap();
    assert_eq!(&hid.feature.borrow()[0][..3], &[3, 8, 65]);
    deck.write_key_image(0, &vec![0xab; 1500]).unwrap();
    assert_eq!(hid.output.borrow().len(), 2);
    hid.short.set(true);
    assert!(matches!(
        deck.write_key_image(0, &vec![0xab; 1500]),
        Err(DeckError::ShortWrite { .. })
    ));
    assert_eq!(hid.output.borrow().len(), 3);
}

#[test]
fn galleon_host_mode_waits_and_redraws_after_timeout() {
    use streamlux_platform::{HostMode, HostStep};
    let mut host = HostMode::new();
    let step = |ms| Duration::from_millis(ms);
    assert_eq!(
        host.update(step(0)),
        HostStep {
            ping: false,
            ready: false,
            redraw: false
        }
    );
    assert_eq!(
        host.update(step(199)),
        HostStep {
            ping: false,
            ready: false,
            redraw: false
        }
    );
    assert_eq!(
        host.update(step(200)),
        HostStep {
            ping: true,
            ready: false,
            redraw: false
        }
    );
    assert_eq!(
        host.update(step(700)),
        HostStep {
            ping: true,
            ready: false,
            redraw: false
        }
    );
    assert_eq!(
        host.update(step(1200)),
        HostStep {
            ping: true,
            ready: true,
            redraw: true
        }
    );
    assert_eq!(
        host.update(step(1400)),
        HostStep {
            ping: false,
            ready: true,
            redraw: false
        }
    );
    assert_eq!(
        host.update(step(3200)),
        HostStep {
            ping: true,
            ready: false,
            redraw: false
        }
    );
    assert_eq!(
        host.update(step(3700)),
        HostStep {
            ping: true,
            ready: false,
            redraw: false
        }
    );
    assert_eq!(
        host.update(step(4200)),
        HostStep {
            ping: true,
            ready: true,
            redraw: true
        }
    );
}
