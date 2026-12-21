use crate::{
    actions::{self, ACTIONS, Outcome},
    application_worker, artwork, audio_worker, claude_worker, ha_worker, keyboard_worker,
    macro_runner::{
        self, Gestures, Origin as MacroOrigin, Reply as MacroReply, Runner as MacroRunner,
    },
    media_controls::{self, Group as MediaGroup, MediaRack, Role as MediaRole, Scrub},
    media_worker,
    mixer::{InlineMixer, Mixer},
    power_hold::Hold as PowerHold,
    rack::{
        ClaudeRack, InlineClaude, InlineClaudeConfig, InlineRoom, InlineRoomConfig, Rack, RackData,
        RoomRack,
    },
    render,
    runtime::{self, Runtime},
    sdk_host::{
        self, Controller as SdkController, Desired as SdkDesired, Host as SdkHost,
        Update as SdkUpdate,
    },
    system_worker,
};
use eframe::egui::{self, Color32, RichText};
use image::{Rgb, RgbImage};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::PathBuf,
    sync::mpsc,
    time::{Duration, Instant},
};
use streamlux_core::{
    ActionClip, BindingEditor, BindingLocation, ControlAddress, ControlScope, DeckLayout,
    DialDirection, DialStackKind, ScopeChange, Workspace,
};
use streamlux_platform::{
    DeckInfo, DeviceManager,
    applications::Catalog,
    audio::{AudioSnapshot, DeviceKind},
    claude::{Inventory as ClaudeInventory, usage as claude_usage},
    desktop_instance::{Instance as DesktopInstance, Request as DesktopRequest},
    home_assistant::{ConnectionConfig, matching_room},
    media::{MediaPlayer, select_player},
    sdk_package::{BundledProfile, Package},
    system::Action as SystemAction,
};
use streamlux_protocol::{
    DeviceSpec, InputEvent, TouchGesture, encode_key_image, encode_window_image,
};

fn preview_caption(text: &str, width: f32) -> String {
    let max_chars = ((width - 14.0) / 6.0).floor().clamp(2.0, 30.0) as usize;
    let max_lines = ((width - 10.0) / 15.0).floor().clamp(1.0, 3.0) as usize;
    let mut lines = Vec::new();
    for paragraph in text.split('\n') {
        let mut line = String::new();
        for word in paragraph.split_whitespace() {
            let count = word.chars().count();
            if !line.is_empty() && line.chars().count() + 1 + count > max_chars {
                lines.push(std::mem::take(&mut line));
            }
            if count > max_chars {
                let mut chars = word.chars();
                while chars.clone().count() > max_chars {
                    lines.push(chars.by_ref().take(max_chars).collect());
                }
                line.extend(chars);
            } else {
                if !line.is_empty() {
                    line.push(' ');
                }
                line.push_str(word);
            }
        }
        if !line.is_empty() {
            lines.push(line);
        }
    }
    if lines.len() > max_lines {
        lines.truncate(max_lines);
        let last = lines.last_mut().expect("at least one preview line");
        let mut truncated: String = last.chars().take(max_chars.saturating_sub(1)).collect();
        truncated.push('…');
        *last = truncated;
    }
    lines.join("\n")
}

pub fn run(
    path: PathBuf,
    preview: bool,
    instance: DesktopInstance,
    visible: bool,
) -> eframe::Result {
    let mut editor = Editor::new(path, preview).map_err(eframe::Error::AppCreation)?;
    editor.desktop_instance = Some(instance);
    editor.window_visible = visible;
    editor.poll_desktop_launches();
    if !editor.window_visible {
        // Passive browser callbacks and background launches keep the real workers
        // running without mapping a window until an explicit activation.
        let ctx = egui::Context::default();
        while !editor.window_visible {
            editor.tick(&ctx);
            std::thread::sleep(Duration::from_millis(50));
        }
        editor.plugin_preview_images.clear();
    }
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_app_id("dev.streamlux.Streamlux")
            .with_inner_size(if editor.controls_only {
                [720.0, 600.0]
            } else {
                [1240.0, 790.0]
            })
            .with_min_inner_size(if editor.controls_only {
                [400.0, 350.0]
            } else {
                [900.0, 620.0]
            }),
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
                    "../assets/fonts/Inter-Variable.ttf"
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
            Ok(Box::new(editor))
        }),
    )
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum CreateKind {
    Profile,
    Page,
    LinkedPage,
}
struct CreateDialog {
    kind: CreateKind,
    name: String,
    context: (String, String),
    selected: ControlAddress,
    layer: Option<usize>,
}

