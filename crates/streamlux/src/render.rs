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
    let power = streamlux_platform::system::Action::from_kind(&binding.kind);
    let progress = binding
        .setting("power_progress")
        .and_then(serde_json::Value::as_u64)
        .map(|value| value.min(100));
    let color = match binding.kind.as_str() {
        "empty" => [28, 30, 31],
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
    frame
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

fn text_width(text: &str, scale: f32) -> f32 {
    let face = font().as_scaled(PxScale::from(scale));
    text.chars()
        .map(|ch| face.h_advance(face.glyph_id(ch)))
        .sum()
}
fn fit_line(text: &str, scale: f32, width: f32) -> String {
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
