//! Native SDK canvas validation, partial property updates and rasterization.
use ab_glyph::{Font, PxScale, ScaleFont, point};
use image::{Pixel, RgbImage, Rgba, RgbaImage, imageops};
use serde_json::{Value, json};
use std::collections::BTreeSet;
use streamlux_platform::sdk_package::Package;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Surface {
    Encoder,
    Neo,
}
impl Surface {
    fn size(self) -> (u32, u32) {
        match self {
            Self::Encoder => (200, 100),
            Self::Neo => (232, 50),
        }
    }
    fn name(self) -> &'static str {
        match self {
            Self::Encoder => "Encoder",
            Self::Neo => "Neo",
        }
    }
}
const MAX_LAYOUT_BYTES: u64 = 128 * 1024;
const MAX_STATE: usize = 16 * 1024 * 1024;
type Result<T> = std::result::Result<T, String>;
#[derive(Clone, Debug, PartialEq)]
struct Item {
    key: String,
    kind: String,
    rect: [u32; 4],
    props: Value,
}
#[derive(Clone, Debug, PartialEq)]
pub struct Layout {
    surface: Surface,
    items: Vec<Item>,
}
fn text<'a>(value: &'a Value, key: &str) -> Option<&'a str> {
    value.get(key).and_then(Value::as_str)
}
fn number(value: &Value, default: f64) -> f64 {
    value
        .as_f64()
        .filter(|value| value.is_finite() && value.abs() <= 1e12)
        .unwrap_or(default)
}
fn preset(name: &str) -> Option<Value> {
    let title = json!({"key":"title","type":"text","rect":[12,6,176,25],"alignment":"left","font":{"size":17,"weight":700},"zOrder":1});
    let mut items = vec![title];
    match name {
        "$A0" => {
            items.extend([
                json!({"key":"full-canvas","type":"pixmap","rect":[0,0,200,100]}),
                json!({"key":"canvas","type":"pixmap","rect":[12,34,176,60],"zOrder":1}),
            ]);
        }
        "$C1" => {
            for (index, y) in [(1, 36), (2, 67)] {
                items.push(
                    json!({"key":format!("icon{index}"),"type":"pixmap","rect":[13,y,23,23]}),
                );
                items.push(json!({"key":format!("indicator{index}"),"type":"bar","rect":[46,y+6,140,11],"bar_fill_c":"#75d7b6"}));
            }
        }
        "$A1" | "$B1" | "$B2" | "$X1" => {
            let rect = if name == "$X1" {
                [72, 35, 56, 56]
            } else {
                [12, 39, 43, 43]
            };
            items.push(json!({"key":"icon","type":"pixmap","rect":rect}));
            if name != "$X1" {
                items.push(json!({"key":"value","type":"text","rect":[66,34,122,34],"alignment":"right","font":{"size":24,"weight":700}}));
            }
            if name == "$B1" {
                items.push(json!({"key":"indicator","type":"bar","rect":[65,75,121,12],"bar_fill_c":"#75d7b6"}));
            }
            if name == "$B2" {
                items.push(json!({"key":"indicator","type":"gbar","rect":[65,72,121,22],"bar_h":11,"bar_fill_c":"#f4f4f5","bar_bg_c":"0:#6a65b9,0.5:#76c7ae,1:#f6cb70"}));
            }
        }
        _ => return None,
    }
    Some(json!({"controller":"Encoder","items":items}))
}
fn overlaps(a: [u32; 4], b: [u32; 4]) -> bool {
    a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3]
}
impl Layout {
    pub fn load(package: &Package, reference: &str, surface: Surface) -> Result<Self> {
        let source = if surface == Surface::Encoder
            && let Some(source) = preset(reference)
        {
            source
        } else {
            let bytes = package.file(reference, MAX_LAYOUT_BYTES)?;
            serde_json::from_slice(&bytes).map_err(|error| error.to_string())?
        };
        Self::parse(source, surface)
    }
    fn parse(source: Value, surface: Surface) -> Result<Self> {
        if source
            .get("controller")
            .is_some_and(|controller| controller != surface.name())
        {
            return Err(format!("Expected a {} layout", surface.name()));
        }
        let size = surface.size();
        let definitions = source["items"]
            .as_array()
            .filter(|items| (1..=64).contains(&items.len()))
            .ok_or("Feedback layout requires 1–64 items")?;
        let mut keys = BTreeSet::new();
        let mut items: Vec<Item> = Vec::new();
        for definition in definitions {
            let key = text(definition, "key")
                .filter(|key| !key.is_empty() && key.len() <= 128)
                .ok_or("Invalid feedback item key")?
                .to_owned();
            let kind = text(definition, "type")
                .filter(|kind| matches!(*kind, "text" | "pixmap" | "bar" | "gbar"))
                .ok_or("Unknown feedback item type")?
                .to_owned();
            let values = definition["rect"]
                .as_array()
                .filter(|values| values.len() == 4)
                .ok_or("Invalid feedback rectangle")?;
            let mut rect = [0; 4];
            for (dst, value) in rect.iter_mut().zip(values) {
                *dst = value
                    .as_u64()
                    .and_then(|value| u32::try_from(value).ok())
                    .ok_or("Invalid feedback rectangle")?;
            }
            if rect[2] == 0
                || rect[3] == 0
                || rect[0].saturating_add(rect[2]) > size.0
                || rect[1].saturating_add(rect[3]) > size.1
                || !keys.insert(key.clone())
            {
                return Err("Feedback item is outside its layout or has a duplicate key".into());
            }
            let z = number(&definition["zOrder"], 0.0);
            if !(0.0..=700.0).contains(&z)
                || items.iter().any(|item| {
                    number(&item.props["zOrder"], 0.0) == z && overlaps(rect, item.rect)
                })
            {
                return Err("Feedback layout has overlapping items on the same layer".into());
            }
            items.push(Item {
                key,
                kind,
                rect,
                props: definition.clone(),
            });
        }
        Ok(Self { surface, items })
    }
    pub fn with_icon(&mut self, icon: Option<&str>) {
        if let Some(icon) = icon
            && let Some(item) = self.items.iter_mut().find(|item| {
                item.key == "icon" && item.kind == "pixmap" && item.props.get("value").is_none()
            })
        {
            item.props["value"] = json!(icon);
        }
    }
    pub fn update(&mut self, feedback: &Value) -> Result<bool> {
        let Some(feedback) = feedback.as_object() else {
            return Err("Feedback payload must be an object".into());
        };
        let mut candidate = self.clone();
        for item in &mut candidate.items {
            let Some(update) = feedback.get(&item.key) else {
                continue;
            };
            if let Some(fields) = update.as_object() {
                for (key, value) in fields {
                    if matches!(
                        key.as_str(),
                        "value"
                            | "background"
                            | "bar_bg_c"
                            | "bar_border_c"
                            | "bar_fill_c"
                            | "bar_h"
                            | "border_w"
                            | "enabled"
                            | "opacity"
                            | "range"
                            | "subtype"
                            | "zOrder"
                            | "alignment"
                            | "font"
                            | "color"
                            | "text-overflow"
                    ) {
                        item.props[key] = value.clone();
                    }
                }
            } else {
                item.props["value"] = update.clone();
            }
            if !(0.0..=700.0).contains(&number(&item.props["zOrder"], 0.0)) {
                return Err("Invalid feedback layer".into());
            }
        }
        for (index, item) in candidate.items.iter().enumerate() {
            if candidate.items[index + 1..].iter().any(|other| {
                number(&item.props["zOrder"], 0.0) == number(&other.props["zOrder"], 0.0)
                    && overlaps(item.rect, other.rect)
            }) {
                return Err("Feedback layout has overlapping items on the same layer".into());
            }
        }
        let bytes: usize = candidate
            .items
            .iter()
            .map(|item| item.props.to_string().len())
            .sum();
        if bytes > MAX_STATE {
            return Err("Feedback state exceeds the size limit".into());
        }
        if *self == candidate {
            return Ok(false);
        }
        *self = candidate;
        Ok(true)
    }
    pub fn render(
        &self,
        background: Option<&str>,
        title: Option<&str>,
        default_title: &str,
        show_title: bool,
        icon: Option<&RgbImage>,
        mut pixmap: impl FnMut(&str, u32, u32) -> Option<RgbaImage>,
    ) -> RgbImage {
        let size = self.surface.size();
        let mut canvas = RgbaImage::from_pixel(size.0, size.1, Rgba([13, 13, 15, 255]));
        if let Some(image) = background.and_then(|reference| pixmap(reference, size.0, size.1)) {
            imageops::overlay(&mut canvas, &image, 0, 0);
        }
        let mut items: Vec<_> = self.items.iter().collect();
        items.sort_by(|a, b| {
            number(&a.props["zOrder"], 0.0).total_cmp(&number(&b.props["zOrder"], 0.0))
        });
        for item in items {
            if item.props["enabled"].as_bool() == Some(false) {
                continue;
            }
            let [x, y, width, height] = item.rect;
            let mut tile = RgbaImage::new(width, height);
            paint_colors(
                &mut tile,
                text(&item.props, "background"),
                Rgba([0, 0, 0, 0]),
            );
            match item.kind.as_str() {
                "text" => {
                    let value = if item.key == "title" {
                        if !show_title {
                            ""
                        } else {
                            title
                                .or_else(|| text(&item.props, "value"))
                                .unwrap_or(default_title)
                        }
                    } else {
                        text(&item.props, "value").unwrap_or("")
                    };
                    paint_text(&mut tile, &item.props, value);
                }
                "pixmap" => {
                    let cached = if item.key == "icon" { icon } else { None };
                    if let Some(image) = cached {
                        let resized =
                            imageops::resize(image, width, height, imageops::FilterType::Lanczos3);
                        let rgba = image::DynamicImage::ImageRgb8(resized).to_rgba8();
                        imageops::overlay(&mut tile, &rgba, 0, 0);
                    } else if let Some(image) = text(&item.props, "value")
                        .and_then(|reference| pixmap(reference, width, height))
                    {
                        imageops::overlay(&mut tile, &image, 0, 0);
                    }
                }
                "bar" | "gbar" => paint_bar(&mut tile, &item.props, item.kind == "gbar"),
                _ => {}
            }
            let opacity = number(&item.props["opacity"], 1.0).clamp(0.0, 1.0);
            if opacity < 1.0 {
                for pixel in tile.pixels_mut() {
                    pixel.0[3] = (f64::from(pixel.0[3]) * opacity).round() as u8;
                }
            }
            imageops::overlay(&mut canvas, &tile, i64::from(x), i64::from(y));
        }
        image::DynamicImage::ImageRgba8(canvas).to_rgb8()
    }
}
fn color(value: Option<&str>, default: Rgba<u8>) -> Rgba<u8> {
    if value == Some("transparent") {
        return Rgba([0, 0, 0, 0]);
    }
    value
        .and_then(|value| value.parse::<svgtypes::Color>().ok())
        .map(|value| Rgba([value.red, value.green, value.blue, value.alpha]))
        .unwrap_or(default)
}
fn paint_colors(image: &mut RgbaImage, value: Option<&str>, default: Rgba<u8>) {
    let mut stops: Vec<_> = value
        .filter(|value| value.contains(':'))
        .into_iter()
        .flat_map(|value| value.split(',').take(16))
        .filter_map(|stop| {
            let (position, value) = stop.split_once(':')?;
            let position = position
                .parse::<f32>()
                .ok()
                .filter(|value| (0.0..=1.0).contains(value))?;
            Some((position, color(Some(value), default)))
        })
        .collect();
    if stops.is_empty() {
        let color = color(value, default);
        for pixel in image.pixels_mut() {
            *pixel = color;
        }
        return;
    }
    stops.sort_by(|a, b| a.0.total_cmp(&b.0));
    for x in 0..image.width() {
        let fraction = x as f32 / image.width().saturating_sub(1).max(1) as f32;
        let right = stops
            .partition_point(|stop| stop.0 < fraction)
            .min(stops.len() - 1);
        let left = right.saturating_sub(1);
        let (a, first) = stops[left];
        let (b, second) = stops[right];
        let f = if b > a {
            ((fraction - a) / (b - a)).clamp(0.0, 1.0)
        } else {
            0.0
        };
        let mut pixel = [0; 4];
        for (index, channel) in pixel.iter_mut().enumerate() {
            *channel = (f32::from(first.0[index]) * (1.0 - f) + f32::from(second.0[index]) * f)
                .round() as u8;
        }
        for y in 0..image.height() {
            image.put_pixel(x, y, Rgba(pixel));
        }
    }
}
fn paint_text(tile: &mut RgbaImage, props: &Value, value: &str) {
    let scale = number(&props["font"]["size"], 13.0).clamp(1.0, 64.0) as f32;
    let face = crate::render::font().as_scaled(PxScale::from(scale));
    let value: String = value.chars().take(256).collect();
    let value = value.split_whitespace().collect::<Vec<_>>().join(" ");
    let overflow = text(props, "text-overflow").unwrap_or("ellipsis");
    let value = if overflow == "ellipsis" {
        crate::render::fit_line(&value, scale, tile.width() as f32)
    } else {
        value
    };
    let text_width = crate::render::text_width(&value, scale);
    let mut caret = point(
        match text(props, "alignment") {
            Some("left") => 0.0,
            Some("right") => tile.width() as f32 - text_width,
            _ => (tile.width() as f32 - text_width) * 0.5,
        },
        (tile.height() as f32 - face.height()) * 0.5 + face.ascent(),
    );
    let fill = color(text(props, "color"), Rgba([255, 255, 255, 255]));
    let bold = number(&props["font"]["weight"], 400.0) >= 700.0 && scale >= 14.0;
    for ch in value.chars() {
        let id = face.glyph_id(ch);
        let glyph = id.with_scale_and_position(scale, caret);
        caret.x += face.h_advance(id);
        if let Some(outline) = crate::render::font().outline_glyph(glyph) {
            let bounds = outline.px_bounds();
            outline.draw(|x, y, coverage| {
                let px = bounds.min.x as i32 + x as i32;
                let py = bounds.min.y as i32 + y as i32;
                let alpha = (f32::from(fill.0[3]) * coverage).round() as u8;
                let pixel = Rgba([fill.0[0], fill.0[1], fill.0[2], alpha]);
                for offset in 0..=i32::from(bold) {
                    let x = px + offset;
                    if x >= 0 && py >= 0 && (x as u32) < tile.width() && (py as u32) < tile.height()
                    {
                        tile.get_pixel_mut(x as u32, py as u32).blend(&pixel);
                    }
                }
            });
        }
    }
    if overflow == "fade" && text_width > tile.width() as f32 {
        let fade = tile.width().min(12);
        for y in 0..tile.height() {
            for offset in 0..fade {
                let x = tile.width() - 1 - offset;
                let pixel = tile.get_pixel_mut(x, y);
                pixel.0[3] = (f32::from(pixel.0[3]) * offset as f32 / fade.max(1) as f32) as u8;
            }
        }
    }
}
fn paint_bar(tile: &mut RgbaImage, props: &Value, gauge: bool) {
    let start = number(&props["range"]["min"], 0.0);
    let end = number(&props["range"]["max"], 100.0);
    let progress = if end > start {
        ((number(&props["value"], start) - start) / (end - start)).clamp(0.0, 1.0)
    } else {
        0.0
    };
    let gauge = gauge && tile.height() >= 4;
    let height = if gauge {
        number(&props["bar_h"], f64::from(tile.height()) * 0.6)
            .clamp(1.0, f64::from(tile.height() - 3)) as u32
    } else {
        tile.height()
    };
    let width = tile.width();
    let mut track = RgbaImage::new(width, height);
    paint_colors(&mut track, text(props, "bar_bg_c"), Rgba([64, 64, 68, 255]));
    let endpoint = (progress * f64::from(width.saturating_sub(1))).round() as i32;
    if gauge {
        let center = if width >= 5 {
            endpoint.clamp(2, width as i32 - 3)
        } else {
            endpoint
        };
        let accent = color(text(props, "bar_fill_c"), Rgba([255, 255, 255, 255]));
        for y in height..tile.height() {
            let half =
                ((y - height) as f32 / (tile.height() - height).max(1) as f32 * 4.0).round() as i32;
            for x in (center - half).max(0)..=(center + half).min(width as i32 - 1) {
                tile.put_pixel(x as u32, y, accent);
            }
        }
    } else if progress > 0.0 {
        let mut fill = RgbaImage::new(width, height);
        paint_colors(
            &mut fill,
            text(props, "bar_fill_c"),
            Rgba([255, 255, 255, 255]),
        );
        let filled = (progress * f64::from(width)).ceil() as u32;
        for y in 0..height {
            for x in 0..filled.min(width) {
                track.get_pixel_mut(x, y).blend(fill.get_pixel(x, y));
            }
        }
    }
    let border =
        number(&props["border_w"], 0.0).clamp(0.0, f64::from(width.min(height) / 2)) as u32;
    let border_color = color(text(props, "bar_border_c"), Rgba([255, 255, 255, 255]));
    let subtype = props["subtype"].as_u64().unwrap_or(4);
    for y in 0..height {
        for x in 0..width {
            let edge = x.min(width - 1 - x);
            let sloped = matches!(subtype, 2 | 3)
                && edge < (height.saturating_sub(1 + y) / 2).min(width / 3);
            let gap = matches!(subtype, 1 | 3) && height >= 5 && y == height / 2;
            let rounded = subtype == 4
                && height >= 5
                && width >= 5
                && edge == 0
                && (y == 0 || y == height - 1);
            if sloped || gap || rounded {
                track.get_pixel_mut(x, y).0[3] = 0;
            } else if border > 0 && (edge < border || y < border || y >= height - border) {
                track.put_pixel(x, y, border_color);
            }
        }
    }
    imageops::overlay(tile, &track, 0, 0);
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn layout_updates_preserve_geometry_and_render_gradient_pixmap_and_opacity() {
        let source = json!({"items":[
            {"key":"icon","type":"pixmap","rect":[0,0,24,24],"value":"fixture"},
            {"key":"bar","type":"bar","rect":[0,30,200,20],"range":{"min":-10,"max":10},"bar_bg_c":"#222222","bar_fill_c":"0:red,1:blue","subtype":0},
            {"key":"title","type":"text","rect":[30,0,170,24],"value":"hello"},
            {"key":"overlay","type":"text","rect":[0,30,200,20],"background":"white","opacity":0.5,"zOrder":7,"enabled":false}
        ]});
        let mut layout = Layout::parse(source, Surface::Encoder).unwrap();
        assert!(layout.update(&json!({"bar":{"rect":[0,0,1,1],"value":0,"type":"text"},"overlay":{"enabled":true}})).unwrap());
        assert_eq!(layout.items[1].rect, [0, 30, 200, 20]);
        assert_eq!(layout.items[1].kind, "bar");
        assert!(
            layout
                .update(&json!({"overlay":{"enabled":false}}))
                .unwrap()
        );
        let image = layout.render(None, None, "", true, None, |_, w, h| {
            Some(RgbaImage::from_pixel(w, h, Rgba([0, 255, 0, 255])))
        });
        assert_eq!(*image.get_pixel(10, 10), image::Rgb([0, 255, 0]));
        assert!(image.get_pixel(10, 40).0[0] > 200);
        assert_eq!(*image.get_pixel(170, 40), image::Rgb([34, 34, 34]));
        assert!(
            Layout::parse(
                json!({"items":[{"key":"a","type":"text","rect":[199,0,2,2]}]}),
                Surface::Encoder
            )
            .is_err()
        );
    }
    #[test]
    fn all_stock_layouts_validate() {
        for preset in ["$A0", "$A1", "$B1", "$B2", "$C1", "$X1"] {
            Layout::parse(super::preset(preset).unwrap(), Surface::Encoder).unwrap();
        }
    }
    #[test]
    fn neo_layout_has_its_own_canvas_and_checks_layer_updates() {
        let source = json!({"controller":"Neo","items":[
            {"key":"title","type":"text","rect":[40,15,152,20],"value":"Neo"},
            {"key":"edge","type":"pixmap","rect":[202,15,20,20]},
            {"key":"overlay","type":"bar","rect":[40,15,20,10],"zOrder":1,"value":50}
        ]});
        let mut layout = Layout::parse(source.clone(), Surface::Neo).unwrap();
        assert!(Layout::parse(source, Surface::Encoder).is_err());
        assert_eq!(
            layout
                .render(None, None, "", true, None, |_, _, _| None)
                .dimensions(),
            (232, 50)
        );
        assert!(layout.update(&json!({"overlay":{"zOrder":0}})).is_err());
        assert!(
            Layout::parse(
                json!({"controller":"Neo","items":[{"key":"a","type":"text","rect":[0,49,10,2]}]}),
                Surface::Neo
            )
            .is_err()
        );
        assert!(layout.update(&json!({"title":"Updated"})).unwrap());
    }
}
