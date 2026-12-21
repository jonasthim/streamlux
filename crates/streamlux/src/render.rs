use ab_glyph::{Font, FontArc, PxScale, ScaleFont, point};
use image::{GrayImage, Luma, Rgb, RgbImage, imageops};
use std::{
    collections::BTreeMap,
    path::Path,
    sync::{Mutex, OnceLock},
};
use streamlux_core::{BindingEditor, TitleStyle};
use streamlux_protocol::PixelSize;

pub(crate) fn font() -> &'static FontArc {
    static FONT: OnceLock<FontArc> = OnceLock::new();
    FONT.get_or_init(|| {
        FontArc::try_from_slice(include_bytes!(
            "../../../streamlux/fonts/Inter-Variable.ttf"
        ))
        .expect("bundled Inter font")
    })
}

fn title_font(style: &TitleStyle) -> FontArc {
    if style.family.is_none() && style.font_style.is_none() {
        return font().clone();
    }
    static FONTS: OnceLock<Mutex<BTreeMap<(String, String), FontArc>>> = OnceLock::new();
    let family = style.family.as_deref().unwrap_or("Inter");
    let typography = style.font_style.as_deref().unwrap_or("Regular");
    let key = (family.to_owned(), typography.to_owned());
    let mut fonts = FONTS
        .get_or_init(|| Mutex::new(BTreeMap::new()))
        .lock()
        .unwrap_or_else(|error| error.into_inner());
    if let Some(font) = fonts.get(&key) {
        return font.clone();
    }
    let resolved = std::process::Command::new("fc-match")
        .args(["--format=%{file}", &format!("{family}:style={typography}")])
        .output()
        .ok()
        .filter(|output| output.status.success())
        .and_then(|output| String::from_utf8(output.stdout).ok())
        .and_then(|path| {
            let path = Path::new(path.trim());
            path.metadata()
                .ok()
                .filter(|metadata| metadata.is_file() && metadata.len() <= 32 * 1024 * 1024)?;
            std::fs::read(path).ok()
        })
        .and_then(|bytes| FontArc::try_from_vec(bytes).ok())
        .unwrap_or_else(|| font().clone());
    if fonts.len() >= 32 {
        fonts.clear();
    }
    fonts.insert(key, resolved.clone());
    resolved
}

