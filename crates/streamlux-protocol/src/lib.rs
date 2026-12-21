//! Streamlux-owned Stream Deck wire protocol. No device I/O is performed here.
mod device;
mod identity;
mod input;
mod output;

pub use device::{DeviceModel, DeviceSpec, EncoderLights, ImageEncoding, PixelSize, Protocol};
pub use identity::IdentityQuery;
pub use input::{InputError, InputEvent, InputState, Point, TouchGesture};
pub use output::{
    ImageRegion, OutputError, brightness_report, encode_key_image, encode_window_image,
    encoder_light_reports, keepalive_report, key_color_report, key_image_reports,
    partial_window_reports, show_logo_report, window_image_reports,
};
