use crate::{DeviceSpec, Protocol};
use std::{error::Error, fmt};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Point {
    pub x: u16,
    pub y: u16,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TouchGesture {
    Tap(Point),
    Hold(Point),
    Swipe { start: Point, end: Point },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InputEvent {
    Key { index: u8, pressed: bool },
    TouchPoint { index: u8, pressed: bool },
    EncoderPress { index: u8, pressed: bool },
    EncoderTurn { index: u8, ticks: i8, held: bool },
    Touch(TouchGesture),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InputError {
    Truncated,
    InvalidLength,
    InvalidButtonState,
    InvalidCoordinate,
}

impl fmt::Display for InputError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Truncated => "truncated HID input report",
            Self::InvalidLength => "unexpected HID payload length",
            Self::InvalidButtonState => "invalid HID key state",
            Self::InvalidCoordinate => "touch coordinate outside the display",
        })
    }
}
impl Error for InputError {}

pub struct InputState {
    spec: DeviceSpec,
    buttons: Vec<bool>,
    encoders: Vec<bool>,
}

impl InputState {
    pub fn new(spec: DeviceSpec) -> Self {
        Self {
            spec,
            buttons: vec![false; spec.input_buttons() as usize],
            encoders: vec![false; spec.encoders as usize],
        }
    }

    /// Decode one report. Button snapshots are compared to the last complete report.
    /// A malformed snapshot never mutates the saved press state.
    pub fn decode(&mut self, report: &[u8]) -> Result<Vec<InputEvent>, InputError> {
        if report.is_empty() || report[0] != 0x01 {
            return Ok(Vec::new());
        }
        if self.spec.protocol != Protocol::Modern {
            let end = 1 + self.buttons.len();
            return self.button_changes(report.get(1..end).ok_or(InputError::Truncated)?);
        }
        let header = report.get(..4).ok_or(InputError::Truncated)?;
        let size = u16::from_le_bytes([header[2], header[3]]) as usize;
        let payload = report.get(4..4 + size).ok_or(InputError::Truncated)?;
        match header[1] {
            0x00 => self.button_changes(payload),
            0x02 if self.spec.touch_window => self.touch(payload),
            0x03 if self.spec.encoders > 0 => self.encoder_changes(payload),
            _ => Ok(Vec::new()),
        }
    }

    fn button_changes(&mut self, payload: &[u8]) -> Result<Vec<InputEvent>, InputError> {
        if payload.len() != self.buttons.len() {
            return Err(InputError::InvalidLength);
        }
        if payload.iter().any(|byte| *byte > 1) {
            return Err(InputError::InvalidButtonState);
        }
        let mut events = Vec::new();
        for (index, previous) in self.buttons.iter_mut().enumerate() {
            let wire = self
                .spec
                .wire_key(index as u8)
                .expect("valid logical button") as usize;
            let pressed = payload[wire] != 0;
            if pressed == *previous {
                continue;
            }
            *previous = pressed;
            let index = index as u8;
            let event = if index < self.spec.key_count() {
                InputEvent::Key { index, pressed }
            } else {
                InputEvent::TouchPoint {
                    index: index - self.spec.key_count(),
                    pressed,
                }
            };
            events.push(event);
        }
        Ok(events)
    }

    fn encoder_changes(&mut self, payload: &[u8]) -> Result<Vec<InputEvent>, InputError> {
        let (&kind, states) = payload.split_first().ok_or(InputError::Truncated)?;
        if states.len() != self.encoders.len() {
            return Err(InputError::InvalidLength);
        }
        match kind {
            0 => {
                if states.iter().any(|byte| *byte > 1) {
                    return Err(InputError::InvalidButtonState);
                }
                let mut events = Vec::new();
                for (index, (state, previous)) in states.iter().zip(&mut self.encoders).enumerate()
                {
                    let pressed = *state != 0;
                    if pressed != *previous {
                        *previous = pressed;
                        events.push(InputEvent::EncoderPress {
                            index: index as u8,
                            pressed,
                        });
                    }
                }
                Ok(events)
            }
            1 => Ok(states
                .iter()
                .zip(&self.encoders)
                .enumerate()
                .filter_map(|(index, (&raw, &held))| {
                    let ticks = i8::from_ne_bytes([raw]);
                    (ticks != 0).then_some(InputEvent::EncoderTurn {
                        index: index as u8,
                        ticks,
                        held,
                    })
                })
                .collect()),
            _ => Ok(Vec::new()),
        }
    }

    fn touch(&self, payload: &[u8]) -> Result<Vec<InputEvent>, InputError> {
        let kind = *payload.first().ok_or(InputError::Truncated)?;
        if !matches!(kind, 1..=3) {
            return Ok(Vec::new());
        }
        let start = self.point(payload, 2)?;
        let gesture = match kind {
            1 => TouchGesture::Tap(start),
            2 => TouchGesture::Hold(start),
            3 => TouchGesture::Swipe {
                start,
                end: self.point(payload, 6)?,
            },
            _ => unreachable!(),
        };
        Ok(vec![InputEvent::Touch(gesture)])
    }

    fn point(&self, payload: &[u8], offset: usize) -> Result<Point, InputError> {
        let bytes = payload
            .get(offset..offset + 4)
            .ok_or(InputError::Truncated)?;
        let point = Point {
            x: u16::from_le_bytes([bytes[0], bytes[1]]),
            y: u16::from_le_bytes([bytes[2], bytes[3]]),
        };
        let size = self
            .spec
            .window_image
            .expect("touch windows have dimensions");
        if point.x >= size.width || point.y >= size.height {
            return Err(InputError::InvalidCoordinate);
        }
        Ok(point)
    }

    /// Release every held control when the connection is lost or the profile context changes.
    pub fn release_all(&mut self) -> Vec<InputEvent> {
        let mut released = Vec::new();
        for (index, pressed) in self.buttons.iter_mut().enumerate() {
            if !std::mem::take(pressed) {
                continue;
            }
            let index = index as u8;
            released.push(if index < self.spec.key_count() {
                InputEvent::Key {
                    index,
                    pressed: false,
                }
            } else {
                InputEvent::TouchPoint {
                    index: index - self.spec.key_count(),
                    pressed: false,
                }
            });
        }
        for (index, pressed) in self.encoders.iter_mut().enumerate() {
            if std::mem::take(pressed) {
                released.push(InputEvent::EncoderPress {
                    index: index as u8,
                    pressed: false,
                });
            }
        }
        released
    }
}