fn paint_key_title(frame: &mut RgbImage, title: &str, style: &TitleStyle) {
    let (width, height) = frame.dimensions();
    let scale = style
        .size
        .map(|size| {
            (size as f32 * width.min(height) as f32 / 72.0)
                .clamp(4.0, (height as f32 * 0.28).max(4.0))
        })
        .unwrap_or_else(|| (height as f32 * 0.17).clamp(10.0, 28.0));
    let font = title_font(style);
    let scaled = font.as_scaled(PxScale::from(scale));
    let stroke = style
        .outline
        .map(|size| {
            ((size as f32 * width.min(height) as f32 / 72.0).round() as i32)
                .min((scale / 3.0).ceil() as i32)
        })
        .unwrap_or(0);
    let max_width = (width as f32 - 8.0 - 2.0 * stroke as f32).max(1.0);
    let mut lines = Vec::new();
    let mut line = String::new();
    let mut used = 0.0;
    for character in title.chars().take(120) {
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
    let block = lines.len() as f32 * line_height;
    let top = match style.position.as_deref() {
        Some("top") => 3.0 + stroke as f32,
        Some("bottom") => (height as f32 - block - 3.0 - stroke as f32).max(0.0),
        _ => ((height as f32 - block) * 0.5).max(0.0),
    };
    let mut mask = GrayImage::new(width, height);
    for (index, line) in lines.iter().enumerate() {
        let text_width: f32 = line
            .chars()
            .map(|ch| scaled.h_advance(scaled.glyph_id(ch)))
            .sum();
        let baseline = top + scaled.ascent() + index as f32 * line_height;
        let left = (width as f32 - text_width) * 0.5;
        let mut caret = point(left, baseline);
        for ch in line.chars() {
            let id = scaled.glyph_id(ch);
            let glyph = id.with_scale_and_position(scale, caret);
            caret.x += scaled.h_advance(id);
            if let Some(outline) = font.outline_glyph(glyph) {
                let bounds = outline.px_bounds();
                outline.draw(|x, y, coverage| {
                    let px = bounds.min.x as i32 + x as i32;
                    let py = bounds.min.y as i32 + y as i32;
                    if px >= 0 && py >= 0 && px < width as i32 && py < height as i32 {
                        let pixel = mask.get_pixel_mut(px as u32, py as u32);
                        pixel.0[0] = pixel.0[0].max((coverage * 255.0).round() as u8);
                    }
                });
            }
        }
        if style.underline == Some(true) && !line.trim().is_empty() {
            let y = (baseline + scale * 0.12).round() as i32;
            for dy in 0..(scale / 12.0).round().max(1.0) as i32 {
                for x in (left.floor() as i32).max(0)
                    ..((left + text_width).ceil() as i32).min(width as i32)
                {
                    if y + dy >= 0 && y + dy < height as i32 {
                        mask.put_pixel(x as u32, (y + dy) as u32, Luma([255]));
                    }
                }
            }
        }
    }
    let mut border = GrayImage::new(width, height);
    if stroke > 0 {
        for (x, y, alpha) in mask
            .enumerate_pixels()
            .filter(|(_, _, alpha)| alpha.0[0] > 0)
        {
            for dy in -stroke..=stroke {
                for dx in -stroke..=stroke {
                    if dx * dx + dy * dy > stroke * stroke {
                        continue;
                    }
                    let (px, py) = (x as i32 + dx, y as i32 + dy);
                    if px >= 0 && py >= 0 && px < width as i32 && py < height as i32 {
                        let pixel = border.get_pixel_mut(px as u32, py as u32);
                        pixel.0[0] = pixel.0[0].max(alpha.0[0]);
                    }
                }
            }
        }
    }
    let color = style.rgb();
    for (x, y, pixel) in frame.enumerate_pixels_mut() {
        let coverage = f32::from(mask.get_pixel(x, y).0[0]) / 255.0;
        let stroke = f32::from(border.get_pixel(x, y).0[0]) / 255.0;
        for (channel, value) in pixel.0.iter_mut().zip(color) {
            *channel = (f32::from(*channel) * (1.0 - stroke) * (1.0 - coverage)
                + f32::from(value) * coverage)
                .round() as u8;
        }
    }
}

pub fn key(binding: &BindingEditor, images: &Path, size: PixelSize) -> RgbImage {
    plugin_key(binding, images, size, None, None)
}
pub fn plugin_key(
    binding: &BindingEditor,
    images: &Path,
    size: PixelSize,
    live: Option<&RgbImage>,
    status: Option<bool>,
) -> RgbImage {
    if binding.kind == "clock" {
        return clock_key(binding, size);
    }
    let (width, height) = (u32::from(size.width), u32::from(size.height));
    let power = streamlux_platform::system::Action::from_kind(&binding.kind);
    let progress = binding
        .setting("power_progress")
        .and_then(serde_json::Value::as_u64)
        .map(|value| value.min(100));
    let color = match binding.kind.as_str() {
        "empty" => [28, 30, 31],
        "audio_app"
            if binding
                .setting("mixer_solo_active")
                .and_then(serde_json::Value::as_bool)
                == Some(true) =>
        {
            [76, 63, 23]
        }
        "volume" | "mute" | "audio_device" | "audio_app" | "audio_output_cycle" => [22, 57, 51],
        "brightness" | "set_brightness" => [72, 56, 29],
        "page" | "back" | "page_home" | "page_history" | "switch_profile" => [40, 50, 80],
        _ if power.is_some_and(|action| action.requires_hold()) => {
            if progress == Some(100) {
                [100, 35, 28]
            } else {
                [75, 47, 30]
            }
        }
        "keep_awake"
            if binding
                .setting("awake_active")
                .and_then(serde_json::Value::as_bool)
                == Some(true) =>
        {
            [22, 57, 51]
        }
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
    if let Some(live) = live {
        frame = imageops::resize(live, width, height, imageops::FilterType::Lanczos3);
    }
    if binding.show_title && binding.kind != "empty" {
        let title = if binding.title.is_empty() {
            crate::actions::label(binding)
        } else {
            &binding.title
        };
        paint_key_title(&mut frame, title, &binding.title_style());
    }
    if binding
        .setting("launcher_running")
        .and_then(serde_json::Value::as_bool)
        == Some(true)
    {
        let radius = (width.min(height) / 13).max(1) as i32;
        let center = (width as i32 - radius - 3, radius + 3);
        for y in -radius..=radius {
            for x in -radius..=radius {
                if x * x + y * y <= radius * radius {
                    let px = center.0 + x;
                    let py = center.1 + y;
                    if px >= 0 && py >= 0 && px < width as i32 && py < height as i32 {
                        frame.put_pixel(px as u32, py as u32, Rgb([92, 225, 148]));
                    }
                }
            }
        }
    }
    if let Some(progress) = progress {
        let margin = width.min(8) / 2;
        let track = width.saturating_sub(2 * margin);
        let fill = (u64::from(track) * progress / 100) as u32;
        for y in height.saturating_sub(7)..height.saturating_sub(2) {
            for x in margin..margin + track {
                frame.put_pixel(
                    x,
                    y,
                    Rgb(if x < margin + fill {
                        [246, 187, 78]
                    } else {
                        [65, 59, 57]
                    }),
                );
            }
        }
    }
    if let Some(ok) = status {
        let color = if ok { [72, 215, 132] } else { [240, 90, 84] };
        let side = width.min(height).min(18);
        for y in 0..side {
            for x in 0..side {
                if x + y < side {
                    frame.put_pixel(width - 1 - x, y, Rgb(color));
                }
            }
        }
    }
    frame
}

pub fn mixer_pager(cell: &mut RgbImage, slot: usize, slots: usize, active: usize, pages: usize) {
    let width = cell.width() as usize;
    let height = cell.height();
    if width == 0 || slots == 0 || pages == 0 {
        return;
    }
    for y in height.saturating_sub(10)..height {
        for x in 0..width {
            let global = slot * width + x;
            let page = global * pages / (slots * width);
            let edge = (global * pages) % (slots * width);
            let color = if edge < pages * 2 {
                [24, 25, 29]
            } else if page == active {
                [167, 229, 151]
            } else {
                [63, 67, 73]
            };
            cell.put_pixel(x as u32, y, Rgb(color));
        }
    }
}

pub fn media_cover(
    binding: &BindingEditor,
    images: &Path,
    size: PixelSize,
    cover: Option<&RgbImage>,
) -> RgbImage {
    let Some(cover) = cover.filter(|_| binding.image.is_empty()) else {
        return key(binding, images, size);
    };
    imageops::resize(
        cover,
        u32::from(size.width),
        u32::from(size.height),
        imageops::FilterType::Lanczos3,
    )
}

pub struct ClaudeTicker {
    started: std::collections::BTreeMap<String, (String, std::time::Instant)>,
}
impl ClaudeTicker {
    pub fn new() -> Self {
        Self {
            started: std::collections::BTreeMap::new(),
        }
    }
    pub fn update(
        &mut self,
        sessions: &[streamlux_platform::claude::Session],
        now: std::time::Instant,
    ) {
        use streamlux_platform::claude::State;
        self.started.retain(|id, _| {
            sessions.iter().any(|session| {
                session.identity == *id && session.running() && session.state == State::Waiting
            })
        });
        for session in sessions
            .iter()
            .filter(|session| session.running() && session.state == State::Waiting)
        {
            let start = self
                .started
                .entry(session.identity.clone())
                .or_insert_with(|| (session.question.clone(), now));
            if start.0 != session.question {
                *start = (session.question.clone(), now);
            }
        }
    }
    pub fn elapsed(
        &self,
        session: &streamlux_platform::claude::Session,
        now: std::time::Instant,
    ) -> Option<std::time::Duration> {
        self.started
            .get(&session.identity)
            .filter(|(question, _)| *question == session.question)
            .map(|(_, start)| now.saturating_duration_since(*start))
    }
}

pub(crate) fn text_width(text: &str, scale: f32) -> f32 {
    let face = font().as_scaled(PxScale::from(scale));
    text.chars()
        .map(|ch| face.h_advance(face.glyph_id(ch)))
        .sum()
}
pub(crate) fn fit_line(text: &str, scale: f32, width: f32) -> String {
    if text_width(text, scale) <= width {
        return text.into();
    }
    let mut fitted = String::new();
    let ellipsis = text_width("…", scale);
    let face = font().as_scaled(PxScale::from(scale));
    let mut used = 0.0;
    for ch in text.chars() {
        let advance = face.h_advance(face.glyph_id(ch));
        if used + advance + ellipsis > width {
            break;
        }
        fitted.push(ch);
        used += advance;
    }
    fitted.push('…');
    fitted
}
fn draw_line(frame: &mut RgbImage, text: &str, scale: f32, x: f32, baseline: f32, color: [u8; 3]) {
    let scaled = font().as_scaled(PxScale::from(scale));
    let mut caret = point(x, baseline);
    for ch in text.chars() {
        let id = scaled.glyph_id(ch);
        let glyph = id.with_scale_and_position(scale, caret);
        caret.x += scaled.h_advance(id);
        if let Some(outline) = font().outline_glyph(glyph) {
            let bounds = outline.px_bounds();
            outline.draw(|x, y, coverage| {
                let px = bounds.min.x as i32 + x as i32;
                let py = bounds.min.y as i32 + y as i32;
                if px >= 0 && py >= 0 && (px as u32) < frame.width() && (py as u32) < frame.height()
                {
                    let pixel = frame.get_pixel_mut(px as u32, py as u32);
                    for (channel, value) in pixel.0.iter_mut().zip(color) {
                        *channel = (f32::from(*channel) * (1.0 - coverage)
                            + f32::from(value) * coverage) as u8;
                    }
                }
            });
        }
    }
}

fn paint_segment(
    frame: &mut RgbImage,
    start: (f32, f32),
    end: (f32, f32),
    radius: f32,
    color: [u8; 3],
) {
    let (dx, dy) = (end.0 - start.0, end.1 - start.1);
    let length = dx * dx + dy * dy;
    for (x, y, pixel) in frame.enumerate_pixels_mut() {
        let (px, py) = (x as f32 + 0.5 - start.0, y as f32 + 0.5 - start.1);
        let t = if length > 0.0 {
            ((px * dx + py * dy) / length).clamp(0.0, 1.0)
        } else {
            0.0
        };
        let distance = (px - t * dx).hypot(py - t * dy);
        let alpha = (radius + 0.5 - distance).clamp(0.0, 1.0);
        if alpha > 0.0 {
            for (channel, value) in pixel.0.iter_mut().zip(color) {
                *channel =
                    (f32::from(*channel) * (1.0 - alpha) + f32::from(value) * alpha).round() as u8;
            }
        }
    }
}

pub fn clock_key(binding: &BindingEditor, size: PixelSize) -> RgbImage {
    let (width, height) = (u32::from(size.width), u32::from(size.height));
    let reading = streamlux_core::clock::reading(binding);
    let background = [21, 48, 42];
    let foreground = [211, 247, 233];
    let mut frame = RgbImage::from_pixel(width, height, Rgb(background));
    let mut style = binding.title_style();
    style.position.get_or_insert_with(|| "bottom".into());
    let band = if binding.show_title {
        height as f32 * 0.31
    } else {
        0.0
    };
    let (top, body) = match style.position.as_deref() {
        Some("top") => (band, height as f32 - band),
        Some("middle") if binding.show_title => (
            height as f32 / 2.0 + band / 2.0,
            height as f32 / 2.0 - band / 2.0,
        ),
        _ => (0.0, height as f32 - band),
    };
    let center = (width as f32 / 2.0, top + body / 2.0);
    if let Some((hour, minute)) = reading.analog {
        let radius = (width as f32).min(body) * 0.43;
        for (x, y, pixel) in frame.enumerate_pixels_mut() {
            let distance = (x as f32 + 0.5 - center.0).hypot(y as f32 + 0.5 - center.1);
            if (distance - radius).abs() < 0.8 {
                *pixel = Rgb([100, 155, 134]);
            }
        }
        let end = |turn: f32, length: f32| {
            let angle = turn * std::f32::consts::TAU;
            (
                center.0 + angle.sin() * radius * length,
                center.1 - angle.cos() * radius * length,
            )
        };
        for quarter in 0..4 {
            let point = end(quarter as f32 / 4.0, 0.84);
            paint_segment(&mut frame, point, point, 1.1, foreground);
        }
        paint_segment(
            &mut frame,
            center,
            end(
                (f32::from(hour % 12) + f32::from(minute) / 60.0) / 12.0,
                0.55,
            ),
            1.6,
            foreground,
        );
        paint_segment(
            &mut frame,
            center,
            end(f32::from(minute) / 60.0, 0.76),
            1.0,
            foreground,
        );
    } else {
        let initial = (body * 0.72).clamp(9.0, 48.0);
        let scale = (initial
            * ((width as f32 - 8.0).max(1.0) / text_width(&reading.text, initial).max(1.0))
                .min(1.0))
        .max(4.0);
        let text = fit_line(&reading.text, scale, (width as f32 - 8.0).max(1.0));
        let scaled = font().as_scaled(PxScale::from(scale));
        let baseline = center.1 + (scaled.ascent() + scaled.descent()) * 0.5;
        draw_line(
            &mut frame,
            &text,
            scale,
            center.0 - text_width(&text, scale) * 0.5,
            baseline,
            foreground,
        );
    }
    if binding.show_title {
        let scale = style
            .size
            .map(|size| size as f32 * width.min(height) as f32 / 72.0)
            .unwrap_or(width as f32 / 8.0)
            .clamp(4.0, (height as f32 * 0.28).max(4.0));
        let caption = fit_line(&reading.caption, scale, (width as f32 - 8.0).max(1.0));
        paint_key_title(&mut frame, &caption, &style);
    }
    frame
}

pub struct InfobarReading {
    pub title: String,
    pub caption: String,
    pub position: usize,
    pub count: usize,
    pub back: bool,
    pub position_only: bool,
}
pub fn infobar(reading: &InfobarReading, sdk: Option<&RgbImage>) -> RgbImage {
    let mut frame = RgbImage::from_pixel(248, 58, Rgb([13, 13, 15]));
    if let Some(sdk) = sdk {
        // The SDK canvas sits inside the physical Neo screen's bezel.
        let image = if sdk.dimensions() == (232, 50) {
            sdk.clone()
        } else {
            imageops::resize(sdk, 232, 50, imageops::FilterType::Lanczos3)
        };
        imageops::replace(&mut frame, &image, 8, 4);
        return frame;
    }
    let position = format!("{}/{}", reading.position, reading.count);
    let badge = if reading.position_only {
        0.0
    } else {
        text_width(&position, 12.0) + 12.0
    };
    let available = 184.0 - badge;
    let title = fit_line(
        &reading
            .title
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" "),
        21.0,
        available,
    );
    let caption = fit_line(
        &reading
            .caption
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" "),
        12.0,
        available,
    );
    draw_line(&mut frame, &title, 21.0, 30.0, 25.0, [244, 244, 245]);
    draw_line(&mut frame, &caption, 12.0, 30.0, 48.0, [161, 161, 170]);
    if !reading.position_only {
        let x = (218.0 - badge).max(30.0) as u32;
        for py in 17..41 {
            for px in x..218 {
                frame.put_pixel(px, py, Rgb([35, 51, 44]));
            }
        }
        draw_line(
            &mut frame,
            &position,
            12.0,
            218.0 - badge / 2.0 - text_width(&position, 12.0) / 2.0,
            34.0,
            [143, 224, 190],
        );
    }
    let left = if reading.position == 1 && reading.back {
        "↑"
    } else {
        "‹"
    };
    for (symbol, x, enabled) in [
        (left, 13.0, reading.position > 1 || reading.back),
        ("›", 235.0, reading.position < reading.count),
    ] {
        draw_line(
            &mut frame,
            symbol,
            23.0,
            x - text_width(symbol, 23.0) * 0.5,
            36.0,
            if enabled {
                [213, 238, 133]
            } else {
                [54, 54, 59]
            },
        );
    }
    frame
}

