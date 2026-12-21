use crate::{DeviceSpec, EncoderLights, ImageEncoding, PixelSize, Protocol};
use image::{
    ExtendedColorType, ImageEncoder, RgbImage,
    codecs::{bmp::BmpEncoder, jpeg::JpegEncoder},
    imageops,
};
use std::{error::Error, fmt, io::Cursor};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ImageRegion {
    pub x: u16,
    pub y: u16,
    pub width: u16,
    pub height: u16,
}

#[derive(Debug)]
pub enum OutputError {
    Unsupported,
    InvalidKey,
    InvalidBrightness,
    InvalidImage,
    InvalidRegion,
    ImageTooLarge,
    Encode(image::ImageError),
}

impl fmt::Display for OutputError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Unsupported => f.write_str("this device does not support the requested output"),
            Self::InvalidKey => f.write_str("key is outside the device layout"),
            Self::InvalidBrightness => f.write_str("brightness must be between 0 and 100"),
            Self::InvalidImage => f.write_str("image does not match the device display dimensions"),
            Self::InvalidRegion => f.write_str("image region is outside the device display"),
            Self::ImageTooLarge => f.write_str("image exceeds the HID transfer chunk limit"),
            Self::Encode(error) => write!(f, "could not encode device image: {error}"),
        }
    }
}
impl Error for OutputError {}
impl From<image::ImageError> for OutputError {
    fn from(error: image::ImageError) -> Self {
        Self::Encode(error)
    }
}

fn report(size: usize, prefix: &[u8]) -> Vec<u8> {
    let mut buffer = vec![0; size];
    buffer[..prefix.len()].copy_from_slice(prefix);
    buffer
}

pub fn brightness_report(spec: DeviceSpec, percent: u8) -> Result<Vec<u8>, OutputError> {
    if spec.key_image.is_none() {
        return Err(OutputError::Unsupported);
    }
    if percent > 100 {
        return Err(OutputError::InvalidBrightness);
    }
    Ok(match spec.protocol {
        Protocol::Modern => report(spec.feature_report_size(), &[0x03, 0x08, percent]),
        Protocol::Original | Protocol::Mini => report(
            spec.feature_report_size(),
            &[0x05, 0x55, 0xaa, 0xd1, 0x01, percent],
        ),
    })
}

pub fn show_logo_report(spec: DeviceSpec) -> Result<Vec<u8>, OutputError> {
    if spec.key_image.is_none() {
        return Err(OutputError::Unsupported);
    }
    Ok(match spec.protocol {
        Protocol::Modern => report(spec.feature_report_size(), &[0x03, 0x02]),
        Protocol::Original | Protocol::Mini => report(spec.feature_report_size(), &[0x0b, 0x63]),
    })
}

pub fn key_color_report(spec: DeviceSpec, key: u8, rgb: [u8; 3]) -> Result<Vec<u8>, OutputError> {
    if spec.protocol != Protocol::Modern || spec.key_image.is_none() {
        return Err(OutputError::Unsupported);
    }
    let wire = spec.wire_key(key).ok_or(OutputError::InvalidKey)?;
    Ok(report(
        spec.feature_report_size(),
        &[0x03, 0x06, wire, rgb[0], rgb[1], rgb[2]],
    ))
}

fn encode_image(
    image: &RgbImage,
    size: PixelSize,
    rotation: u16,
    encoding: ImageEncoding,
) -> Result<Vec<u8>, OutputError> {
    if image.dimensions() != (u32::from(size.width), u32::from(size.height)) {
        return Err(OutputError::InvalidImage);
    }
    let rotated = match rotation {
        0 => image.clone(),
        90 => imageops::rotate90(image),
        180 => imageops::rotate180(image),
        _ => return Err(OutputError::InvalidImage),
    };
    let (width, height) = rotated.dimensions();
    let mut buffer = Vec::new();
    match encoding {
        ImageEncoding::Bmp => BmpEncoder::new(&mut Cursor::new(&mut buffer)).write_image(
            rotated.as_raw(),
            width,
            height,
            ExtendedColorType::Rgb8,
        )?,
        ImageEncoding::Jpeg => JpegEncoder::new_with_quality(&mut buffer, 90).write_image(
            rotated.as_raw(),
            width,
            height,
            ExtendedColorType::Rgb8,
        )?,
    }
    Ok(buffer)
}

