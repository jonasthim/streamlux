use crate::{
    actions::{self, ACTIONS, Outcome},
    audio_worker, media_worker,
    mixer::Mixer,
    render,
    runtime::{self, Runtime},
};
use eframe::egui::{self, Color32, RichText};
use image::{Rgb, RgbImage};
use std::{path::PathBuf, sync::mpsc, time::Duration};
use streamlux_core::{BindingEditor, ControlAddress, DeckLayout, DialDirection, Workspace};
use streamlux_platform::{
    DeckInfo, DeviceManager,
    audio::{AudioSnapshot, DeviceKind},
    media::MediaPlayer,
};
use streamlux_protocol::{InputEvent, TouchGesture, encode_key_image, encode_window_image};

pub fn run(path: PathBuf, preview: bool) -> eframe::Result {
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([1240.0, 790.0])
            .with_min_inner_size([900.0, 620.0]),
        renderer: eframe::Renderer::Glow,
        ..Default::default()
    };
    eframe::run_native(
        "Streamlux",
        options,
        Box::new(move |cc| {
            let mut visuals = egui::Visuals::dark();
            visuals.panel_fill = Color32::from_rgb(27, 29, 30);
            visuals.selection.bg_fill = Color32::from_rgb(48, 77, 73);
            cc.egui_ctx.set_visuals(visuals);
            let mut fonts = egui::FontDefinitions::default();
            fonts.font_data.insert(
                "Inter".into(),
                std::sync::Arc::new(egui::FontData::from_static(include_bytes!(
                    "../../../streamlux/fonts/Inter-Variable.ttf"
                ))),
            );
            fonts
                .families
                .entry(egui::FontFamily::Proportional)
                .or_default()
                .insert(0, "Inter".into());
            cc.egui_ctx.set_fonts(fonts);
            cc.egui_ctx.global_style_mut(|style| {
                style
                    .text_styles
                    .insert(egui::TextStyle::Body, egui::FontId::proportional(14.0));
                style
                    .text_styles
                    .insert(egui::TextStyle::Button, egui::FontId::proportional(14.0));
                style
                    .text_styles
                    .insert(egui::TextStyle::Heading, egui::FontId::proportional(20.0));
                style.spacing.item_spacing = egui::vec2(8.0, 7.0);
                style.spacing.button_padding = egui::vec2(10.0, 5.0);
            });
            Ok(Box::new(Editor::new(path, preview)?))
        }),
    )
}