/// Overlay stack navigation without modifying the action's original artwork.
pub fn dial_stack_overlay(
    frame: &mut RgbImage,
    stack: &streamlux_core::DialStackInfo,
    size: PixelSize,
) {
    let (width, height) = (u32::from(size.width), u32::from(size.height));
    if width < 24 || height < 16 {
        return;
    }
    let accent = [213, 238, 133];
    let scale = (height as f32 * 0.14).clamp(10.0, 20.0);
    if stack.kind == streamlux_core::DialStackKind::Wheel && stack.count > 1 {
        let side = (width * 22 / 100).max(1);
        let image = std::mem::replace(
            frame,
            RgbImage::from_pixel(width, height, Rgb([23, 26, 27])),
        );
        image::imageops::replace(frame, &image, i64::from(side), 0);
        for (symbol, center) in [
            ("‹", side as f32 / 2.0),
            ("›", width as f32 - side as f32 / 2.0),
        ] {
            draw_line(
                frame,
                symbol,
                scale * 1.6,
                center - text_width(symbol, scale * 1.6) / 2.0,
                height as f32 / 2.0 + scale * 0.5,
                accent,
            );
        }
    } else if let Some(position) = stack.position() {
        let badge = (text_width(&position, scale) + 10.0).ceil() as u32;
        let left = width.saturating_sub(badge + 4);
        let top = height.saturating_sub(scale.ceil() as u32 + 8);
        for y in top..height {
            for x in left..width {
                frame.put_pixel(x, y, Rgb([23, 26, 27]));
            }
        }
        draw_line(
            frame,
            &position,
            scale,
            left as f32 + 4.0,
            height as f32 - 5.0,
            accent,
        );
    }
}

