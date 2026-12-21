use ab_glyph::{Font, FontArc, PxScale, ScaleFont, point};
use image::{Rgb, RgbImage, imageops};
use std::{path::Path, sync::OnceLock};
use streamlux_core::BindingEditor;
use streamlux_protocol::PixelSize;

fn font() -> &'static FontArc {
    static FONT: OnceLock<FontArc> = OnceLock::new();
    FONT.get_or_init(|| {
        FontArc::try_from_slice(include_bytes!(
            "../../../streamlux/fonts/Inter-Variable.ttf"
        ))
        .expect("bundled Inter font")
    })
}

pub fn key(binding: &BindingEditor, images: &Path, size: PixelSize) -> RgbImage {
    let (width, height) = (u32::from(size.width), u32::from(size.height));
    let color = match binding.kind.as_str() {
        "empty" => [28, 30, 31],
        "volume" | "mute" | "audio_device" | "audio_app" | "audio_output_cycle" => [22, 57, 51],
        "brightness" | "set_brightness" => [72, 56, 29],
        "page" | "back" | "page_home" => [40, 50, 80],
        _ => [40, 44, 49],
    };
    let mut frame = RgbImage::from_pixel(width, height, Rgb(color));
    // Artwork is content-addressed in old workspaces; never interpret an arbitrary path as an image.
    let name = binding.image.as_bytes();
    if name.len() == 68
        && name[..64].iter().all(u8::is_ascii_hexdigit)
        && name[64..] == *b".png"
        && let Ok(artwork) = image::open(images.join(&binding.image))
    {
        frame = imageops::resize(
            &artwork.to_rgb8(),
            width,
            height,
            imageops::FilterType::Lanczos3,
        );
    }
    if binding.show_title && binding.kind != "empty" {
        let title = if binding.title.is_empty() {
            crate::actions::label(binding)
        } else {
            &binding.title
        };
        let scale = (height as f32 * 0.17).clamp(10.0, 28.0);
        let scaled = font().as_scaled(PxScale::from(scale));
        let max_width = width as f32 - 8.0;
        let mut lines: Vec<String> = Vec::new();
        let mut line = String::new();
        let mut used = 0.0;
        for character in title.chars().take(80) {
            let advance = scaled.h_advance(scaled.glyph_id(character));
            if character == '\n' || used + advance > max_width && !line.is_empty() {
                lines.push(std::mem::take(&mut line));
                used = 0.0;
            }
            if lines.len() >= 3 {
                break;
            }
            if character != '\n' {
                line.push(character);
                used += advance;
            }
        }
        if !line.is_empty() && lines.len() < 3 {
            lines.push(line);
        }
        let line_height = scale * 1.12;
        let y = (height as f32 - lines.len() as f32 * line_height) * 0.5 + scaled.ascent();
        for (index, line) in lines.iter().enumerate() {
            let text_width: f32 = line
                .chars()
                .map(|ch| scaled.h_advance(scaled.glyph_id(ch)))
                .sum();
            let mut caret = point(
                (width as f32 - text_width) * 0.5,
                y + index as f32 * line_height,
            );
            for ch in line.chars() {
                let id = scaled.glyph_id(ch);
                let glyph = id.with_scale_and_position(scale, caret);
                caret.x += scaled.h_advance(id);
                if let Some(outline) = font().outline_glyph(glyph) {
                    let bounds = outline.px_bounds();
                    outline.draw(|x, y, coverage| {
                        let px = bounds.min.x as i32 + x as i32;
                        let py = bounds.min.y as i32 + y as i32;
                        if px >= 0 && py >= 0 && (px as u32) < width && (py as u32) < height {
                            let pixel = frame.get_pixel_mut(px as u32, py as u32);
                            for channel in &mut pixel.0 {
                                *channel = (f32::from(*channel) * (1.0 - coverage)
                                    + 245.0 * coverage)
                                    as u8;
                            }
                        }
                    });
                }
            }
        }
    }
    frame
}
