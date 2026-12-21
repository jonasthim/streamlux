//! Linux USB HID discovery and connections for the Streamlux wire protocol.
pub mod application_windows;
pub mod applications;
pub mod artwork;
pub mod audio;
pub mod claude;
pub mod claude_focus;
pub mod desktop_instance;
pub mod home_assistant;
mod host_mode;
pub mod media;
pub mod releases;
pub mod sdk_inspector;
pub mod sdk_package;
pub mod sdk_resources;
pub mod sdk_transport;
pub mod system;
use hidapi::{BusType, HidApi, HidDevice, HidError};
pub use host_mode::{HostMode, HostStep};
use std::{error::Error, ffi::CString, fmt, time::Duration};
use streamlux_protocol::{
    DeviceModel, DeviceSpec, EncoderLights, IdentityQuery, InputError, InputEvent, InputState,
    OutputError, brightness_report, encoder_light_reports, keepalive_report, key_image_reports,
    window_image_reports,
};

// The TLS consumers share Rustls's process-wide provider.
fn init_tls() {
    let _ = rustls::crypto::aws_lc_rs::default_provider().install_default();
}

#[derive(Debug, Clone)]
pub struct DeckInfo {
    pub model: DeviceModel,
    pub vendor_id: u16,
    pub product_id: u16,
    pub path: CString,
    pub serial: Option<String>,
}

impl DeckInfo {
    pub fn spec(&self) -> DeviceSpec {
        self.model.spec()
    }
}

#[derive(Debug)]
pub enum DeckError {
    Hid(HidError),
    Input(InputError),
    Output(OutputError),
    IdentityChanged,
    InvalidIdentityReport,
    HostSettling,
    Clock(std::io::Error),
    ShortWrite { actual: usize, expected: usize },
}

impl fmt::Display for DeckError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Hid(error) => write!(f, "USB HID: {error}"),
            Self::Input(error) => write!(f, "USB input: {error}"),
            Self::Output(error) => write!(f, "USB output: {error}"),
            Self::IdentityChanged => f.write_str("the USB device changed while opening"),
            Self::InvalidIdentityReport => f.write_str("invalid device identity feature report"),
            Self::HostSettling => f.write_str("USB host mode is settling"),
            Self::Clock(error) => write!(f, "USB host clock: {error}"),
            Self::ShortWrite { actual, expected } => {
                write!(f, "USB output wrote {actual} of {expected} bytes")
            }
        }
    }
}
impl Error for DeckError {}
impl From<HidError> for DeckError {
    fn from(error: HidError) -> Self {
        Self::Hid(error)
    }
}
impl From<InputError> for DeckError {
    fn from(error: InputError) -> Self {
        Self::Input(error)
    }
}
impl From<OutputError> for DeckError {
    fn from(error: OutputError) -> Self {
        Self::Output(error)
    }
}

/// The same protocol session drives real USB and test transports.
pub trait HidTransport {
    fn read_report(&self, buffer: &mut [u8], timeout: Duration) -> Result<usize, DeckError>;
    fn write_report(&self, report: &[u8]) -> Result<usize, DeckError>;
    fn write_feature(&self, report: &[u8]) -> Result<(), DeckError>;
    fn read_feature(&self, report: &mut [u8]) -> Result<usize, DeckError>;
}

impl HidTransport for HidDevice {
    fn read_report(&self, buffer: &mut [u8], timeout: Duration) -> Result<usize, DeckError> {
        let millis = timeout.as_millis().min(i32::MAX as u128) as i32;
        Ok(self.read_timeout(buffer, millis)?)
    }
    fn write_report(&self, report: &[u8]) -> Result<usize, DeckError> {
        Ok(self.write(report)?)
    }
    fn write_feature(&self, report: &[u8]) -> Result<(), DeckError> {
        Ok(self.send_feature_report(report)?)
    }
    fn read_feature(&self, report: &mut [u8]) -> Result<usize, DeckError> {
        Ok(self.get_feature_report(report)?)
    }
}

pub struct DeviceManager {
    api: HidApi,
}

impl DeviceManager {
    pub fn new() -> Result<Self, DeckError> {
        Ok(Self {
            api: HidApi::new()?,
        })
    }

    /// Discovery only reads the USB device inventory and does not send output reports.
    pub fn enumerate(&mut self) -> Result<Vec<DeckInfo>, DeckError> {
        self.api.refresh_devices()?;
        Ok(self
            .api
            .device_list()
            .filter_map(|info| {
                if !matches!(info.bus_type(), BusType::Usb) || info.interface_number() != 0 {
                    return None;
                }
                let vendor_id = info.vendor_id();
                let product_id = info.product_id();
                let model = DeviceModel::from_usb(vendor_id, product_id)?;
                Some(DeckInfo {
                    model,
                    vendor_id,
                    product_id,
                    path: info.path().to_owned(),
                    serial: info
                        .serial_number()
                        .filter(|value| !value.is_empty())
                        .map(str::to_owned),
                })
            })
            .collect())
    }

