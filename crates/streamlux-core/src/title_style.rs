//! Portable key appearance, including the original Streamlux and Elgato fields.
use serde_json::{Value, json};

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct TitleStyle {
    pub position: Option<String>,
    pub size: Option<u32>,
    pub color: Option<String>,
    pub family: Option<String>,
    pub font_style: Option<String>,
    pub underline: Option<bool>,
    pub outline: Option<u32>,
}
impl TitleStyle {
    pub fn from_saved(value: &Value) -> Self {
        let color = value["color"]
            .as_str()
            .map(|value| value.strip_prefix('#').unwrap_or(value))
            .filter(|value| value.len() == 6 && value.bytes().all(|byte| byte.is_ascii_hexdigit()))
            .map(|value| format!("#{}", value.to_ascii_lowercase()));
        Self {
            position: value["position"]
                .as_str()
                .filter(|value| matches!(*value, "top" | "middle" | "bottom"))
                .map(str::to_owned),
            size: value["size"]
                .as_u64()
                .filter(|size| (4..=72).contains(size))
                .map(|size| size as u32),
            color,
            family: value["family"]
                .as_str()
                .map(str::trim)
                .filter(|family| {
                    !family.is_empty()
                        && family.len() <= 128
                        && !family.chars().any(char::is_control)
                })
                .map(str::to_owned),
            font_style: value["font_style"]
                .as_str()
                .filter(|style| matches!(*style, "Regular" | "Bold" | "Italic" | "Bold Italic"))
                .map(str::to_owned),
            underline: value["underline"].as_bool(),
            outline: value["outline"]
                .as_u64()
                .filter(|size| *size <= 8)
                .map(|size| size as u32),
        }
    }
    pub fn from_elgato(value: &Value) -> Self {
        Self::from_saved(
            &json!({"position":value["TitleAlignment"],"size":value["FontSize"],
            "color":value["TitleColor"],"family":value["FontFamily"],"font_style":value["FontStyle"],
            "underline":value["FontUnderline"],"outline":value["OutlineThickness"]}),
        )
    }
    pub fn data(&self) -> Value {
        if self == &Self::default() {
            return Value::Null;
        }
        json!({"position":self.position,"size":self.size,"color":self.color,"family":self.family,
            "font_style":self.font_style,"underline":self.underline,"outline":self.outline})
    }
    pub fn over(&self, default: &Self) -> Self {
        Self {
            position: self.position.clone().or_else(|| default.position.clone()),
            size: self.size.or(default.size),
            color: self.color.clone().or_else(|| default.color.clone()),
            family: self.family.clone().or_else(|| default.family.clone()),
            font_style: self
                .font_style
                .clone()
                .or_else(|| default.font_style.clone()),
            underline: self.underline.or(default.underline),
            outline: self.outline.or(default.outline),
        }
    }
    pub fn rgb(&self) -> [u8; 3] {
        let Some(color) = self
            .color
            .as_deref()
            .and_then(|color| color.strip_prefix('#'))
            .filter(|color| color.len() == 6 && color.bytes().all(|byte| byte.is_ascii_hexdigit()))
        else {
            return [255; 3];
        };
        std::array::from_fn(|index| {
            u8::from_str_radix(&color[index * 2..index * 2 + 2], 16).unwrap_or(255)
        })
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Appearance {
    pub title: String,
    pub image: String,
    pub show_title: bool,
    pub style: TitleStyle,
}
impl Default for Appearance {
    fn default() -> Self {
        Self {
            title: String::new(),
            image: String::new(),
            show_title: true,
            style: TitleStyle::default(),
        }
    }
}
impl Appearance {
    pub(crate) fn from_data(value: &Value) -> Self {
        Self {
            title: value["title"].as_str().unwrap_or_default().into(),
            image: value["image"].as_str().unwrap_or_default().into(),
            show_title: value["show_title"].as_bool().unwrap_or(true),
            style: TitleStyle::from_saved(&value["title_style"]),
        }
    }
    pub(crate) fn data(&self) -> Value {
        json!({"title":self.title,"image":self.image,"show_title":self.show_title,"title_style":self.style.data()})
    }
}