pub struct MediaStrip<'a> {
    pub title: &'a str,
    pub artist: &'a str,
    pub cover: Option<&'a RgbImage>,
    pub progress: Option<f32>,
    pub scrubbing: bool,
    pub elapsed: Option<std::time::Duration>,
    pub labels: &'a [String],
}
pub fn media_strip(size: PixelSize, data: MediaStrip<'_>) -> RgbImage {
    let width = u32::from(size.width);
    let height = u32::from(size.height);
    let background = [24, 25, 29];
    let mut frame = RgbImage::from_pixel(width, height, Rgb(background));
    let ratio = height as f32 / 100.0;
    let margin = (12.0 * ratio).max(3.0);
    let mut text_x = margin;
    if let Some(cover) = data.cover {
        let side = (58.0 * ratio).max(1.0) as u32;
        if side + ((margin * 3.0) as u32) < width {
            let cover = imageops::resize(cover, side, side, imageops::FilterType::Lanczos3);
            imageops::replace(&mut frame, &cover, margin as i64, (9.0 * ratio) as i64);
            text_x += side as f32 + 12.0 * ratio;
        }
    }
    let available = (width as f32 - text_x - margin).max(1.0);
    for (text, baseline, scale, color) in [
        (
            data.title,
            if data.artist.is_empty() { 43.0 } else { 31.0 },
            22.0,
            [244, 244, 245],
        ),
        (data.artist, 56.0, 14.0, [161, 161, 170]),
    ] {
        if text.is_empty() {
            continue;
        }
        let scale = scale * ratio;
        let baseline = baseline * ratio;
        let metrics = text_width(text, scale);
        let mut line = RgbImage::from_pixel(
            available as u32,
            (30.0 * ratio).ceil().max(1.0) as u32,
            Rgb(background),
        );
        let offset_y = baseline - 23.0 * ratio;
        if let Some(elapsed) = data.elapsed
            && metrics > available
        {
            let span = metrics + 32.0 * ratio;
            let offset = ((elapsed.as_secs_f32() - 1.5).max(0.0) * 32.0 * ratio) % span;
            draw_line(&mut line, text, scale, -offset, 23.0 * ratio, color);
            draw_line(&mut line, text, scale, span - offset, 23.0 * ratio, color);
        } else {
            draw_line(
                &mut line,
                &fit_line(text, scale, available),
                scale,
                0.0,
                23.0 * ratio,
                color,
            );
        }
        imageops::replace(&mut frame, &line, text_x as i64, offset_y.max(0.0) as i64);
    }
    if let Some(progress) = data.progress {
        let left = margin as u32;
        let right = width.saturating_sub(left);
        let end =
            left + ((right.saturating_sub(left)) as f32 * progress.clamp(0.0, 1.0)).round() as u32;
        for y in (72.0 * ratio) as u32..((78.0 * ratio) as u32).min(height) {
            for x in left..right {
                let color = if data.scrubbing && x.abs_diff(end) <= (3.0 * ratio).max(1.0) as u32 {
                    [249, 249, 250]
                } else if x < end {
                    [167, 229, 151]
                } else {
                    [57, 60, 68]
                };
                frame.put_pixel(x, y, Rgb(color));
            }
        }
    }
    let cell = width as f32 / data.labels.len().max(1) as f32;
    for (index, label) in data.labels.iter().enumerate() {
        let scale = 12.0 * ratio;
        let label = fit_line(label, scale, (cell - 8.0 * ratio).max(1.0));
        let x = cell * (index as f32 + 0.5) - text_width(&label, scale) * 0.5;
        draw_line(&mut frame, &label, scale, x, 94.0 * ratio, [171, 174, 182]);
    }
    frame
}

