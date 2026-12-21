//! Read-only feature report queries for USB identity and firmware.
use crate::{DeviceSpec, Protocol};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum IdentityQuery {
    SerialNumber,
    FirmwareVersion,
}

impl IdentityQuery {
    pub const fn report_id(self, spec: DeviceSpec) -> u8 {
        match (spec.protocol, self) {
            (Protocol::Modern, Self::SerialNumber) => 0x06,
            (Protocol::Modern, Self::FirmwareVersion) => 0x05,
            (Protocol::Original | Protocol::Mini, Self::SerialNumber) => 0x03,
            (Protocol::Original, Self::FirmwareVersion) => 0x04,
            (Protocol::Mini, Self::FirmwareVersion) => 0xa1,
        }
    }

    pub fn request(self, spec: DeviceSpec) -> Vec<u8> {
        let mut bytes = vec![0; spec.feature_report_size()];
        bytes[0] = self.report_id(spec);
        bytes
    }

    pub fn decode(self, spec: DeviceSpec, report: &[u8]) -> Option<String> {
        if report.first() != Some(&self.report_id(spec)) {
            return None;
        }
        let field = match (spec.protocol, self) {
            (Protocol::Modern, Self::SerialNumber) => {
                let size = usize::from(*report.get(1)?);
                if !(1..=30).contains(&size) {
                    return None;
                }
                report.get(2..2 + size)?
            }
            (Protocol::Modern, Self::FirmwareVersion) => {
                if *report.get(1)? < 4 {
                    return None;
                }
                let size = usize::from(report[1]) - 4;
                report.get(6..6 + size)?
            }
            (Protocol::Original | Protocol::Mini, _) => report.get(5..)?,
        };
        let end = field
            .iter()
            .position(|byte| *byte == 0)
            .unwrap_or(field.len());
        if end == 0
            || !field[..end]
                .iter()
                .all(|byte| byte.is_ascii_graphic() || *byte == b' ')
        {
            return None;
        }
        Some(String::from_utf8_lossy(&field[..end]).trim().to_owned())
    }
}