pub fn encode_key_image(spec: DeviceSpec, image: &RgbImage) -> Result<Vec<u8>, OutputError> {
    let size = spec.key_image.ok_or(OutputError::Unsupported)?;
    encode_image(image, size, spec.key_rotation, spec.key_encoding)
}

pub fn encode_window_image(spec: DeviceSpec, image: &RgbImage) -> Result<Vec<u8>, OutputError> {
    let size = spec.window_image.ok_or(OutputError::Unsupported)?;
    encode_image(image, size, spec.window_rotation, ImageEncoding::Jpeg)
}

/// The protocol's modern reports include chunk length and a 16-bit sequence index.
fn modern_image_reports(
    spec: DeviceSpec,
    command: u8,
    target: u8,
    image: &[u8],
) -> Result<Vec<Vec<u8>>, OutputError> {
    if image.is_empty() {
        return Err(OutputError::InvalidImage);
    }
    let report_size = spec.output_report_size();
    let chunk_size = report_size - 8;
    let count = image.len().div_ceil(chunk_size);
    if count > u16::MAX as usize + 1 {
        return Err(OutputError::ImageTooLarge);
    }
    Ok(image
        .chunks(chunk_size)
        .enumerate()
        .map(|(index, chunk)| {
            let mut buffer = report(
                report_size,
                &[0x02, command, target, u8::from(index + 1 == count)],
            );
            buffer[4..6].copy_from_slice(&(chunk.len() as u16).to_le_bytes());
            buffer[6..8].copy_from_slice(&(index as u16).to_le_bytes());
            buffer[8..8 + chunk.len()].copy_from_slice(chunk);
            buffer
        })
        .collect())
}

pub fn key_image_reports(
    spec: DeviceSpec,
    key: u8,
    image: &[u8],
) -> Result<Vec<Vec<u8>>, OutputError> {
    if spec.key_image.is_none() {
        return Err(OutputError::Unsupported);
    }
    if key >= spec.key_count() {
        return Err(OutputError::InvalidKey);
    }
    let wire = spec.wire_key(key).ok_or(OutputError::InvalidKey)?;
    if spec.protocol == Protocol::Modern {
        return modern_image_reports(spec, 0x07, wire, image);
    }
    if image.is_empty() {
        return Err(OutputError::InvalidImage);
    }
    let report_size = spec.output_report_size();
    let chunk_size = if spec.protocol == Protocol::Original {
        // 2017 devices use two equal transport halves of one 72x72 BMP.
        if image.len() != 54 + 72 * 72 * 3 || !image.starts_with(b"BM") {
            return Err(OutputError::InvalidImage);
        }
        image.len() / 2
    } else {
        report_size - 16
    };
    let count = image.len().div_ceil(chunk_size);
    if count > 256 {
        return Err(OutputError::ImageTooLarge);
    }
    Ok(image
        .chunks(chunk_size)
        .enumerate()
        .map(|(index, chunk)| {
            let last = u8::from(index + 1 == count);
            let header = if spec.protocol == Protocol::Original {
                [0x02, 0x01, index as u8 + 1, 0, index as u8, wire + 1]
            } else {
                [0x02, 0x01, index as u8, 0, last, wire]
            };
            let mut buffer = report(report_size, &header);
            buffer[16..16 + chunk.len()].copy_from_slice(chunk);
            buffer
        })
        .collect())
}

pub fn window_image_reports(spec: DeviceSpec, image: &[u8]) -> Result<Vec<Vec<u8>>, OutputError> {
    let size = spec.window_image.ok_or(OutputError::Unsupported)?;
    if spec.partial_window {
        // The Plus family was tested with the region upload command even for a full strip.
        return partial_window_reports(
            spec,
            ImageRegion {
                x: 0,
                y: 0,
                width: size.width,
                height: size.height,
            },
            image,
        );
    }
    modern_image_reports(spec, 0x0b, 0, image)
}