pub fn claude_strip(
    session: &streamlux_platform::claude::Session,
    size: PixelSize,
    elapsed: Option<std::time::Duration>,
    pager: Option<(usize, usize)>,
) -> RgbImage {
    let width = u32::from(size.width);
    let height = u32::from(size.height);
    let background = [24, 25, 29];
    let mut frame = RgbImage::from_pixel(width, height, Rgb(background));
    let ratio = height as f32 / 100.0;
    let margin = (12.0 * ratio).max(3.0);
    let available = (width as f32 - 2.0 * margin).max(1.0);
    let color = match session.status() {
        "Waiting" => [255, 191, 85],
        "Working" => [104, 213, 181],
        "Idle" => [173, 182, 201],
        _ => [135, 142, 153],
    };
    let tick = elapsed
        .map(|elapsed| elapsed.as_millis() / 125)
        .unwrap_or(0);
    let radius = if elapsed.is_some() {
        (3.0 + (tick % 16).min(16 - tick % 16) as f32 / 3.0) * ratio
    } else {
        4.0 * ratio
    };
    let (cx, cy) = (17.0 * ratio, 17.0 * ratio);
    for y in 0..height {
        for x in 0..width {
            if (x as f32 - cx).powi(2) + (y as f32 - cy).powi(2) <= radius.powi(2) {
                frame.put_pixel(x, y, Rgb(color));
            }
        }
    }
    draw_line(
        &mut frame,
        session.status(),
        12.0 * ratio,
        30.0 * ratio,
        21.0 * ratio,
        color,
    );
    let title = fit_line(&session.title, 17.0 * ratio, available);
    draw_line(
        &mut frame,
        &title,
        17.0 * ratio,
        margin,
        48.0 * ratio,
        [247, 247, 248],
    );
    if !session.question.is_empty() {
        let row_width = available.floor().max(1.0) as u32;
        let row_height = (28.0 * ratio).ceil().max(1.0) as u32;
        let mut row = RgbImage::from_pixel(row_width, row_height, Rgb(background));
        let scale = 14.0 * ratio;
        let metrics = text_width(&session.question, scale);
        if let Some(elapsed) = elapsed
            && metrics > available
        {
            let span = metrics + 32.0 * ratio;
            let offset = ((elapsed.as_secs_f32() - 1.5).max(0.0) * 32.0 * ratio) % span;
            draw_line(
                &mut row,
                &session.question,
                scale,
                -offset,
                19.0 * ratio,
                [213, 215, 220],
            );
            draw_line(
                &mut row,
                &session.question,
                scale,
                span - offset,
                19.0 * ratio,
                [213, 215, 220],
            );
        } else {
            draw_line(
                &mut row,
                &fit_line(&session.question, scale, available),
                scale,
                0.0,
                19.0 * ratio,
                [213, 215, 220],
            );
        }
        imageops::replace(&mut frame, &row, margin as i64, (57.0 * ratio) as i64);
    }
    if let Some((page, pages)) = pager {
        let label = format!("{}/{}", page + 1, pages);
        let scale = 11.0 * ratio;
        draw_line(
            &mut frame,
            &label,
            scale,
            (width as f32 - margin - text_width(&label, scale)).max(margin),
            96.0 * ratio,
            [173, 182, 201],
        );
    }
    frame
}