#[derive(Clone, PartialEq)]
enum SdkPreviewSource {
    Key {
        appearance: streamlux_core::Appearance,
        image: Option<std::sync::Arc<RgbImage>>,
        status: Option<bool>,
    },
    Canvas(std::sync::Arc<RgbImage>),
}
impl SdkPreviewSource {
    fn render(&self, images: &std::path::Path) -> std::sync::Arc<RgbImage> {
        match self {
            Self::Key {
                appearance,
                image,
                status,
            } => {
                let mut binding = BindingEditor::new("plugin", "", "");
                binding.set_appearance(appearance.clone());
                std::sync::Arc::new(render::plugin_key(
                    &binding,
                    images,
                    streamlux_protocol::PixelSize {
                        width: 96,
                        height: 96,
                    },
                    image.as_deref(),
                    *status,
                ))
            }
            Self::Canvas(image) => image.clone(),
        }
    }
}
enum ShareOperation {
    NativeExport,
    WindowsExport(streamlux_core::ElgatoExport),
    Import,
}
struct ShareDialog {
    operation: ShareOperation,
    context: (String, String),
    address: ControlAddress,
    path: String,
}
struct Editor {
    workspace: Workspace,
    desktop_instance: Option<DesktopInstance>,
    path_edit: String,
    import_path: String,
    import_open: bool,
    transfer_open: bool,
    updates: crate::update_dialog::Dialog,
    transfer_path: String,
    transfer_history: bool,
    elgato_export: Option<streamlux_core::ElgatoExport>,
    restore_pending: bool,
    create_dialog: Option<CreateDialog>,
    action_clip: Option<ActionClip>,
    share_dialog: Option<ShareDialog>,
    selected: ControlAddress,
    infobar_pinned: bool,
    dial_edit_layer: Option<usize>,
    routed_presses: BTreeMap<u8, (BindingLocation, Instant)>,
    dial_save_at: Option<Instant>,
    binding: BindingEditor,
    sdk: SdkHost,
    plugins_open: bool,
    plugin_archive: String,
    plugin_search: String,
    plugin_settings_text: String,
    plugin_preview_images: BTreeMap<String, (SdkPreviewSource, egui::TextureHandle)>,
    search: String,
    action_category: String,
    status: String,
    devices: Vec<DeckInfo>,
    device_index: usize,
    runtime: Option<Runtime>,
    ready: bool,
    preview: bool,
    controls_only: bool,
    window_visible: bool,
    status_tx: mpsc::Sender<String>,
    status_rx: mpsc::Receiver<String>,
    media: media_worker::Worker,
    media_players: Vec<MediaPlayer>,
    media_received: Instant,
    media_track_times: BTreeMap<String, (String, Instant)>,
    media_scrubs: BTreeMap<String, Scrub>,
    artwork: artwork::Cache,
    media_preview: Option<egui::TextureHandle>,
    media_animation_at: Instant,
    audio: audio_worker::Worker,
    audio_inventory: Option<AudioSnapshot>,
    inline_mixer: Option<InlineMixer>,
    mixer_draft: serde_json::Value,
    solo_target: Option<String>,
    rack: Option<Rack>,
    ha: ha_worker::Worker,
    ha_inventory: Option<ha_worker::Inventory>,
    ha_draft: ConnectionConfig,
    ha_settings_open: bool,
    ha_saving: bool,
    ha_settings_result: String,
    room_request: u64,
    pending_room: Option<(u64, bool, (String, String))>,
    inline_room: Option<InlineRoom>,
    claude: claude_worker::Worker,
    claude_inventory: ClaudeInventory,
    inline_claude: Option<InlineClaude>,
    claude_watch_at: Instant,
    claude_ticker: render::ClaudeTicker,
    claude_animation_at: Instant,
    clock_animation_at: Instant,
    clock_minute: Option<u64>,
    keyboard: keyboard_worker::Worker,
    keyboard_enabled: bool,
    macros: MacroRunner,
    pending_sdk_steps: Vec<PendingSdkStep>,
    gestures: Gestures,
    held_gesture: Vec<(ControlAddress, Instant, BindingEditor)>,
    held_power: Vec<PowerHold>,
    power_animation_at: Instant,
    system: system_worker::Worker,
    awake: bool,
    applications: application_worker::Worker,
    app_catalog: Catalog,
    running_apps: BTreeSet<String>,
    app_search: String,
}
struct PendingSdkStep {
    location: BindingLocation,
    action: String,
    reply: MacroReply,
    deadline: Instant,
}
impl Editor {
    fn new(path: PathBuf, preview: bool) -> Result<Self, Box<dyn std::error::Error + Send + Sync>> {
        let workspace = Workspace::open(path.clone())?;
        let selected = ControlAddress::Key { column: 0, row: 0 };
        let binding = workspace.binding(selected);
        let (status_tx, status_rx) = mpsc::channel();
        let ha_path = path.with_file_name("home-assistant.json");
        let (ha_config, ha_settings_result) = match ConnectionConfig::load(&ha_path) {
            Ok(config) => (config, String::new()),
            Err(error) => (ConnectionConfig::default(), error),
        };
        let mixer_draft = workspace.page_mixer_settings();
        let sdk = SdkHost::new(
            path.parent()
                .unwrap_or(std::path::Path::new("."))
                .join("plugins"),
        );
        let plugin_settings_text =
            serde_json::to_string_pretty(&binding.settings()).unwrap_or_default();
        let mut editor = Self {
            workspace,
            desktop_instance: None,
            path_edit: path.to_string_lossy().into(),
            import_path: String::new(),
            import_open: false,
            transfer_open: false,
            updates: Default::default(),
            transfer_path: String::new(),
            transfer_history: true,
            elgato_export: None,
            restore_pending: false,
            create_dialog: None,
            action_clip: None,
            share_dialog: None,
            selected,
            infobar_pinned: false,
            dial_edit_layer: None,
            routed_presses: BTreeMap::new(),
            dial_save_at: None,
            action_category: actions::category(&binding.kind).into(),
            binding,
            sdk,
            plugins_open: false,
            plugin_archive: String::new(),
            plugin_search: String::new(),
            plugin_settings_text,
            plugin_preview_images: BTreeMap::new(),
            search: String::new(),
            status: "Ready".into(),
            devices: Vec::new(),
            device_index: 0,
            runtime: None,
            ready: false,
            preview,
            controls_only: false,
            window_visible: false,
            status_tx,
            status_rx,
            media: media_worker::Worker::start(),
            media_players: Vec::new(),
            media_received: Instant::now(),
            media_track_times: BTreeMap::new(),
            media_scrubs: BTreeMap::new(),
            artwork: artwork::Cache::new(),
            media_preview: None,
            media_animation_at: Instant::now(),
            audio: audio_worker::Worker::start(),
            audio_inventory: None,
            inline_mixer: None,
            mixer_draft,
            solo_target: None,
            rack: None,
            ha: ha_worker::Worker::start(ha_path, ha_config.clone()),
            ha_inventory: None,
            ha_draft: ha_config,
            ha_settings_open: false,
            ha_saving: false,
            ha_settings_result,
            room_request: 0,
            pending_room: None,
            inline_room: None,
            claude: claude_worker::Worker::start(),
            claude_inventory: ClaudeInventory::default(),
            inline_claude: None,
            claude_watch_at: Instant::now(),
            claude_ticker: render::ClaudeTicker::new(),
            claude_animation_at: Instant::now(),
            clock_animation_at: Instant::now(),
            clock_minute: None,
            keyboard: keyboard_worker::Worker::start(),
            keyboard_enabled: false,
            macros: MacroRunner::default(),
            pending_sdk_steps: Vec::new(),
            gestures: Gestures::default(),
            held_gesture: Vec::new(),
            held_power: Vec::new(),
            power_animation_at: Instant::now(),
            system: system_worker::Worker::start(),
            awake: false,
            applications: application_worker::Worker::start(),
            app_catalog: Catalog::default(),
            running_apps: BTreeSet::new(),
            app_search: String::new(),
        };
        if !preview {
            editor.scan();
        }
        editor.sync_inline_controls();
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
        if !matches!((self.selected, address), (ControlAddress::Dial {index: old, ..}, ControlAddress::Dial {index: new, ..}) if old == new)
        {
            self.dial_edit_layer = None;
        }
        self.selected = address;
        self.refresh_dial_editor_address();
        self.binding = self.editor_binding();
        self.infobar_pinned = address == ControlAddress::Infobar
            && self.binding.kind != "empty"
            && self.workspace.binding_location(address).pinned;
        self.mixer_draft = self.workspace.page_mixer_settings();
        self.plugin_settings_text =
            serde_json::to_string_pretty(&self.binding.settings()).unwrap_or_default();
        self.search.clear();
        self.action_category = actions::category(&self.binding.kind).into();
    }
    fn refresh_dial_editor_address(&mut self) {
        if let ControlAddress::Dial { index, .. } = self.selected {
            if let Some(stack) = self.workspace.dial_stack(index) {
                self.dial_edit_layer = Some(
                    self.dial_edit_layer
                        .unwrap_or(stack.selected)
                        .min(stack.count - 1),
                );
                if stack.kind == DialStackKind::Wheel {
                    self.selected = ControlAddress::Dial {
                        index,
                        direction: DialDirection::Press,
                    };
                }
            } else {
                self.dial_edit_layer = None;
            }
        }
    }
    fn editor_binding(&self) -> BindingEditor {
        self.dial_edit_layer.map_or_else(
            || self.workspace.runtime_binding(self.selected),
            |layer| self.workspace.dial_layer_binding(self.selected, layer),
        )
    }
    fn editor_location(&self) -> BindingLocation {
        self.workspace
            .dial_layer_location(self.selected, self.dial_edit_layer)
    }
    fn cancel_dial_inputs(&mut self, index: u8) {
        let matches =
            |address| matches!(address, ControlAddress::Dial {index: slot, ..} if slot == index);
        for direction in [
            DialDirection::Press,
            DialDirection::Clockwise,
            DialDirection::Counterclockwise,
        ] {
            let address = ControlAddress::Dial { index, direction };
            self.macros.cancel_key(address);
            self.gestures.cancel_key(address);
            self.sdk.release_gestures(Some(address));
        }
        self.pending_sdk_steps
            .retain(|step| !matches(step.location.address));
        self.held_gesture
            .retain(|(address, _, _)| !matches(*address));
        self.held_power.retain(|hold| !matches(hold.address));
        self.routed_presses.remove(&index);
    }
    fn dial_selection_changed(
        &mut self,
        index: u8,
        result: Result<bool, streamlux_core::WorkspaceError>,
    ) {
        match result {
            Ok(true) => {
                self.cancel_dial_inputs(index);
                if self.workspace.dial_wheel(index) {
                    self.dial_save_at = Some(Instant::now() + Duration::from_millis(200));
                } else {
                    self.dial_save_at = None;
                    if let Err(error) = self.workspace.save() {
                        self.status = error.to_string();
                    }
                }
                self.send_frame();
            }
            Ok(false) => {}
            Err(error) => self.status = error.to_string(),
        }
    }
    fn flush_dial_selection(&mut self) {
        if self.dial_save_at.take().is_some()
            && let Err(error) = self.workspace.save()
        {
            self.status = error.to_string();
        }
    }
    fn step_dial_stack(&mut self, index: u8, ticks: i32) {
        let result = self.workspace.step_dial_layer(index, ticks);
        self.dial_selection_changed(index, result);
    }
    fn activate_dial_stack(&mut self, index: u8, layer: usize) {
        let result = self.workspace.activate_dial_layer(index, layer);
        self.dial_selection_changed(index, result);
    }
    fn dial_stack_edited(&mut self, index: u8, layer: Option<usize>) {
        self.cancel_dial_inputs(index);
        self.sdk.invalidate_dial(index);
        self.dial_edit_layer = layer;
        self.select(self.selected);
        self.sync_inline_controls();
        if let Err(error) = self.workspace.save() {
            self.status = error.to_string();
        }
        self.send_frame();
    }
    fn refresh_selection(&mut self) {
        let context = self.deck_context();
        if self
            .pending_room
            .as_ref()
            .is_some_and(|(_, _, pending)| *pending != context)
        {
            self.pending_room = None;
        }
        self.media_scrubs.clear();
        self.held_gesture.clear();
        self.held_power.clear();
        self.routed_presses.clear();
        self.dial_edit_layer = None;
        if self.selected == ControlAddress::Infobar && !self.active_layout().infobar {
            self.selected = ControlAddress::Key { column: 0, row: 0 };
        }
        self.refresh_dial_editor_address();
        self.binding = self.editor_binding();
        self.infobar_pinned = self.selected == ControlAddress::Infobar
            && self.binding.kind != "empty"
            && self.workspace.binding_location(self.selected).pinned;
        self.mixer_draft = self.workspace.page_mixer_settings();
        self.plugin_settings_text =
            serde_json::to_string_pretty(&self.binding.settings()).unwrap_or_default();
        self.search.clear();
        self.action_category = actions::category(&self.binding.kind).into();
        self.sync_inline_controls();
        self.send_frame();
    }
    fn connect(&mut self) {
        self.cancel_macros();
        if self.runtime.is_some() {
            self.runtime = None;
            self.ready = false;
            self.rack = None;
            self.workspace.clear_bundled_profiles();
            self.sync_mixer_owner();
            self.media_scrubs.clear();
            self.held_gesture.clear();
            self.held_power.clear();
            self.refresh_selection();
            self.status = "Disconnected".into();
            return;
        }
        if let Some(deck) = self.devices.get(self.device_index) {
            self.runtime = Some(Runtime::connect(deck.clone()));
            if self.workspace.clear_bundled_profiles() {
                self.refresh_selection();
            }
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
                infobar: spec.touch_points == 2 && spec.window_image.is_some(),
            };
        }
        self.workspace.device_layout()
    }
    fn begin_create(&mut self, kind: CreateKind) {
        self.create_dialog = Some(CreateDialog {
            kind,
            name: String::new(),
            context: self.deck_context(),
            selected: self.selected,
            layer: self.dial_edit_layer,
        });
    }
    fn create_dialog(&mut self, ctx: &egui::Context) {
        let Some(mut dialog) = self.create_dialog.take() else {
            return;
        };
        let mut open = true;
        let mut completed = false;
        let title = match dialog.kind {
            CreateKind::Profile => "New profile",
            CreateKind::Page => "New page",
            CreateKind::LinkedPage => "New linked page",
        };
        egui::Window::new(title)
            .open(&mut open)
            .collapsible(false)
            .resizable(false)
            .show(ctx, |ui| {
                ui.label("Name");
                ui.add(egui::TextEdit::singleline(&mut dialog.name).desired_width(320.0));
                if ui.button("Create").clicked() {
                    let result = match dialog.kind {
                        CreateKind::Profile => self.workspace.create_profile(&dialog.name),
                        CreateKind::Page if dialog.context.0 == self.deck_context().0 => {
                            self.workspace.create_page(&dialog.name)
                        }
                        CreateKind::LinkedPage
                            if dialog.context == self.deck_context()
                                && dialog.selected == self.selected
                                && dialog.layer == self.dial_edit_layer =>
                        {
                            self.workspace.create_linked_page_at(
                                self.selected,
                                dialog.layer,
                                &dialog.name,
                                &mut self.binding,
                            )
                        }
                        _ => Err(streamlux_core::WorkspaceError::Invalid(
                            "The selected profile or control changed",
                        )),
                    };
                    match result {
                        Ok(()) => {
                            completed = true;
                            self.rack = None;
                            self.pending_room = None;
                            if dialog.kind != CreateKind::LinkedPage {
                                self.select(ControlAddress::Key { column: 0, row: 0 });
                            }
                            self.refresh_selection();
                            self.status = format!("{title} created. Save workspace to keep it.");
                        }
                        Err(error) => self.status = error.to_string(),
                    }
                }
            });
        if open && !completed {
            self.create_dialog = Some(dialog);
        }
    }
    fn deck_context(&self) -> (String, String) {
        (
            self.workspace.profiles()[self.workspace.active_profile()]["id"]
                .as_str()
                .unwrap_or_default()
                .into(),
            self.workspace.pages()[self.workspace.active_page()]["id"]
                .as_str()
                .unwrap_or_default()
                .into(),
        )
    }
    fn request_room(&mut self, target: String, inline: bool) {
        self.room_request = self.room_request.wrapping_add(1);
        self.pending_room = Some((self.room_request, inline, self.deck_context()));
        self.status = match self.ha.open_room(self.room_request, target) {
            Ok(()) => "Loading Home Assistant room…".into(),
            Err(error) => {
                self.pending_room = None;
                error
            }
        };
    }
    fn sync_inline_controls(&mut self) {
        self.sync_inline_mixer();
        self.sync_inline_room();
        self.sync_inline_claude();
    }
    fn sync_inline_mixer(&mut self) {
        let slots: Vec<_> = (0..self.active_layout().dials)
            .filter(|index| {
                !self.workspace.dial_has_stack(*index)
                    && self
                        .workspace
                        .binding(ControlAddress::Dial {
                            index: *index,
                            direction: DialDirection::Press,
                        })
                        .kind
                        == "audio_mixer_channel"
            })
            .collect();
        if slots.is_empty() {
            self.inline_mixer = None;
            self.sync_mixer_owner();
            return;
        }
        let context = self.deck_context();
        let settings = self.workspace.page_mixer_settings();
        if self.inline_mixer.as_ref().is_none_or(|group| {
            group.context != context || group.slots != slots || group.settings != settings
        }) {
            self.inline_mixer = Some(InlineMixer::new(
                context,
                slots,
                settings,
                self.audio_inventory.as_ref(),
            ));
        }
        self.sync_mixer_owner();
    }
    fn move_inline_mixer(&mut self, direction: i32) {
        if let Some(group) = &mut self.inline_mixer {
            group.move_page(self.audio_inventory.as_ref(), direction);
            self.held_gesture.clear();
            self.held_power.clear();
            self.send_frame();
        }
    }
    fn sync_inline_claude(&mut self) {
        let layout = self.active_layout();
        let slots: Vec<_> = (0..layout.dials)
            .filter(|index| {
                !self.workspace.dial_has_stack(*index)
                    && self
                        .workspace
                        .binding(ControlAddress::Dial {
                            index: *index,
                            direction: DialDirection::Press,
                        })
                        .kind
                        == "claude_session_channel"
            })
            .collect();
        if slots.is_empty() {
            self.inline_claude = None;
            return;
        }
        let (profile, page) = self.deck_context();
        let config = InlineClaudeConfig {
            profile,
            page,
            slots,
        };
        if self
            .inline_claude
            .as_ref()
            .is_none_or(|group| group.config != config)
        {
            self.inline_claude = Some(InlineClaude::new(config));
        }
    }
    fn rack_data(&self) -> RackData<'_> {
        RackData {
            audio: self.audio_inventory.as_ref(),
            ha: self.ha_inventory.as_ref(),
            claude: &self.claude_inventory,
        }
    }
    fn watch_claude(&self) -> bool {
        if actions::is_claude(&self.binding.kind)
            || self.inline_claude.is_some()
            || matches!(self.rack, Some(Rack::Claude(_)))
        {
            return true;
        }
        let layout = self.active_layout();
        (0..layout.rows).any(|row| {
            (0..layout.columns).any(|column| {
                actions::is_claude(
                    &self
                        .workspace
                        .binding(ControlAddress::Key { column, row })
                        .kind,
                )
            })
        }) || (0..layout.dials).any(|index| {
            actions::is_claude(
                &self
                    .workspace
                    .binding(ControlAddress::Dial {
                        index,
                        direction: DialDirection::Press,
                    })
                    .kind,
            )
        })
    }
    fn sync_inline_room(&mut self) {
        let layout = self.active_layout();
        let mut slots = Vec::new();
        let mut default = String::new();
        for index in 0..layout.dials {
            let binding = self.workspace.binding(ControlAddress::Dial {
                index,
                direction: DialDirection::Press,
            });
            if !self.workspace.dial_has_stack(index) && binding.kind == "ha_room_channel" {
                slots.push(index);
                if default.is_empty() && !binding.value.trim().is_empty() {
                    default = binding.value.trim().into();
                }
            }
        }
        if slots.is_empty() {
            self.inline_room = None;
            if self
                .pending_room
                .as_ref()
                .is_some_and(|(_, inline, _)| *inline)
            {
                self.pending_room = None;
            }
            return;
        }
        let (profile, page) = self.deck_context();
        let config = InlineRoomConfig {
            profile,
            page,
            slots,
            default: default.clone(),
        };
        if self
            .inline_room
            .as_ref()
            .is_some_and(|room| room.config == config)
        {
            return;
        }
        if self
            .pending_room
            .as_ref()
            .is_some_and(|(_, inline, _)| *inline)
        {
            self.pending_room = None;
        }
        self.inline_room = Some(InlineRoom::new(config));
        if !default.is_empty() {
            self.request_room(default, true);
        }
    }
    fn effective_binding(&self, address: ControlAddress) -> BindingEditor {
        if let Some(mixer) = &self.rack {
            mixer.binding(&self.active_layout(), address, self.rack_data())
        } else {
            if let ControlAddress::Dial { index, direction } = address
                && let Some(group) = &self.inline_mixer
                && group.slots.contains(&index)
                && (direction == DialDirection::Press
                    || self.workspace.binding(address).kind == "empty")
                && let Some(binding) =
                    group.binding(index, direction, self.audio_inventory.as_ref())
            {
                return binding;
            }
            if let ControlAddress::Dial { index, direction } = address
                && let Some(room) = &self.inline_room
                && room.config.slots.contains(&index)
            {
                let binding = self.workspace.binding(address);
                if direction == DialDirection::Press || binding.kind == "empty" {
                    if let Some(binding) =
                        room.binding(index, direction, self.ha_inventory.as_ref())
                    {
                        return binding;
                    }
                    if direction == DialDirection::Press {
                        let mut binding = binding;
                        if binding.title.is_empty() {
                            binding.title = if room.room.is_some() {
                                "No entity".into()
                            } else {
                                "Choose room".into()
                            };
                        }
                        return binding;
                    }
                }
            }
            if let ControlAddress::Dial {
                index,
                direction: DialDirection::Press,
            } = address
                && let Some(group) = &self.inline_claude
                && group.config.slots.contains(&index)
            {
                if let Some(binding) = group.binding(index, &self.claude_inventory) {
                    return binding;
                }
                return BindingEditor::new("claude_session_channel", "No running session", "");
            }
            if let ControlAddress::Dial { index, direction } = address
                && !self.workspace.dial_wheel(index)
            {
                let press = self.workspace.binding(ControlAddress::Dial {
                    index,
                    direction: DialDirection::Press,
                });
                if press.kind == "media_dial"
                    && (direction == DialDirection::Press
                        || self.workspace.binding(address).kind == "empty")
                {
                    let role = MediaRole::from_binding(&press).unwrap_or(MediaRole::Track);
                    return role.binding(&press, direction, false);
                }
            }
            self.workspace.runtime_binding(address)
        }
    }
    fn close_rack(&mut self) {
        self.pending_room = None;
        self.media_scrubs.clear();
        self.held_gesture.clear();
        self.held_power.clear();
        let title = self
            .rack
            .as_ref()
            .map(Rack::title)
            .unwrap_or("Controls")
            .to_owned();
        self.rack = None;
        self.status = format!("{title} closed");
        self.send_frame();
    }
    fn move_rack(&mut self, direction: i32) {
        let layout = self.active_layout();
        if let Some(mixer) = &mut self.rack {
            self.media_scrubs.clear();
            self.held_gesture.clear();
            self.held_power.clear();
            mixer.move_page(
                &layout,
                RackData {
                    audio: self.audio_inventory.as_ref(),
                    ha: self.ha_inventory.as_ref(),
                    claude: &self.claude_inventory,
                },
                direction,
            );
            self.send_frame();
        }
    }
    fn click_control(&mut self, address: ControlAddress) {
        if self.rack.is_some() || self.controls_only {
            self.run_control(address, 1);
        } else {
            self.select(address);
        }
    }
    fn click_solo(&mut self, address: ControlAddress) {
        if self.mixer_owner() != 0
            && let Some(binding) = Self::hold_binding(&self.effective_binding(address))
            && binding.kind == "audio_solo"
        {
            self.run_binding(binding, DialDirection::Press, 1);
        }
    }
    fn media_groups(&self) -> Vec<MediaGroup> {
        let mut groups = Vec::<MediaGroup>::new();
        for index in 0..self.active_layout().dials {
            if self.rack.is_none() && self.workspace.dial_has_stack(index) {
                continue;
            }
            let binding = self.effective_binding(ControlAddress::Dial {
                index,
                direction: DialDirection::Press,
            });
            if !actions::is_media(&binding.kind) {
                continue;
            }
            let Some(role) = MediaRole::from_binding(&binding) else {
                continue;
            };
            let preference = media_controls::preference(&binding);
            let group = if let Some(group) = groups
                .iter_mut()
                .find(|group| group.preference == preference)
            {
                group
            } else {
                groups.push(MediaGroup::new(&binding));
                groups.last_mut().expect("new media group")
            };
            group.slots.push((index, role));
        }
        groups
    }
    fn cover_source(&self, binding: &BindingEditor) -> Option<&str> {
        if binding.kind != "media_cover" || !binding.image.is_empty() {
            return None;
        }
        select_player(&self.media_players, media_controls::preference(binding))?
            .artwork
            .as_deref()
    }
    fn refresh_media_artwork(&mut self, ctx: &egui::Context) -> bool {
        let mut sources = BTreeSet::new();
        let layout = self.active_layout();
        for row in 0..layout.rows {
            for column in 0..layout.columns {
                let binding = self.effective_binding(ControlAddress::Key { column, row });
                if let Some(source) = self.cover_source(&binding) {
                    sources.insert(source.to_owned());
                }
            }
        }
        for group in self.media_groups() {
            if let Some(source) = select_player(&self.media_players, &group.preference)
                .and_then(|player| player.artwork.as_ref())
            {
                sources.insert(source.clone());
            }
        }
        let updated = self.artwork.poll(ctx);
        for source in sources {
            self.artwork.request(&source);
        }
        updated
    }
    fn sync_media_tracks(&mut self, now: Instant) {
        self.media_track_times.retain(|owner, _| {
            self.media_players
                .iter()
                .any(|player| &player.owner == owner)
        });
        for player in &self.media_players {
            let identity = format!("{:?} {:?} {:?}", player.track, player.title, player.artist);
            let entry = self
                .media_track_times
                .entry(player.owner.clone())
                .or_insert_with(|| (identity.clone(), now));
            if entry.0 != identity {
                *entry = (identity, now);
            }
        }
    }
    fn paint_media_groups(&self, strip: &mut RgbImage, cells: u8, now: Instant) {
        if cells == 0 {
            return;
        }
        let cell_width = strip.width() / u32::from(cells);
        if cell_width == 0 {
            return;
        }
        for group in self.media_groups() {
            let Some(width) = cell_width
                .checked_mul(group.slots.len() as u32)
                .and_then(|width| u16::try_from(width).ok())
            else {
                continue;
            };
            let size = streamlux_protocol::PixelSize::new(width, strip.height() as u16);
            let player = select_player(&self.media_players, &group.preference);
            let elapsed = now.saturating_duration_since(self.media_received);
            let scrub = player.and_then(|player| {
                self.media_scrubs
                    .get(&group.preference)
                    .filter(|scrub| scrub.group == group && scrub.matches(player))
            });
            let position = scrub
                .map(|scrub| scrub.target)
                .or_else(|| player.and_then(|player| player.position_after(elapsed)));
            let progress = player
                .and_then(|player| player.length)
                .filter(|length| *length > 0)
                .and_then(|length| position.map(|pos| pos as f32 / length as f32));
            let title = if group.title {
                player
                    .and_then(|player| player.title.as_deref())
                    .unwrap_or("No track")
            } else {
                ""
            };
            let artist = if group.artist {
                player
                    .and_then(|player| player.artist.as_deref())
                    .unwrap_or("")
            } else {
                ""
            };
            let cover = player
                .and_then(|player| player.artwork.as_deref())
                .and_then(|source| self.artwork.image(source));
            let marquee = player
                .and_then(|player| self.media_track_times.get(&player.owner))
                .filter(|_| group.scroll)
                .map(|(_, start)| now.saturating_duration_since(*start));
            let labels: Vec<_> = group
                .slots
                .iter()
                .map(|(_, role)| role.reading(player, position))
                .collect();
            let rendered = render::media_strip(
                size,
                render::MediaStrip {
                    title,
                    artist,
                    cover,
                    progress,
                    scrubbing: scrub.is_some(),
                    elapsed: marquee,
                    labels: &labels,
                },
            );
            for (offset, (index, _)) in group
                .slots
                .iter()
                .enumerate()
                .filter(|(_, (index, _))| *index < cells)
            {
                let portion = image::imageops::crop_imm(
                    &rendered,
                    offset as u32 * cell_width,
                    0,
                    cell_width,
                    strip.height(),
                )
                .to_image();
                image::imageops::replace(
                    strip,
                    &portion,
                    i64::from(u32::from(*index) * cell_width),
                    0,
                );
            }
        }
    }
    fn media_scrub_control(
        &mut self,
        address: ControlAddress,
        binding: &BindingEditor,
        ticks: i32,
    ) -> bool {
        let ControlAddress::Dial { index, direction } = address else {
            return false;
        };
        let preference = media_controls::preference(binding);
        let Some(group) = self.media_groups().into_iter().find(|group| {
            group.preference == preference && group.slots.iter().any(|(slot, _)| *slot == index)
        }) else {
            return false;
        };
        if direction == DialDirection::Press
            && matches!(binding.kind.as_str(), "media_restart" | "play")
            && self.media_scrubs.contains_key(preference)
        {
            self.finish_media_scrub(preference);
            return true;
        }
        if binding.kind != "media_seek" || direction == DialDirection::Press {
            return false;
        }
        let Some(player) = select_player(&self.media_players, preference) else {
            return false;
        };
        let Ok(step) = binding.value.parse::<i32>().or_else(|_| {
            if binding.value.trim().is_empty() {
                Ok(5)
            } else {
                Err(())
            }
        }) else {
            return false;
        };
        if step == 0 || step.unsigned_abs() > 600 {
            return false;
        }
        let sign = if direction == DialDirection::Counterclockwise {
            -1
        } else {
            1
        };
        let offset = i64::from(step)
            .saturating_mul(i64::from(ticks))
            .saturating_mul(sign * 1_000_000);
        let now = Instant::now();
        if let Some(scrub) = Scrub::update(
            self.media_scrubs.get(preference),
            group,
            player,
            offset,
            now.saturating_duration_since(self.media_received),
            now,
        ) {
            self.media_scrubs.insert(preference.into(), scrub);
            self.status = "Seeking…".into();
            self.media_animation_at = now;
            self.send_frame();
            true
        } else {
            false
        }
    }
    fn finish_media_scrub(&mut self, preference: &str) {
        let Some(scrub) = self.media_scrubs.remove(preference) else {
            return;
        };
        if !self.media_groups().contains(&scrub.group)
            || !select_player(&self.media_players, preference)
                .is_some_and(|player| scrub.matches(player))
        {
            return;
        }
        self.status = match self.media.submit(preference.into(), scrub.action()) {
            Ok(()) => "Seeking to selected position…".into(),
            Err(error) => error,
        };
        self.send_frame();
    }
    fn animate_media(&mut self, ctx: &egui::Context) {
        let now = Instant::now();
        let expired: Vec<_> = self
            .media_scrubs
            .iter()
            .filter(|(_, scrub)| now >= scrub.deadline)
            .map(|(key, _)| key.clone())
            .collect();
        for key in expired {
            self.finish_media_scrub(&key);
        }
        if now < self.media_animation_at {
            return;
        }
        self.media_animation_at = now + Duration::from_millis(125);
        let groups = self.media_groups();
        if groups.is_empty() {
            self.media_preview = None;
            return;
        }
        let layout = self.active_layout();
        let mut preview =
            RgbImage::from_pixel(u32::from(layout.dials) * 200, 100, Rgb([23, 26, 27]));
        self.paint_media_groups(&mut preview, layout.dials, now);
        let image = egui::ColorImage::from_rgb(
            [preview.width() as usize, preview.height() as usize],
            preview.as_raw(),
        );
        if let Some(texture) = &mut self.media_preview {
            texture.set(image, egui::TextureOptions::LINEAR);
        } else {
            self.media_preview =
                Some(ctx.load_texture("media-strip", image, egui::TextureOptions::LINEAR));
        }
        if self.ready
            && let Some(runtime) = &self.runtime
            && let Some(deck) = self.devices.get(self.device_index)
        {
            let image_dir = self
                .workspace
                .path()
                .parent()
                .unwrap_or(std::path::Path::new("."))
                .join("images");
            if let Some(window) = self.render_window(deck.spec(), &image_dir)
                && !runtime.window(window)
            {
                self.ready = false;
                self.rack = None;
                self.sync_mixer_owner();
            }
        }
        ctx.request_repaint_after(Duration::from_millis(125));
    }
    fn displayed_binding(&self, address: ControlAddress) -> BindingEditor {
        let mut binding = self.effective_binding(address);
        if matches!(binding.kind.as_str(), "sequence_switch" | "hotkey_switch") {
            let field = if binding.kind == "hotkey_switch" {
                "shortcut_next"
            } else {
                "sequence_next"
            };
            let index =
                usize::from(binding.setting(field).and_then(serde_json::Value::as_u64) == Some(1));
            if let Some(face) = binding.steps().get(index) {
                if !face.title.is_empty() {
                    binding.title = face.title.clone();
                }
                if !face.image.is_empty() {
                    binding.image = face.image.clone();
                }
                binding.show_title = face.show_title;
            }
        }
        if let Some((step, total)) = self.macros.progress(&self.deck_context(), address) {
            let title = if binding.title.is_empty() {
                actions::label(&binding).to_owned()
            } else {
                binding.title.clone()
            };
            binding.title = format!("{title}\nStep {step}/{total}");
            binding.show_title = true;
            return binding;
        }
        if let Some(action) = SystemAction::from_kind(&binding.kind) {
            if let Some(hold) = self
                .held_power
                .iter()
                .find(|hold| hold.address == address && hold.binding == binding)
            {
                let percent = hold.percent(Instant::now());
                let title = if binding.title.is_empty() {
                    action.label().to_owned()
                } else {
                    binding.title.clone()
                };
                binding.title = if percent == 100 {
                    format!("{title}\nRelease to confirm")
                } else {
                    format!("{title}\nHold {percent}%")
                };
                binding.set_setting("power_progress", serde_json::json!(percent));
            } else if action == SystemAction::KeepAwake {
                let title = if binding.title.is_empty() {
                    action.label().to_owned()
                } else {
                    binding.title.clone()
                };
                binding.title = format!("{title}\n{}", if self.awake { "On" } else { "Off" });
                binding.set_setting("awake_active", serde_json::json!(self.awake));
            }
            return binding;
        }
        if matches!(binding.kind.as_str(), "app" | "close_app") {
            if binding.title.is_empty()
                && let Some(app) = self.app_catalog.get(&binding.value)
            {
                binding.title = app.name.clone();
            }
            if self.running_apps.contains(&binding.value) && binding.kind == "app" {
                binding.set_setting("launcher_running", serde_json::json!(true));
            }
            return binding;
        }
        if binding.kind == "claude_usage" {
            let reading = claude_usage(&self.claude_inventory.sessions, &binding.value);
            let details = reading.lines.join("\n");
            binding.title = if binding.title.is_empty() {
                details
            } else {
                format!("{}\n{details}", binding.title)
            };
            return binding;
        }
        if matches!(binding.kind.as_str(), "claude_session" | "claude_continue") {
            let (waiting, slot, running_only) = actions::claude_selection(&binding);
            if let Some(session) =
                self.claude_inventory
                    .select(&binding.value, waiting, slot, running_only)
            {
                let title = if binding.title.is_empty() {
                    session.title.clone()
                } else {
                    binding.title.clone()
                };
                let question = if session.state == streamlux_platform::claude::State::Waiting
                    && !session.question.is_empty()
                {
                    format!("\n{}", session.question)
                } else {
                    String::new()
                };
                binding.title = format!("{title}\n{}{question}", session.status());
            } else if binding.title.is_empty() {
                binding.title = if waiting {
                    "No waiting session".into()
                } else {
                    "Session unavailable".into()
                };
            }
            return binding;
        }
        if actions::is_ha(&binding.kind) {
            if let Some(inventory) = &self.ha_inventory {
                if matches!(
                    binding.kind.as_str(),
                    "ha_room" | "ha_room_toggle" | "ha_room_channel"
                ) {
                    if let Some(room) = matching_room(&inventory.rooms, &binding.value) {
                        let on = room
                            .entries
                            .iter()
                            .filter(|entry| {
                                inventory
                                    .states
                                    .get(&entry.entity)
                                    .is_some_and(|state| state.state == "on")
                            })
                            .count();
                        let title = if binding.title.is_empty() {
                            room.name.clone()
                        } else {
                            binding.title.clone()
                        };
                        binding.title = format!("{title}\n{on}/{} on", room.entries.len());
                    }
                } else if let Some(state) = inventory.states.get(&binding.value) {
                    let title = if binding.title.is_empty() {
                        state.name.clone()
                    } else {
                        binding.title.clone()
                    };
                    binding.title = format!("{title}\n{}", state.reading());
                }
            }
            return binding;
        }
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
                let solo = binding.kind == "audio_app"
                    && self.solo_target.as_deref().is_some_and(|identity| {
                        binding
                            .setting("audio_target")
                            .and_then(serde_json::Value::as_str)
                            == Some(identity)
                    });
                if solo {
                    binding.set_setting("mixer_solo_active", serde_json::json!(true));
                    binding.title = format!("Solo · {title}\n{reading}");
                } else {
                    binding.title = format!("{title}\n{reading}");
                }
            }
            return binding;
        }
        if !actions::is_media(&binding.kind) {
            return binding;
        }
        let Some(player) = select_player(&self.media_players, media_controls::preference(&binding))
        else {
            return binding;
        };
        let reading = match binding.kind.as_str() {
            "media_now_playing" => player
                .title
                .clone()
                .unwrap_or_else(|| player.family.clone()),
            "media_volume" => player
                .volume
                .map(|vol| format!("{:.0}%", vol * 100.0))
                .unwrap_or_default(),
            "media_mute" => player
                .volume
                .map(|vol| {
                    if vol <= 0.0 {
                        "Muted".to_owned()
                    } else {
                        format!("{:.0}%", vol * 100.0)
                    }
                })
                .unwrap_or_default(),
            "media_shuffle" => player
                .shuffle
                .map(|shuffle| if shuffle { "Shuffle on" } else { "Shuffle off" }.to_owned())
                .unwrap_or_default(),
            "media_repeat" => player
                .repeat
                .as_deref()
                .map(|value| {
                    match value {
                        "Track" => "Repeat track",
                        "Playlist" => "Repeat all",
                        _ => "Repeat off",
                    }
                    .into()
                })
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
        if !reading.is_empty() {
            if binding.title.is_empty()
                || binding.title == actions::label(&binding)
                || binding.kind == "media_now_playing"
            {
                binding.title = reading;
            } else {
                binding.title = format!("{}\n{reading}", binding.title);
            }
        }
        binding
    }
    fn claude_dial_session(&self, index: u8) -> Option<&streamlux_platform::claude::Session> {
        let binding = self.effective_binding(ControlAddress::Dial {
            index,
            direction: DialDirection::Press,
        });
        if !matches!(binding.kind.as_str(), "claude_session" | "claude_continue") {
            return None;
        }
        let (waiting, slot, running_only) = actions::claude_selection(&binding);
        self.claude_inventory
            .select(&binding.value, waiting, slot, running_only)
    }
    fn infobar_reading(&self) -> render::InfobarReading {
        let layout = self.active_layout();
        if let Some(rack) = &self.rack {
            return render::InfobarReading {
                title: rack.title().into(),
                caption: self.workspace.profile_name().into(),
                position: rack
                    .page()
                    .min(rack.pages(&layout, self.rack_data()).saturating_sub(1))
                    + 1,
                count: rack.pages(&layout, self.rack_data()).max(1),
                back: true,
                position_only: false,
            };
        }
        let (position, count, back) = self.workspace.page_position();
        let binding = self.workspace.binding(ControlAddress::Infobar);
        let mut reading = render::InfobarReading {
            title: self.workspace.page_name().into(),
            caption: self.workspace.profile_name().into(),
            position,
            count,
            back,
            position_only: false,
        };
        match binding.kind.as_str() {
            "clock" => {
                let clock = streamlux_core::clock::reading(&binding);
                reading.title = clock.text;
                reading.caption = clock.caption;
            }
            "page_indicator" => {
                reading.title = format!("{position} / {count}");
                reading.caption = self.workspace.page_name().into();
                reading.position_only = true;
            }
            "plugin" => {
                let action = self
                    .sdk
                    .catalog
                    .find(&binding.value)
                    .filter(|(_, action)| action.supports("Neo"));
                reading.title = if binding.title.is_empty() {
                    action
                        .map(|(_, action)| action.name.clone())
                        .unwrap_or(binding.value)
                } else {
                    binding.title
                };
                reading.caption = if action.is_some() {
                    "Waiting for plugin display".into()
                } else {
                    "Neo plugin action unavailable".into()
                };
            }
            _ => {}
        }
        reading
    }
    fn infobar_image(&self, hardware: bool) -> RgbImage {
        let frame = if self.rack.is_none() {
            self.sdk
                .infobar_feedback(hardware)
                .map(|frame| frame.as_ref())
        } else {
            None
        };
        render::infobar(&self.infobar_reading(), frame)
    }
    fn infobar_touch(&mut self, index: u8) {
        if index > 1 || !self.active_layout().infobar {
            return;
        }
        let reading = self.infobar_reading();
        if index == 0 && reading.position == 1 && reading.back {
            if self.rack.is_some() {
                self.close_rack();
                return;
            }
            if self
                .workspace
                .navigate("back", "")
                .is_ok_and(|changed| changed)
            {
                self.refresh_selection();
                return;
            }
            if let Some(plugin) = self.workspace.active_bundled_plugin().map(str::to_owned)
                && self.workspace.return_from_bundled_profile(&plugin)
            {
                self.refresh_selection();
            }
            return;
        }
        let direction = if index == 0 && reading.position > 1 {
            -1
        } else if index == 1 && reading.position < reading.count {
            1
        } else {
            return;
        };
        if self.rack.is_some() {
            self.move_rack(direction);
        } else if self
            .workspace
            .navigate(if direction < 0 { "previous" } else { "next" }, "")
            .is_ok_and(|changed| changed)
        {
            self.refresh_selection();
        }
    }
    fn render_dial_cell(
        &self,
        index: u8,
        size: streamlux_protocol::PixelSize,
        image_dir: &std::path::Path,
        hardware: bool,
    ) -> RgbImage {
        let full_size = size;
        let stack = if self.rack.is_none() {
            self.workspace.dial_stack(index)
        } else {
            None
        };
        let size = if stack
            .as_ref()
            .is_some_and(|stack| stack.kind == DialStackKind::Wheel && stack.count > 1)
        {
            streamlux_protocol::PixelSize::new(
                size.width - 2 * (size.width * 22 / 100),
                size.height,
            )
        } else {
            size
        };
        let pager = if self.rack.is_none() {
            self.inline_claude
                .as_ref()
                .filter(|group| {
                    group.config.slots.last() == Some(&index)
                        && group.pages(&self.claude_inventory) > 1
                })
                .map(|group| {
                    (
                        group.page(&self.claude_inventory),
                        group.pages(&self.claude_inventory),
                    )
                })
        } else {
            None
        };
        let mut cell = if let Some(frame) = self.sdk.feedback(index, hardware) {
            image::imageops::resize(
                frame.as_ref(),
                u32::from(size.width),
                u32::from(size.height),
                image::imageops::FilterType::Lanczos3,
            )
        } else if let Some(session) = self.claude_dial_session(index) {
            render::claude_strip(
                session,
                size,
                self.claude_ticker.elapsed(session, Instant::now()),
                pager,
            )
        } else {
            let mut address = ControlAddress::Dial {
                index,
                direction: DialDirection::Press,
            };
            let mut binding = self.displayed_binding(address);
            if binding.kind == "empty"
                && stack
                    .as_ref()
                    .is_some_and(|stack| stack.kind != DialStackKind::Wheel)
            {
                for direction in [DialDirection::Clockwise, DialDirection::Counterclockwise] {
                    let candidate = ControlAddress::Dial { index, direction };
                    let turn = self.displayed_binding(candidate);
                    if turn.kind != "empty" {
                        address = candidate;
                        binding = turn;
                        break;
                    }
                }
            }
            if self.rack.is_none()
                && let Some(room) = &self.inline_room
                && room.config.slots.last() == Some(&index)
                && room.pages() > 1
            {
                binding.title = format!("{}\n{}/{}", binding.title, room.page() + 1, room.pages());
            }
            let binding = self.sdk_display(address, binding, hardware);
            let face = self.sdk.face(address, hardware);
            let mut cell = render::plugin_key(
                &binding,
                image_dir,
                size,
                face.as_ref().and_then(|face| face.image.as_deref()),
                self.sdk.feedback_status(address),
            );
            if self.rack.is_none()
                && let Some(group) = &self.inline_mixer
                && group.slots.contains(&index)
                && group.pages(self.audio_inventory.as_ref()) > 1
            {
                let pages = group.pages(self.audio_inventory.as_ref());
                let page = group.mixer.page.min(pages - 1);
                let offset = group
                    .slots
                    .iter()
                    .position(|slot| *slot == index)
                    .unwrap_or(0);
                render::mixer_pager(&mut cell, offset, group.slots.len(), page, pages);
            }
            cell
        };
        if let Some(stack) = stack {
            render::dial_stack_overlay(&mut cell, &stack, full_size);
        }
        cell
    }
    fn render_window(&self, spec: DeviceSpec, image_dir: &std::path::Path) -> Option<Vec<u8>> {
        let size = spec.window_image?;
        if spec.touch_points == 2 && spec.encoders == 0 {
            return encode_window_image(spec, &self.infobar_image(true)).ok();
        }
        let mut strip =
            RgbImage::from_pixel(size.width.into(), size.height.into(), Rgb([23, 26, 27]));
        if spec.encoders > 0 {
            let width = size.width / u16::from(spec.encoders);
            for index in 0..spec.encoders {
                let size = streamlux_protocol::PixelSize::new(width, size.height);
                let cell = self.render_dial_cell(index, size, image_dir, true);
                image::imageops::replace(&mut strip, &cell, i64::from(u16::from(index) * width), 0);
            }
        }
        self.paint_media_groups(&mut strip, spec.encoders, Instant::now());
        encode_window_image(spec, &strip).ok()
    }
    fn animate_clocks(&mut self) {
        let now = Instant::now();
        if !self.ready || now < self.clock_animation_at {
            return;
        }
        self.clock_animation_at = now + Duration::from_secs(1);
        let minute = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .ok()
            .map(|time| time.as_secs() / 60);
        let minute_changed = minute != self.clock_minute;
        self.clock_minute = minute;
        let layout = self.active_layout();
        let needs_update = |binding: BindingEditor| {
            binding.kind == "clock"
                && (minute_changed
                    || binding
                        .setting("clock_seconds")
                        .and_then(serde_json::Value::as_bool)
                        == Some(true))
        };
        if (layout.infobar && needs_update(self.effective_binding(ControlAddress::Infobar)))
            || (0..layout.rows).any(|row| {
                (0..layout.columns).any(|column| {
                    needs_update(self.effective_binding(ControlAddress::Key { column, row }))
                })
            })
            || (0..layout.dials).any(|index| {
                needs_update(self.effective_binding(ControlAddress::Dial {
                    index,
                    direction: DialDirection::Press,
                }))
            })
        {
            self.send_frame();
        }
    }
    fn animate_claude_strip(&mut self) {
        let now = Instant::now();
        if !self.ready || now < self.claude_animation_at {
            return;
        }
        self.claude_animation_at = now + Duration::from_millis(125);
        let Some(runtime) = self.runtime.as_ref() else {
            return;
        };
        let Some(deck) = self.devices.get(self.device_index) else {
            return;
        };
        let spec = deck.spec();
        if spec.window_image.is_none()
            || !(0..spec.encoders).any(|index| {
                self.claude_dial_session(index)
                    .is_some_and(|session| self.claude_ticker.elapsed(session, now).is_some())
            })
        {
            return;
        }
        let image_dir = self
            .workspace
            .path()
            .parent()
            .unwrap_or(std::path::Path::new("."))
            .join("images");
        if let Some(window) = self.render_window(spec, &image_dir)
            && !runtime.window(window)
        {
            self.ready = false;
            self.status = "USB runtime disconnected".into();
        }
    }
    fn mixer_owner(&self) -> u64 {
        match &self.rack {
            Some(Rack::Mixer(mixer)) => mixer.owner,
            None if self.ready || self.preview => self
                .inline_mixer
                .as_ref()
                .map(|group| group.mixer.owner)
                .unwrap_or(0),
            _ => 0,
        }
    }
    fn sync_mixer_owner(&self) {
        self.audio.set_mixer_owner(self.mixer_owner());
    }
    fn sync_sdk(&mut self) {
        let active = self.ready || self.preview || self.controls_only;
        let layout = self.active_layout();
        let device = if active {
            let id = if self.ready {
                self.devices
                    .get(self.device_index)
                    .and_then(|deck| deck.serial.clone())
                    .unwrap_or_else(|| "streamlux-usb".into())
            } else {
                "streamlux-virtual".into()
            };
            Some(sdk_host::device(&id, &layout))
        } else {
            None
        };
        let mut desired = Vec::new();
        if active && self.rack.is_none() {
            for row in 0..layout.rows {
                for column in 0..layout.columns {
                    let address = ControlAddress::Key { column, row };
                    let binding = self.effective_binding(address);
                    SdkDesired::collect(
                        self.workspace.binding_location(address),
                        binding,
                        SdkController::Keypad,
                        false,
                        &mut desired,
                    );
                }
            }
            if layout.infobar {
                let address = ControlAddress::Infobar;
                let binding = self.workspace.binding(address);
                if binding.kind == "plugin" {
                    SdkDesired::collect(
                        self.workspace.binding_location(address),
                        binding,
                        SdkController::Neo,
                        false,
                        &mut desired,
                    );
                }
            }
            for index in 0..layout.dials {
                for direction in [
                    DialDirection::Press,
                    DialDirection::Counterclockwise,
                    DialDirection::Clockwise,
                ] {
                    let address = ControlAddress::Dial { index, direction };
                    let binding = self.effective_binding(address);
                    let keypad = self.workspace.dial_wheel(index)
                        || binding.plugin_keypad()
                        || direction != DialDirection::Press
                        || self
                            .sdk
                            .catalog
                            .find(&binding.value)
                            .is_some_and(|(_, action)| {
                                !action.supports("Encoder") && action.supports("Keypad")
                            });
                    SdkDesired::collect(
                        self.workspace.binding_location(address),
                        binding,
                        if keypad {
                            SdkController::Keypad
                        } else {
                            SdkController::Encoder
                        },
                        false,
                        &mut desired,
                    );
                }
            }
        }
        if active {
            // Sequences that navigate to another page keep their original SDK contexts
            // until the last step completes. Read current plugin-owned settings from disk state.
            for origin in self.macros.origins() {
                if let Some(binding) = self.workspace.binding_at(&origin.location)
                    && binding.same_action_tree(&origin.binding)
                {
                    SdkDesired::collect(
                        origin.location.clone(),
                        binding,
                        SdkController::Keypad,
                        true,
                        &mut desired,
                    );
                }
            }
        }
        let globals = self
            .sdk
            .catalog
            .packages
            .iter()
            .map(|package| {
                (
                    package.id.clone(),
                    self.workspace.plugin_globals(&package.id),
                )
            })
            .collect();
        self.sdk.set_globals(globals);
        if let Err(error) = self.sdk.sync(device, desired) {
            self.status = error;
        }
    }
    fn sdk_display(
        &self,
        address: ControlAddress,
        mut binding: BindingEditor,
        hardware: bool,
    ) -> BindingEditor {
        if binding.kind != "plugin" {
            return binding;
        }
        if let Some(face) = self.sdk.face(address, hardware) {
            let mut appearance = face.appearance;
            if appearance.title.is_empty() && appearance.show_title {
                if face.image.is_none() && appearance.image.is_empty() {
                    appearance.title = self
                        .sdk
                        .catalog
                        .find(&binding.value)
                        .map(|(_, action)| action.name.clone())
                        .unwrap_or_else(|| "Plugin unavailable".into());
                } else {
                    appearance.show_title = false;
                }
            }
            binding.set_appearance(appearance);
        } else if let Some((_, action)) = self.sdk.catalog.find(&binding.value) {
            if action.definition["UserTitleEnabled"].as_bool() == Some(false) {
                let state =
                    &action.definition["States"][binding.plugin_state().min(action.states() - 1)];
                binding.title = state["Title"].as_str().unwrap_or(&action.name).into();
                binding.show_title = state["ShowTitle"].as_bool() != Some(false);
                binding.set_title_style(&streamlux_core::TitleStyle::from_elgato(state));
            } else if binding.title.is_empty() {
                binding.title = action.name.clone();
            }
        } else if binding.title.is_empty() {
            binding.title = "Plugin unavailable".into();
        }
        binding
    }
    fn load_sdk_profile(
        &mut self,
        package: &Package,
        profile: &BundledProfile,
        page: Option<usize>,
    ) -> Result<(usize, bool), String> {
        let source = streamlux_core::PluginProfileSource {
            plugin: package.id.clone(),
            name: profile.name.clone(),
            device_type: profile.device_type,
            readonly: profile.readonly,
        };
        if let Some(index) = self.workspace.bundled_profile_index(&source) {
            return Ok((index, false));
        }
        let path = profile.path(package)?;
        streamlux_core::import_bundled_profile(&mut self.workspace, &path, &source, page)
            .map_err(|error| error.to_string())
    }
    fn switch_sdk_profile(
        &mut self,
        plugin: &str,
        profile: Option<BundledProfile>,
        page: Option<usize>,
    ) -> Result<String, String> {
        let Some(profile) = profile else {
            if self.workspace.return_from_bundled_profile(plugin) {
                self.rack = None;
                self.refresh_selection();
                return Ok("Returned to previous profile".into());
            }
            return Ok("No active bundled profile for this plugin".into());
        };
        if sdk_host::device_type(&self.active_layout()) != profile.device_type {
            return Err("Bundled profile does not match the active deck".into());
        }
        let package = self
            .sdk
            .catalog
            .packages
            .iter()
            .find(|package| package.id == plugin)
            .cloned()
            .ok_or("Plugin package unavailable")?;
        let (index, imported) = self.load_sdk_profile(&package, &profile, page)?;
        if imported {
            self.workspace.save().map_err(|error| error.to_string())?;
        }
        self.workspace
            .activate_bundled_profile(index, page)
            .map_err(|error| error.to_string())?;
        self.rack = None;
        self.refresh_selection();
        Ok(format!(
            "{} · {}",
            self.workspace.profile_name(),
            self.workspace.page_name()
        ))
    }
    fn install_sdk_profiles(
        &mut self,
        package: &Package,
        first_install: bool,
    ) -> Result<String, String> {
        let device_type = sdk_host::device_type(&self.active_layout());
        let mut imported = 0;
        let mut switch = None;
        let mut errors = Vec::new();
        for profile in package
            .profiles
            .iter()
            .filter(|profile| profile.auto_install)
        {
            match self.load_sdk_profile(package, profile, None) {
                Ok((index, true)) => {
                    imported += 1;
                    if first_install
                        && switch.is_none()
                        && profile.auto_switch
                        && profile.device_type == device_type
                    {
                        switch = Some(index);
                    }
                }
                Ok(_) => {}
                Err(error) => errors.push(format!("{}: {error}", profile.name)),
            }
        }
        if imported > 0 {
            self.workspace.save().map_err(|error| error.to_string())?;
            if let Some(index) = switch {
                self.workspace
                    .activate_bundled_profile(index, None)
                    .map_err(|error| error.to_string())?;
                self.rack = None;
                self.refresh_selection();
            }
        }
        let mut message = format!(
            "{} installed · {imported} bundled profile(s) imported",
            package.name
        );
        if !errors.is_empty() {
            message.push_str(&format!(" · {}", errors.join("; ")));
        }
        Ok(message)
    }
    fn reconcile_sdk_profile(&mut self) {
        let mut changed = false;
        while let Some(plugin) = self.workspace.active_bundled_plugin().map(str::to_owned) {
            if self
                .sdk
                .catalog
                .packages
                .iter()
                .any(|package| package.id == plugin)
            {
                break;
            }
            changed |= self.workspace.return_from_bundled_profile(&plugin);
        }
        if changed {
            self.rack = None;
            self.refresh_selection();
        }
    }
    fn bind_desktop_workspace(&mut self, path: &std::path::Path) -> Result<(), String> {
        if self
            .desktop_instance
            .as_ref()
            .is_some_and(|instance| !instance.matches(path))
        {
            let Some(instance) = DesktopInstance::acquire(path, DesktopRequest::Activate)? else {
                return Err("Workspace is open in another Streamlux window".into());
            };
            self.desktop_instance = Some(instance);
        }
        Ok(())
    }
    fn poll_applications(&mut self) {
        let mut apps_changed = false;
        for event in self.applications.events() {
            match event {
                application_worker::Event::Catalog(catalog) => {
                    self.app_catalog = catalog;
                    apps_changed = true;
                }
                application_worker::Event::Snapshot(snapshot) => {
                    let running = self.app_catalog.running(&snapshot);
                    apps_changed |= self.running_apps != running;
                    self.running_apps = running;
                    if let Err(error) = self.sdk.monitor_applications(&snapshot) {
                        self.status = error;
                    }
                }
                application_worker::Event::Status(status) => self.status = status,
            }
        }
        if apps_changed {
            self.send_frame();
        }
    }
    fn poll_desktop_launches(&mut self) -> Option<bool> {
        let mut visibility = None;
        let requests: Vec<_> = self
            .desktop_instance
            .as_ref()
            .map(|instance| instance.requests().collect())
            .unwrap_or_default();
        for request in requests {
            let requested = match request {
                DesktopRequest::Activate => {
                    self.controls_only = false;
                    self.rack = None;
                    Some(true)
                }
                DesktopRequest::Panel | DesktopRequest::TogglePanel => {
                    let hide = matches!(request, DesktopRequest::TogglePanel)
                        && self.controls_only
                        && self.window_visible;
                    self.controls_only = true;
                    self.rack = None;
                    Some(!hide)
                }
                DesktopRequest::Mixer => {
                    self.controls_only = true;
                    self.run_binding(
                        BindingEditor::new("audio_mixer", "", ""),
                        DialDirection::Press,
                        1,
                    );
                    Some(true)
                }
                DesktopRequest::Background => {
                    if !self.preview && self.runtime.is_none() && !self.devices.is_empty() {
                        self.connect();
                    }
                    Some(false)
                }
                DesktopRequest::PluginLink(link) => {
                    let passive = link.passive;
                    match self.sdk.receive_deep_link(link) {
                        Ok(()) => {
                            self.status = "Plugin browser callback queued".into();
                            if passive { None } else { Some(true) }
                        }
                        Err(error) => {
                            self.status = error;
                            self.controls_only = false;
                            Some(true)
                        }
                    }
                }
                DesktopRequest::File(path) => {
                    self.controls_only = false;
                    if let Some(path) = path.to_str() {
                        if path.to_ascii_lowercase().ends_with(".streamdeckplugin") {
                            self.plugin_archive = path.into();
                            self.plugins_open = true;
                        } else {
                            self.import_path = path.into();
                            self.import_open = true;
                        }
                    } else {
                        self.status = "The selected file path cannot be displayed".into();
                    }
                    Some(true)
                }
            };
            if let Some(visible) = requested {
                self.window_visible = visible;
                visibility = Some(visible);
            }
        }
        visibility
    }
    fn poll_sdk(&mut self, ctx: &egui::Context) {
        let mut changed = false;
        let updates = self.sdk.poll();
        let mut save = false;
        for update in updates {
            match update {
                SdkUpdate::Settings {
                    location,
                    action,
                    settings,
                    previous,
                } => {
                    if previous.is_some_and(|previous| {
                        self.workspace
                            .binding_at(&location)
                            .is_none_or(|binding| binding.settings() != previous)
                    }) {
                        continue;
                    }
                    let updated = self.workspace.set_plugin_field_at(
                        &location,
                        &action,
                        "settings",
                        settings.clone(),
                    );
                    if updated {
                        if self.rack.is_none()
                            && self.editor_location()
                                == (BindingLocation {
                                    path: Vec::new(),
                                    ..location.clone()
                                })
                            && self.binding.update_plugin_child(
                                &location.path,
                                &action,
                                "settings",
                                settings,
                            )
                            && location.path.is_empty()
                        {
                            self.plugin_settings_text =
                                serde_json::to_string_pretty(&self.binding.settings())
                                    .unwrap_or_default();
                        }
                        save = true;
                    }
                }
                SdkUpdate::Resources {
                    location,
                    action,
                    resources,
                    previous,
                } => {
                    if previous.is_some_and(|previous| {
                        self.workspace
                            .binding_at(&location)
                            .is_none_or(|binding| binding.resources() != previous)
                    }) {
                        continue;
                    }
                    let updated = self.workspace.set_plugin_field_at(
                        &location,
                        &action,
                        "resources",
                        resources.clone(),
                    );
                    if updated {
                        if self.rack.is_none()
                            && self.editor_location()
                                == (BindingLocation {
                                    path: Vec::new(),
                                    ..location.clone()
                                })
                        {
                            self.binding.update_plugin_child(
                                &location.path,
                                &action,
                                "resources",
                                resources,
                            );
                        }
                        save = true;
                    }
                }
                SdkUpdate::Globals { plugin, settings } => {
                    save |= self.workspace.set_plugin_globals(&plugin, settings)
                }
                SdkUpdate::SwitchProfile {
                    plugin,
                    profile,
                    page,
                } => {
                    self.status = self
                        .switch_sdk_profile(&plugin, profile, page)
                        .unwrap_or_else(|error| error)
                }
                SdkUpdate::Installed(package) => {
                    self.status = self
                        .install_sdk_profiles(&package, false)
                        .unwrap_or_else(|error| error);
                    self.reconcile_sdk_profile();
                    self.sync_sdk();
                    changed = true;
                }
                SdkUpdate::Status(message) => self.status = message,
                SdkUpdate::Feedback => changed = true,
            }
        }
        if save {
            if let Err(error) = self.workspace.save() {
                self.status = error.to_string();
            }
            self.sync_sdk();
        }
        if changed {
            self.send_frame();
        }
        let layout = self.active_layout();
        let mut sources = BTreeMap::new();
        for row in 0..layout.rows {
            for column in 0..layout.columns {
                let address = ControlAddress::Key { column, row };
                let binding = self.sdk_display(address, self.displayed_binding(address), false);
                if binding.kind == "plugin" {
                    sources.insert(
                        format!("{column},{row}"),
                        SdkPreviewSource::Key {
                            appearance: binding.appearance(),
                            image: self.sdk.face(address, false).and_then(|face| face.image),
                            status: self.sdk.feedback_status(address),
                        },
                    );
                } else if binding.kind == "clock" {
                    sources.insert(
                        format!("{column},{row}"),
                        SdkPreviewSource::Canvas(std::sync::Arc::new(render::clock_key(
                            &binding,
                            streamlux_protocol::PixelSize {
                                width: 96,
                                height: 96,
                            },
                        ))),
                    );
                }
            }
        }
        for index in 0..layout.dials {
            if self.rack.is_none() && self.workspace.dial_has_stack(index) {
                let images = self
                    .workspace
                    .path()
                    .parent()
                    .unwrap_or(std::path::Path::new("."))
                    .join("images");
                sources.insert(
                    format!("dial:{index}"),
                    SdkPreviewSource::Canvas(std::sync::Arc::new(self.render_dial_cell(
                        index,
                        streamlux_protocol::PixelSize::new(200, 100),
                        &images,
                        false,
                    ))),
                );
            } else if let Some(image) = self.sdk.feedback(index, false).cloned() {
                sources.insert(format!("dial:{index}"), SdkPreviewSource::Canvas(image));
            } else {
                let binding = self.effective_binding(ControlAddress::Dial {
                    index,
                    direction: DialDirection::Press,
                });
                if binding.kind == "clock" {
                    sources.insert(
                        format!("dial:{index}"),
                        SdkPreviewSource::Canvas(std::sync::Arc::new(render::clock_key(
                            &binding,
                            streamlux_protocol::PixelSize {
                                width: 200,
                                height: 100,
                            },
                        ))),
                    );
                }
            }
        }
        if layout.infobar {
            sources.insert(
                "infobar".into(),
                SdkPreviewSource::Canvas(std::sync::Arc::new(self.infobar_image(false))),
            );
        }
        let images = self
            .workspace
            .path()
            .parent()
            .unwrap_or(std::path::Path::new("."))
            .join("images");
        let mut textures = BTreeMap::new();
        for (key, source) in sources {
            let previous = self.plugin_preview_images.remove(&key);
            if let Some((old, texture)) = previous.as_ref()
                && old == &source
            {
                textures.insert(key, (source, texture.clone()));
                continue;
            }
            let image = source.render(&images);
            let image = egui::ColorImage::from_rgb(
                [image.width() as usize, image.height() as usize],
                image.as_raw(),
            );
            let texture = if let Some((_, mut texture)) = previous {
                texture.set(image, egui::TextureOptions::LINEAR);
                texture
            } else {
                ctx.load_texture(format!("sdk-{key}"), image, egui::TextureOptions::LINEAR)
            };
            textures.insert(key, (source, texture));
        }
        self.plugin_preview_images = textures;
    }
    fn send_frame(&mut self) {
        self.sync_sdk();
        self.sync_mixer_owner();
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
                    let address = ControlAddress::Key { column, row };
                    let binding = self.sdk_display(address, self.displayed_binding(address), true);
                    let cover = self
                        .cover_source(&binding)
                        .and_then(|source| self.artwork.image(source));
                    let face = self.sdk.face(address, true);
                    let frame = if binding.kind == "plugin" {
                        render::plugin_key(
                            &binding,
                            &image_dir,
                            size,
                            face.as_ref().and_then(|face| face.image.as_deref()),
                            self.sdk.feedback_status(address),
                        )
                    } else {
                        render::media_cover(&binding, &image_dir, size, cover)
                    };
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
        let window = self.render_window(spec, &image_dir);
        if !runtime.frame(runtime::Frame {
            brightness: self.workspace.brightness(),
            keys,
            window,
        }) {
            self.status = "USB runtime disconnected".into();
            self.ready = false;
            self.rack = None;
            self.sync_mixer_owner();
        }
    }
    fn clock_step(
        &mut self,
        location: BindingLocation,
        binding: &BindingEditor,
        direction: DialDirection,
        ticks: i32,
    ) -> Result<String, String> {
        let delta = if direction == DialDirection::Counterclockwise {
            -ticks.saturating_abs()
        } else {
            ticks.saturating_abs()
        };
        let (binding, changed) = self.workspace.cycle_clock(&location, binding, delta)?;
        if changed {
            self.workspace.save().map_err(|error| error.to_string())?;
            self.refresh_selection();
        }
        let reading = streamlux_core::clock::reading(&binding);
        Ok(format!("{} · {}", reading.caption, reading.text))
    }
    fn run_control(&mut self, address: ControlAddress, ticks: i32) {
        if address == ControlAddress::Infobar {
            return;
        }
        if let ControlAddress::Dial { index, direction } = address
            && self.rack.is_none()
            && self.workspace.dial_wheel(index)
            && direction != DialDirection::Press
        {
            let delta = if direction == DialDirection::Counterclockwise {
                -ticks
            } else {
                ticks
            };
            self.step_dial_stack(index, delta);
            return;
        }
        self.sync_sdk();
        if let ControlAddress::Dial { index, direction } = address
            && direction != DialDirection::Press
            && self.effective_binding(address).kind == "empty"
            && self.sdk.encoder(index)
        {
            let sign = if direction == DialDirection::Counterclockwise {
                -1
            } else {
                1
            };
            if let Err(error) = self.sdk.rotate(index, ticks * sign, false) {
                self.status = error;
            }
            return;
        }
        if let ControlAddress::Dial { index, direction } = address
            && direction != DialDirection::Press
            && !self.workspace.dial_wheel(index)
            && self.effective_binding(address).kind == "empty"
        {
            let press = ControlAddress::Dial {
                index,
                direction: DialDirection::Press,
            };
            let binding = self.effective_binding(press);
            if binding.kind == "clock" {
                self.run_binding_at(press, binding, direction, ticks);
                return;
            }
        }
        let binding = self.effective_binding(address);
        if binding.kind == "plugin" {
            let count = if matches!(
                address,
                ControlAddress::Dial {
                    direction: DialDirection::Clockwise | DialDirection::Counterclockwise,
                    ..
                }
            ) {
                ticks.unsigned_abs().min(128)
            } else {
                1
            };
            for _ in 0..count {
                if let Err(error) = self.sdk.tap(address) {
                    self.status = error;
                    break;
                }
            }
            return;
        }
        if binding.kind == "key_gestures" {
            self.run_gesture_slot(address, binding, 0);
            return;
        }
        match binding.kind.as_str() {
            "rack_close" => {
                self.close_rack();
                return;
            }
            "rack_previous" => {
                self.move_rack(-1);
                return;
            }
            "rack_next" => {
                self.move_rack(1);
                return;
            }
            _ => {}
        }
        let direction = match address {
            ControlAddress::Dial { direction, .. } => direction,
            _ => DialDirection::Press,
        };
        if !self.media_scrub_control(address, &binding, ticks) {
            self.run_binding_at(address, binding, direction, ticks);
        }
    }
    fn run_binding(&mut self, binding: BindingEditor, direction: DialDirection, ticks: i32) {
        self.run_binding_at(self.selected, binding, direction, ticks);
    }
    fn run_binding_at(
        &mut self,
        address: ControlAddress,
        binding: BindingEditor,
        direction: DialDirection,
        ticks: i32,
    ) {
        if binding.kind == "clock" {
            self.status = self
                .clock_step(
                    self.workspace.binding_location(address),
                    &binding,
                    direction,
                    ticks,
                )
                .unwrap_or_else(|error| error);
            return;
        }
        if macro_runner::is_container(&binding.kind) {
            let origin = MacroOrigin::root(self.workspace.binding_location(address), binding);
            self.status = self
                .macros
                .start(origin, direction, ticks, Instant::now())
                .unwrap_or_else(|error| error);
            return;
        }
        if binding.kind == "key_gestures" {
            self.run_gesture_slot(address, binding, 0);
            return;
        }

        if binding.kind == "audio_solo" {
            let owner = self.mixer_owner();
            if owner == 0 {
                self.status = "Open the application mixer to solo a channel".into();
                return;
            }
            self.sync_mixer_owner();
            self.status = match self.audio.solo(owner, binding.value.clone()) {
                Ok(()) => "Updating application solo…".into(),
                Err(error) => error,
            };
            return;
        }
        match actions::execute(&mut self.workspace, &binding, direction, ticks) {
            Ok(Outcome::Done(message)) => {
                self.status = message;
                self.refresh_selection();
            }
            Ok(Outcome::Keyboard(request)) => {
                self.status = self
                    .keyboard
                    .submit(request, None)
                    .map(|_| "Sending desktop input…".into())
                    .unwrap_or_else(|error| error);
            }
            Ok(Outcome::Application(request)) => {
                self.status = match self.applications.submit(request) {
                    Ok(()) => "Sending application action…".into(),
                    Err(error) => error,
                };
            }
            Ok(Outcome::System(action)) => {
                self.status = match self.system.submit(action, false) {
                    Ok(()) => format!("{} requested…", action.label()),
                    Err(error) => error,
                };
            }
            Ok(Outcome::Audio(request)) => {
                self.status = match self.audio.submit(request) {
                    Ok(()) => "Sending audio action…".into(),
                    Err(error) => error,
                };
            }
            Ok(Outcome::ShowMedia) => {
                self.pending_room = None;
                self.media_scrubs.clear();
                self.held_gesture.clear();
                self.held_power.clear();
                self.rack = Some(Rack::Media(MediaRack::new(binding)));
                self.status = "Media controls opened".into();
                self.send_frame();
            }
            Ok(Outcome::ShowMixer) => {
                if Mixer::capacity(&self.active_layout()) == 0 {
                    self.status =
                        "This mixer needs a deck with room for at least one channel".into();
                } else {
                    self.pending_room = None;
                    self.media_scrubs.clear();
                    self.held_gesture.clear();
                    self.held_power.clear();
                    let mut mixer = Mixer::new(binding);
                    mixer.update(self.audio_inventory.as_ref());
                    self.rack = Some(Rack::Mixer(mixer));
                    self.status = "Application mixer opened".into();
                    self.send_frame();
                }
            }
            Ok(Outcome::HomeAssistant { action, target }) => {
                self.status = match self.ha.control(action, target) {
                    Ok(()) => "Sending Home Assistant action…".into(),
                    Err(error) => error,
                };
            }
            Ok(Outcome::HomeRoom(target)) => {
                let inline = self.inline_room.is_some() && self.rack.is_none();
                if !inline && RoomRack::capacity(&self.active_layout()) == 0 {
                    self.status = "This deck has no room for entity controls".into();
                    return;
                }
                self.request_room(target, inline);
            }
            Ok(Outcome::Claude(request)) => {
                self.status = match self.claude.request(request) {
                    Ok(()) => "Checking Claude Code sessions…".into(),
                    Err(error) => error,
                };
            }
            Ok(Outcome::ShowClaude) => {
                if RoomRack::capacity(&self.active_layout()) == 0 {
                    self.status = "This deck has no room for session controls".into();
                    return;
                }
                self.pending_room = None;
                self.media_scrubs.clear();
                self.held_gesture.clear();
                self.held_power.clear();
                self.rack = Some(Rack::Claude(ClaudeRack::default()));
                self.claude.watch(true);
                self.status = match self.claude.request(claude_worker::Request::Refresh) {
                    Ok(()) => "Opening Claude Code sessions…".into(),
                    Err(error) => error,
                };
                self.send_frame();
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
    fn run_gesture_slot(&mut self, address: ControlAddress, source: BindingEditor, index: usize) {
        let Some(binding) = source
            .steps()
            .get(index)
            .filter(|child| child.kind != "empty")
            .cloned()
        else {
            return;
        };
        if macro_runner::is_container(&binding.kind) {
            let origin = MacroOrigin::root(
                self.workspace.binding_location(address).child(index),
                binding,
            );
            self.status = self
                .macros
                .start(origin, DialDirection::Press, 1, Instant::now())
                .unwrap_or_else(|error| error);
        } else if binding.kind == "clock" {
            self.status = self
                .clock_step(
                    self.workspace.binding_location(address).child(index),
                    &binding,
                    DialDirection::Press,
                    1,
                )
                .unwrap_or_else(|error| error);
        } else if binding.kind == "plugin" {
            self.sync_sdk();
            let location = self.workspace.binding_location(address).child(index);
            self.status = self
                .sdk
                .nested_tap(&location, &binding.value)
                .map(|_| "Plugin gesture delivered".into())
                .unwrap_or_else(|error| error);
        } else {
            self.run_binding_at(address, binding, DialDirection::Press, 1);
        }
    }
    fn fire_gestures(&mut self, events: Vec<macro_runner::Fired>) {
        for event in events {
            if event.context == self.deck_context()
                && event
                    .source
                    .same_action_tree(&self.effective_binding(event.address))
            {
                debug_assert_eq!(event.source.steps().get(event.index), Some(&event.binding));
                if event.binding.kind == "plugin" && event.delivery != macro_runner::Delivery::Tap {
                    let location = self
                        .workspace
                        .binding_location(event.address)
                        .child(event.index);
                    self.sync_sdk();
                    if let Err(error) = self.sdk.nested_press(
                        &location,
                        &event.binding.value,
                        event.delivery == macro_runner::Delivery::Down,
                    ) {
                        self.status = error;
                    }
                } else {
                    self.run_gesture_slot(event.address, event.source, event.index);
                }
            }
        }
    }
    fn cancel_macros(&mut self) {
        self.macros.cancel();
        self.pending_sdk_steps.clear();
        self.sdk.release_gestures(None);
        self.gestures.cancel();
    }
    fn macro_step(
        &mut self,
        binding: BindingEditor,
        direction: DialDirection,
        ticks: i32,
        reply: MacroReply,
    ) {
        let result = actions::execute(&mut self.workspace, &binding, direction, ticks);
        let worker = match result {
            Ok(Outcome::Done(message)) => {
                self.status = message.clone();
                self.refresh_selection();
                reply.finish(Ok(message));
                return;
            }
            Ok(Outcome::Keyboard(request)) => self.keyboard.submit(request, Some(reply.clone())),
            Ok(Outcome::Application(request)) => self
                .applications
                .submit_with_reply(request, Some(reply.clone())),
            Ok(Outcome::System(action)) => {
                self.system
                    .submit_with_reply(action, false, Some(reply.clone()))
            }
            Ok(Outcome::Audio(request)) => {
                self.audio.submit_with_reply(request, Some(reply.clone()))
            }
            Ok(Outcome::Media { preference, action }) => {
                self.media
                    .submit_with_reply(preference, action, Some(reply.clone()))
            }
            Ok(Outcome::HomeAssistant { action, target }) => {
                self.ha
                    .control_with_reply(action, target, Some(reply.clone()))
            }
            Ok(Outcome::Claude(request)) => {
                self.claude.request_with_reply(request, Some(reply.clone()))
            }
            Ok(Outcome::Desktop(mut command)) => {
                let caption = actions::label(&binding).to_owned();
                let sender = self.status_tx.clone();
                self.status = format!("Running {caption}…");
                std::thread::spawn(move || {
                    if !reply.active() {
                        return;
                    }
                    let result = command
                        .spawn()
                        .map_err(|error| format!("{caption}: {error}"))
                        .and_then(|mut child| {
                            loop {
                                if !reply.active() {
                                    let _ = child.kill();
                                    let _ = child.wait();
                                    break Err("Sequence canceled".into());
                                }
                                match child.try_wait() {
                                    Ok(Some(status)) => {
                                        break if status.success() {
                                            Ok(caption)
                                        } else {
                                            Err(format!("{caption}: {status}"))
                                        };
                                    }
                                    Ok(None) => std::thread::sleep(Duration::from_millis(25)),
                                    Err(error) => break Err(format!("{caption}: {error}")),
                                }
                            }
                        });
                    if reply.active() {
                        let _ = sender.send(macro_runner::complete(Some(reply), result));
                    }
                });
                return;
            }
            Ok(_) => Err("This action opens a control rack and needs its own deck control".into()),
            Err(error) => Err(error),
        };
        if let Err(error) = worker {
            reply.finish(Err(error));
        } else {
            self.status = format!("Running {}…", actions::label(&binding));
        }
    }
    fn poll_macros(&mut self, ctx: &egui::Context) {
        let context = self.deck_context();
        let now = Instant::now();
        let gestures = self.gestures.tick(&context, now);
        self.fire_gestures(gestures);
        let context = self.deck_context();
        let events = self.macros.tick(&context, now);
        let changed = !events.is_empty();
        for event in events {
            match event {
                macro_runner::Event::Dispatch {
                    id,
                    context,
                    location,
                    binding,
                    direction,
                    ticks,
                    reply,
                } => {
                    if context != self.deck_context() {
                        reply.finish(Err("Control context changed".into()));
                        continue;
                    }
                    if binding.kind == "plugin" {
                        self.pending_sdk_steps.push(PendingSdkStep {
                            location,
                            action: binding.value,
                            reply,
                            deadline: now + Duration::from_secs(8),
                        });
                    } else if binding.kind == "clock" {
                        let result = self.clock_step(location, &binding, direction, ticks);
                        self.status = result.clone().unwrap_or_else(|error| error);
                        reply.finish(result);
                    } else {
                        self.macro_step(binding, direction, ticks, reply);
                    }
                    self.macros.adopt_context(id, self.deck_context());
                }
                macro_runner::Event::Finished {
                    origin,
                    state,
                    message,
                } => {
                    if let Some((key, value)) = state
                        && self.workspace.update_macro_state_at(
                            &origin.location,
                            &origin.binding,
                            key,
                            value,
                        )
                    {
                        if let Err(error) = self.workspace.save() {
                            self.status = error.to_string();
                            continue;
                        }
                        self.refresh_selection();
                    }
                    self.status = message;
                }
                macro_runner::Event::Status(message) => self.status = message,
            }
        }
        if !self.pending_sdk_steps.is_empty() {
            self.sync_sdk();
            let mut retained = Vec::new();
            for step in self.pending_sdk_steps.drain(..) {
                if !step.reply.active() {
                    continue;
                }
                match self.sdk.nested_ready(&step.location, &step.action) {
                    Ok(true) => {
                        step.reply.finish(
                            self.sdk
                                .nested_tap(&step.location, &step.action)
                                .map(|_| "Plugin action delivered".into()),
                        );
                    }
                    Ok(false) if now < step.deadline => retained.push(step),
                    Ok(false) => step
                        .reply
                        .finish(Err("Plugin did not register in time".into())),
                    Err(error) => step.reply.finish(Err(error)),
                }
            }
            self.pending_sdk_steps = retained;
        }
        if changed {
            self.send_frame();
        }
        if self.macros.active() || self.gestures.active() {
            ctx.request_repaint_after(Duration::from_millis(20));
        }
    }
    fn hold_binding(binding: &BindingEditor) -> Option<BindingEditor> {
        if binding.kind == "audio_app"
            && binding
                .setting("mixer_hold_solo")
                .and_then(serde_json::Value::as_bool)
                == Some(true)
            && let Some(identity) = binding
                .setting("audio_target")
                .and_then(serde_json::Value::as_str)
        {
            return Some(BindingEditor::new("audio_solo", &binding.title, identity));
        }
        if binding.kind == "app" && actions::app_hold_close(binding) {
            return Some(BindingEditor::new(
                "close_app",
                &binding.title,
                &binding.value,
            ));
        }
        if binding.kind == "ha_room" {
            return Some(BindingEditor::new(
                "ha_room_toggle",
                &binding.title,
                &binding.value,
            ));
        }
        if binding.kind == "ha_toggle"
            && binding.value.starts_with("light.")
            && binding
                .setting("ha_hold_full")
                .and_then(serde_json::Value::as_bool)
                == Some(true)
        {
            let mut action = BindingEditor::new("ha_brightness", &binding.title, &binding.value);
            action.set_setting("ha_brightness_pct", serde_json::json!(100));
            return Some(action);
        }
        None
    }
    fn press_event(&mut self, address: ControlAddress, pressed: bool) {
        if let ControlAddress::Dial {
            index,
            direction: DialDirection::Press,
        } = address
            && self.rack.is_none()
            && let Some(stack) = self.workspace.dial_stack(index)
        {
            if stack.kind == DialStackKind::Stack {
                if pressed {
                    self.step_dial_stack(index, 1);
                }
                return;
            }
            if stack.kind == DialStackKind::Routed {
                let location = self.workspace.binding_location(address);
                if pressed {
                    self.routed_presses
                        .entry(index)
                        .or_insert((location, Instant::now()));
                } else if let Some((origin, start)) = self.routed_presses.remove(&index)
                    && origin == location
                {
                    if start.elapsed() >= Duration::from_secs(3) {
                        self.step_dial_stack(index, 1);
                    } else {
                        self.run_control(address, 1);
                    }
                }
                return;
            }
        }
        let binding = self.effective_binding(address);
        if binding.kind == "key_gestures" || self.gestures.handles(address) {
            let events = self.gestures.event(
                address,
                binding,
                self.deck_context(),
                pressed,
                Instant::now(),
            );
            self.fire_gestures(events);
            return;
        }
        self.sync_sdk();
        if self.effective_binding(address).kind == "plugin" {
            if let Err(error) = self.sdk.press(address, pressed) {
                self.status = error;
            }
            return;
        }
        if pressed {
            let binding = self.effective_binding(address);
            if let Some(hold) = PowerHold::begin(
                address,
                binding.clone(),
                self.deck_context(),
                Instant::now(),
            ) {
                if !self
                    .held_power
                    .iter()
                    .any(|existing| existing.address == address)
                {
                    self.held_power.push(hold);
                    self.status =
                        "Hold the control for 1.6 seconds, then release to confirm".into();
                    self.send_frame();
                }
                return;
            }
            if Self::hold_binding(&binding).is_some() {
                if !self
                    .held_gesture
                    .iter()
                    .any(|(held, _, _)| *held == address)
                {
                    self.held_gesture.push((address, Instant::now(), binding));
                }
            } else {
                self.run_control(address, 1);
            }
        } else if let Some(index) = self
            .held_power
            .iter()
            .position(|hold| hold.address == address)
        {
            let hold = self.held_power.remove(index);
            let current = self.effective_binding(address);
            let context = self.deck_context();
            if let Some(action) = hold.confirm(&current, &context, Instant::now()) {
                self.status = match self.system.submit(action, true) {
                    Ok(()) => format!("{} confirmed", action.label()),
                    Err(error) => error,
                };
            } else {
                self.status = "Power action canceled".into();
            }
            self.send_frame();
        } else if let Some(index) = self
            .held_gesture
            .iter()
            .position(|(held, _, _)| *held == address)
        {
            let (_, start, binding) = self.held_gesture.remove(index);
            let current = self.effective_binding(address);
            if current != binding {
                return;
            }
            let action = if start.elapsed() >= Duration::from_millis(550) {
                Self::hold_binding(&binding).unwrap_or(binding)
            } else {
                binding
            };
            self.run_binding_at(address, action, DialDirection::Press, 1);
        }
    }
    fn process_input(&mut self, event: InputEvent) {
        let Some(device) = self.devices.get(self.device_index) else {
            return;
        };
        let spec = device.spec();
        match event {
            InputEvent::Key { index, pressed } => self.press_event(
                ControlAddress::Key {
                    column: index % spec.columns,
                    row: index / spec.columns,
                },
                pressed,
            ),
            InputEvent::EncoderPress { index, pressed } => self.press_event(
                ControlAddress::Dial {
                    index,
                    direction: DialDirection::Press,
                },
                pressed,
            ),
            InputEvent::EncoderTurn { index, ticks, held } => {
                let direction = if ticks < 0 {
                    DialDirection::Counterclockwise
                } else {
                    DialDirection::Clockwise
                };
                if self.rack.is_none() && self.workspace.dial_wheel(index) {
                    self.step_dial_stack(index, i32::from(ticks));
                    return;
                }
                self.sync_sdk();
                if self.sdk.encoder(index)
                    && self
                        .effective_binding(ControlAddress::Dial { index, direction })
                        .kind
                        == "empty"
                {
                    if let Err(error) = self.sdk.rotate(index, i32::from(ticks), held) {
                        self.status = error;
                    }
                    return;
                }
                if held {
                    self.sdk.release_gestures(Some(ControlAddress::Dial {
                        index,
                        direction: DialDirection::Press,
                    }));
                    self.gestures.cancel_key(ControlAddress::Dial {
                        index,
                        direction: DialDirection::Press,
                    });
                    self.held_power.retain(|hold| {
                        hold.address
                            != ControlAddress::Dial {
                                index,
                                direction: DialDirection::Press,
                            }
                    });
                    self.held_gesture.retain(|(address, _, _)| {
                        *address
                            != ControlAddress::Dial {
                                index,
                                direction: DialDirection::Press,
                            }
                    });
                }
                if held {
                    let direction = if ticks < 0 {
                        DialDirection::Counterclockwise
                    } else {
                        DialDirection::Clockwise
                    };
                    let address = ControlAddress::Dial { index, direction };
                    let mut binding = self.effective_binding(address);
                    if binding.kind == "scroll"
                        && let Some(target) = binding
                            .setting("wheel_held_direction")
                            .and_then(serde_json::Value::as_str)
                            .map(str::to_owned)
                    {
                        binding.value = target;
                        self.run_binding_at(address, binding, direction, i32::from(ticks).abs());
                        return;
                    }
                }
                self.run_control(
                    ControlAddress::Dial {
                        index,
                        direction: if ticks < 0 {
                            DialDirection::Counterclockwise
                        } else {
                            DialDirection::Clockwise
                        },
                    },
                    i32::from(ticks).unsigned_abs() as i32,
                );
            }
            InputEvent::Touch(TouchGesture::Tap(point) | TouchGesture::Hold(point))
                if spec.encoders > 0 =>
            {
                if let Some(size) = spec.window_image {
                    let index = (u32::from(point.x) * u32::from(spec.encoders)
                        / u32::from(size.width)) as u8;
                    if index >= spec.encoders {
                        return;
                    }
                    if self.rack.is_none()
                        && let Some(stack) = self.workspace.dial_stack(index)
                        && stack.kind == DialStackKind::Wheel
                        && stack.count > 1
                    {
                        let width = u32::from(size.width) / u32::from(spec.encoders);
                        let x = u32::from(point.x) % width;
                        let delta = if x * 100 < width * 22 {
                            -1
                        } else if x * 100 >= width * 78 {
                            1
                        } else {
                            0
                        };
                        if delta != 0 {
                            if matches!(event, InputEvent::Touch(TouchGesture::Tap(_))) {
                                // Wheel side buttons always navigate visually left/right.
                                let layer = (stack.selected as i64 + delta)
                                    .rem_euclid(stack.count as i64)
                                    as usize;
                                self.activate_dial_stack(index, layer);
                            }
                            return;
                        }
                    }
                    self.sync_sdk();
                    if self.sdk.encoder(index) {
                        let width = u32::from(size.width) / u32::from(spec.encoders);
                        let x = (u32::from(point.x) % width) * 200 / width;
                        let y = u32::from(point.y) * 100 / u32::from(size.height);
                        if let Err(error) = self.sdk.touch(
                            index,
                            x as u16,
                            y.min(99) as u16,
                            matches!(event, InputEvent::Touch(TouchGesture::Hold(_))),
                        ) {
                            self.status = error;
                        }
                        return;
                    }
                    if self.rack.is_none()
                        && matches!(event, InputEvent::Touch(TouchGesture::Tap(_)))
                        && u32::from(point.y) * 100 >= u32::from(size.height) * 88
                        && let Some(group) = &mut self.inline_mixer
                        && let Some(slot) = group.slots.iter().position(|slot| *slot == index)
                    {
                        let pages = group.pages(self.audio_inventory.as_ref());
                        if pages > 1 {
                            let cell_width = u32::from(size.width) / u32::from(spec.encoders);
                            let offset = slot * cell_width as usize
                                + (u32::from(point.x) % cell_width) as usize;
                            let page = offset * pages / (cell_width as usize * group.slots.len());
                            group.select_page(self.audio_inventory.as_ref(), page);
                            self.held_gesture.clear();
                            self.send_frame();
                            return;
                        }
                    }
                    let address = ControlAddress::Dial {
                        index,
                        direction: DialDirection::Press,
                    };
                    if matches!(event, InputEvent::Touch(TouchGesture::Hold(_))) {
                        let binding = self.effective_binding(address);
                        if binding.kind == "key_gestures" {
                            self.run_gesture_slot(address, binding, 2);
                        } else if let Some(action) = Self::hold_binding(&binding) {
                            self.run_binding_at(address, action, DialDirection::Press, 1);
                        }
                    } else {
                        self.run_control(address, 1);
                    }
                }
            }
            InputEvent::Touch(TouchGesture::Swipe { start, end }) => {
                let delta = i32::from(end.x) - i32::from(start.x);
                if delta.unsigned_abs() > 30 {
                    let direction = if delta < 0 { 1 } else { -1 };
                    if self.rack.is_some() {
                        self.move_rack(direction);
                    } else if let Some(size) = spec.window_image
                        && spec.encoders > 0
                    {
                        let index = (u32::from(start.x) * u32::from(spec.encoders)
                            / u32::from(size.width)) as u8;
                        if self
                            .inline_mixer
                            .as_ref()
                            .is_some_and(|group| group.slots.contains(&index))
                        {
                            self.move_inline_mixer(direction);
                        } else if let Some(room) = &mut self.inline_room
                            && room.config.slots.contains(&index)
                        {
                            self.media_scrubs.clear();
                            self.held_gesture.clear();
                            self.held_power.clear();
                            room.move_page(direction);
                            self.send_frame();
                        } else if let Some(group) = &mut self.inline_claude
                            && group.config.slots.contains(&index)
                        {
                            group.move_page(&self.claude_inventory, direction);
                            self.send_frame();
                        } else if self
                            .workspace
                            .navigate(if direction > 0 { "next" } else { "previous" }, "")
                            .is_ok_and(|changed| changed)
                        {
                            self.refresh_selection();
                        }
                    }
                }
            }
            InputEvent::TouchPoint {
                index,
                pressed: true,
            } => self.infobar_touch(index),
            _ => {}
        }
    }
    fn controls(&mut self, ui: &mut egui::Ui) {
        let layout = self.active_layout();
        if let Some(mixer) = &self.rack {
            ui.heading(mixer.title());
            ui.label(format!(
                "Page {} of {}",
                mixer.page().min(mixer.pages(&layout, self.rack_data()) - 1) + 1,
                mixer.pages(&layout, self.rack_data())
            ));
            ui.horizontal(|ui| {
                if ui.button("Previous").clicked() {
                    self.move_rack(-1);
                }
                if ui.button("Close controls").clicked() {
                    self.close_rack();
                }
                if ui.button("Next").clicked() {
                    self.move_rack(1);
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
                    let binding = self.sdk_display(address, self.displayed_binding(address), false);
                    let cover_texture = self
                        .cover_source(&binding)
                        .and_then(|source| self.artwork.texture(source))
                        .cloned();
                    let running = binding
                        .setting("launcher_running")
                        .and_then(serde_json::Value::as_bool)
                        == Some(true);
                    let mut caption = if binding.kind == "empty" {
                        format!(
                            "{}",
                            u16::from(row) * u16::from(layout.columns) + u16::from(column) + 1
                        )
                    } else if binding.title.is_empty() {
                        actions::label(&binding).into()
                    } else {
                        binding.title.clone()
                    };
                    if running {
                        caption.push_str("\n● Running");
                    }
                    let fill = if self.selected == address {
                        Color32::from_rgb(49, 102, 94)
                    } else {
                        Color32::from_rgb(39, 44, 46)
                    };
                    let sdk_texture = self
                        .plugin_preview_images
                        .get(&format!("{column},{row}"))
                        .map(|(_, texture)| texture);
                    let button = if let Some(texture) = sdk_texture {
                        egui::Button::image(egui::Image::new((
                            texture.id(),
                            egui::vec2(key_size - 10.0, key_size - 10.0),
                        )))
                    } else if let Some(texture) = &cover_texture {
                        egui::Button::image(egui::Image::new((
                            texture.id(),
                            egui::vec2(key_size - 10.0, key_size - 10.0),
                        )))
                    } else {
                        egui::Button::new(
                            RichText::new(preview_caption(&caption, key_size)).size(12.0),
                        )
                        .wrap()
                    };
                    let response = ui
                        .add_sized([key_size, key_size], button.fill(fill))
                        .on_hover_text(caption);
                    if response.clicked() {
                        self.click_control(address);
                    } else if response.secondary_clicked() {
                        self.click_solo(address);
                    }
                }
            });
        }
        if layout.infobar {
            let reading = self.infobar_reading();
            ui.add_space(6.0);
            let width = (ui.available_width() - 68.0).clamp(120.0, 372.0);
            ui.allocate_ui_with_layout(
                egui::vec2(ui.available_width(), width * 58.0 / 248.0 + 12.0),
                egui::Layout::left_to_right(egui::Align::Center),
                |ui| {
                    if ui
                        .add_enabled(
                            reading.position > 1 || reading.back,
                            egui::Button::new(if reading.position == 1 && reading.back {
                                "↑"
                            } else {
                                "‹"
                            }),
                        )
                        .clicked()
                    {
                        self.infobar_touch(0);
                    }
                    if let Some((_, texture)) = self.plugin_preview_images.get("infobar") {
                        if ui
                            .add(egui::Button::image(egui::Image::new((
                                texture.id(),
                                egui::vec2(width, width * 58.0 / 248.0),
                            ))))
                            .on_hover_text("Neo Infobar settings")
                            .clicked()
                            && self.rack.is_none()
                        {
                            self.select(ControlAddress::Infobar);
                        }
                    } else if ui.button("Neo Infobar").clicked() && self.rack.is_none() {
                        self.select(ControlAddress::Infobar);
                    }
                    if ui
                        .add_enabled(reading.position < reading.count, egui::Button::new("›"))
                        .clicked()
                    {
                        self.infobar_touch(1);
                    }
                },
            );
        }
        if layout.dials > 0 {
            ui.add_space(14.0);
            ui.label("Encoders");
            if let Some(texture) = &self.media_preview {
                let size = texture.resolution_vec2();
                let width = ui.available_width().min(size.x);
                ui.image((texture.id(), egui::vec2(width, width * size.y / size.x)));
            }
            if self.rack.is_none()
                && let Some(group) = &self.inline_claude
            {
                ui.label(format!(
                    "Claude Code sessions · page {} of {}",
                    group.page(&self.claude_inventory) + 1,
                    group.pages(&self.claude_inventory)
                ));
            }
            if self.rack.is_none()
                && let Some(inline) = &self.inline_room
                && let Some(room) = &inline.room
            {
                ui.label(format!(
                    "{} · page {} of {}",
                    room.name,
                    inline.page() + 1,
                    inline.pages()
                ));
            }
            if self.rack.is_none()
                && let Some(group) = &self.inline_mixer
            {
                let pages = group.pages(self.audio_inventory.as_ref());
                let page = group.mixer.page.min(pages - 1);
                ui.horizontal(|ui| {
                    ui.label(format!("Application mixer · page {}/{}", page + 1, pages));
                    if ui.button("‹").clicked() {
                        self.move_inline_mixer(-1);
                    }
                    if ui.button("›").clicked() {
                        self.move_inline_mixer(1);
                    }
                });
            }
            for index in 0..layout.dials {
                ui.horizontal(|ui| {
                    ui.label(format!("{}", index + 1));
                    if self.rack.is_none()
                        && self
                            .inline_mixer
                            .as_ref()
                            .is_some_and(|group| group.slots.contains(&index))
                    {
                        let address = ControlAddress::Dial {
                            index,
                            direction: DialDirection::Press,
                        };
                        let binding = self.displayed_binding(address);
                        if ui
                            .add_sized(
                                [(ui.available_width() - 150.0).clamp(60.0, 240.0), 24.0],
                                egui::Button::new(if binding.title.is_empty() {
                                    "Empty channel".into()
                                } else {
                                    binding.title.replace('\n', " · ")
                                }),
                            )
                            .clicked()
                        {
                            self.select(address);
                        }
                        for (direction, label) in [
                            (DialDirection::Counterclockwise, "−"),
                            (DialDirection::Press, "Mute"),
                            (DialDirection::Clockwise, "+"),
                        ] {
                            let address = ControlAddress::Dial { index, direction };
                            let response = ui.add_enabled(
                                self.effective_binding(address).kind != "empty",
                                egui::Button::new(label),
                            );
                            if response.clicked() {
                                self.run_control(address, 1);
                            } else if response.secondary_clicked() {
                                if direction == DialDirection::Press {
                                    self.click_solo(address);
                                } else {
                                    self.select(address);
                                }
                            }
                        }
                        return;
                    }
                    if self.rack.is_none()
                        && let Some(stack) = self.workspace.dial_stack(index)
                    {
                        let press = ControlAddress::Dial {
                            index,
                            direction: DialDirection::Press,
                        };
                        let binding = self.displayed_binding(press);
                        let title = if binding.title.is_empty() {
                            actions::label(&binding).to_owned()
                        } else {
                            binding.title.replace('\n', " ")
                        };
                        let caption = format!("{} · {}/{}", title, stack.selected + 1, stack.count);
                        let response = if let Some((_, texture)) =
                            self.plugin_preview_images.get(&format!("dial:{index}"))
                        {
                            ui.add(egui::Button::image(egui::Image::new((
                                texture.id(),
                                egui::vec2(144.0, 72.0),
                            ))))
                            .on_hover_text(&caption)
                        } else {
                            ui.button(&caption)
                        };
                        if response.clicked() {
                            let relative = response
                                .interact_pointer_pos()
                                .map(|pos| (pos.x - response.rect.left()) / response.rect.width());
                            let side = if stack.kind == DialStackKind::Wheel
                                && stack.count > 1
                                && relative.is_some()
                            {
                                let x = relative.unwrap_or(0.5);
                                if x < 0.22 {
                                    -1
                                } else if x >= 0.78 {
                                    1
                                } else {
                                    0
                                }
                            } else {
                                0
                            };
                            if side != 0 {
                                let layer = (stack.selected as i64 + side)
                                    .rem_euclid(stack.count as i64)
                                    as usize;
                                self.activate_dial_stack(index, layer);
                            } else {
                                self.select(press);
                            }
                        }
                        if ui
                            .button("−")
                            .on_hover_text("Turn counterclockwise")
                            .clicked()
                        {
                            self.run_control(
                                ControlAddress::Dial {
                                    index,
                                    direction: DialDirection::Counterclockwise,
                                },
                                1,
                            );
                        }
                        if ui
                            .button(if stack.kind == DialStackKind::Stack {
                                "Next layer"
                            } else {
                                "Press"
                            })
                            .clicked()
                        {
                            self.press_event(press, true);
                            self.press_event(press, false);
                        }
                        if ui.button("+").on_hover_text("Turn clockwise").clicked() {
                            self.run_control(
                                ControlAddress::Dial {
                                    index,
                                    direction: DialDirection::Clockwise,
                                },
                                1,
                            );
                        }
                        if stack.kind == DialStackKind::Stack && ui.button("Tap").clicked() {
                            if self.sdk.encoder(index) {
                                if let Err(error) = self.sdk.touch(index, 100, 50, false) {
                                    self.status = error;
                                }
                            } else {
                                self.run_control(press, 1);
                            }
                        }
                        if stack.kind == DialStackKind::Routed && ui.button("Next layer").clicked()
                        {
                            self.step_dial_stack(index, 1);
                        }
                        return;
                    }
                    if self.sdk.encoder(index) {
                        let press = ControlAddress::Dial {
                            index,
                            direction: DialDirection::Press,
                        };
                        let binding = self.sdk_display(press, self.displayed_binding(press), false);
                        if let Some((_, texture)) =
                            self.plugin_preview_images.get(&format!("dial:{index}"))
                        {
                            if ui
                                .add(egui::Button::image(egui::Image::new((
                                    texture.id(),
                                    egui::vec2(180.0, 90.0),
                                ))))
                                .clicked()
                            {
                                self.select(press);
                            }
                        } else if ui
                            .button(if binding.title.is_empty() {
                                "SDK encoder".into()
                            } else {
                                binding.title
                            })
                            .clicked()
                        {
                            self.select(press);
                        }
                        let descriptions = self
                            .sdk
                            .encoder_triggers(index)
                            .cloned()
                            .unwrap_or_default();
                        let hint = |key: &str, fallback: &str| {
                            descriptions
                                .get(key)
                                .cloned()
                                .unwrap_or_else(|| fallback.into())
                        };
                        for (direction, label, description) in [
                            (
                                DialDirection::Counterclockwise,
                                "−",
                                hint("rotate", "Turn counterclockwise"),
                            ),
                            (DialDirection::Press, "Press", hint("push", "Press dial")),
                            (
                                DialDirection::Clockwise,
                                "+",
                                hint("rotate", "Turn clockwise"),
                            ),
                        ] {
                            if ui.button(label).on_hover_text(description).clicked() {
                                self.run_control(ControlAddress::Dial { index, direction }, 1);
                            }
                        }
                        for (label, hold, description) in [
                            ("Touch", false, hint("touch", "Tap strip")),
                            ("Hold", true, hint("longTouch", "Hold strip")),
                        ] {
                            if ui.button(label).on_hover_text(description).clicked()
                                && let Err(error) = self.sdk.touch(index, 100, 50, hold)
                            {
                                self.status = error;
                            }
                        }
                        return;
                    }
                    let press = ControlAddress::Dial {
                        index,
                        direction: DialDirection::Press,
                    };
                    if self.effective_binding(press).kind == "clock" {
                        if let Some((_, texture)) =
                            self.plugin_preview_images.get(&format!("dial:{index}"))
                        {
                            if ui
                                .add(egui::Button::image(egui::Image::new((
                                    texture.id(),
                                    egui::vec2(180.0, 90.0),
                                ))))
                                .clicked()
                            {
                                self.select(press);
                            }
                        } else if ui.button("World clock").clicked() {
                            self.select(press);
                        }
                        for (direction, label) in [
                            (DialDirection::Counterclockwise, "−"),
                            (DialDirection::Press, "Press"),
                            (DialDirection::Clockwise, "+"),
                        ] {
                            let address = ControlAddress::Dial { index, direction };
                            let response = ui.button(label);
                            if response.clicked() {
                                self.run_control(address, 1);
                            } else if response.secondary_clicked() {
                                self.select(address);
                            }
                        }
                        return;
                    }
                    if let Some(rack) = &self.rack {
                        let press_label = rack.press_label().to_owned();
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
                            (DialDirection::Press, press_label.as_str()),
                            (DialDirection::Clockwise, "+"),
                        ] {
                            let address = ControlAddress::Dial { index, direction };
                            let response = ui.add_enabled(
                                self.effective_binding(address).kind != "empty",
                                egui::Button::new(label),
                            );
                            if response.clicked() {
                                self.click_control(address);
                            } else if response.secondary_clicked()
                                && direction == DialDirection::Press
                            {
                                self.click_solo(address);
                            }
                        }
                        return;
                    }
                    let cell_width = ((ui.available_width() - 16.0) / 3.0).max(28.0);
                    for (direction, label) in [
                        (DialDirection::Counterclockwise, "CCW"),
                        (DialDirection::Press, "Press"),
                        (DialDirection::Clockwise, "CW"),
                    ] {
                        let address = ControlAddress::Dial { index, direction };
                        let binding = self.displayed_binding(address);
                        let text = if binding.kind == "empty" {
                            label.into()
                        } else if actions::is_claude(&binding.kind) || actions::is_ha(&binding.kind)
                        {
                            format!("{label} · {}", binding.title.replace('\n', " · "))
                        } else {
                            format!("{label} · {}", actions::label(&binding))
                        };
                        if ui
                            .add_sized(
                                [cell_width, 24.0],
                                egui::Button::selectable(self.selected == address, &text)
                                    .truncate(),
                            )
                            .on_hover_text(text)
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
    fn edit_application(&mut self, ui: &mut egui::Ui) {
        if !matches!(self.binding.kind.as_str(), "app" | "close_app") {
            return;
        }
        ui.label("Application");
        let selected = self
            .app_catalog
            .get(&self.binding.value)
            .map(|app| app.name.as_str())
            .unwrap_or(if self.binding.value.is_empty() {
                "Choose application"
            } else {
                &self.binding.value
            });
        egui::ComboBox::from_id_salt("application-picker")
            .selected_text(selected)
            .width(ui.available_width())
            .show_ui(ui, |ui| {
                ui.add(
                    egui::TextEdit::singleline(&mut self.app_search)
                        .hint_text("Search applications"),
                );
                let filter = self.app_search.to_lowercase();
                egui::ScrollArea::vertical()
                    .max_height(280.0)
                    .show(ui, |ui| {
                        for app in self.app_catalog.entries.iter().filter(|app| {
                            app.visible
                                && (filter.is_empty()
                                    || app.name.to_lowercase().contains(&filter)
                                    || app.id.to_lowercase().contains(&filter)
                                    || app.keywords.to_lowercase().contains(&filter))
                        }) {
                            ui.selectable_value(&mut self.binding.value, app.id.clone(), &app.name)
                                .on_hover_text(&app.id);
                        }
                    });
            });
        if self.running_apps.contains(&self.binding.value) {
            ui.label(RichText::new("Running").color(Color32::LIGHT_GREEN));
        }
        if self.binding.kind == "app" {
            let mut focus = actions::app_focus(&self.binding);
            let mut hold = actions::app_hold_close(&self.binding);
            if ui.checkbox(&mut focus, "Focus existing window").changed() {
                self.binding
                    .set_setting("focus_existing", serde_json::json!(focus));
            }
            if ui.checkbox(&mut hold, "Hold to close windows").changed() {
                self.binding
                    .set_setting("hold_to_close", serde_json::json!(hold));
            }
        }
    }

    fn whole_control(&self) -> ControlAddress {
        match self.selected {
            ControlAddress::Dial { index, .. } => ControlAddress::Dial {
                index,
                direction: DialDirection::Press,
            },
            address => address,
        }
    }
    fn finish_control_edit(&mut self, address: ControlAddress, message: String) {
        match address {
            ControlAddress::Dial { index, .. } => self.cancel_dial_inputs(index),
            _ => {
                self.macros.cancel_key(address);
                self.gestures.cancel_key(address);
                self.sdk.release_gestures(Some(address));
            }
        }
        self.sdk.invalidate_control(address);
        self.dial_edit_layer = None;
        self.selected = address;
        self.refresh_selection();
        self.status = self
            .workspace
            .save()
            .map(|_| message)
            .unwrap_or_else(|error| error.to_string());
    }
    fn scope_editor(&mut self, ui: &mut egui::Ui) {
        let address = self.whole_control();
        let scope = self.workspace.control_scope(address);
        let root = self.workspace.is_root_page();
        let editable = self.workspace.can_edit_control();
        let mut change = None;
        match scope {
            ControlScope::Empty => return,
            ControlScope::Page => {
                if root
                    && ui
                        .add_enabled(
                            editable
                                && streamlux_core::has_shareable_control(&self.workspace, address),
                            egui::Button::new("Pin to profile"),
                        )
                        .clicked()
                {
                    change = Some(ScopeChange::Pin);
                }
            }
            ControlScope::Inherited => {
                ui.label(RichText::new("Inherited from profile").color(Color32::LIGHT_GREEN));
                ui.horizontal_wrapped(|ui| {
                    if ui
                        .add_enabled(editable, egui::Button::new("Customize on this page"))
                        .clicked()
                    {
                        change = Some(ScopeChange::Customize);
                    }
                    if root
                        && ui
                            .add_enabled(editable, egui::Button::new("Unpin"))
                            .on_hover_text("Keep this control on the current page")
                            .clicked()
                    {
                        change = Some(ScopeChange::Unpin);
                    }
                });
            }
            ControlScope::Override => {
                ui.horizontal_wrapped(|ui| {
                    ui.label("Page override");
                    if ui
                        .add_enabled(editable, egui::Button::new("Restore pin"))
                        .clicked()
                    {
                        change = Some(ScopeChange::Restore);
                    }
                });
            }
        }
        if let Some(change) = change {
            match self.workspace.change_control_scope(address, change) {
                Ok(()) => self.finish_control_edit(
                    address,
                    match change {
                        ScopeChange::Pin => "Pinned across profile",
                        ScopeChange::Unpin => "Unpinned on this page",
                        ScopeChange::Customize => "Page override created",
                        ScopeChange::Restore => "Pinned control restored",
                    }
                    .into(),
                ),
                Err(error) => self.status = error.to_string(),
            }
        }
    }
    fn share_menu(&mut self, ui: &mut egui::Ui) {
        let address = self.whole_control();
        if address == ControlAddress::Infobar {
            return;
        }
        let dial = matches!(address, ControlAddress::Dial { .. });
        let shareable = streamlux_core::has_shareable_control(&self.workspace, address);
        let editable = self.workspace.can_edit_control();
        ui.menu_button("Share action", |ui| {
            if ui
                .add_enabled(
                    shareable,
                    egui::Button::new(if dial { "Copy dial" } else { "Copy key" }),
                )
                .clicked()
            {
                match ActionClip::capture(&self.workspace, address) {
                    Ok(clip) => {
                        self.action_clip = Some(clip);
                        self.status = "Control copied".into();
                    }
                    Err(error) => self.status = error.to_string(),
                }
                ui.close();
            }
            if ui
                .add_enabled(
                    editable
                        && self
                            .action_clip
                            .as_ref()
                            .is_some_and(|clip| clip.accepts(address)),
                    egui::Button::new(if dial { "Paste dial" } else { "Paste key" }),
                )
                .clicked()
            {
                if let Some(clip) = &self.action_clip {
                    match clip.paste(&mut self.workspace, address) {
                        Ok(count) => self.finish_control_edit(
                            address,
                            format!("Control pasted · {count} linked folder(s)"),
                        ),
                        Err(error) => self.status = error.to_string(),
                    }
                }
                ui.close();
            }
            ui.separator();
            let mut operation = None;
            if ui
                .add_enabled(editable, egui::Button::new("Import action…"))
                .clicked()
            {
                operation = Some(ShareOperation::Import);
            }
            if ui
                .add_enabled(shareable, egui::Button::new("Export action…"))
                .clicked()
            {
                operation = Some(ShareOperation::NativeExport);
            }
            if ui
                .add_enabled(
                    shareable,
                    egui::Button::new("Export for Elgato on Windows…"),
                )
                .clicked()
            {
                match streamlux_core::prepare_elgato_action(
                    &self.workspace,
                    address,
                    &crate::export_plugin_catalog(&self.sdk.catalog),
                ) {
                    Ok(export) => operation = Some(ShareOperation::WindowsExport(export)),
                    Err(error) => self.status = error.to_string(),
                }
            }
            if let Some(operation) = operation {
                self.share_dialog = Some(ShareDialog {
                    operation,
                    context: self.deck_context(),
                    address,
                    path: String::new(),
                });
                ui.close();
            }
        });
    }
    fn share_window(&mut self, ctx: &egui::Context) {
        let Some(mut dialog) = self.share_dialog.take() else {
            return;
        };
        let (title, hint) = match &dialog.operation {
            ShareOperation::NativeExport => ("Export action", "/path/to/shared.streamlux-action"),
            ShareOperation::WindowsExport(_) => (
                "Export action for Elgato",
                "/path/to/shared.streamDeckAction",
            ),
            ShareOperation::Import => (
                "Import action",
                "/path/to/shared.streamlux-action or .streamDeckAction",
            ),
        };
        let mut open = true;
        let mut completed = false;
        let valid_context = dialog.context == self.deck_context()
            && dialog.address == self.whole_control()
            && self.rack.is_none();
        egui::Window::new(title)
            .open(&mut open)
            .collapsible(false)
            .show(ctx, |ui| {
                if !valid_context {
                    ui.colored_label(
                        Color32::LIGHT_RED,
                        "Return to the selected page and control to continue.",
                    );
                }
                let compatible = if let ShareOperation::WindowsExport(export) = &dialog.operation {
                    for omission in &export.omissions {
                        ui.colored_label(Color32::LIGHT_RED, omission);
                    }
                    if !export.required_plugins.is_empty() {
                        ui.label("Required plugins on Windows");
                        for plugin in &export.required_plugins {
                            ui.label(plugin);
                        }
                    }
                    export.omissions.is_empty()
                } else {
                    true
                };
                ui.add(
                    egui::TextEdit::singleline(&mut dialog.path)
                        .hint_text(hint)
                        .desired_width(460.0),
                );
                let importing = matches!(dialog.operation, ShareOperation::Import);
                let label = if importing {
                    "Import into selected control"
                } else {
                    "Save action archive"
                };
                if ui
                    .add_enabled(
                        valid_context
                            && compatible
                            && !dialog.path.trim().is_empty()
                            && (!importing || self.workspace.can_edit_control()),
                        egui::Button::new(label),
                    )
                    .clicked()
                {
                    let path = std::path::Path::new(dialog.path.trim());
                    let result = match &dialog.operation {
                        ShareOperation::NativeExport => {
                            streamlux_core::export_action(&self.workspace, dialog.address, path)
                                .map(|_| 0)
                        }
                        ShareOperation::WindowsExport(export) => {
                            export.save(&self.workspace, path, false).map(|_| 0)
                        }
                        ShareOperation::Import => {
                            streamlux_core::import_action(&mut self.workspace, dialog.address, path)
                        }
                    };
                    match result {
                        Ok(count) => {
                            if importing {
                                self.finish_control_edit(
                                    dialog.address,
                                    format!("Action imported · {count} linked folder(s)"),
                                );
                            } else {
                                self.status = format!("Action exported to {}", path.display());
                            }
                            completed = true;
                        }
                        Err(error) => self.status = error.to_string(),
                    }
                }
            });
        if open && !completed {
            self.share_dialog = Some(dialog);
        }
    }
    fn dial_stack_editor(&mut self, ui: &mut egui::Ui) {
        let ControlAddress::Dial { index, direction } = self.selected else {
            return;
        };
        let Some(stack) = self.workspace.dial_stack(index) else {
            let press = self.workspace.binding(ControlAddress::Dial {
                index,
                direction: DialDirection::Press,
            });
            let inline = matches!(
                press.kind.as_str(),
                "audio_mixer_channel" | "ha_room_channel" | "claude_session_channel"
            );
            ui.horizontal_wrapped(|ui| {
                for (kind, label) in [
                    (DialStackKind::Stack, "Create dial stack"),
                    (DialStackKind::Wheel, "Create action wheel"),
                    (DialStackKind::Routed, "Create dial set"),
                ] {
                    if kind == DialStackKind::Routed
                        && self.active_layout().name != "Galleon 100 SD"
                    {
                        continue;
                    }
                    if ui
                        .add_enabled(!inline, egui::Button::new(label))
                        .on_disabled_hover_text(
                            "Choose an independent action before stacking an inline channel",
                        )
                        .clicked()
                    {
                        match self.workspace.add_dial_layer(index, kind) {
                            Ok(layer) => self.dial_stack_edited(index, Some(layer)),
                            Err(error) => self.status = error.to_string(),
                        }
                    }
                }
            });
            return;
        };
        let mut layer = self
            .dial_edit_layer
            .unwrap_or(stack.selected)
            .min(stack.count - 1);
        ui.label(match stack.kind {
            DialStackKind::Stack => "Dial stack",
            DialStackKind::Wheel => "Action wheel",
            DialStackKind::Routed => "Dial set",
        });
        let caption = |layer: usize| {
            let binding = [
                DialDirection::Press,
                DialDirection::Clockwise,
                DialDirection::Counterclockwise,
            ]
            .into_iter()
            .map(|direction| {
                self.workspace
                    .dial_layer_binding(ControlAddress::Dial { index, direction }, layer)
            })
            .find(|binding| binding.kind != "empty");
            let title = binding.as_ref().map_or("Unassigned", |binding| {
                if binding.title.is_empty() {
                    actions::label(binding)
                } else {
                    &binding.title
                }
            });
            format!(
                "{} · {}{}",
                layer + 1,
                title.replace('\n', " "),
                if layer == stack.selected {
                    " · Active"
                } else {
                    ""
                }
            )
        };
        egui::ComboBox::from_id_salt("dial-layer")
            .selected_text(caption(layer))
            .width(ui.available_width())
            .show_ui(ui, |ui| {
                for i in 0..stack.count {
                    ui.selectable_value(&mut layer, i, caption(i));
                }
            });
        if self.dial_edit_layer != Some(layer) {
            self.dial_edit_layer = Some(layer);
            self.select(self.selected);
        }
        let mut edit = None;
        ui.horizontal_wrapped(|ui| {
            if ui
                .add_enabled(stack.count < stack.limit(), egui::Button::new("Add"))
                .clicked()
            {
                edit = Some(self.workspace.add_dial_layer(index, stack.kind).map(Some));
            }
            if ui
                .add_enabled(layer > 0, egui::Button::new("Move up"))
                .clicked()
            {
                edit = Some(
                    self.workspace
                        .move_dial_layer(index, layer, layer - 1)
                        .map(|_| Some(layer - 1)),
                );
            }
            if ui
                .add_enabled(layer + 1 < stack.count, egui::Button::new("Move down"))
                .clicked()
            {
                edit = Some(
                    self.workspace
                        .move_dial_layer(index, layer, layer + 1)
                        .map(|_| Some(layer + 1)),
                );
            }
            if ui.button("Remove").clicked() {
                edit = Some(
                    self.workspace
                        .remove_dial_layer(index, layer)
                        .map(|_| Some(layer.min(stack.count.saturating_sub(2)))),
                );
            }
        });
        if let Some(result) = edit {
            match result {
                Ok(layer) => self.dial_stack_edited(index, layer),
                Err(error) => self.status = error.to_string(),
            }
            return;
        }
        let mut indicator = stack.show_indicator;
        let mut inverted = stack.inverted;
        let changed = match stack.kind {
            DialStackKind::Stack => ui.checkbox(&mut indicator, "Show layer position").changed(),
            DialStackKind::Wheel => ui
                .checkbox(&mut inverted, "Reverse dial rotation")
                .changed(),
            DialStackKind::Routed => false,
        };
        if changed {
            match self
                .workspace
                .configure_dial_stack(index, indicator, inverted)
            {
                Ok(()) => self.dial_stack_edited(index, Some(layer)),
                Err(error) => self.status = error.to_string(),
            }
        }
        if ui
            .add_enabled(
                layer != stack.selected,
                egui::Button::new("Activate on deck"),
            )
            .clicked()
        {
            self.activate_dial_stack(index, layer);
        }
        if stack.kind != DialStackKind::Wheel {
            ui.horizontal(|ui| {
                for (mode, label) in [
                    (DialDirection::Counterclockwise, "CCW"),
                    (
                        DialDirection::Press,
                        if stack.kind == DialStackKind::Stack {
                            "Tap"
                        } else {
                            "Press"
                        },
                    ),
                    (DialDirection::Clockwise, "CW"),
                ] {
                    if ui.selectable_label(direction == mode, label).clicked() {
                        self.select(ControlAddress::Dial {
                            index,
                            direction: mode,
                        });
                    }
                }
            });
        }
        ui.separator();
    }
    fn plugin_editor(&mut self, ui: &mut egui::Ui) {
        if self.binding.kind != "plugin" {
            return;
        }
        ui.label("Installed SDK actions");
        ui.add(
            egui::TextEdit::singleline(&mut self.plugin_search).hint_text("Search plugin actions"),
        );
        let filter = self.plugin_search.to_lowercase();
        let mut choice = None;
        let mut selected_name = self.binding.value.clone();
        let encoder = !matches!(self.selected, ControlAddress::Dial { index, .. } if self.workspace.dial_wheel(index))
            && matches!(
                self.selected,
                ControlAddress::Dial {
                    direction: DialDirection::Press,
                    ..
                }
            );
        let dial = matches!(self.selected, ControlAddress::Dial { .. });
        for package in &self.sdk.catalog.packages {
            let available: Vec<_> = package
                .actions
                .iter()
                .filter(|action| {
                    (if self.selected == ControlAddress::Infobar {
                        action.supports("Neo")
                    } else {
                        action.supports("Keypad") || encoder && action.supports("Encoder")
                    }) && (action.definition["VisibleInActionsList"].as_bool() != Some(false)
                        || action.id == self.binding.value)
                        && format!("{} {} {}", package.name, action.name, action.id)
                            .to_lowercase()
                            .contains(&filter)
                })
                .collect();
            if available.is_empty() {
                continue;
            }
            if let Some(action) = available
                .iter()
                .find(|action| action.id == self.binding.value)
            {
                selected_name = action.name.clone();
            }
            egui::CollapsingHeader::new(&package.name)
                .default_open(
                    !filter.is_empty()
                        || available
                            .iter()
                            .any(|action| action.id == self.binding.value),
                )
                .show(ui, |ui| {
                    for action in available {
                        if ui
                            .selectable_label(self.binding.value == action.id, &action.name)
                            .on_hover_text(&action.id)
                            .clicked()
                        {
                            choice = Some(action.id.clone());
                        }
                    }
                });
        }
        if let Some(choice) = choice
            && self.binding.value != choice
        {
            self.binding = BindingEditor::new("plugin", "", &choice);
            self.plugin_settings_text = "{}".into();
        }
        if !selected_name.is_empty() {
            ui.label(selected_name);
        }
        if let Some((_, action)) = self.sdk.catalog.find(&self.binding.value)
            && dial
            && encoder
            && action.supports("Keypad")
            && action.supports("Encoder")
        {
            let mut keypad = self.binding.plugin_keypad();
            if ui
                .checkbox(&mut keypad, "Use keypad action on this dial")
                .changed()
            {
                self.binding.set_plugin_keypad(keypad);
            }
        }
        let applied = self.editor_binding();
        if self.editor_location() == self.workspace.binding_location(self.selected)
            && applied.kind == "plugin"
            && applied.value == self.binding.value
            && self.sdk.has_inspector(self.selected)
        {
            ui.horizontal(|ui| {
                if ui.button("Open plugin settings").clicked() {
                    self.status = match self.sdk.open_inspector(self.selected) {
                        Ok(url) => match sdk_host::open_browser(&serde_json::json!({"url":url})) {
                            Ok(()) => "Property inspector opened in browser".into(),
                            Err(error) => {
                                self.sdk.close_inspector();
                                error
                            }
                        },
                        Err(error) => error,
                    };
                }
                if self.sdk.inspector_open() && ui.button("Close inspector").clicked() {
                    self.sdk.close_inspector();
                }
            });
        }
        ui.label("Action settings (JSON)");
        ui.add(
            egui::TextEdit::multiline(&mut self.plugin_settings_text)
                .desired_rows(5)
                .code_editor(),
        );
        if ui.button("Manage plugins").clicked() {
            self.plugins_open = true;
        }
    }
    fn plugin_manager(&mut self, ctx: &egui::Context) {
        let mut open = self.plugins_open;
        egui::Window::new("SDK plugins")
            .open(&mut open)
            .default_width(620.0)
            .show(ctx, |ui| {
                ui.label(self.sdk.directory().display().to_string());
                ui.horizontal(|ui| {
                    ui.add(
                        egui::TextEdit::singleline(&mut self.plugin_archive)
                            .hint_text("/path/to/plugin.streamDeckPlugin")
                            .desired_width(420.0),
                    );
                    if ui.button("Install or update").clicked() {
                        self.status = match self
                            .sdk
                            .install(std::path::Path::new(self.plugin_archive.trim()))
                        {
                            Ok(Some(package)) => self
                                .install_sdk_profiles(&package, true)
                                .unwrap_or_else(|error| error),
                            Ok(None) => "Checking plugin update registration…".into(),
                            Err(error) => error,
                        };
                        self.sync_sdk();
                        self.send_frame();
                    }
                });
                if self.sdk.inspector_open() && ui.button("Close property inspector").clicked() {
                    self.sdk.close_inspector();
                }
                if ui.button("Refresh installed plugins").clicked() {
                    if let Err(error) = self.sdk.rescan() {
                        self.status = error;
                    }
                    self.reconcile_sdk_profile();
                    self.sync_sdk();
                    self.send_frame();
                }
                for error in &self.sdk.catalog.problems {
                    ui.colored_label(Color32::LIGHT_RED, error);
                }
                let packages: Vec<_> = self
                    .sdk
                    .catalog
                    .packages
                    .iter()
                    .map(|package| {
                        (
                            package.id.clone(),
                            package.name.clone(),
                            package.version.clone(),
                            package.actions.len(),
                        )
                    })
                    .collect();
                if packages.is_empty() {
                    ui.label("No compatible SDK plugins installed.");
                }
                egui::ScrollArea::vertical()
                    .max_height(380.0)
                    .show(ui, |ui| {
                        for (id, name, version, count) in packages {
                            ui.separator();
                            ui.horizontal(|ui| {
                                ui.strong(&name);
                                ui.label(format!("{version} · {count} actions"));
                                if ui.button("Restart").clicked() {
                                    if let Err(error) = self.sdk.restart(&id) {
                                        self.status = error;
                                    }
                                    self.sync_sdk();
                                }
                                if ui
                                    .button("Remove")
                                    .on_hover_text(
                                        "Archive the plugin files and preserve profile settings",
                                    )
                                    .clicked()
                                {
                                    self.status = match self.sdk.uninstall(&id) {
                                        Ok(status) => status,
                                        Err(error) => error,
                                    };
                                    self.reconcile_sdk_profile();
                                    self.sync_sdk();
                                    self.send_frame();
                                }
                            });
                            ui.label(self.sdk.status(&id));
                            egui::CollapsingHeader::new(format!("{name} log")).show(ui, |ui| {
                                ui.monospace(self.sdk.log(&id));
                            });
                        }
                    });
            });
        self.plugins_open = open;
    }
    fn edit_audio(&mut self, ui: &mut egui::Ui) {
        let kind = self.binding.kind.clone();
        if matches!(kind.as_str(), "audio_mixer" | "audio_mixer_channel") {
            let inline = kind == "audio_mixer_channel";
            if inline {
                ui.label("Mixer settings for this page");
            }
            let mut options = if inline {
                self.mixer_draft.clone()
            } else {
                let mut options = serde_json::json!({});
                for key in [
                    "mixer_step",
                    "mixer_include_system",
                    "mixer_include_microphone",
                    "mixer_active_only",
                    "mixer_channels",
                ] {
                    if let Some(value) = self.binding.setting(key) {
                        options[key] = value.clone();
                    }
                }
                options
            };
            let mut step = options["mixer_step"].as_u64().unwrap_or(5).clamp(1, 25);
            if ui
                .add(egui::Slider::new(&mut step, 1..=25).text("Volume step"))
                .changed()
            {
                options["mixer_step"] = serde_json::json!(step);
            }
            for (key, label, default) in [
                ("mixer_include_system", "System volume", true),
                ("mixer_include_microphone", "Microphone", true),
                ("mixer_active_only", "Playing applications only", false),
            ] {
                let mut value = options[key].as_bool().unwrap_or(default);
                if ui.checkbox(&mut value, label).changed() {
                    options[key] = serde_json::json!(value);
                }
            }
            let mut applications: BTreeMap<String, String> = self
                .audio_inventory
                .iter()
                .flat_map(|graph| graph.applications.iter())
                .map(|app| (app.identity.clone(), app.label.clone()))
                .collect();
            if let Some(saved) = options["mixer_channels"].as_object() {
                for (id, choice) in saved {
                    applications
                        .entry(id.clone())
                        .or_insert_with(|| choice["label"].as_str().unwrap_or(id).to_owned());
                }
            }
            egui::CollapsingHeader::new("Channel placement").show(ui, |ui| {
                for (identity, label) in applications {
                    let before = options["mixer_channels"][&identity]["mode"]
                        .as_str()
                        .unwrap_or("flow")
                        .to_owned();
                    let mut selected = before.clone();
                    ui.horizontal(|ui| {
                        ui.label(&label);
                        egui::ComboBox::from_id_salt(("mixer-channel", &identity))
                            .selected_text(match selected.as_str() {
                                "first" => "Pin at start",
                                "last" => "Pin at end",
                                "hidden" => "Hidden",
                                _ => "Automatic",
                            })
                            .show_ui(ui, |ui| {
                                for (mode, title) in [
                                    ("flow", "Automatic"),
                                    ("first", "Pin at start"),
                                    ("last", "Pin at end"),
                                    ("hidden", "Hide"),
                                ] {
                                    ui.selectable_value(&mut selected, mode.to_string(), title);
                                }
                            });
                    });
                    if selected != before {
                        if !options["mixer_channels"].is_object() {
                            options["mixer_channels"] = serde_json::json!({});
                        }
                        if selected == "flow" {
                            options["mixer_channels"]
                                .as_object_mut()
                                .unwrap()
                                .remove(&identity);
                        } else {
                            options["mixer_channels"][identity] =
                                serde_json::json!({"mode":selected,"label":label});
                        }
                    }
                }
            });
            if inline {
                self.mixer_draft = options;
            } else if let Some(options) = options.as_object() {
                for (key, value) in options {
                    self.binding.set_setting(key, value.clone());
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
    fn edit_claude(&mut self, ui: &mut egui::Ui) {
        let kind = self.binding.kind.clone();
        if !actions::is_claude(&kind) {
            return;
        }
        if kind == "claude_session_channel" {
            ui.label(
                "Displays running sessions on this dial and opens the selected session on press.",
            );
            return;
        }
        if !matches!(kind.as_str(), "claude_session" | "claude_usage") {
            return;
        }
        let mut identity = self.binding.value.clone();
        let automatic = if kind == "claude_usage" {
            "All recent sessions"
        } else {
            "Most recent session"
        };
        let label = self
            .claude_inventory
            .by_id(&identity)
            .map(|session| session.title.as_str())
            .unwrap_or(if identity.is_empty() {
                automatic
            } else {
                &identity
            });
        ui.label("Claude Code session");
        egui::ComboBox::from_id_salt("claude-session")
            .selected_text(label)
            .show_ui(ui, |ui| {
                ui.selectable_value(&mut identity, String::new(), automatic);
                for session in &self.claude_inventory.sessions {
                    ui.selectable_value(
                        &mut identity,
                        session.identity.clone(),
                        format!("{} · {}", session.title, session.status()),
                    );
                }
            });
        self.binding.value = identity;
        if kind == "claude_session" {
            let mut running = self
                .binding
                .setting("claude_running_only")
                .and_then(serde_json::Value::as_bool)
                .unwrap_or(false);
            if ui.checkbox(&mut running, "Running sessions only").changed() {
                self.binding
                    .set_setting("claude_running_only", serde_json::json!(running));
            }
            if self.binding.value.is_empty() {
                let mut slot = self
                    .binding
                    .setting("claude_slot")
                    .and_then(serde_json::Value::as_u64)
                    .unwrap_or(0)
                    .min(64);
                if ui
                    .add(egui::Slider::new(&mut slot, 0..=64).text("Session slot (0 = automatic)"))
                    .changed()
                {
                    self.binding
                        .set_setting("claude_slot", serde_json::json!(slot));
                }
            }
        }
    }
    fn edit_ha(&mut self, ui: &mut egui::Ui) {
        if !actions::is_ha(&self.binding.kind) {
            return;
        }
        if ui.button("Home Assistant settings").clicked() {
            self.ha_settings_open = true;
        }
        if matches!(
            self.binding.kind.as_str(),
            "ha_room" | "ha_room_toggle" | "ha_room_channel"
        ) {
            ui.label("Room");
            if let Some(inventory) = &self.ha_inventory {
                let mut target = self.binding.value.clone();
                let selected = matching_room(&inventory.rooms, &target)
                    .map(|room| room.name.as_str())
                    .unwrap_or(if target.is_empty() {
                        "Choose room"
                    } else {
                        &target
                    });
                egui::ComboBox::from_id_salt("ha-room")
                    .selected_text(selected)
                    .show_ui(ui, |ui| {
                        if self.binding.kind == "ha_room_channel" {
                            ui.selectable_value(&mut target, String::new(), "Choose on the deck");
                        }
                        for room in &inventory.rooms {
                            if !room.entries.is_empty() {
                                ui.selectable_value(&mut target, room.id.clone(), &room.name);
                            }
                        }
                    });
                self.binding.value = target;
                if ui.button("Refresh rooms").clicked()
                    && let Err(error) = self.ha.refresh_rooms()
                {
                    self.status = error;
                }
            } else {
                ui.label("Connect to Home Assistant to browse rooms");
            }
        } else {
            ui.label("Entity");
            if let Some(inventory) = &self.ha_inventory {
                let mut target = self.binding.value.clone();
                let selected = inventory
                    .states
                    .get(&target)
                    .map(|state| state.name.as_str())
                    .unwrap_or(if target.is_empty() {
                        "Choose entity"
                    } else {
                        &target
                    });
                let action = actions::ha_action(&self.binding, 1, 1).ok();
                egui::ComboBox::from_id_salt("ha-entity")
                    .selected_text(selected)
                    .show_ui(ui, |ui| {
                        for state in inventory.states.values().filter(|state| {
                            action
                                .as_ref()
                                .is_some_and(|action| action.accepts(&state.id))
                        }) {
                            ui.selectable_value(
                                &mut target,
                                state.id.clone(),
                                format!("{} · {}", state.name, state.id),
                            );
                        }
                    });
                self.binding.value = target;
            } else {
                ui.label("Connect to Home Assistant to browse entities");
            }
        }
        if self.binding.kind == "ha_brightness" {
            let mut step = self
                .binding
                .setting("ha_step")
                .and_then(serde_json::Value::as_u64)
                .unwrap_or(10)
                .clamp(1, 100);
            let mut full = self
                .binding
                .setting("ha_brightness_pct")
                .and_then(serde_json::Value::as_u64)
                == Some(100);
            if ui.checkbox(&mut full, "Set full brightness").changed() {
                self.binding.set_setting(
                    "ha_brightness_pct",
                    if full {
                        serde_json::json!(100)
                    } else {
                        serde_json::Value::Null
                    },
                );
            }
            if !full
                && ui
                    .add(egui::Slider::new(&mut step, 1..=100).text("Brightness step %"))
                    .changed()
            {
                self.binding.set_setting("ha_step", serde_json::json!(step));
            }
        }
    }
    fn set_ha_workspace(&mut self) {
        let path = self.workspace.path().with_file_name("home-assistant.json");
        let (config, error) = match ConnectionConfig::load(&path) {
            Ok(config) => (config, String::new()),
            Err(error) => (ConnectionConfig::default(), error),
        };
        self.ha = ha_worker::Worker::start(path, config.clone());
        self.ha_draft = config;
        self.ha_inventory = None;
        self.ha_saving = false;
        self.ha_settings_result = error;
        self.pending_room = None;
        self.inline_room = None;
        self.media_scrubs.clear();
        self.held_gesture.clear();
        self.held_power.clear();
    }
    fn ha_settings(&mut self, ctx: &egui::Context) {
        let mut open = self.ha_settings_open;
        egui::Window::new("Home Assistant settings")
            .open(&mut open)
            .collapsible(false)
            .resizable(false)
            .show(ctx, |ui| {
                ui.add_enabled_ui(!self.ha_saving, |ui| {
                    ui.label("Server URL");
                    ui.add(
                        egui::TextEdit::singleline(&mut self.ha_draft.url)
                            .desired_width(420.0)
                            .hint_text("https://homeassistant.example.org"),
                    );
                    ui.label("Long-lived access token");
                    ui.add(
                        egui::TextEdit::singleline(&mut self.ha_draft.token)
                            .password(true)
                            .desired_width(420.0),
                    );
                    ui.label("Dashboard path (optional)");
                    ui.add(
                        egui::TextEdit::singleline(&mut self.ha_draft.dashboard)
                            .desired_width(420.0)
                            .hint_text("dashboard-home/lights"),
                    );
                    if ui.button("Test and save connection").clicked() {
                        match self.ha.configure(self.ha_draft.clone()) {
                            Ok(()) => {
                                self.ha_saving = true;
                                self.ha_settings_result = "Checking connection…".into();
                            }
                            Err(error) => self.ha_settings_result = error,
                        }
                    }
                });
                if !self.ha_settings_result.is_empty() {
                    ui.label(&self.ha_settings_result);
                } else if self.ha_inventory.is_some() {
                    ui.label("Connected");
                }
            });
        self.ha_settings_open = open;
    }
    fn edit_infobar(&mut self, ui: &mut egui::Ui) {
        ui.heading("Neo Infobar");
        let choices = [
            ("empty", "Profile and page"),
            ("clock", "World clock"),
            ("page_indicator", "Page number"),
            ("plugin", "SDK plugin display"),
        ];
        let mut kind = self.binding.kind.clone();
        let name = choices
            .iter()
            .find(|(value, _)| *value == kind)
            .map(|(_, label)| *label)
            .unwrap_or("Choose display");
        egui::ComboBox::from_id_salt("infobar-display")
            .selected_text(name)
            .show_ui(ui, |ui| {
                for (value, label) in choices {
                    ui.selectable_value(&mut kind, value.into(), label);
                }
            });
        if kind != self.binding.kind {
            self.binding =
                BindingEditor::new(&kind, "", if kind == "clock" { "Local" } else { "" });
            self.plugin_settings_text = "{}".into();
        }
        if kind == "clock" {
            crate::clock_editor::edit(ui, &mut self.binding, true);
        }
        if kind == "plugin" {
            self.plugin_editor(ui);
        }
        egui::ComboBox::from_id_salt("infobar-scope")
            .selected_text(if self.infobar_pinned {
                "Across this profile"
            } else {
                "This page only"
            })
            .show_ui(ui, |ui| {
                ui.selectable_value(&mut self.infobar_pinned, false, "This page only");
                ui.selectable_value(&mut self.infobar_pinned, true, "Across this profile");
            });
    }
    fn edit(&mut self, ui: &mut egui::Ui) {
        if let Some(rack) = &self.rack {
            ui.heading(rack.title());
            ui.label(match rack {Rack::Mixer(_)=>"Turn a dial to adjust volume, press to mute, or hold an application channel to solo it. Right-click a virtual application mute control to solo.",Rack::HomeRoom(_)=>"Turn a light's dial to adjust brightness or press it to toggle the entity. Click the virtual controls to operate the room.",Rack::Claude(_)=>"Press a session to focus its running terminal or resume saved work. Browse further sessions with the page controls.",Rack::Media(_)=>"Turn to change tracks, seek, adjust player volume or cycle repeat. Press the corresponding dial for playback, mute or shuffle."});
            if ui.button("Return to profile").clicked() {
                self.close_rack();
            }
            return;
        }
        if self.selected == ControlAddress::Infobar {
            self.edit_infobar(ui);
            return;
        }
        ui.heading("Action");
        self.scope_editor(ui);
        self.dial_stack_editor(ui);
        ui.label(match self.selected {
            ControlAddress::Key { column, row } => format!("Key {}, {}", column + 1, row + 1),
            ControlAddress::Infobar => "Neo Infobar".into(),
            ControlAddress::Dial { index, direction } => {
                let trigger = match direction {
                    DialDirection::Clockwise => "Clockwise",
                    DialDirection::Counterclockwise => "Counterclockwise",
                    DialDirection::Press
                        if self
                            .workspace
                            .dial_stack(index)
                            .is_some_and(|stack| stack.kind == DialStackKind::Stack) =>
                    {
                        "Tap"
                    }
                    DialDirection::Press => "Press",
                };
                format!("Dial {} · {trigger}", index + 1)
            }
        });
        let mut categories = Vec::new();
        for action in ACTIONS {
            if action.kind != "page_indicator" && !categories.contains(&action.category) {
                categories.push(action.category);
            }
        }
        egui::ComboBox::from_id_salt("action-category")
            .selected_text(if self.action_category.is_empty() {
                "All categories"
            } else {
                &self.action_category
            })
            .width(ui.available_width())
            .show_ui(ui, |ui| {
                ui.selectable_value(&mut self.action_category, String::new(), "All categories");
                for category in &categories {
                    ui.selectable_value(
                        &mut self.action_category,
                        (*category).to_owned(),
                        *category,
                    );
                }
            });
        if ui
            .add(
                egui::TextEdit::singleline(&mut self.search)
                    .hint_text("Search all actions")
                    .desired_width(f32::INFINITY),
            )
            .changed()
            && !self.search.is_empty()
        {
            self.action_category.clear();
        }
        let filter = self.search.trim().to_lowercase();
        let category_filter = self.action_category.clone();
        let selected = self.selected;
        let mut choice = None;
        egui::ScrollArea::vertical()
            .id_salt("action-choices")
            .max_height(280.0)
            .show(ui, |ui| {
                for category in categories {
                    if !category_filter.is_empty() && category_filter != category {
                        continue;
                    }
                    let choices: Vec<_> = ACTIONS
                        .iter()
                        .filter(|action| {
                            action.category == category
                                && !matches!(action.kind, "delay" | "page_indicator")
                                && (action.kind != "key_gestures"
                                    || matches!(
                                        selected,
                                        ControlAddress::Key { .. }
                                            | ControlAddress::Dial {
                                                direction: DialDirection::Press,
                                                ..
                                            }
                                    ))
                                && (filter.is_empty()
                                    || format!("{} {}", action.category, action.label)
                                        .to_lowercase()
                                        .contains(&filter))
                                && (!matches!(
                                    action.kind,
                                    "ha_room_channel"
                                        | "claude_session_channel"
                                        | "audio_mixer_channel"
                                ) || matches!(selected, ControlAddress::Dial { index, direction: DialDirection::Press } if !self.workspace.dial_has_stack(index)))
                                && (action.kind != "media_dial" || matches!(selected, ControlAddress::Dial {index,direction:DialDirection::Press} if !self.workspace.dial_wheel(index)))
                        })
                        .collect();
                    if choices.is_empty() {
                        continue;
                    }
                    let mut show_choices = |ui: &mut egui::Ui| {
                        for action in &choices {
                            if ui
                                .selectable_label(self.binding.kind == action.kind, action.label)
                                .clicked()
                            {
                                choice = Some(*action);
                            }
                        }
                    };
                    if category_filter.is_empty() {
                        egui::CollapsingHeader::new(category)
                            .default_open(
                                !filter.is_empty()
                                    || actions::category(&self.binding.kind) == category,
                            )
                            .show(ui, show_choices);
                    } else {
                        show_choices(ui);
                    }
                }
            });
        if let Some(action) = choice
            && self.binding.kind != action.kind
        {
            self.binding.kind = action.kind.into();
            if action.kind == "plugin" {
                self.plugin_settings_text = "{}".into();
            }
            self.binding.value = action.default.into();
        }
        if !ACTIONS.iter().any(|a| a.kind == self.binding.kind) {
            ui.label(
                RichText::new(format!("Imported action: {}", self.binding.kind))
                    .color(Color32::LIGHT_YELLOW),
            );
        }
        ui.separator();
        ui.label("Title");
        let user_title_enabled = self.binding.kind != "plugin"
            || self
                .sdk
                .catalog
                .find(&self.binding.value)
                .is_none_or(|(_, action)| {
                    action.definition["UserTitleEnabled"].as_bool() != Some(false)
                });
        ui.add_enabled(
            user_title_enabled,
            egui::TextEdit::singleline(&mut self.binding.title),
        );

        if self.binding.kind == "clock" {
            crate::clock_editor::edit(ui, &mut self.binding, false);
        } else if crate::keyboard_editor::supported(&self.binding.kind) {
            ui.push_id(
                (
                    self.deck_context(),
                    format!("{:?}", self.selected),
                    self.dial_edit_layer,
                ),
                |ui| crate::keyboard_editor::edit(ui, &mut self.binding),
            );
            if (std::env::var("XDG_SESSION_TYPE").as_deref() == Ok("wayland")
                || std::env::var_os("WAYLAND_DISPLAY").is_some())
                && ui
                    .button(if self.keyboard_enabled {
                        "Disconnect desktop input"
                    } else {
                        "Enable desktop input"
                    })
                    .clicked()
            {
                let request = if self.keyboard_enabled {
                    streamlux_platform::keyboard::Request::Disable
                } else {
                    streamlux_platform::keyboard::Request::Enable
                };
                self.status = self
                    .keyboard
                    .submit(request, None)
                    .map(|_| "Desktop input request…".into())
                    .unwrap_or_else(|error| error);
            }
        } else if macro_runner::is_container(&self.binding.kind)
            || self.binding.kind == "key_gestures"
        {
            if let Some(path) = crate::macro_editor::edit(
                ui,
                &mut self.binding,
                &self.app_catalog,
                &self.workspace,
                &self.sdk.catalog,
            ) {
                let mut location = self.editor_location();
                location.path = path;
                if !self.binding.same_action_tree(&self.editor_binding()) {
                    self.status = "Apply the action tree before opening plugin settings".into();
                } else {
                    self.status = match self.sdk.open_inspector_at(&location) {
                        Ok(url) => match sdk_host::open_browser(&serde_json::json!({"url":url})) {
                            Ok(()) => "Property inspector opened in browser".into(),
                            Err(error) => {
                                self.sdk.close_inspector();
                                error
                            }
                        },
                        Err(error) => error,
                    };
                }
            }
            if self.sdk.inspector_open() && ui.button("Close inspector").clicked() {
                self.sdk.close_inspector();
            }
            if self.binding.kind == "key_gestures" {
                ui.horizontal(|ui| {
                    for (index, label) in ["Try press", "Try double press", "Try hold"]
                        .into_iter()
                        .enumerate()
                    {
                        if ui
                            .add_enabled(
                                self.editor_location()
                                    == self.workspace.binding_location(self.selected),
                                egui::Button::new(label).small(),
                            )
                            .clicked()
                        {
                            self.run_gesture_slot(self.selected, self.binding.clone(), index);
                        }
                    }
                });
            }
        }
        if SystemAction::from_kind(&self.binding.kind).is_some_and(SystemAction::requires_hold) {
            ui.label(
                "Hold the assigned physical key or dial for 1.6 seconds, then release to confirm.",
            );
        }
        if SystemAction::from_kind(&self.binding.kind).is_none()
            && !crate::keyboard_editor::supported(&self.binding.kind)
            && !matches!(
                self.binding.kind.as_str(),
                "plugin"
                    | "clock"
                    | "sequence"
                    | "sequence_switch"
                    | "random_action"
                    | "key_gestures"
                    | "audio_mixer"
                    | "audio_mixer_channel"
                    | "claude_rack"
                    | "claude_session_channel"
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
                    | "media_rack"
                    | "empty"
                    | "back"
                    | "next"
                    | "previous"
                    | "page_home"
                    | "page_history"
                    | "page"
                    | "switch_profile"
                    | "app"
                    | "close_app"
            )
        {
            ui.label(
                if matches!(
                    self.binding.kind.as_str(),
                    "ha_room" | "ha_room_channel" | "ha_room_toggle"
                ) {
                    "Room ID or name"
                } else if actions::is_ha(&self.binding.kind) {
                    "Entity ID"
                } else {
                    "Value"
                },
            );
            ui.text_edit_singleline(&mut self.binding.value);
        }
        self.edit_application(ui);
        self.plugin_editor(ui);
        self.edit_audio(ui);
        self.edit_ha(ui);
        self.edit_claude(ui);
        if actions::is_media(&self.binding.kind)
            || matches!(self.binding.kind.as_str(), "media_dial" | "media_rack")
        {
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
        if self.binding.kind == "media_dial" {
            let mut role = MediaRole::from_binding(&self.binding).unwrap_or(MediaRole::Track);
            let previous = role;
            ui.label("Encoder role");
            egui::ComboBox::from_id_salt("media-role")
                .selected_text(role.label())
                .show_ui(ui, |ui| {
                    for candidate in MediaRole::ALL {
                        ui.selectable_value(&mut role, candidate, candidate.label());
                    }
                });
            if role != previous {
                self.binding
                    .set_setting("media_dial_role", serde_json::json!(role.id()));
            }
            ui.label("The role supplies the press and both turn actions when no explicit turn is assigned.");
        }
        if matches!(self.binding.kind.as_str(), "media_dial" | "media_rack") {
            for (key, label) in [
                ("media_title", "Show track title"),
                ("media_artist", "Show artist"),
                ("media_scroll", "Scroll long track text"),
            ] {
                let mut enabled = self
                    .binding
                    .setting(key)
                    .and_then(serde_json::Value::as_bool)
                    != Some(false);
                if ui.checkbox(&mut enabled, label).changed() {
                    self.binding.set_setting(key, serde_json::json!(enabled));
                }
            }
        }
        if self.binding.kind == "page" {
            ui.label("Destination");
            let mut target = self.binding.value.clone();
            let name = self
                .workspace
                .pages()
                .iter()
                .find(|page| page["id"].as_str() == Some(target.as_str()))
                .and_then(|page| page["name"].as_str())
                .unwrap_or("Choose page");
            egui::ComboBox::from_id_salt("destination-page")
                .selected_text(name)
                .show_ui(ui, |ui| {
                    for page in self.workspace.pages() {
                        if let Some(id) = page["id"].as_str() {
                            ui.selectable_value(
                                &mut target,
                                id.to_string(),
                                page["name"].as_str().unwrap_or("Page"),
                            );
                        }
                    }
                });
            self.binding.value = target;
            if ui.button("Create new destination").clicked() {
                self.begin_create(CreateKind::LinkedPage);
            }
        }
        if self.binding.kind == "switch_profile" {
            ui.label("Destination profile");
            let mut target = self.binding.value.clone();
            let existing = target.clone();
            let name = self
                .workspace
                .profiles()
                .iter()
                .find(|profile| profile["id"].as_str() == Some(target.as_str()))
                .and_then(|profile| profile["name"].as_str())
                .unwrap_or("Choose profile");
            egui::ComboBox::from_id_salt("destination-profile")
                .selected_text(name)
                .show_ui(ui, |ui| {
                    for profile in self.workspace.profiles() {
                        if let Some(id) = profile["id"].as_str() {
                            ui.selectable_value(
                                &mut target,
                                id.to_string(),
                                profile["name"].as_str().unwrap_or("Profile"),
                            );
                        }
                    }
                });
            if existing != target {
                self.binding
                    .set_setting("target_page", serde_json::json!(""));
                self.binding
                    .set_setting("target_deck", serde_json::json!(""));
            }
            self.binding.value = target;
            if let Some(profile) = self
                .workspace
                .profiles()
                .iter()
                .find(|profile| profile["id"].as_str() == Some(self.binding.value.as_str()))
            {
                let mut target = self
                    .binding
                    .setting("target_page")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or_default()
                    .to_owned();
                let existing = target.clone();
                let pages = profile["pages"].as_array().expect("validated pages");
                let name = pages
                    .iter()
                    .find(|page| page["id"].as_str() == Some(target.as_str()))
                    .and_then(|page| page["name"].as_str())
                    .unwrap_or("Saved page");
                ui.label("Destination page");
                egui::ComboBox::from_id_salt("destination-profile-page")
                    .selected_text(name)
                    .show_ui(ui, |ui| {
                        ui.selectable_value(&mut target, String::new(), "Saved page");
                        for page in pages {
                            if let Some(id) = page["id"].as_str() {
                                ui.selectable_value(
                                    &mut target,
                                    id.to_string(),
                                    page["name"].as_str().unwrap_or("Page"),
                                );
                            }
                        }
                    });
                if target != existing {
                    self.binding
                        .set_setting("target_page", serde_json::json!(target));
                    self.binding
                        .set_setting("target_deck", serde_json::json!(""));
                }
            }
        }
        let user_title_enabled = self.binding.kind != "plugin"
            || self
                .sdk
                .catalog
                .find(&self.binding.value)
                .is_none_or(|(_, action)| {
                    action.definition["UserTitleEnabled"].as_bool() != Some(false)
                });
        if user_title_enabled && self.binding.kind != "empty" {
            ui.checkbox(&mut self.binding.show_title, "Show title");
            egui::CollapsingHeader::new("Title appearance").show(ui, |ui| {
                let mut style = self.binding.title_style();
                let previous = style.clone();
                crate::title_editor::edit(ui, &mut style);
                if style != previous {
                    self.binding.set_title_style(&style);
                }
            });
        } else if !user_title_enabled {
            ui.label("The plugin controls its title");
        }
        if self.binding.kind == "plugin"
            && self
                .sdk
                .catalog
                .find(&self.binding.value)
                .is_some_and(|(_, action)| action.states() == 2)
        {
            let mut initial = self.binding.plugin_state();
            egui::ComboBox::from_id_salt("plugin-initial-state")
                .selected_text(format!("Initial state {}", initial + 1))
                .show_ui(ui, |ui| {
                    for state in 0..2 {
                        ui.selectable_value(&mut initial, state, format!("State {}", state + 1));
                    }
                });
            if initial != self.binding.plugin_state() {
                self.binding.set_plugin_state(initial);
            }
            if user_title_enabled {
                let mut alternate = self.binding.plugin_alternate();
                let mut enabled = alternate.is_some();
                if ui
                    .checkbox(&mut enabled, format!("Customize state {}", 2 - initial))
                    .changed()
                {
                    alternate = enabled.then(streamlux_core::Appearance::default);
                    self.binding.set_plugin_alternate(alternate.clone());
                }
                if let Some(mut appearance) = alternate {
                    let before = appearance.clone();
                    ui.push_id("alternate-face", |ui| {
                        ui.add(
                            egui::TextEdit::singleline(&mut appearance.title)
                                .hint_text("Alternate title"),
                        );
                        ui.checkbox(&mut appearance.show_title, "Show alternate title");
                        crate::title_editor::edit(ui, &mut appearance.style);
                    });
                    if appearance != before {
                        self.binding.set_plugin_alternate(Some(appearance));
                    }
                }
            }
        }
    }
    fn edit_buttons(&mut self, ui: &mut egui::Ui) {
        if self.rack.is_some() {
            return;
        }
        self.share_menu(ui);
        ui.horizontal(|ui| {
            if ui.button("Apply binding").clicked() {
                if self.binding.kind == "plugin" {
                    let settings =
                        serde_json::from_str::<serde_json::Value>(&self.plugin_settings_text);
                    match settings {
                        Ok(settings) if settings.is_object() => {
                            self.binding.replace_settings(settings)
                        }
                        _ => {
                            self.status = "Plugin settings must be a JSON object".into();
                            return;
                        }
                    }
                }
                let result = if let Some(layer) = self.dial_edit_layer {
                    self.workspace
                        .assign_dial_layer(self.selected, layer, &self.binding)
                } else if self.selected == ControlAddress::Infobar {
                    self.workspace
                        .assign_infobar(&self.binding, self.infobar_pinned)
                } else if self.binding.kind == "audio_mixer_channel" {
                    self.workspace.assign_mixer_channel(
                        self.selected,
                        &self.binding,
                        self.mixer_draft.clone(),
                    )
                } else {
                    self.workspace.assign(self.selected, &self.binding)
                };
                match result {
                    Ok(()) => {
                        self.macros.cancel_key(self.selected);
                        self.sdk.release_gestures(Some(self.selected));
                        self.gestures.cancel_key(self.selected);
                        self.status = "Binding applied".into();
                        if self.selected == ControlAddress::Infobar {
                            self.refresh_selection();
                        } else {
                            self.sync_inline_controls();
                            self.send_frame();
                        }
                    }
                    Err(error) => self.status = error.to_string(),
                }
            }
            let hold_required = SystemAction::from_kind(&self.binding.kind)
                .is_some_and(SystemAction::requires_hold);
            if ui
                .add_enabled(
                    self.selected != ControlAddress::Infobar
                        && self.editor_location() == self.workspace.binding_location(self.selected)
                        && !hold_required
                        && self.binding.kind != "audio_mixer_channel",
                    egui::Button::new("Try action"),
                )
                .clicked()
            {
                let direction = match self.selected {
                    ControlAddress::Dial { direction, .. } => direction,
                    _ => DialDirection::Press,
                };
                if self.binding.kind == "plugin" {
                    if self.workspace.binding(self.selected).value != self.binding.value {
                        self.status = "Apply the plugin binding before trying it".into();
                    } else {
                        self.run_control(self.selected, 1);
                    }
                    return;
                }
                let binding = if self.binding.kind == "media_dial" {
                    MediaRole::from_binding(&self.binding)
                        .unwrap_or(MediaRole::Track)
                        .binding(&self.binding, direction, false)
                } else {
                    self.binding.clone()
                };
                self.run_binding(binding, direction, 1);
            }
        });
    }
}
impl Drop for Editor {
    fn drop(&mut self) {
        self.flush_dial_selection();
    }
}
impl Editor {
    fn tick(&mut self, ctx: &egui::Context) {
        if let Some(deadline) = self.dial_save_at {
            if Instant::now() >= deadline {
                self.flush_dial_selection();
            } else {
                ctx.request_repaint_after(deadline.saturating_duration_since(Instant::now()));
            }
        }
        let previous_mode = self.controls_only;
        if let Some(visible) = self.poll_desktop_launches() {
            ctx.send_viewport_cmd(egui::ViewportCommand::Visible(visible));
            if visible {
                ctx.send_viewport_cmd(egui::ViewportCommand::Focus);
            }
        }
        if previous_mode != self.controls_only {
            self.resize_view(ctx);
        }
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
                    self.sync_inline_controls();
                    self.send_frame();
                }
                runtime::Event::Input(event) => self.process_input(event),
                runtime::Event::Failed(error) => {
                    self.cancel_macros();
                    self.ready = false;
                    self.runtime = None;
                    self.rack = None;
                    if self.workspace.clear_bundled_profiles() {
                        self.refresh_selection();
                    }
                    self.sync_mixer_owner();
                    self.media_scrubs.clear();
                    self.held_gesture.clear();
                    self.held_power.clear();
                    self.status = error;
                }
            }
        }
        self.sync_sdk();
        self.poll_sdk(ctx);
        self.sync_mixer_owner();
        while let Ok(message) = self.status_rx.try_recv() {
            self.status = message;
        }
        for event in self.keyboard.events() {
            self.keyboard_enabled = event.enabled;
            if !event.status.is_empty() {
                self.status = event.status;
            }
        }
        self.poll_applications();
        let layout = self.active_layout();
        let watch_apps = matches!(self.binding.kind.as_str(), "app" | "close_app")
            || (0..layout.rows).any(|row| {
                (0..layout.columns).any(|column| {
                    matches!(
                        self.effective_binding(ControlAddress::Key { column, row })
                            .kind
                            .as_str(),
                        "app" | "close_app"
                    )
                })
            })
            || (0..layout.dials).any(|index| {
                matches!(
                    self.effective_binding(ControlAddress::Dial {
                        index,
                        direction: DialDirection::Press
                    })
                    .kind
                    .as_str(),
                    "app" | "close_app"
                )
            });
        self.applications
            .watch(watch_apps || self.sdk.watches_applications());
        let mut system_changed = false;
        for event in self.system.events() {
            system_changed |= self.awake != event.awake;
            self.awake = event.awake;
            self.status = event.status;
        }
        if system_changed {
            self.send_frame();
        }
        let now = Instant::now();
        if !self.held_power.is_empty() && now >= self.power_animation_at {
            self.power_animation_at = now + Duration::from_millis(80);
            if self.held_power.iter().any(|hold| hold.percent(now) == 100) {
                self.status = "Release the held control to confirm".into();
            }
            self.send_frame();
        }
        let mut media_changed = false;
        let media_events: Vec<_> = self.media.events().collect();
        for event in media_events {
            match event {
                media_worker::Event::Inventory(players) if self.media_players != players => {
                    self.media_players = players;
                    self.media_received = Instant::now();
                    self.sync_media_tracks(self.media_received);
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
                    if let Some(Rack::Mixer(mixer)) = &mut self.rack {
                        mixer.update(self.audio_inventory.as_ref());
                    }
                    if let Some(group) = &mut self.inline_mixer {
                        group.mixer.update(self.audio_inventory.as_ref());
                    }
                    audio_changed = true;
                }
                audio_worker::Event::Inventory(_) => {}
                audio_worker::Event::Solo(target) => {
                    self.solo_target = target;
                    audio_changed = true;
                }
                audio_worker::Event::Status(status) => self.status = status,
            }
        }
        let mut ha_changed = false;
        let events: Vec<_> = self.ha.events().collect();
        for event in events {
            match event {
                ha_worker::Event::Inventory(inventory) if self.ha_inventory != inventory => {
                    self.ha_inventory = inventory;
                    ha_changed = true;
                }
                ha_worker::Event::Inventory(_) => {}
                ha_worker::Event::Status(status) => self.status = status,
                ha_worker::Event::Configured(result) => {
                    self.ha_saving = false;
                    self.ha_settings_result = match result {
                        Ok(()) => {
                            self.ha_draft = self.ha_draft.validate().unwrap_or_default();
                            self.pending_room = None;
                            self.inline_room = None;
                            self.media_scrubs.clear();
                            self.held_gesture.clear();
                            self.held_power.clear();
                            self.sync_inline_controls();
                            if matches!(self.rack, Some(Rack::HomeRoom(_))) {
                                self.rack = None;
                                ha_changed = true;
                            }
                            "Home Assistant settings saved".into()
                        }
                        Err(error) => error,
                    };
                }
                ha_worker::Event::RoomOpened(id, result)
                    if self
                        .pending_room
                        .as_ref()
                        .is_some_and(|(pending, _, context)| {
                            *pending == id && *context == self.deck_context()
                        }) =>
                {
                    let (_, inline, _) = self.pending_room.take().unwrap();
                    match result {
                        Ok(room) => {
                            self.status = format!("Opened {}", room.name);
                            self.media_scrubs.clear();
                            self.held_gesture.clear();
                            self.held_power.clear();
                            if inline {
                                if let Some(group) = &mut self.inline_room {
                                    group.show(room);
                                    ha_changed = true;
                                }
                            } else {
                                self.rack = Some(Rack::HomeRoom(RoomRack::new(room)));
                                ha_changed = true;
                            }
                        }
                        Err(error) => self.status = error,
                    }
                }
                ha_worker::Event::RoomOpened(_, _) => {}
            }
        }
        let mut claude_changed = false;
        for event in self.claude.events() {
            match event {
                claude_worker::Event::Inventory(inventory) => {
                    self.claude_ticker
                        .update(&inventory.sessions, Instant::now());
                    self.claude_inventory = inventory;
                    claude_changed = true;
                }
                claude_worker::Event::Status(status) => self.status = status,
            }
        }
        if Instant::now() >= self.claude_watch_at {
            self.claude.watch(self.watch_claude());
            self.claude_watch_at = Instant::now() + Duration::from_secs(1);
        }
        if claude_changed {
            self.send_frame();
        }
        if ha_changed {
            self.send_frame();
        }
        if audio_changed {
            self.send_frame();
        }
        let art_changed = self.refresh_media_artwork(ctx);
        if media_changed || art_changed {
            self.send_frame();
        }
        self.animate_media(ctx);
        self.animate_claude_strip();
        self.animate_clocks();
        self.poll_macros(ctx);
        ctx.request_repaint_after(Duration::from_millis(250));
        if self.runtime.is_some() {
            ctx.request_repaint_after(Duration::from_millis(40));
        }
    }
    fn resize_view(&self, ctx: &egui::Context) {
        ctx.send_viewport_cmd(egui::ViewportCommand::MinInnerSize(if self.controls_only {
            egui::vec2(400., 350.)
        } else {
            egui::vec2(900., 620.)
        }));
        ctx.send_viewport_cmd(egui::ViewportCommand::InnerSize(if self.controls_only {
            egui::vec2(720., 600.)
        } else {
            egui::vec2(1240., 790.)
        }));
    }
    fn panel_ui(&mut self, ui: &mut egui::Ui) {
        egui::Panel::top("panel-toolbar").show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.strong(self.workspace.profile_name());
                ui.label(self.workspace.page_name());
                if ui.button("‹").clicked()
                    && self
                        .workspace
                        .navigate("previous", "")
                        .is_ok_and(|changed| changed)
                {
                    self.refresh_selection();
                }
                if ui.button("›").clicked()
                    && self
                        .workspace
                        .navigate("next", "")
                        .is_ok_and(|changed| changed)
                {
                    self.refresh_selection();
                }
                if ui.button("Edit profile").clicked() {
                    self.controls_only = false;
                    self.close_rack();
                    self.resize_view(ui.ctx());
                }
                if ui.button("Hide").clicked() {
                    self.window_visible = false;
                    ui.ctx()
                        .send_viewport_cmd(egui::ViewportCommand::Visible(false));
                }
            });
        });
        egui::Panel::bottom("panel-status").show(ui, |ui| {
            ui.label(&self.status);
        });
        egui::CentralPanel::default().show(ui, |ui| {
            egui::ScrollArea::vertical().show(ui, |ui| self.controls(ui));
        });
    }
}
impl eframe::App for Editor {
    fn logic(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.tick(ctx);
    }
    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
        if self.controls_only {
            self.panel_ui(ui);
            return;
        }
        let surface = egui::Frame::new()
            .fill(Color32::from_rgb(28, 30, 31))
            .inner_margin(12);
        egui::Panel::top("toolbar")
            .resizable(false)
            .frame(surface)
            .show(ui, |ui| {
                ui.horizontal(|ui| {
                    ui.heading(RichText::new("Streamlux").size(25.0));
                    if ui
                        .button(env!("CARGO_PKG_VERSION"))
                        .on_hover_text("Check for updates")
                        .clicked()
                    {
                        self.updates.open = true;
                    }
                    ui.separator();
                    if ui.button("Undo").clicked() {
                        self.cancel_macros();
                        match self.workspace.move_history(true) {
                            Ok(true) => self.refresh_selection(),
                            Ok(false) => {}
                            Err(error) => self.status = error.to_string(),
                        }
                    }
                    if ui.button("Redo").clicked() {
                        self.cancel_macros();
                        match self.workspace.move_history(false) {
                            Ok(true) => self.refresh_selection(),
                            Ok(false) => {}
                            Err(error) => self.status = error.to_string(),
                        }
                    }
                    if ui.button("Import profile").clicked() {
                        self.import_open = true;
                    }
                    if self.macros.active() && ui.button("Stop sequences").clicked() {
                        self.cancel_macros();
                        self.status = "Sequences canceled".into();
                        self.send_frame();
                    }
                    if ui.button("Backups & sharing").clicked() {
                        self.transfer_open = true;
                    }
                    if ui.button("Plugins").clicked() {
                        self.plugins_open = true;
                    }
                    if ui.button("Home Assistant").clicked() {
                        self.ha_settings_open = true;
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
                        self.flush_dial_selection();
                        match Workspace::open(PathBuf::from(&self.path_edit)) {
                            Ok(workspace) => {
                                if let Err(error) = self.bind_desktop_workspace(workspace.path()) {
                                    self.status = error;
                                    return;
                                }
                                self.cancel_macros();
                                self.sdk.cancel_updates();
                                self.workspace = workspace;
                                self.action_clip = None;
                                self.share_dialog = None;
                                self.sdk = SdkHost::new(
                                    self.workspace
                                        .path()
                                        .parent()
                                        .unwrap_or(std::path::Path::new("."))
                                        .join("plugins"),
                                );
                                self.plugin_preview_images.clear();
                                self.rack = None;
                                self.set_ha_workspace();
                                self.inline_claude = None;
                                self.sync_inline_controls();
                                self.select(ControlAddress::Key { column: 0, row: 0 });
                                self.status = "Workspace loaded".into();
                                self.send_frame();
                            }
                            Err(error) => self.status = error.to_string(),
                        }
                    }
                });
            });
        self.updates.show(ui.ctx());
        self.ha_settings(ui.ctx());
        self.plugin_manager(ui.ctx());
        self.create_dialog(ui.ctx());
        let mut import_open = self.import_open;
        let mut imported = false;
        egui::Window::new("Import profile")
            .open(&mut import_open)
            .collapsible(false)
            .resizable(false)
            .show(ui.ctx(), |ui| {
                ui.label("Stream Deck archive, original .iic layout, StreamController pages, or Streamlux profile bundle");
                ui.add(egui::TextEdit::singleline(&mut self.import_path).desired_width(420.0));
                if ui.button("Import profile").clicked() {
                    match streamlux_core::import_profile(
                        &mut self.workspace,
                        std::path::Path::new(&self.import_path),
                    ) {
                        Ok(()) => {
                            self.cancel_macros();
                            self.select(ControlAddress::Key { column: 0, row: 0 });
                            self.rack = None;
                            self.refresh_selection();
                            self.status = "Profile imported. Save workspace to keep it.".into();
                            imported = true;
                        }
                        Err(error) => self.status = error.to_string(),
                    }
                }
            });
        self.import_open = import_open && !imported;
        let mut transfer_open = self.transfer_open;
        let mut transfer_done = false;
        egui::Window::new("Backups & sharing")
            .open(&mut transfer_open)
            .collapsible(false)
            .resizable(false)
            .show(ui.ctx(),|ui| {
                ui.label("Backup or profile archive path");
                ui.add(egui::TextEdit::singleline(&mut self.transfer_path).desired_width(420.0));
                ui.checkbox(&mut self.transfer_history,"Include workspace edit history");
                ui.horizontal(|ui| {
                    if ui.button("Back up workspace").clicked(){
                        match streamlux_core::export_backup(&self.workspace,std::path::Path::new(&self.transfer_path),self.transfer_history){
                            Ok(())=>{self.status="Workspace backup saved".into();transfer_done=true;}
                            Err(error)=>self.status=error.to_string(),
                        }
                    }
                    if ui.button("Share active profile").clicked(){
                        match streamlux_core::export_profile_bundle(&self.workspace,std::path::Path::new(&self.transfer_path)){
                            Ok(())=>{self.status="Profile bundle saved".into();transfer_done=true;}
                            Err(error)=>self.status=error.to_string(),
                        }
                    }
                });
                if ui.button("Review Windows Stream Deck export…").clicked(){
                    match streamlux_core::prepare_elgato_export(&self.workspace,&crate::export_plugin_catalog(&self.sdk.catalog)){
                        Ok(export)=>self.elgato_export=Some(export),
                        Err(error)=>self.status=error.to_string(),
                    }
                }
                let mut clear_export=false;
                if let Some(export)=&self.elgato_export {
                    ui.label(format!("Target device: {}",export.model));
                    if export.omissions.is_empty(){ui.label("All configured controls have an export representation.");}
                    else {
                        ui.label(format!("{} controls or assignments require review",export.omissions.len()));
                        egui::ScrollArea::vertical().max_height(180.0).show(ui,|ui|{for omission in &export.omissions{ui.label(omission);}});
                    }
                    ui.horizontal(|ui|{
                        if ui.button("Cancel export").clicked(){clear_export=true;}
                        if ui.button(if export.omissions.is_empty(){"Save .streamDeckProfile"}else{"Save compatible controls only"}).clicked(){
                            match export.save(&self.workspace,std::path::Path::new(&self.transfer_path),true){
                                Ok(())=>{self.status=format!("Stream Deck profile exported ({} omissions)",export.omissions.len());clear_export=true;transfer_done=true;}
                                Err(error)=>self.status=error.to_string(),
                            }
                        }
                    });
                }
                if clear_export{self.elgato_export=None;}
                ui.separator();
                if ui.button("Restore workspace backup…").clicked(){self.restore_pending=true;}
                if self.restore_pending {
                    ui.label("Replace the current workspace with this archive? A recovery archive will be saved first.");
                    ui.horizontal(|ui| {
                        if ui.button("Cancel").clicked(){self.restore_pending=false;}
                        if ui.button("Restore workspace").clicked(){
                            match streamlux_core::restore_backup(&mut self.workspace,std::path::Path::new(&self.transfer_path)){
                                Ok(report)=>{
                                    self.cancel_macros();
                                    self.rack=None;
                                    self.select(ControlAddress::Key{column:0,row:0});
                                    self.refresh_selection();
                                    self.status=format!("Workspace restored. Save to apply. Recovery: {}{}",report.recovery.display(),if report.history_included {""}else{" (edit history omitted)"});
                                    transfer_done=true;
                                    self.restore_pending=false;
                                }
                                Err(error)=>self.status=error.to_string(),
                            }
                        }
                    });
                }
            });
        self.share_window(ui.ctx());
        self.transfer_open = transfer_open && !transfer_done;
        if !self.transfer_open {
            self.elgato_export = None;
            self.restore_pending = false;
        }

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
                        ui.horizontal(|ui| {
                            ui.heading("Profiles");
                            if ui.small_button("+").on_hover_text("New profile").clicked() {
                                self.begin_create(CreateKind::Profile);
                            }
                        });
                        if let Some(plugin) =
                            self.workspace.active_bundled_plugin().map(str::to_owned)
                        {
                            ui.label("Bundled plugin profile");
                            if ui.button("Return to previous profile").clicked() {
                                self.workspace.return_from_bundled_profile(&plugin);
                                self.rack = None;
                                self.refresh_selection();
                            }
                        } else {
                            let mut model = self.workspace.layout().name;
                            let before = model.clone();
                            ui.label("Deck model");
                            egui::ComboBox::from_id_salt("profile-deck-model")
                                .selected_text(&model)
                                .width(ui.available_width())
                                .show_ui(ui, |ui| {
                                    for name in Workspace::PREVIEW_MODELS {
                                        ui.selectable_value(&mut model, (*name).into(), *name);
                                    }
                                });
                            if model != before {
                                match self.workspace.set_preview_model(&model) {
                                    Ok(()) => self.refresh_selection(),
                                    Err(error) => self.status = error.to_string(),
                                }
                            }
                        }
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
                                self.rack = None;
                                self.workspace.select_profile(index);
                                self.refresh_selection();
                            }
                        }
                        ui.add_space(12.0);
                        ui.separator();
                        ui.horizontal(|ui| {
                            ui.heading("Pages");
                            if ui.small_button("+").on_hover_text("New page").clicked() {
                                self.begin_create(CreateKind::Page);
                            }
                        });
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
                                self.rack = None;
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

#[cfg(test)]
mod preview_caption_tests {
    use super::preview_caption;
    #[test]
    fn live_feedback_keeps_key_preview_captions_bounded() {
        let caption = preview_caption(
            "Release work\nWaiting\nWhich branch should have the release build and the changes to the deployment notes?",
            98.0,
        );
        assert_eq!(caption.lines().count(), 3);
        assert!(caption.ends_with('…'));
        assert!(caption.lines().all(|line| line.chars().count() <= 14));
        assert_eq!(
            preview_caption("5.3k out\n40k input\n1 waiting", 98.0),
            "5.3k out\n40k input\n1 waiting"
        );
    }
}

#[cfg(test)]
mod macro_integration_tests {
    use super::*;
    use serde_json::json;
    use std::{fs, thread};

    #[test]
    #[ignore = "requires Node.js 22+ and an isolated desktop session"]
    fn private_sdk_stacked_dials_route_explicit_turns_and_wheel_keypads() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("workspace.json");
        let plugin = temp.path().join("plugins/dev.streamlux.stacked.sdPlugin");
        fs::create_dir_all(&plugin).unwrap();
        let encoder = "dev.streamlux.stacked.encoder";
        let keypad = "dev.streamlux.stacked.keypad";
        fs::write(plugin.join("manifest.json"),json!({"UUID":"dev.streamlux.stacked","Name":"Stacked fixture","Version":"1.0","CodePath":"plugin.mjs","Actions":[{"UUID":encoder,"Name":"Encoder","Controllers":["Encoder"]},{"UUID":keypad,"Name":"Keypad","Controllers":["Keypad","Encoder"]}]}).to_string()).unwrap();
        fs::write(plugin.join("plugin.mjs"),r#"
import {appendFileSync} from 'node:fs';
const arg=key=>process.argv[process.argv.indexOf(key)+1];
const socket=new WebSocket('ws://127.0.0.1:'+arg('-port'));
socket.addEventListener('open',()=>socket.send(JSON.stringify({event:arg('-registerEvent'),uuid:arg('-pluginUUID')})));
socket.addEventListener('message',ev=>appendFileSync(new URL('events.jsonl',import.meta.url),ev.data+'\n'));
"#).unwrap();
        let bind =
            |action, label| json!({"kind":"plugin","value":action,"settings":{"layer":label}});
        fs::write(&path,json!({"version":1,"profile_id":"p","brightness":70,"profiles":[{"id":"p","name":"SDK stacks","page_id":"home","preview_model":"Stream Deck +","pages":[{"id":"home","name":"Home","keys":{},"dials":{},"dial_stacks":{"0":{"selected":0,"layers":[{"press":bind(encoder,"A"),"cw":bind(keypad,"turn")},{"press":bind(encoder,"B")}]},"1":{"selected":0,"wheel":true,"layers":[{"press":bind(keypad,"wheel A")},{"press":bind(keypad,"wheel B")}]}}}]}]}).to_string()).unwrap();
        let mut editor = Editor::new(path, true).unwrap();
        let ctx = egui::Context::default();
        let events = || {
            fs::read_to_string(plugin.join("events.jsonl"))
                .unwrap_or_default()
                .lines()
                .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap())
                .collect::<Vec<_>>()
        };
        let pump = |editor: &mut Editor, wanted: &dyn Fn(&[serde_json::Value]) -> bool| {
            let deadline = Instant::now() + Duration::from_secs(8);
            while Instant::now() < deadline {
                editor.sync_sdk();
                editor.poll_sdk(&ctx);
                if wanted(&events()) {
                    return;
                }
                std::thread::sleep(Duration::from_millis(20));
            }
            panic!("Missing event: {:?}", events());
        };
        let address = |index, direction| ControlAddress::Dial { index, direction };
        pump(&mut editor, &|events| {
            events.iter().filter(|e| e["event"] == "willAppear").count() >= 3
        });
        let first = events();
        let context = |label: &str| {
            first
                .iter()
                .find(|e| e["event"] == "willAppear" && e["payload"]["settings"]["layer"] == label)
                .unwrap()["context"]
                .clone()
        };
        let encoder_a = context("A");
        let turn = context("turn");
        assert_eq!(
            first
                .iter()
                .find(|e| e["context"] == context("wheel A"))
                .unwrap()["payload"]["controller"],
            "Keypad"
        );
        editor.run_control(address(0, DialDirection::Clockwise), 3);
        editor.run_control(address(0, DialDirection::Counterclockwise), 2);
        pump(&mut editor, &|events| {
            events
                .iter()
                .filter(|e| e["context"] == turn && e["event"] == "keyUp")
                .count()
                == 3
                && events.iter().any(|e| {
                    e["context"] == encoder_a
                        && e["event"] == "dialRotate"
                        && e["payload"]["ticks"] == -2
                })
        });
        assert!(!events().iter().any(|e| e["context"] == encoder_a
            && e["event"] == "dialRotate"
            && e["payload"]["ticks"] == 3));
        editor.press_event(address(0, DialDirection::Press), true);
        editor.press_event(address(0, DialDirection::Press), false);
        editor.run_control(address(1, DialDirection::Clockwise), 1);
        pump(&mut editor, &|events| {
            events
                .iter()
                .any(|e| e["context"] == encoder_a && e["event"] == "willDisappear")
                && events
                    .iter()
                    .any(|e| e["event"] == "willAppear" && e["payload"]["settings"]["layer"] == "B")
                && events.iter().any(|e| {
                    e["event"] == "willAppear" && e["payload"]["settings"]["layer"] == "wheel B"
                })
        });
        editor.press_event(address(1, DialDirection::Press), true);
        editor.press_event(address(1, DialDirection::Press), false);
        pump(&mut editor, &|events| {
            events
                .iter()
                .any(|e| e["event"] == "keyUp" && e["payload"]["settings"]["layer"] == "wheel B")
        });
        assert!(!events().iter().any(|e| {
            e["event"] == "dialRotate"
                && e["payload"]["settings"]["layer"]
                    .as_str()
                    .is_some_and(|layer| layer.starts_with("wheel"))
        }));
    }

    #[test]
    #[ignore = "requires isolated desktop session and no connected hardware"]
    fn private_virtual_editor_dial_stacks_wheels_and_routed_sets() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("workspace.json");
        let data = json!({"version":1,"profile_id":"p","brightness":70,"profiles":[{"id":"p","name":"Dial fixture","page_id":"home","preview_model":"Stream Deck +","pages":[{"id":"home","name":"Home","keys":{},"dials":{},"dial_stacks":{
            "0":{"selected":0,"layers":[{"press":{"kind":"set_brightness","value":"25"}},{"press":{"kind":"set_brightness","value":"50"},"cw":{"kind":"brightness","value":"5"}}]},
            "1":{"selected":0,"wheel":true,"inverted":true,"layers":[{"press":{"kind":"set_brightness","value":"20"}},{"press":{"kind":"set_brightness","value":"80"}}]},
            "2":{"selected":0,"routed":true,"layers":[{"press":{"kind":"set_brightness","value":"30"}},{"press":{"kind":"set_brightness","value":"60"}}]}
        }}]}]});
        fs::write(&path, data.to_string()).unwrap();
        let mut editor = Editor::new(path.clone(), true).unwrap();
        let press = |index| ControlAddress::Dial {
            index,
            direction: DialDirection::Press,
        };
        let cw = |index| ControlAddress::Dial {
            index,
            direction: DialDirection::Clockwise,
        };
        let ccw = |index| ControlAddress::Dial {
            index,
            direction: DialDirection::Counterclockwise,
        };
        editor.select(press(0));
        assert_eq!(editor.binding.value, "25");
        editor.press_event(press(0), true);
        editor.press_event(press(0), false);
        assert_eq!(editor.workspace.dial_stack(0).unwrap().selected, 1);
        assert_eq!(editor.binding.value, "25"); // Editor still targets the first layer.
        assert_eq!(editor.workspace.brightness(), 70);
        editor.run_control(press(0), 1); // Touch executes the active layer's action.
        assert_eq!(editor.workspace.brightness(), 50);
        editor.run_control(cw(0), 2);
        assert_eq!(editor.workspace.brightness(), 60);
        editor.run_control(ccw(0), 1);
        assert_eq!(editor.workspace.brightness(), 55);
        editor.run_control(cw(1), 1);
        assert_eq!(editor.workspace.dial_stack(1).unwrap().selected, 1);
        editor.press_event(press(1), true);
        editor.press_event(press(1), false);
        assert_eq!(editor.workspace.brightness(), 80);
        editor.press_event(press(2), true);
        editor.press_event(press(2), false);
        assert_eq!(editor.workspace.brightness(), 30);
        editor.press_event(press(2), true);
        editor.routed_presses.get_mut(&2).unwrap().1 = Instant::now() - Duration::from_secs(4);
        editor.press_event(press(2), false);
        assert_eq!(editor.workspace.dial_stack(2).unwrap().selected, 1);
        assert_eq!(editor.workspace.brightness(), 30);
        editor.press_event(press(2), true);
        editor.press_event(press(2), false);
        assert_eq!(editor.workspace.brightness(), 60);
        let image = editor.render_dial_cell(
            0,
            streamlux_protocol::PixelSize::new(200, 100),
            &temp.path().join("images"),
            false,
        );
        assert_eq!(image.dimensions(), (200, 100));
        let wheel = editor.render_dial_cell(
            1,
            streamlux_protocol::PixelSize::new(200, 100),
            &temp.path().join("images"),
            false,
        );
        assert_ne!(wheel, image);
        editor.workspace.save().unwrap();
        let loaded = Workspace::open(path).unwrap();
        assert_eq!(loaded.dial_stack(0).unwrap().selected, 1);
        assert_eq!(loaded.dial_stack(1).unwrap().selected, 1);
        assert_eq!(loaded.dial_stack(2).unwrap().selected, 1);
    }

    #[test]
    #[ignore = "requires isolated desktop session and no connected hardware"]
    fn private_virtual_editor_executes_sequences_and_cancels_failed_steps() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("workspace.json");
        let data = json!({"version":1,"profile_id":"p","brightness":70,"undo":[],"redo":[],"profiles":[{"id":"p","name":"Fixture","page_id":"home","pages":[{"id":"home","name":"Home","keys":{"0,0":{"kind":"sequence_switch","settings":{"sequence_next":0},"steps":[{"kind":"sequence","steps":[{"kind":"delay","value":"50"},{"kind":"command","value":"/bin/sleep 0.05"},{"kind":"set_brightness","value":"35"}]},{"kind":"sequence","steps":[{"kind":"set_brightness","value":"85"}]}]},"1,0":{"kind":"sequence","steps":[{"kind":"ha_toggle","value":"light.fixture"},{"kind":"set_brightness","value":"10"}]},"2,0":{"kind":"key_gestures","steps":[{"kind":"set_brightness","value":"45"},{"kind":"set_brightness","value":"55"},{"kind":"set_brightness","value":"65"}]},"3,0":{"kind":"sequence","steps":[{"kind":"command","value":"/bin/false"},{"kind":"set_brightness","value":"5"}]}},"dials":{}}]}]});
        fs::write(&path, serde_json::to_vec(&data).unwrap()).unwrap();
        let mut editor = Editor::new(path.clone(), true).unwrap();
        let ctx = egui::Context::default();
        let key = |column| ControlAddress::Key { column, row: 0 };
        let finish = |editor: &mut Editor| {
            let deadline = Instant::now() + Duration::from_secs(5);
            while editor.macros.active() && Instant::now() < deadline {
                editor.poll_macros(&ctx);
                thread::sleep(Duration::from_millis(10));
            }
            assert!(!editor.macros.active(), "{}", editor.status);
        };
        editor.run_control(key(0), 1);
        editor.poll_macros(&ctx);
        assert_eq!(editor.workspace.brightness(), 70);
        finish(&mut editor);
        assert_eq!(editor.workspace.brightness(), 35);
        assert_eq!(
            Workspace::open(path.clone())
                .unwrap()
                .binding(key(0))
                .setting("sequence_next"),
            Some(&json!(1))
        );
        editor.run_control(key(0), 1);
        finish(&mut editor);
        assert_eq!(editor.workspace.brightness(), 85);
        editor.run_control(key(1), 1);
        finish(&mut editor);
        assert_eq!(editor.workspace.brightness(), 85);
        assert!(editor.status.contains("disconnected"), "{}", editor.status);
        editor.run_control(key(3), 1);
        finish(&mut editor);
        assert_eq!(editor.workspace.brightness(), 85);
        assert!(editor.status.contains("stopped at step 1"));
        editor.press_event(key(2), true);
        editor.press_event(key(2), false);
        editor.press_event(key(2), true);
        editor.press_event(key(2), false);
        assert_eq!(editor.workspace.brightness(), 55);
        editor.press_event(key(2), true);
        thread::sleep(Duration::from_millis(560));
        editor.poll_macros(&ctx);
        assert_eq!(editor.workspace.brightness(), 65);
        editor.press_event(key(2), false);
        assert_eq!(editor.workspace.brightness(), 65);
    }
    #[test]
    #[ignore = "requires Node.js 22+ and an isolated desktop session"]
    fn private_virtual_editor_nested_sdk_contexts() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("workspace.json");
        let plugin = temp.path().join("plugins/dev.streamlux.nested.sdPlugin");
        fs::create_dir_all(&plugin).unwrap();
        let action = "dev.streamlux.nested.key";
        let denied = "dev.streamlux.nested.denied";
        fs::write(plugin.join("manifest.json"), json!({
            "UUID":"dev.streamlux.nested","CodePath":"plugin.mjs","Nodejs":{"Version":"22"},
            "Actions":[{"UUID":action,"Name":"Nested","States":[{},{}]},
                {"UUID":denied,"Name":"Denied","SupportedInMultiActions":false,"SupportedInKeyLogicActions":false}]
        }).to_string()).unwrap();
        fs::write(plugin.join("plugin.mjs"), r#"
import {appendFileSync} from 'node:fs';
const arg = key => process.argv[process.argv.indexOf(key)+1];
const socket = new WebSocket('ws://127.0.0.1:'+arg('-port'));
const send = body => socket.send(JSON.stringify(body));
socket.addEventListener('open',()=>send({event:arg('-registerEvent'),uuid:arg('-pluginUUID')}));
socket.addEventListener('message',ev=>{
  const body=JSON.parse(ev.data);
  appendFileSync(new URL('events.jsonl',import.meta.url),JSON.stringify(body)+'\n');
  if (body.event==='keyDown') {
    send({event:'setSettings',context:body.context,payload:{...body.payload.settings,pressed:true}});
  }
});
"#).unwrap();
        let step = |name| json!({"kind":"plugin","value":action,"settings":{"name":name}});
        let mut second = step("after");
        second["multi_state"] = json!(1);
        let data = json!({"version":1,"profile_id":"p","brightness":70,"undo":[],"redo":[],
        "profiles":[{"id":"p","name":"Fixture","page_id":"home","pages":[
            {"id":"home","name":"Home","keys":{
                "0,0":{"kind":"sequence_switch","settings":{"sequence_next":0},"steps":[
                    {"kind":"sequence","steps":[step("before"),{"kind":"page","value":"other"},second]},
                    {"kind":"sequence","steps":[step("alternate")]}]},
                "1,0":{"kind":"key_gestures","steps":[step("press"),step("double"),step("hold")]},
                "2,0":{"kind":"sequence","steps":[{"kind":"plugin","value":denied}]},
                "3,0":{"kind":"key_gestures","steps":[{"kind":"plugin","value":denied}]}
            },"dials":{}},
            {"id":"other","name":"Other","keys":{},"dials":{}}
        ]}]});
        fs::write(&path, data.to_string()).unwrap();
        let mut editor = Editor::new(path.clone(), true).unwrap();
        let ctx = egui::Context::default();
        let key = |column| ControlAddress::Key { column, row: 0 };
        let read = || {
            fs::read_to_string(plugin.join("events.jsonl"))
                .unwrap_or_default()
                .lines()
                .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap())
                .collect::<Vec<_>>()
        };
        let pump = |editor: &mut Editor, condition: &dyn Fn(&Editor) -> bool| {
            let deadline = Instant::now() + Duration::from_secs(10);
            while Instant::now() < deadline {
                editor.poll_sdk(&ctx);
                editor.poll_macros(&ctx);
                if condition(editor) {
                    return;
                }
                thread::sleep(Duration::from_millis(10));
            }
            panic!("fixture timed out: {} {:?}", editor.status, read());
        };
        editor.sync_sdk();
        pump(&mut editor, &|_| {
            read().iter().filter(|e| e["event"] == "willAppear").count() == 6
        });
        let appearances = read()
            .into_iter()
            .filter(|e| e["event"] == "willAppear")
            .collect::<Vec<_>>();
        assert!(appearances.iter().all(|e| e["action"] == action));
        let contexts: BTreeSet<_> = appearances
            .iter()
            .map(|e| e["context"].as_str().unwrap())
            .collect();
        assert_eq!(contexts.len(), 6);
        editor.press_event(key(1), true);
        editor.press_event(key(1), false);
        editor.press_event(key(1), true);
        editor.press_event(key(1), false);
        pump(&mut editor, &|_| {
            read()
                .iter()
                .any(|e| e["event"] == "keyUp" && e["payload"]["settings"]["name"] == "double")
        });
        editor.press_event(key(1), true);
        thread::sleep(Duration::from_millis(560));
        pump(&mut editor, &|_| {
            read()
                .iter()
                .any(|e| e["event"] == "keyDown" && e["payload"]["settings"]["name"] == "hold")
        });
        assert!(
            !read()
                .iter()
                .any(|e| e["event"] == "keyUp" && e["payload"]["settings"]["name"] == "hold")
        );
        editor.press_event(key(1), false);
        pump(&mut editor, &|_| {
            read()
                .iter()
                .any(|e| e["event"] == "keyUp" && e["payload"]["settings"]["name"] == "hold")
        });
        editor.run_control(key(2), 1);
        pump(&mut editor, &|editor| !editor.macros.active());
        assert!(editor.status.contains("unsupported"));
        let origin = editor.workspace.binding_location(key(0));
        editor.run_control(key(0), 1);
        pump(&mut editor, &|editor| {
            !editor.macros.active()
                && editor
                    .workspace
                    .binding_at(&origin.child(0).child(2))
                    .unwrap()
                    .setting("pressed")
                    == Some(&json!(true))
        });
        assert_eq!(editor.workspace.page_name(), "Other");
        assert_eq!(
            editor
                .workspace
                .binding_at(&origin)
                .unwrap()
                .setting("sequence_next"),
            Some(&json!(1))
        );
        assert_eq!(
            editor
                .workspace
                .binding_at(&origin.child(0).child(0))
                .unwrap()
                .setting("pressed"),
            Some(&json!(true))
        );
        let events = read();
        for name in ["before", "after"] {
            let down = events
                .iter()
                .find(|e| e["event"] == "keyDown" && e["payload"]["settings"]["name"] == name)
                .unwrap();
            let up = events
                .iter()
                .find(|e| e["event"] == "keyUp" && e["context"] == down["context"])
                .unwrap();
            assert_eq!(down["payload"]["isInMultiAction"], true);
            assert!(down["payload"].get("coordinates").is_none());
            assert_eq!(
                down["payload"]["userDesiredState"],
                if name == "after" { 1 } else { 0 }
            );
            assert_eq!(
                down["payload"]["userDesiredState"],
                up["payload"]["userDesiredState"]
            );
            assert_eq!(
                appearances
                    .iter()
                    .find(|e| e["payload"]["settings"]["name"] == name)
                    .unwrap()["context"],
                down["context"]
            );
        }
        let hold = events
            .iter()
            .find(|e| e["event"] == "keyDown" && e["payload"]["settings"]["name"] == "hold")
            .unwrap();
        assert_eq!(hold["payload"]["isInMultiAction"], false);
        assert_eq!(hold["payload"]["coordinates"], json!({"column":1,"row":0}));
        let persisted = Workspace::open(path).unwrap();
        assert_eq!(
            persisted
                .binding_at(&origin.child(0).child(2))
                .unwrap()
                .setting("pressed"),
            Some(&json!(true))
        );
    }
    #[test]
    #[ignore = "requires Node.js 22+ and an isolated desktop session"]
    fn private_virtual_editor_sdk_profiles_and_monitoring() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("workspace.json");
        let plugin = temp.path().join("plugins/dev.streamlux.profiles.sdPlugin");
        let bundles = plugin.join("bundles");
        fs::create_dir_all(&bundles).unwrap();
        let action = "dev.streamlux.profiles.key";
        let watch = format!("streamlux-sdk-watch-{}", uuid::Uuid::new_v4().simple());
        fs::write(
            plugin.join("manifest.json"),
            json!({
                "UUID":"dev.streamlux.profiles","Name":"Profile fixture","Version":"1.0.0","CodePath":"plugin.mjs","Nodejs":{"Version":"22"},"SDKVersion":3,"Software":{"MinimumVersion":"7.1"},
                "Actions":[{"UUID":action,"Name":"Profile switch"}],
                "ApplicationsToMonitor":{"linux":[watch.clone()],"windows":["obs64.exe"]},
                "Profiles":[
                    {"Name":"bundles/Auto","DeviceType":7,"Readonly":true},
                    {"Name":"bundles/Lazy","DeviceType":7,"AutoInstall":false,"Readonly":true},
                    {"Name":"bundles/Mismatch","DeviceType":0,"AutoInstall":false}
                ]
            })
            .to_string(),
        )
        .unwrap();
        fs::write(plugin.join("plugin.mjs"),r#"
import {appendFileSync} from 'node:fs';
const arg=key=>process.argv[process.argv.indexOf(key)+1];
const socket=new WebSocket('ws://127.0.0.1:'+arg('-port'));
const send=body=>socket.send(JSON.stringify(body));
socket.addEventListener('open',()=>send({event:arg('-registerEvent'),uuid:arg('-pluginUUID')}));
socket.addEventListener('message',ev=>{
 const body=JSON.parse(ev.data);
 appendFileSync(new URL('events.jsonl',import.meta.url),JSON.stringify(body)+'\n');
 if(body.event!=='keyDown')return;
 const mode=body.payload.settings.mode;
 const payload=mode==='return'?{}:mode==='switch'?{profile:'bundles/Lazy',page:1}:
 mode==='reenter'?{profile:'bundles/Lazy'}:mode==='bad-page'?{profile:'bundles/Lazy',page:99}:
 mode==='mismatch'?{profile:'bundles/Mismatch'}:mode==='bad-target'?{profile:'bundles/Lazy'}:{profile:'Base'};
 send({event:'switchToProfile',context:body.context,device:mode==='bad-target'?'unknown-device':body.device,payload});
});
"#).unwrap();
        // Optional installed official npm SDK exercises the same fixture without a
        // dependency on the SDK in the Rust application or its normal tests.
        if let Some(modules) = std::env::var_os("STREAMLUX_TEST_NODE_MODULES") {
            std::os::unix::fs::symlink(modules, plugin.join("node_modules")).unwrap();
            fs::write(plugin.join("plugin.mjs"), r#"
import streamDeck, {SingletonAction} from '@elgato/streamdeck';
import {appendFileSync} from 'node:fs';
const log = (event, ev) => appendFileSync(new URL('events.jsonl',import.meta.url),
 JSON.stringify({event,payload:{application:ev.application}})+'\n');
class Key extends SingletonAction {
 manifestId='dev.streamlux.profiles.key';
 onKeyDown(ev) {
  const mode=ev.payload.settings.mode;
  const device=mode==='bad-target'?'unknown-device':ev.action.device.id;
  const profile=mode==='return'?undefined:mode==='switch'||mode==='reenter'||mode==='bad-page'||mode==='bad-target'?'bundles/Lazy':mode==='mismatch'?'bundles/Mismatch':'Base';
  const page=mode==='switch'?1:mode==='bad-page'?99:undefined;
  return streamDeck.profiles.switchToProfile(device,profile,page);
 }
}
streamDeck.actions.registerAction(new Key());
streamDeck.system.onApplicationDidLaunch(ev=>log('applicationDidLaunch',ev));
streamDeck.system.onApplicationDidTerminate(ev=>log('applicationDidTerminate',ev));
await streamDeck.connect();
"#).unwrap();
        }
        let binding = |mode: &str| {
            json!({"kind":"plugin","value":action,
            "settings":{"mode":mode},"plugin_source":{"UUID":"dev.streamlux.profiles","Name":"Fixture","Version":"1.0"}})
        };
        let bundle_path = temp.path().join("bundle-workspace.json");
        fs::write(&bundle_path,json!({"version":1,"profile_id":"bundle","profiles":[{"id":"bundle","name":"Panel",
            "preview_model":"Stream Deck +","page_id":"first","pages":[
                {"id":"first","name":"First","parent":"","keys":{"0,0":binding("return")},"dials":{}},
                {"id":"second","name":"Second","parent":"","keys":{"0,0":binding("return"),"1,0":{"kind":"mute"}},"dials":{}}
            ]}]}).to_string()).unwrap();
        let bundle_workspace = Workspace::open(bundle_path).unwrap();
        let plan =
            streamlux_core::prepare_elgato_export(&bundle_workspace, &BTreeMap::new()).unwrap();
        assert!(plan.omissions.is_empty(), "{:?}", plan.omissions);
        let auto = bundles.join("Auto.STREAMDECKPROFILE");
        plan.save(&bundle_workspace, &auto, false).unwrap();
        fs::copy(&auto, bundles.join("Lazy.streamDeckProfile")).unwrap();
        fs::write(&path,json!({"version":1,"profile_id":"base","undo":[],"redo":[],"profiles":[{"id":"base","name":"Base",
            "preview_model":"Stream Deck +","page_id":"home","pages":[{"id":"home","name":"Home","parent":"","keys":{
                "0,0":binding("switch"),"1,0":binding("reenter"),"2,0":binding("bad-page"),"3,0":binding("undeclared"),
                "0,1":binding("bad-target"),"1,1":binding("mismatch")},"dials":{}}]}]}).to_string()).unwrap();
        let mut editor = Editor::new(path.clone(), true).unwrap();
        let package = editor.sdk.catalog.packages.first().unwrap().clone();
        assert_eq!(package.profiles.len(), 3);
        editor.install_sdk_profiles(&package, true).unwrap();
        assert_eq!(editor.workspace.profiles().len(), 2);
        assert_eq!(
            editor.workspace.active_bundled_plugin(),
            Some(package.id.as_str())
        );
        assert_eq!(
            editor.workspace.profiles()[editor.workspace.active_profile()]["plugin_source"]["name"],
            "bundles/Auto"
        );
        assert_eq!(
            Workspace::open(path.clone()).unwrap().profile_name(),
            "Base"
        );
        let ctx = egui::Context::default();
        let key = |column, row| ControlAddress::Key { column, row };
        let read = || {
            fs::read_to_string(plugin.join("events.jsonl"))
                .unwrap_or_default()
                .lines()
                .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap())
                .collect::<Vec<_>>()
        };
        let pump = |editor: &mut Editor, condition: &dyn Fn(&Editor) -> bool| {
            let deadline = Instant::now() + Duration::from_secs(10);
            while Instant::now() < deadline {
                editor.poll_sdk(&ctx);
                if condition(editor) {
                    return;
                }
                thread::sleep(Duration::from_millis(10));
            }
            panic!(
                "fixture timed out: {} {:?} {}",
                editor.status,
                read(),
                editor.sdk.log("dev.streamlux.profiles")
            );
        };
        editor.sync_sdk();
        pump(&mut editor, &|editor| editor.sdk.watches_applications());
        editor.run_control(key(0, 0), 1);
        pump(&mut editor, &|editor| {
            editor.workspace.profile_name() == "Base"
        });
        for (address, message) in [
            (key(2, 0), "page does not exist"),
            (key(3, 0), "no matching bundled profile"),
            (key(0, 1), "destination device is unavailable"),
            (key(1, 1), "no matching bundled profile"),
        ] {
            editor.status.clear();
            editor.run_control(address, 1);
            pump(&mut editor, &|editor| editor.status.contains(message));
            assert_eq!(editor.workspace.profile_name(), "Base");
            assert_eq!(editor.workspace.profiles().len(), 2);
        }
        editor.run_control(key(0, 0), 1);
        pump(&mut editor, &|editor| {
            editor.workspace.binding(key(1, 0)).kind == "mute"
        });
        assert_eq!(editor.workspace.profiles().len(), 3);
        assert_eq!(
            editor.workspace.active_bundled_plugin(),
            Some(package.id.as_str())
        );
        assert_eq!(
            editor.workspace.profiles()[editor.workspace.active_profile()]["plugin_source"]["name"],
            "bundles/Lazy"
        );
        assert!(
            editor
                .workspace
                .assign(key(1, 0), &BindingEditor::new("empty", "", ""))
                .is_err()
        );
        editor.run_control(key(0, 0), 1);
        pump(&mut editor, &|editor| {
            editor.workspace.profile_name() == "Base"
        });
        editor.run_control(key(1, 0), 1);
        pump(&mut editor, &|editor| {
            editor.workspace.binding(key(1, 0)).kind == "mute"
        });
        assert_eq!(editor.workspace.profiles().len(), 3);
        editor.run_control(key(0, 0), 1);
        pump(&mut editor, &|editor| {
            editor.workspace.profile_name() == "Base"
        });
        assert_eq!(Workspace::open(path).unwrap().profile_name(), "Base");

        // Observe an actual short-lived process through the same /proc worker used by launcher badges.
        let executable = temp.path().join(&watch);
        fs::copy("/usr/bin/sleep", &executable).unwrap();
        let mut child = std::process::Command::new(&executable)
            .arg("8")
            .spawn()
            .unwrap();
        editor.applications.watch(true);
        let wait_process = |editor: &mut Editor, event: &str| {
            let deadline = Instant::now() + Duration::from_secs(5);
            while Instant::now() < deadline {
                for update in editor.applications.events() {
                    if let application_worker::Event::Snapshot(snapshot) = update {
                        editor.sdk.monitor_applications(&snapshot).unwrap();
                    }
                }
                editor.poll_sdk(&ctx);
                if read()
                    .iter()
                    .any(|e| e["event"] == event && e["payload"]["application"] == watch)
                {
                    return;
                }
                thread::sleep(Duration::from_millis(20));
            }
            panic!("missing {event}");
        };
        wait_process(&mut editor, "applicationDidLaunch");
        child.kill().unwrap();
        child.wait().unwrap();
        wait_process(&mut editor, "applicationDidTerminate");
        assert_eq!(
            read()
                .iter()
                .filter(|e| e["event"] == "applicationDidLaunch"
                    && e["payload"]["application"] == watch)
                .count(),
            1
        );
    }
    #[test]
    #[ignore = "requires Node.js 22+ and an isolated desktop session"]
    fn private_virtual_editor_neo_infobar_and_clock_navigation() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("workspace.json");
        let plugin = temp.path().join("plugins/dev.streamlux.neo.sdPlugin");
        fs::create_dir_all(&plugin).unwrap();
        let action = "dev.streamlux.neo.display";
        fs::write(plugin.join("manifest.json"),json!({
            "UUID":"dev.streamlux.neo","Name":"Neo fixture","Version":"1.0.0","CodePath":"plugin.mjs",
            "SDKVersion":3,"Software":{"MinimumVersion":"7.6"},"Nodejs":{"Version":"22"},
            "Actions":[{"UUID":action,"Name":"Neo display","Controllers":["Neo"]}]
        }).to_string()).unwrap();
        fs::write(
            plugin.join("layout.json"),
            json!({"controller":"Neo","items":[
                {"key":"leading","type":"pixmap","rect":[0,0,50,50]},
                {"key":"title","type":"text","rect":[52,0,180,50],"font":{"size":18}}
            ]})
            .to_string(),
        )
        .unwrap();
        fs::write(plugin.join("plugin.mjs"),r##"
import {appendFileSync} from 'node:fs';
const arg=key=>process.argv[process.argv.indexOf(key)+1];
const socket=new WebSocket('ws://127.0.0.1:'+arg('-port'));
const send=body=>socket.send(JSON.stringify(body));
const green='<svg xmlns="http://www.w3.org/2000/svg" width="50" height="50"><rect width="50" height="50" fill="#00ff00"/></svg>';
socket.addEventListener('open',()=>send({event:arg('-registerEvent'),uuid:arg('-pluginUUID')}));
socket.addEventListener('message',ev=>{
 const body=JSON.parse(ev.data);
 appendFileSync(new URL('events.jsonl',import.meta.url),JSON.stringify(body)+'\n');
 if(body.event==='willAppear'){
  send({event:'setFeedbackLayout',context:body.context,payload:{layout:'layout.json'}});
  send({event:'setFeedback',context:body.context,payload:{leading:green,title:'Neo ready'}});
  send({event:'setSettings',context:body.context,payload:{...body.payload.settings,ready:true}});
 }
});
"##).unwrap();
        if let Some(modules) = std::env::var_os("STREAMLUX_TEST_NODE_MODULES") {
            std::os::unix::fs::symlink(modules, plugin.join("node_modules")).unwrap();
            fs::write(plugin.join("plugin.mjs"),r##"
import streamDeck,{SingletonAction} from '@elgato/streamdeck';
import {appendFileSync} from 'node:fs';
const green='<svg xmlns="http://www.w3.org/2000/svg" width="50" height="50"><rect width="50" height="50" fill="#00ff00"/></svg>';
const log=(event,ev)=>appendFileSync(new URL('events.jsonl',import.meta.url),JSON.stringify({event,context:ev.action.id,payload:ev.payload})+'\n');
class Neo extends SingletonAction {
 manifestId='dev.streamlux.neo.display';
 async onWillAppear(ev){
  log('willAppear',ev);
  if(!ev.action.isNeoInfobar())throw Error('wrong controller');
  await ev.action.setFeedbackLayout('layout.json');
  await ev.action.setFeedback({leading:green,title:'Neo ready'});
  await ev.action.setSettings({...ev.payload.settings,ready:true});
 }
 onWillDisappear(ev){log('willDisappear',ev);}
}
streamDeck.actions.registerAction(new Neo());
await streamDeck.connect();
"##).unwrap();
        }
        let data = json!({"version":1,"profile_id":"p","brightness":70,"undo":[],"redo":[],"profiles":[
            {"id":"p","name":"Neo test","preview_model":"Stream Deck Neo","page_id":"home",
                "pinned":{"infobar":{"kind":"plugin","value":action,"settings":{"city":"Stockholm"}}},
                "pages":[
                    {"id":"home","name":"Home","parent":"","keys":{},"dials":{}},
                    {"id":"clock","name":"Clock","parent":"","keys":{},"dials":{},"infobar":{"kind":"clock","value":"Europe/Stockholm","settings":{"clock_format":"24h"}}},
                    {"id":"number","name":"Number","parent":"","keys":{},"dials":{},"infobar":{"kind":"page_indicator"}},
                    {"id":"folder","name":"Folder","parent":"home","keys":{},"dials":{},"infobar":{"kind":"page_indicator"}}
                ]},
            {"id":"overlay","name":"Bundle","preview_model":"Stream Deck Neo","page_id":"root",
                "plugin_source":{"plugin":"dev.streamlux.neo","name":"bundle","device_type":9},
                "pages":[{"id":"root","name":"Root","parent":"","keys":{},"dials":{}}]}
        ]});
        fs::write(&path, data.to_string()).unwrap();
        let mut editor = Editor::new(path.clone(), true).unwrap();
        let ctx = egui::Context::default();
        assert!(editor.active_layout().infobar);
        let location = editor.workspace.binding_location(ControlAddress::Infobar);
        assert!(location.pinned);
        let pump = |editor: &mut Editor, condition: &dyn Fn(&Editor) -> bool| {
            let deadline = Instant::now() + Duration::from_secs(10);
            while Instant::now() < deadline {
                editor.poll_sdk(&ctx);
                if condition(editor) {
                    return;
                }
                thread::sleep(Duration::from_millis(10));
            }
            panic!(
                "Neo fixture timed out: {} {}",
                editor.status,
                editor.sdk.log("dev.streamlux.neo")
            );
        };
        editor.sync_sdk();
        pump(&mut editor, &|editor| {
            editor.sdk.infobar_feedback(true).is_some()
                && editor
                    .workspace
                    .binding(ControlAddress::Infobar)
                    .setting("ready")
                    == Some(&json!(true))
        });
        let image = editor.infobar_image(true);
        assert_eq!(image.dimensions(), (248, 58));
        assert_eq!(*image.get_pixel(0, 0), Rgb([13, 13, 15]));
        assert_eq!(*image.get_pixel(30, 25), Rgb([0, 255, 0]));
        let spec = streamlux_protocol::DeviceModel::Neo.spec();
        let encoded = editor.render_window(spec, temp.path()).unwrap();
        assert_eq!(
            image::load_from_memory(&encoded)
                .unwrap()
                .to_rgb8()
                .dimensions(),
            (248, 58)
        );
        assert!(editor.sdk.press(ControlAddress::Infobar, true).is_err());
        let appeared: serde_json::Value = serde_json::from_str(
            fs::read_to_string(plugin.join("events.jsonl"))
                .unwrap()
                .lines()
                .find(|line| line.contains("willAppear"))
                .unwrap(),
        )
        .unwrap();
        assert_eq!(appeared["payload"]["controller"], "Neo");
        assert_eq!(
            appeared["payload"]["coordinates"],
            json!({"column":1,"row":0})
        );
        editor.infobar_touch(1);
        assert_eq!(editor.workspace.page_name(), "Clock");
        assert!(editor.sdk.infobar_feedback(true).is_none());
        assert!(editor.infobar_reading().title.contains(':'));
        editor.infobar_touch(1);
        assert_eq!(editor.infobar_reading().title, "3 / 3");
        editor.infobar_touch(1);
        assert_eq!(editor.workspace.page_name(), "Number");
        editor.infobar_touch(0);
        editor.infobar_touch(0);
        pump(&mut editor, &|editor| {
            editor.sdk.infobar_feedback(true).is_some()
        });
        assert_eq!(editor.workspace.page_name(), "Home");
        editor.workspace.navigate("page", "folder").unwrap();
        editor.refresh_selection();
        editor.infobar_touch(0);
        assert_eq!(editor.workspace.page_name(), "Home");
        editor.workspace.activate_bundled_profile(1, None).unwrap();
        editor.refresh_selection();
        editor.infobar_touch(0);
        assert_eq!(editor.workspace.profile_name(), "Neo test");
        assert_eq!(
            Workspace::open(path.clone())
                .unwrap()
                .binding_at(&location)
                .unwrap()
                .setting("ready"),
            Some(&json!(true))
        );
        editor.workspace.set_preview_model("Stream Deck +").unwrap();
        editor.refresh_selection();
        assert!(!editor.active_layout().infobar);
        let dial = |direction| ControlAddress::Dial {
            index: 0,
            direction,
        };
        let binding = BindingEditor::new("clock", "", "Local, Europe/Stockholm, America/New_York");
        editor
            .workspace
            .assign(dial(DialDirection::Press), &binding)
            .unwrap();
        editor.run_control(dial(DialDirection::Clockwise), 2);
        assert_eq!(
            editor
                .workspace
                .binding(dial(DialDirection::Press))
                .setting("clock_selected"),
            Some(&json!(2))
        );
        editor.run_control(dial(DialDirection::Counterclockwise), 1);
        assert_eq!(
            editor
                .workspace
                .binding(dial(DialDirection::Press))
                .setting("clock_selected"),
            Some(&json!(1))
        );
        assert_eq!(
            Workspace::open(path)
                .unwrap()
                .binding(dial(DialDirection::Press))
                .setting("clock_selected"),
            Some(&json!(1))
        );
    }
}