struct Editor {
    workspace: Workspace,
    path_edit: String,
    import_path: String,
    import_open: bool,
    selected: ControlAddress,
    binding: BindingEditor,
    search: String,
    status: String,
    devices: Vec<DeckInfo>,
    device_index: usize,
    runtime: Option<Runtime>,
    ready: bool,
    preview: bool,
    status_tx: mpsc::Sender<String>,
    status_rx: mpsc::Receiver<String>,
    media: media_worker::Worker,
    media_players: Vec<MediaPlayer>,
    audio: audio_worker::Worker,
    audio_inventory: Option<AudioSnapshot>,
    mixer: Option<Mixer>,
}
impl Editor {
    fn new(path: PathBuf, preview: bool) -> Result<Self, Box<dyn std::error::Error + Send + Sync>> {
        let workspace = Workspace::open(path.clone())?;
        let selected = ControlAddress::Key { column: 0, row: 0 };
        let binding = workspace.binding(selected);
        let (status_tx, status_rx) = mpsc::channel();
        let mut editor = Self {
            workspace,
            path_edit: path.to_string_lossy().into(),
            import_path: String::new(),
            import_open: false,
            selected,
            binding,
            search: String::new(),
            status: "Ready".into(),
            devices: Vec::new(),
            device_index: 0,
            runtime: None,
            ready: false,
            preview,
            status_tx,
            status_rx,
            media: media_worker::Worker::start(),
            media_players: Vec::new(),
            audio: audio_worker::Worker::start(),
            audio_inventory: None,
            mixer: None,
        };
        if !preview {
            editor.scan();
        }
        Ok(editor)
    }
    fn scan(&mut self) {
        match DeviceManager::new().and_then(|mut manager| manager.enumerate()) {
            Ok(devices) => {
                self.devices = devices;
                self.device_index = self.device_index.min(self.devices.len().saturating_sub(1));
                self.status = format!("{} USB deck(s) detected", self.devices.len());
            }
            Err(error) => self.status = error.to_string(),
        }
    }
    fn select(&mut self, address: ControlAddress) {
        self.selected = address;
        self.binding = self.workspace.runtime_binding(address);
    }
    fn refresh_selection(&mut self) {
        self.binding = self.workspace.runtime_binding(self.selected);
        self.send_frame();
    }
    fn connect(&mut self) {
        if self.runtime.is_some() {
            self.runtime = None;
            self.ready = false;
            self.status = "Disconnected".into();
            return;
        }
        if let Some(deck) = self.devices.get(self.device_index) {
            self.runtime = Some(Runtime::connect(deck.clone()));
            self.status = "Opening USB device…".into();
        }
    }
    fn active_layout(&self) -> DeckLayout {
        if self.ready
            && let Some(deck) = self.devices.get(self.device_index)
        {
            let spec = deck.spec();
            return DeckLayout {
                name: spec.name.into(),
                columns: spec.columns,
                rows: spec.rows,
                dials: spec.encoders,
            };
        }
        self.workspace.layout()
    }
    fn effective_binding(&self, address: ControlAddress) -> BindingEditor {
        if let Some(mixer) = &self.mixer {
            mixer.binding(
                &self.active_layout(),
                address,
                self.audio_inventory.as_ref(),
            )
        } else {
            self.workspace.runtime_binding(address)
        }
    }
    fn close_mixer(&mut self) {
        self.mixer = None;
        self.status = "Application mixer closed".into();
        self.send_frame();
    }
    fn move_mixer(&mut self, direction: i32) {
        let layout = self.active_layout();
        if let Some(mixer) = &mut self.mixer {
            mixer.move_page(&layout, self.audio_inventory.as_ref(), direction);
            self.send_frame();
        }
    }
    fn click_control(&mut self, address: ControlAddress) {
        if self.mixer.is_some() {
            self.run_control(address, 1);
        } else {
            self.select(address);
        }
    }
    fn displayed_binding(&self, address: ControlAddress) -> BindingEditor {
        let mut binding = self.effective_binding(address);
        if actions::is_audio(&binding.kind)
            && binding
                .setting("mixer_step_key")
                .and_then(serde_json::Value::as_bool)
                != Some(true)
        {
            let reading = actions::audio_target(&binding)
                .ok()
                .and_then(|target| self.audio_inventory.as_ref()?.reading(&target));
            if let Some(reading) = reading {
                let title = if binding.title.is_empty() {
                    actions::label(&binding).to_owned()
                } else {
                    binding.title.clone()
                };
                binding.title = format!("{title}\n{reading}");
            }
            return binding;
        }
        if !actions::is_media(&binding.kind) || !binding.title.is_empty() {
            return binding;
        }
        let preference = binding
            .setting("media_player")
            .and_then(serde_json::Value::as_str)
            .unwrap_or_default();
        let Some(player) =
            streamlux_platform::media::select_player(&self.media_players, preference)
        else {
            return binding;
        };
        let title = match binding.kind.as_str() {
            "media_now_playing" => player
                .title
                .clone()
                .unwrap_or_else(|| player.family.clone()),
            "media_volume" => player
                .volume
                .map(|volume| format!("{}%", (volume * 100.0).round() as u32))
                .unwrap_or_default(),
            "media_mute" => player
                .volume
                .map(|volume| if volume == 0.0 { "Muted" } else { "Audible" }.to_owned())
                .unwrap_or_default(),
            "play" => {
                if player.playback == "Playing" {
                    "Pause".into()
                } else {
                    "Play".into()
                }
            }
            _ => String::new(),
        };
        if !title.is_empty() {
            binding.title = title;
        }
        binding
    }
    fn send_frame(&mut self) {
        if !self.ready {
            return;
        }
        let Some(runtime) = self.runtime.as_ref() else {
            return;
        };
        let Some(deck) = self.devices.get(self.device_index) else {
            return;
        };
        let spec = deck.spec();
        let mut keys = Vec::new();
        let image_dir = self
            .workspace
            .path()
            .parent()
            .unwrap_or(std::path::Path::new("."))
            .join("images");
        if let Some(size) = spec.key_image {
            for row in 0..spec.rows {
                for column in 0..spec.columns {
                    let binding = self.displayed_binding(ControlAddress::Key { column, row });
                    let frame = render::key(&binding, &image_dir, size);
                    match encode_key_image(spec, &frame) {
                        Ok(data) => keys.push((row * spec.columns + column, data)),
                        Err(error) => {
                            self.status = error.to_string();
                            return;
                        }
                    }
                }
            }
        }
        let window = spec.window_image.and_then(|size| {
            let mut strip =
                RgbImage::from_pixel(size.width.into(), size.height.into(), Rgb([23, 26, 27]));
            if spec.encoders > 0 {
                let width = size.width / u16::from(spec.encoders);
                for index in 0..spec.encoders {
                    let binding = self.displayed_binding(ControlAddress::Dial {
                        index,
                        direction: DialDirection::Press,
                    });
                    let cell = render::key(
                        &binding,
                        &image_dir,
                        streamlux_protocol::PixelSize::new(width, size.height),
                    );
                    image::imageops::replace(
                        &mut strip,
                        &cell,
                        i64::from(u16::from(index) * width),
                        0,
                    );
                }
            }
            encode_window_image(spec, &strip).ok()
        });
        if !runtime.frame(runtime::Frame {
            brightness: self.workspace.brightness(),
            keys,
            window,
        }) {
            self.status = "USB runtime disconnected".into();
            self.ready = false;
        }
    }
    fn run_control(&mut self, address: ControlAddress, ticks: i32) {
        let binding = self.effective_binding(address);
        match binding.kind.as_str() {
            "mixer_close" => {
                self.close_mixer();
                return;
            }
            "mixer_previous" => {
                self.move_mixer(-1);
                return;
            }
            "mixer_next" => {
                self.move_mixer(1);
                return;
            }
            _ => {}
        }
        let direction = match address {
            ControlAddress::Dial { direction, .. } => direction,
            _ => DialDirection::Press,
        };
        self.run_binding(binding, direction, ticks);
    }
    fn run_binding(&mut self, binding: BindingEditor, direction: DialDirection, ticks: i32) {
        match actions::execute(&mut self.workspace, &binding, direction, ticks) {
            Ok(Outcome::Done(message)) => {
                self.status = message;
                self.refresh_selection();
            }
            Ok(Outcome::Audio(request)) => {
                self.status = match self.audio.submit(request) {
                    Ok(()) => "Sending audio action…".into(),
                    Err(error) => error,
                };
            }
            Ok(Outcome::ShowMixer) => {
                if Mixer::capacity(&self.active_layout()) == 0 {
                    self.status =
                        "This mixer needs a deck with room for at least one channel".into();
                } else {
                    self.mixer = Some(Mixer::new(binding));
                    self.status = "Application mixer opened".into();
                    self.send_frame();
                }
            }
            Ok(Outcome::Media { preference, action }) => {
                self.status = match self.media.submit(preference, action) {
                    Ok(()) => "Sending media action…".into(),
                    Err(error) => error,
                };
            }
            Ok(Outcome::Desktop(mut command)) => {
                let sender = self.status_tx.clone();
                let caption = actions::label(&binding).to_owned();
                self.status = format!("Running {caption}…");
                std::thread::spawn(move || {
                    let message = match command.status() {
                        Ok(status) if status.success() => caption,
                        Ok(status) => format!("{caption}: {status}"),
                        Err(error) => format!("{caption}: {error}"),
                    };
                    let _ = sender.send(message);
                });
            }
            Err(error) => self.status = error,
        }
    }
    fn process_input(&mut self, event: InputEvent) {
        let Some(device) = self.devices.get(self.device_index) else {
            return;
        };
        let spec = device.spec();
        match event {
            InputEvent::Key {
                index,
                pressed: true,
            } => self.run_control(
                ControlAddress::Key {
                    column: index % spec.columns,
                    row: index / spec.columns,
                },
                1,
            ),
            InputEvent::EncoderPress {
                index,
                pressed: true,
            } => self.run_control(
                ControlAddress::Dial {
                    index,
                    direction: DialDirection::Press,
                },
                1,
            ),
            InputEvent::EncoderTurn { index, ticks, .. } => self.run_control(
                ControlAddress::Dial {
                    index,
                    direction: if ticks < 0 {
                        DialDirection::Counterclockwise
                    } else {
                        DialDirection::Clockwise
                    },
                },
                i32::from(ticks).unsigned_abs() as i32,
            ),
            InputEvent::Touch(TouchGesture::Tap(point)) if spec.encoders > 0 => {
                if let Some(size) = spec.window_image {
                    let index = (u32::from(point.x) * u32::from(spec.encoders)
                        / u32::from(size.width)) as u8;
                    self.run_control(
                        ControlAddress::Dial {
                            index,
                            direction: DialDirection::Press,
                        },
                        1,
                    );
                }
            }
            InputEvent::TouchPoint {
                index,
                pressed: true,
            } => {
                if self.mixer.is_some() {
                    self.move_mixer(if index == 0 { -1 } else { 1 });
                    return;
                }
                let n = self.workspace.pages().len();
                let page = self.workspace.active_page();
                self.workspace.select_page(if index == 0 {
                    (page + n - 1) % n
                } else {
                    (page + 1) % n
                });
                self.refresh_selection();
            }
            _ => {}
        }
    }
    fn controls(&mut self, ui: &mut egui::Ui) {
        let layout = self.active_layout();
        if let Some(mixer) = &self.mixer {
            ui.heading("Application mixer");
            ui.label(format!(
                "Page {} of {}",
                mixer
                    .page
                    .min(mixer.pages(&layout, self.audio_inventory.as_ref()) - 1)
                    + 1,
                mixer.pages(&layout, self.audio_inventory.as_ref())
            ));
            ui.horizontal(|ui| {
                if ui.button("Previous").clicked() {
                    self.move_mixer(-1);
                }
                if ui.button("Close mixer").clicked() {
                    self.close_mixer();
                }
                if ui.button("Next").clicked() {
                    self.move_mixer(1);
                }
            });
        } else {
            ui.heading(&layout.name);
        }
        ui.label(format!(
            "{} keys · {} dials",
            u16::from(layout.columns) * u16::from(layout.rows),
            layout.dials
        ));
        ui.add_space(12.0);
        let key_size = (ui.available_width() / f32::from(layout.columns) - 6.0).clamp(28.0, 98.0);
        for row in 0..layout.rows {
            ui.horizontal(|ui| {
                for column in 0..layout.columns {
                    let address = ControlAddress::Key { column, row };
                    let binding = self.displayed_binding(address);
                    let caption = if binding.kind == "empty" {
                        format!(
                            "{}",
                            u16::from(row) * u16::from(layout.columns) + u16::from(column) + 1
                        )
                    } else if binding.title.is_empty() {
                        actions::label(&binding).into()
                    } else {
                        binding.title
                    };
                    let fill = if self.selected == address {
                        Color32::from_rgb(49, 102, 94)
                    } else {
                        Color32::from_rgb(39, 44, 46)
                    };
                    if ui
                        .add_sized(
                            [key_size, key_size],
                            egui::Button::new(RichText::new(caption).size(12.0))
                                .wrap()
                                .fill(fill),
                        )
                        .clicked()
                    {
                        self.click_control(address);
                    }
                }
            });
        }
        if layout.dials > 0 {
            ui.add_space(14.0);
            ui.label("Encoders");
            for index in 0..layout.dials {
                ui.horizontal(|ui| {
                    ui.label(format!("{}", index + 1));
                    if self.mixer.is_some() {
                        let press = ControlAddress::Dial {
                            index,
                            direction: DialDirection::Press,
                        };
                        let binding = self.displayed_binding(press);
                        let width = (ui.available_width() - 145.0).clamp(70.0, 240.0);
                        ui.add_sized(
                            [width, 24.0],
                            egui::Label::new(binding.title.replace('\n', " · ")).truncate(),
                        );
                        for (direction, label) in [
                            (DialDirection::Counterclockwise, "−"),
                            (DialDirection::Press, "Mute"),
                            (DialDirection::Clockwise, "+"),
                        ] {
                            let address = ControlAddress::Dial { index, direction };
                            if ui
                                .add_enabled(binding.kind != "empty", egui::Button::new(label))
                                .clicked()
                            {
                                self.click_control(address);
                            }
                        }
                        return;
                    }
                    for (direction, label) in [
                        (DialDirection::Counterclockwise, "CCW"),
                        (DialDirection::Press, "Press"),
                        (DialDirection::Clockwise, "CW"),
                    ] {
                        let address = ControlAddress::Dial { index, direction };
                        let binding = self.displayed_binding(address);
                        let text = if binding.kind == "empty" {
                            label.into()
                        } else {
                            format!("{label} · {}", actions::label(&binding))
                        };
                        if ui
                            .selectable_label(self.selected == address, text)
                            .clicked()
                        {
                            self.click_control(address);
                        }
                    }
                });
            }
        }
        ui.separator();
        let mut brightness = self.workspace.brightness();
        if ui
            .add(egui::Slider::new(&mut brightness, 0..=100).text("Brightness"))
            .changed()
        {
            self.workspace.set_brightness(brightness);
            self.send_frame();
        }
    }
    fn edit_audio(&mut self, ui: &mut egui::Ui) {
        let kind = self.binding.kind.clone();
        if kind == "audio_mixer" {
            let mut step = self
                .binding
                .setting("mixer_step")
                .and_then(serde_json::Value::as_u64)
                .unwrap_or(5)
                .clamp(1, 25);
            if ui
                .add(egui::Slider::new(&mut step, 1..=25).text("Volume step"))
                .changed()
            {
                self.binding
                    .set_setting("mixer_step", serde_json::json!(step));
            }
            for (key, label, default) in [
                ("mixer_include_system", "System volume", true),
                ("mixer_include_microphone", "Microphone", true),
                ("mixer_active_only", "Playing applications only", false),
            ] {
                let mut value = self
                    .binding
                    .setting(key)
                    .and_then(serde_json::Value::as_bool)
                    .unwrap_or(default);
                if ui.checkbox(&mut value, label).changed() {
                    self.binding.set_setting(key, serde_json::json!(value));
                }
            }
            return;
        }
        if !matches!(kind.as_str(), "audio_device" | "audio_app") {
            return;
        }
        let inventory = self.audio_inventory.as_ref();
        let mut target = self
            .binding
            .setting("audio_target")
            .and_then(serde_json::Value::as_str)
            .unwrap_or_default()
            .to_owned();
        let old_target = target.clone();
        if kind == "audio_device" {
            let mut device_kind = if self
                .binding
                .setting("audio_kind")
                .and_then(serde_json::Value::as_str)
                == Some("input")
            {
                DeviceKind::Input
            } else {
                DeviceKind::Output
            };
            let previous_kind = device_kind;
            ui.horizontal(|ui| {
                ui.selectable_value(&mut device_kind, DeviceKind::Output, "Output");
                ui.selectable_value(&mut device_kind, DeviceKind::Input, "Input");
            });
            if previous_kind != device_kind {
                self.binding.set_setting(
                    "audio_kind",
                    serde_json::json!(if device_kind == DeviceKind::Output {
                        "output"
                    } else {
                        "input"
                    }),
                );
                target.clear();
            }
            let label = if target.is_empty() {
                "Default device"
            } else {
                inventory
                    .and_then(|graph| graph.device(device_kind, &target))
                    .map(|device| device.label.as_str())
                    .unwrap_or(&target)
            };
            let reassign = self
                .binding
                .setting("audio_reassign")
                .and_then(serde_json::Value::as_bool)
                == Some(true);
            ui.label("Audio device");
            let mut confirmed = false;
            egui::ComboBox::from_id_salt("audio-target")
                .selected_text(if reassign { "Choose device" } else { label })
                .show_ui(ui, |ui| {
                    confirmed |= ui
                        .selectable_value(&mut target, String::new(), "Default device")
                        .clicked();
                    if let Some(graph) = inventory {
                        for device in graph
                            .devices
                            .iter()
                            .filter(|device| device.kind == device_kind)
                        {
                            confirmed |= ui
                                .selectable_value(&mut target, device.name.clone(), &device.label)
                                .clicked();
                        }
                    }
                });
            if confirmed || previous_kind != device_kind {
                self.binding
                    .set_setting("audio_reassign", serde_json::json!(false));
                self.binding.set_setting(
                    "audio_kind",
                    serde_json::json!(if device_kind == DeviceKind::Output {
                        "output"
                    } else {
                        "input"
                    }),
                );
            }
        } else {
            ui.label("Playback application");
            let label = if target.is_empty() {
                "Choose application"
            } else {
                inventory
                    .and_then(|graph| graph.application(&target))
                    .map(|app| app.label.as_str())
                    .unwrap_or(&target)
            };
            egui::ComboBox::from_id_salt("audio-target")
                .selected_text(label)
                .show_ui(ui, |ui| {
                    if let Some(graph) = inventory {
                        for application in &graph.applications {
                            ui.selectable_value(
                                &mut target,
                                application.identity.clone(),
                                &application.label,
                            );
                        }
                    }
                });
        }
        if target != old_target {
            self.binding
                .set_setting("audio_target", serde_json::json!(target));
        }
        let mut operation = self
            .binding
            .setting("audio_operation")
            .and_then(serde_json::Value::as_str)
            .unwrap_or("adjust")
            .to_owned();
        let previous = operation.clone();
        ui.label("Operation");
        egui::ComboBox::from_id_salt("audio-operation")
            .selected_text(match operation.as_str() {
                "adjust" => "Adjust volume",
                "set" => "Set volume",
                "toggle" => "Toggle mute",
                "mute" => "Mute",
                "unmute" => "Unmute",
                _ => "Choose operation",
            })
            .show_ui(ui, |ui| {
                for (value, label) in [
                    ("adjust", "Adjust volume"),
                    ("set", "Set volume"),
                    ("toggle", "Toggle mute"),
                    ("mute", "Mute"),
                    ("unmute", "Unmute"),
                ] {
                    ui.selectable_value(&mut operation, value.to_owned(), label);
                }
            });
        if operation != previous {
            if matches!(operation.as_str(), "adjust" | "set") && self.binding.value.is_empty() {
                self.binding.value = "5".into();
            }
            self.binding
                .set_setting("audio_operation", serde_json::json!(operation));
        }
        if inventory.is_none() {
            ui.label("PipeWire is unavailable");
        }
    }
    fn edit(&mut self, ui: &mut egui::Ui) {
        if self.mixer.is_some() {
            ui.heading("Application mixer");
            ui.label("Turn a dial to adjust volume or press it to toggle mute. On the virtual deck, click the controls to operate the mixer.");
            if ui.button("Return to profile").clicked() {
                self.close_mixer();
            }
            return;
        }
        ui.heading("Action");
        ui.label(match self.selected {
            ControlAddress::Key { column, row } => format!("Key {}, {}", column + 1, row + 1),
            ControlAddress::Dial { index, direction } => {
                format!("Dial {} · {direction:?}", index + 1)
            }
        });
        ui.add(
            egui::TextEdit::singleline(&mut self.search)
                .hint_text("Search actions or categories")
                .desired_width(f32::INFINITY),
        );
        let filter = self.search.to_lowercase();
        let mut categories = Vec::new();
        for action in ACTIONS {
            if !categories.contains(&action.category) {
                categories.push(action.category);
            }
        }
        egui::ScrollArea::vertical()
            .id_salt("action-choices")
            .max_height(280.0)
            .show(ui, |ui| {
                for category in categories {
                    let choices: Vec<_> = ACTIONS
                        .iter()
                        .filter(|a| {
                            a.category == category
                                && (filter.is_empty()
                                    || format!("{} {}", a.category, a.label)
                                        .to_lowercase()
                                        .contains(&filter))
                        })
                        .collect();
                    if choices.is_empty() {
                        continue;
                    }
                    egui::CollapsingHeader::new(category)
                        .default_open(!filter.is_empty() || category == "Audio and media")
                        .show(ui, |ui| {
                            for action in choices {
                                if ui
                                    .selectable_label(
                                        self.binding.kind == action.kind,
                                        action.label,
                                    )
                                    .clicked()
                                    && self.binding.kind != action.kind
                                {
                                    self.binding.kind = action.kind.into();
                                    self.binding.value = action.default.into();
                                }
                            }
                        });
                }
            });
        if !ACTIONS.iter().any(|a| a.kind == self.binding.kind) {
            ui.label(
                RichText::new(format!("Imported action: {}", self.binding.kind))
                    .color(Color32::LIGHT_YELLOW),
            );
        }
        ui.separator();
        ui.label("Title");
        ui.text_edit_singleline(&mut self.binding.title);
        if !matches!(
            self.binding.kind.as_str(),
            "audio_mixer"
                | "mute"
                | "audio_output_cycle"
                | "play"
                | "next_track"
                | "prev_track"
                | "media_stop"
                | "media_mute"
                | "media_shuffle"
                | "media_repeat"
                | "media_restart"
                | "media_now_playing"
                | "media_cover"
                | "empty"
                | "back"
                | "next"
                | "previous"
                | "page_home"
        ) {
            ui.label("Value");
            ui.text_edit_singleline(&mut self.binding.value);
        }
        self.edit_audio(ui);
        if actions::is_media(&self.binding.kind) {
            ui.label("Media player");
            let mut preference = self
                .binding
                .setting("media_player")
                .and_then(serde_json::Value::as_str)
                .unwrap_or_default()
                .to_owned();
            let previous = preference.clone();
            let mut families: Vec<_> = self
                .media_players
                .iter()
                .map(|player| player.family.as_str())
                .collect();
            families.sort_unstable();
            families.dedup();
            egui::ComboBox::from_id_salt("media-player")
                .selected_text(if preference.is_empty() {
                    "Automatic"
                } else {
                    &preference
                })
                .show_ui(ui, |ui| {
                    ui.selectable_value(&mut preference, String::new(), "Automatic");
                    for family in families {
                        ui.selectable_value(&mut preference, family.to_owned(), family);
                    }
                });
            if preference != previous {
                self.binding
                    .set_setting("media_player", serde_json::json!(preference));
            }
        }
        if self.binding.kind == "page" {
            ui.label("Destination");
            for page in self.workspace.pages() {
                let id = page["id"].as_str().unwrap_or_default();
                let name = page["name"].as_str().unwrap_or("Page");
                if ui
                    .selectable_label(self.binding.value == id, name)
                    .clicked()
                {
                    self.binding.value = id.into();
                }
            }
        }
        ui.checkbox(&mut self.binding.show_title, "Show title");
    }
    fn edit_buttons(&mut self, ui: &mut egui::Ui) {
        if self.mixer.is_some() {
            return;
        }
        ui.horizontal(|ui| {
            if ui.button("Apply binding").clicked() {
                match self.workspace.assign(self.selected, &self.binding) {
                    Ok(()) => {
                        self.status = "Binding applied".into();
                        self.send_frame();
                    }
                    Err(error) => self.status = error.to_string(),
                }
            }
            if ui.button("Try action").clicked() {
                let direction = match self.selected {
                    ControlAddress::Dial { direction, .. } => direction,
                    _ => DialDirection::Press,
                };
                self.run_binding(self.binding.clone(), direction, 1);
            }
        });
    }
}
impl eframe::App for Editor {
    fn logic(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        let events = self
            .runtime
            .as_ref()
            .map(Runtime::events)
            .unwrap_or_default();
        for event in events {
            match event {
                runtime::Event::Ready => {
                    self.ready = true;
                    self.status = "USB connected".into();
                    self.send_frame();
                }
                runtime::Event::Input(event) => self.process_input(event),
                runtime::Event::Failed(error) => {
                    self.ready = false;
                    self.runtime = None;
                    self.status = error;
                }
            }
        }
        while let Ok(message) = self.status_rx.try_recv() {
            self.status = message;
        }
        let mut media_changed = false;
        for event in self.media.events() {
            match event {
                media_worker::Event::Inventory(players) if self.media_players != players => {
                    self.media_players = players;
                    media_changed = true;
                }
                media_worker::Event::Inventory(_) => {}
                media_worker::Event::Status(status) => self.status = status,
            }
        }
        let mut audio_changed = false;
        for event in self.audio.events() {
            match event {
                audio_worker::Event::Inventory(inventory) if self.audio_inventory != inventory => {
                    self.audio_inventory = inventory;
                    audio_changed = true;
                }
                audio_worker::Event::Inventory(_) => {}
                audio_worker::Event::Status(status) => self.status = status,
            }
        }
        if audio_changed {
            self.send_frame();
        }
        if media_changed {
            self.send_frame();
        }
        ctx.request_repaint_after(Duration::from_millis(250));
        if self.runtime.is_some() {
            ctx.request_repaint_after(Duration::from_millis(40));
        }
    }
    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
        let surface = egui::Frame::new()
            .fill(Color32::from_rgb(28, 30, 31))
            .inner_margin(12);
        egui::Panel::top("toolbar")
            .resizable(false)
            .frame(surface)
            .show(ui, |ui| {
                ui.horizontal(|ui| {
                    ui.heading(RichText::new("Streamlux").size(25.0));
                    ui.label(
                        RichText::new("Rust · 2.0 alpha")
                            .small()
                            .color(Color32::GRAY),
                    );
                    ui.separator();
                    if ui.button("Undo").clicked() {
                        match self.workspace.move_history(true) {
                            Ok(true) => self.refresh_selection(),
                            Ok(false) => {}
                            Err(error) => self.status = error.to_string(),
                        }
                    }
                    if ui.button("Redo").clicked() {
                        match self.workspace.move_history(false) {
                            Ok(true) => self.refresh_selection(),
                            Ok(false) => {}
                            Err(error) => self.status = error.to_string(),
                        }
                    }
                    if ui.button("Import original layout").clicked() {
                        self.import_open = true;
                    }
                    if ui
                        .add(
                            egui::Button::new("Save workspace").fill(Color32::from_rgb(37, 84, 76)),
                        )
                        .clicked()
                    {
                        self.status = match self.workspace.save() {
                            Ok(()) => "Workspace saved".into(),
                            Err(error) => error.to_string(),
                        };
                    }
                });
                ui.horizontal(|ui| {
                    ui.label("Workspace");
                    ui.add(
                        egui::TextEdit::singleline(&mut self.path_edit)
                            .desired_width((ui.available_width() - 85.0).max(100.0)),
                    );
                    if ui.button("Open").clicked() {
                        match Workspace::open(PathBuf::from(&self.path_edit)) {
                            Ok(workspace) => {
                                self.workspace = workspace;
                                self.mixer = None;
                                self.select(ControlAddress::Key { column: 0, row: 0 });
                                self.status = "Workspace loaded".into();
                                self.send_frame();
                            }
                            Err(error) => self.status = error.to_string(),
                        }
                    }
                });
            });
        let mut import_open = self.import_open;
        let mut imported = false;
        egui::Window::new("Import Stream Deck 1.0 layout")
            .open(&mut import_open)
            .collapsible(false)
            .resizable(false)
            .show(ui.ctx(), |ui| {
                ui.label("Path to the original .iic layout file");
                ui.add(egui::TextEdit::singleline(&mut self.import_path).desired_width(420.0));
                if ui.button("Import profile").clicked() {
                    match streamlux_core::import_classic(
                        &mut self.workspace,
                        std::path::Path::new(&self.import_path),
                    ) {
                        Ok(()) => {
                            self.select(ControlAddress::Key { column: 0, row: 0 });
                            self.status =
                                "Original layout imported. Save workspace to keep it.".into();
                            self.send_frame();
                            imported = true;
                        }
                        Err(error) => self.status = error.to_string(),
                    }
                }
            });
        self.import_open = import_open && !imported;
        egui::Panel::bottom("status")
            .resizable(false)
            .frame(surface)
            .show(ui, |ui| {
                ui.label(&self.status);
            });
        egui::Panel::left("navigation")
            .exact_size(215.0)
            .resizable(false)
            .frame(surface)
            .show(ui, |ui| {
                egui::ScrollArea::vertical()
                    .id_salt("navigation-scroll")
                    .show(ui, |ui| {
                        ui.heading("Devices");
                        if !self.preview {
                            if ui.button("Refresh devices").clicked() {
                                self.scan();
                            }
                            for (index, device) in self.devices.iter().enumerate() {
                                if ui
                                    .selectable_label(
                                        self.device_index == index,
                                        device.spec().name,
                                    )
                                    .clicked()
                                    && self.runtime.is_none()
                                {
                                    self.device_index = index;
                                }
                            }
                            if !self.devices.is_empty()
                                && ui
                                    .button(if self.runtime.is_some() {
                                        "Disconnect"
                                    } else {
                                        "Connect"
                                    })
                                    .clicked()
                            {
                                self.connect();
                            }
                        } else {
                            ui.label("Virtual preview");
                        }
                        ui.add_space(12.0);
                        ui.separator();
                        ui.heading("Profiles");
                        let names: Vec<_> = self
                            .workspace
                            .profiles()
                            .iter()
                            .map(|p| p["name"].as_str().unwrap_or("Profile").to_owned())
                            .collect();
                        for (index, name) in names.into_iter().enumerate() {
                            if ui
                                .selectable_label(self.workspace.active_profile() == index, name)
                                .clicked()
                            {
                                self.mixer = None;
                                self.workspace.select_profile(index);
                                self.refresh_selection();
                            }
                        }
                        ui.add_space(12.0);
                        ui.separator();
                        ui.heading("Pages");
                        let names: Vec<_> = self
                            .workspace
                            .pages()
                            .iter()
                            .map(|p| p["name"].as_str().unwrap_or("Page").to_owned())
                            .collect();
                        for (index, name) in names.into_iter().enumerate() {
                            if ui
                                .selectable_label(self.workspace.active_page() == index, name)
                                .clicked()
                            {
                                self.mixer = None;
                                self.workspace.select_page(index);
                                self.refresh_selection();
                            }
                        }
                    });
            });
        egui::Panel::right("inspector")
            .exact_size(315.0)
            .resizable(false)
            .frame(surface)
            .show(ui, |ui| {
                egui::Panel::bottom("inspector-buttons")
                    .resizable(false)
                    .show(ui, |ui| self.edit_buttons(ui));
                egui::ScrollArea::vertical()
                    .id_salt("inspector-scroll")
                    .show(ui, |ui| self.edit(ui));
            });
        egui::CentralPanel::default()
            .frame(
                egui::Frame::new()
                    .fill(Color32::from_rgb(20, 22, 23))
                    .inner_margin(24),
            )
            .show(ui, |ui| {
                egui::ScrollArea::vertical()
                    .id_salt("controls-scroll")
                    .show(ui, |ui| self.controls(ui));
            });
    }
}