    pub fn open(&self, deck: &DeckInfo) -> Result<DeckSession<HidDevice>, DeckError> {
        let handle = self.api.open_path(&deck.path)?;
        let current = handle.get_device_info()?;
        if current.vendor_id() != deck.vendor_id
            || current.product_id() != deck.product_id
            || current.interface_number() != 0
            || deck
                .serial
                .as_deref()
                .is_some_and(|serial| current.serial_number() != Some(serial))
        {
            return Err(DeckError::IdentityChanged);
        }
        Ok(DeckSession::new(deck.spec(), handle))
    }
}

pub struct DeckSession<T> {
    spec: DeviceSpec,
    transport: T,
    state: InputState,
    buffer: Vec<u8>,
    host_mode: Option<HostMode>,
    last_feature: std::cell::Cell<Option<std::time::Instant>>,
}

impl<T: HidTransport> DeckSession<T> {
    pub fn new(spec: DeviceSpec, transport: T) -> Self {
        Self {
            spec,
            transport,
            state: InputState::new(spec),
            buffer: vec![0; spec.input_report_size()],
            host_mode: spec.host_keepalive.then(HostMode::new),
            last_feature: std::cell::Cell::new(None),
        }
    }

    pub fn prepare_display(&mut self) -> Result<HostStep, DeckError> {
        let Some(host) = self.host_mode.as_mut() else {
            return Ok(HostStep {
                ping: false,
                ready: true,
                redraw: false,
            });
        };
        let mut time = libc::timespec {
            tv_sec: 0,
            tv_nsec: 0,
        };
        // CLOCK_BOOTTIME includes suspension. A firmware keepalive deadline expires during sleep.
        if unsafe { libc::clock_gettime(libc::CLOCK_BOOTTIME, &mut time) } != 0 {
            return Err(DeckError::Clock(std::io::Error::last_os_error()));
        }
        let step = host.update(Duration::new(time.tv_sec as u64, time.tv_nsec as u32));
        if step.ping {
            self.send_feature(&keepalive_report(self.spec)?)?;
        }
        Ok(step)
    }

    fn send_feature(&self, report: &[u8]) -> Result<(), DeckError> {
        if self.spec.host_keepalive
            && let Some(previous) = self.last_feature.get()
        {
            let wait = Duration::from_millis(2).saturating_sub(previous.elapsed());
            if !wait.is_zero() {
                std::thread::sleep(wait);
            }
        }
        self.transport.write_feature(report)?;
        self.last_feature.set(Some(std::time::Instant::now()));
        Ok(())
    }

    pub fn read_events(&mut self, timeout: Duration) -> Result<Vec<InputEvent>, DeckError> {
        let length = self.transport.read_report(&mut self.buffer, timeout)?;
        if length == 0 {
            return Ok(Vec::new());
        }
        let report = self.buffer.get(..length).ok_or(InputError::Truncated)?;
        Ok(self.state.decode(report)?)
    }

    pub fn query_identity(&self, query: IdentityQuery) -> Result<String, DeckError> {
        let mut report = query.request(self.spec);
        let length = self.transport.read_feature(&mut report)?;
        query
            .decode(
                self.spec,
                report
                    .get(..length)
                    .ok_or(DeckError::InvalidIdentityReport)?,
            )
            .ok_or(DeckError::InvalidIdentityReport)
    }

    pub fn release_inputs(&mut self) -> Vec<InputEvent> {
        self.state.release_all()
    }

    pub fn set_brightness(&mut self, percent: u8) -> Result<(), DeckError> {
        if !self.prepare_display()?.ready {
            return Err(DeckError::HostSettling);
        }
        self.send_feature(&brightness_report(self.spec, percent)?)
    }

    pub fn write_key_image(&mut self, key: u8, image: &[u8]) -> Result<(), DeckError> {
        self.write_reports(key_image_reports(self.spec, key, image)?)
    }

    pub fn write_window_image(&mut self, image: &[u8]) -> Result<(), DeckError> {
        self.write_reports(window_image_reports(self.spec, image)?)
    }

    pub fn set_encoder_lights(
        &mut self,
        index: u8,
        level: u8,
        rgb: [u8; 3],
    ) -> Result<(), DeckError> {
        let reports = encoder_light_reports(self.spec, index, level, rgb)?;
        if self.spec.encoder_lights == EncoderLights::Galleon {
            if !self.prepare_display()?.ready {
                return Err(DeckError::HostSettling);
            }
            for report in reports {
                self.send_feature(&report)?;
            }
            Ok(())
        } else {
            self.write_reports(reports)
        }
    }

    fn write_reports(&mut self, reports: Vec<Vec<u8>>) -> Result<(), DeckError> {
        for report in reports {
            if !self.prepare_display()?.ready {
                return Err(DeckError::HostSettling);
            }
            let actual = self.transport.write_report(&report)?;
            if actual != report.len() {
                return Err(DeckError::ShortWrite {
                    actual,
                    expected: report.len(),
                });
            }
        }
        Ok(())
    }
}

pub mod keyboard;