pub fn partial_window_reports(
    spec: DeviceSpec,
    region: ImageRegion,
    image: &[u8],
) -> Result<Vec<Vec<u8>>, OutputError> {
    let size = spec.window_image.ok_or(OutputError::Unsupported)?;
    if spec.protocol != Protocol::Modern {
        return Err(OutputError::Unsupported);
    }
    if region.width == 0
        || region.height == 0
        || u32::from(region.x) + u32::from(region.width) > u32::from(size.width)
        || u32::from(region.y) + u32::from(region.height) > u32::from(size.height)
    {
        return Err(OutputError::InvalidRegion);
    }
    if image.is_empty() {
        return Err(OutputError::InvalidImage);
    }
    let report_size = spec.output_report_size();
    let chunk_size = report_size - 16;
    let count = image.len().div_ceil(chunk_size);
    if count > u16::MAX as usize + 1 {
        return Err(OutputError::ImageTooLarge);
    }
    Ok(image
        .chunks(chunk_size)
        .enumerate()
        .map(|(index, chunk)| {
            let mut buffer = report(report_size, &[0x02, 0x0c]);
            buffer[2..4].copy_from_slice(&region.x.to_le_bytes());
            buffer[4..6].copy_from_slice(&region.y.to_le_bytes());
            buffer[6..8].copy_from_slice(&region.width.to_le_bytes());
            buffer[8..10].copy_from_slice(&region.height.to_le_bytes());
            buffer[10] = u8::from(index + 1 == count);
            buffer[11..13].copy_from_slice(&(index as u16).to_le_bytes());
            buffer[13..15].copy_from_slice(&(chunk.len() as u16).to_le_bytes());
            buffer[16..16 + chunk.len()].copy_from_slice(chunk);
            buffer
        })
        .collect())
}

/// Galleon host-mode keepalive, recovered for the separate Stream Deck interface.
pub fn keepalive_report(spec: DeviceSpec) -> Result<Vec<u8>, OutputError> {
    if !spec.host_keepalive {
        return Err(OutputError::Unsupported);
    }
    Ok(report(spec.feature_report_size(), &[0x03, 0x27]))
}

/// Produce LED reports for the two device-specific encoder designs.
/// Studio ring and knob commands use output reports; Galleon LED commands are feature reports.
pub fn encoder_light_reports(
    spec: DeviceSpec,
    index: u8,
    level: u8,
    rgb: [u8; 3],
) -> Result<Vec<Vec<u8>>, OutputError> {
    if index >= spec.encoders {
        return Err(OutputError::InvalidKey);
    }
    if level > 100 {
        return Err(OutputError::InvalidBrightness);
    }
    match spec.encoder_lights {
        EncoderLights::None => Err(OutputError::Unsupported),
        EncoderLights::Studio => {
            let lit = (u16::from(level) * 20).div_ceil(100) as usize;
            let mut ring = vec![0x02, 0x0f, index];
            for i in 0..20 {
                ring.extend_from_slice(if i < lit { &rgb } else { &[0, 0, 0] });
            }
            Ok(vec![ring, vec![0x02, 0x10, index, rgb[0], rgb[1], rgb[2]]])
        }
        EncoderLights::Galleon => {
            let leds = if index == 0 {
                [5, 4, 7, 6]
            } else {
                [3, 2, 1, 0]
            };
            let lit = (u16::from(level) * 4).div_ceil(100) as usize;
            Ok(leds
                .into_iter()
                .enumerate()
                .map(|(position, led)| {
                    let color = if position < lit { rgb } else { [0, 0, 0] };
                    report(
                        spec.feature_report_size(),
                        &[0x03, 0x24, led, color[0], color[1], color[2]],
                    )
                })
                .collect())
        }
    }
}