#[cfg(test)]
mod claude_strip_tests {
    use super::*;
    use streamlux_platform::claude::{ProcessIdentity, Session, State};
    #[test]
    fn waiting_session_marquee_and_dot_have_independent_timelines() {
        let first=Session{identity:"first".into(),title:"Release work".into(),directory:"/tmp".into(),state:State::Waiting,question:"Which branch should have the release build and the changes to the deployment notes?".into(),tokens:0,modified:0,processes:vec![ProcessIdentity{pid:21,start:"fixture".into()}],input_tokens:None,timestamped_input:None};
        let second = Session {
            identity: "second".into(),
            ..first.clone()
        };
        let now = std::time::Instant::now();
        let mut ticker = ClaudeTicker::new();
        ticker.update(std::slice::from_ref(&first), now);
        let size = PixelSize::new(200, 100);
        let start = claude_strip(&first, size, ticker.elapsed(&first, now), None);
        ticker.update(
            &[first.clone(), second.clone()],
            now + std::time::Duration::from_secs(3),
        );
        let later = claude_strip(
            &first,
            size,
            ticker.elapsed(&first, now + std::time::Duration::from_secs(3)),
            None,
        );
        let other = claude_strip(
            &second,
            size,
            ticker.elapsed(&second, now + std::time::Duration::from_secs(3)),
            None,
        );
        assert_eq!(start, other);
        assert_ne!(start, later);
        assert_eq!(
            imageops::crop_imm(&start, 0, 30, 200, 25).to_image(),
            imageops::crop_imm(&later, 0, 30, 200, 25).to_image()
        );
        let saved = Session {
            processes: Vec::new(),
            ..first.clone()
        };
        ticker.update(
            &[saved.clone(), second],
            now + std::time::Duration::from_secs(4),
        );
        assert!(ticker.elapsed(&saved, now).is_none());
    }
}

#[cfg(test)]
mod media_strip_tests {
    use super::*;
    #[test]
    fn artwork_and_seek_preview_render_across_encoder_cells() {
        let cover = RgbImage::from_pixel(192, 192, Rgb([224, 45, 91]));
        let labels = ["Track · Playing".into(), "Seek · 0:45".into()];
        let frame = media_strip(
            PixelSize::new(400, 100),
            MediaStrip {
                title: "Native track",
                artist: "Artist",
                cover: Some(&cover),
                progress: Some(0.5),
                scrubbing: true,
                elapsed: None,
                labels: &labels,
            },
        );
        assert_eq!(frame.dimensions(), (400, 100));
        assert_eq!(*frame.get_pixel(30, 30), Rgb([224, 45, 91]));
        assert_eq!(*frame.get_pixel(40, 74), Rgb([167, 229, 151]));
        assert_eq!(*frame.get_pixel(200, 74), Rgb([249, 249, 250]));
        assert_eq!(*frame.get_pixel(360, 74), Rgb([57, 60, 68]));
    }
}
