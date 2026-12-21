//! A small asynchronous, bounded album-art cache shared by the preview and hardware.
use eframe::egui;
use image::{ImageReader, RgbImage};
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    io::Cursor,
    sync::mpsc,
};
pub struct Cache {
    sender: mpsc::SyncSender<String>,
    receiver: mpsc::Receiver<(String, Option<RgbImage>)>,
    images: BTreeMap<String, Option<RgbImage>>,
    textures: BTreeMap<String, egui::TextureHandle>,
    order: VecDeque<String>,
    pending: BTreeSet<String>,
}
impl Cache {
    pub fn new() -> Self {
        let (sender, commands) = mpsc::sync_channel::<String>(1);
        let (events, receiver) = mpsc::channel();
        std::thread::spawn(move || {
            while let Ok(source) = commands.recv() {
                let image =
                    streamlux_platform::artwork::load(&source).and_then(|bytes| decode(&bytes));
                if events.send((source, image)).is_err() {
                    break;
                }
            }
        });
        Self {
            sender,
            receiver,
            images: BTreeMap::new(),
            textures: BTreeMap::new(),
            order: VecDeque::new(),
            pending: BTreeSet::new(),
        }
    }
    pub fn request(&mut self, source: &str) {
        if self.images.contains_key(source) {
            self.order.retain(|entry| entry != source);
            self.order.push_back(source.into());
        } else if !self.pending.contains(source) && self.sender.try_send(source.into()).is_ok() {
            self.pending.insert(source.into());
        }
    }
    pub fn poll(&mut self, ctx: &egui::Context) -> bool {
        let mut changed = false;
        while let Ok((source, image)) = self.receiver.try_recv() {
            self.pending.remove(&source);
            if let Some(image) = &image {
                let texture = ctx.load_texture(
                    "media-artwork",
                    egui::ColorImage::from_rgb(
                        [image.width() as usize, image.height() as usize],
                        image.as_raw(),
                    ),
                    egui::TextureOptions::LINEAR,
                );
                self.textures.insert(source.clone(), texture);
                changed = true;
            }
            self.images.insert(source.clone(), image);
            self.order.push_back(source);
            while self.order.len() > 12 {
                if let Some(old) = self.order.pop_front() {
                    self.images.remove(&old);
                    self.textures.remove(&old);
                }
            }
        }
        changed
    }
    pub fn image(&self, source: &str) -> Option<&RgbImage> {
        self.images.get(source)?.as_ref()
    }
    pub fn texture(&self, source: &str) -> Option<&egui::TextureHandle> {
        self.textures.get(source)
    }
}
fn decode(bytes: &[u8]) -> Option<RgbImage> {
    let reader = || {
        ImageReader::new(Cursor::new(bytes))
            .with_guessed_format()
            .ok()
    };
    let (width, height) = reader()?.into_dimensions().ok()?;
    if width == 0 || height == 0 || u64::from(width) * u64::from(height) > 4096 * 4096 {
        return None;
    }
    let mut reader = reader()?;
    let mut limits = image::Limits::default();
    limits.max_image_width = Some(4096);
    limits.max_image_height = Some(4096);
    limits.max_alloc = Some(96 * 1024 * 1024);
    reader.limits(limits);
    let image = reader.decode().ok()?;
    Some(
        image
            .resize_to_fill(192, 192, image::imageops::FilterType::Lanczos3)
            .to_rgb8(),
    )
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn decodes_bounded_square_cover() {
        let mut bytes = Cursor::new(Vec::new());
        image::DynamicImage::ImageRgb8(RgbImage::from_pixel(32, 24, image::Rgb([7, 40, 90])))
            .write_to(&mut bytes, image::ImageFormat::Png)
            .unwrap();
        let image = decode(bytes.get_ref()).unwrap();
        assert_eq!(image.dimensions(), (192, 192));
        assert_eq!(*image.get_pixel(96, 96), image::Rgb([7, 40, 90]));
        assert!(decode(b"not an image").is_none());
    }
}
