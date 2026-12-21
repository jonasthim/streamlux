use eframe::egui;
use std::sync::mpsc;
use streamlux_platform::releases::{self, Release};

#[derive(Default)]
pub struct Dialog {
    pub open: bool,
    previews: bool,
    result: Option<Result<Release, String>>,
    pending: Option<mpsc::Receiver<Result<Release, String>>>,
}
impl Dialog {
    pub fn show(&mut self, ctx: &egui::Context) {
        if let Some(receiver) = &self.pending {
            match receiver.try_recv() {
                Ok(result) => {
                    self.result = Some(result);
                    self.pending = None;
                }
                Err(mpsc::TryRecvError::Disconnected) => {
                    self.result = Some(Err("Release check stopped".into()));
                    self.pending = None;
                }
                Err(mpsc::TryRecvError::Empty) => {}
            }
        }
        let mut open = self.open;
        egui::Window::new("Streamlux updates")
            .open(&mut open)
            .collapsible(false)
            .resizable(false)
            .show(ctx, |ui| {
                ui.label(format!("Installed version · {}", env!("CARGO_PKG_VERSION")));
                let appimage = std::env::var_os("APPIMAGE").is_some();
                ui.label(if appimage {
                    "AppImage"
                } else {
                    "Native executable"
                });
                ui.add_enabled_ui(self.pending.is_none(), |ui| {
                    if ui
                        .checkbox(&mut self.previews, "Include preview releases")
                        .changed()
                    {
                        self.result = None;
                    }
                    if ui.button("Check for updates").clicked() {
                        let (tx, rx) = mpsc::channel();
                        let previews = self.previews;
                        let repaint = ctx.clone();
                        std::thread::spawn(move || {
                            let _ = tx.send(releases::check(previews));
                            repaint.request_repaint();
                        });
                        self.result = None;
                        self.pending = Some(rx);
                    }
                });
                if self.pending.is_some() {
                    ui.horizontal(|ui| {
                        ui.spinner();
                        ui.label("Checking GitHub releases…");
                    });
                }
                if let Some(result) = &self.result {
                    match result {
                        Ok(release) => {
                            ui.label(release.message(env!("CARGO_PKG_VERSION")));
                            ui.hyperlink_to("View release and downloads", release.url());
                        }
                        Err(error) => {
                            ui.label(format!("Could not check for updates. {error}"));
                        }
                    }
                }
                ui.hyperlink_to("All releases", releases::RELEASES);
                ui.hyperlink_to("Installation instructions", "https://streamlux.thim.dev/");
            });
        self.open = open;
    }
}
