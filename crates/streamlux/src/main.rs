mod actions;
mod application_worker;
mod artwork;
mod audio_worker;
mod claude_worker;
mod clock_editor;
mod desktop_install;
mod gui;
mod ha_worker;
mod keyboard_editor;
mod keyboard_worker;
mod macro_editor;
mod macro_runner;
mod media_controls;
mod media_worker;
mod mixer;
mod power_hold;
mod rack;
mod render;
mod runtime;
mod sdk_feedback;
mod sdk_host;
mod system_worker;
mod title_editor;
mod update_dialog;
mod windows_dial_check;

use std::{env, error::Error, path::PathBuf};
use streamlux_platform::{
    DeviceManager,
    desktop_instance::{Instance, Request},
};

fn export_plugin_catalog(
    catalog: &streamlux_platform::sdk_package::Catalog,
) -> std::collections::BTreeMap<String, streamlux_core::PluginExportInfo> {
    catalog.packages.iter().flat_map(|package|package.actions.iter().map(|action|(action.id.clone(),streamlux_core::PluginExportInfo{
        owner:serde_json::json!({"UUID":package.id,"Name":package.name,"Version":package.version}),name:action.name.clone(),keypad:action.supports("Keypad"),encoder:action.supports("Encoder"),neo:action.supports("Neo")
    }))).collect()
}

fn list_devices() -> Result<(), Box<dyn Error>> {
    let mut manager = DeviceManager::new()?;
    let devices = manager.enumerate()?;
    if devices.is_empty() {
        println!("No supported Stream Deck connected");
    }
    for device in devices {
        println!(
            "{} ({:04x}:{:04x}) · {}",
            device.spec().name,
            device.vendor_id,
            device.product_id,
            device.path.to_string_lossy()
        );
    }
    Ok(())
}

fn probe_devices() -> Result<(), Box<dyn Error>> {
    let mut manager = DeviceManager::new()?;
    for device in manager.enumerate()? {
        let deck = manager.open(&device)?;
        let serial = deck.query_identity(streamlux_protocol::IdentityQuery::SerialNumber)?;
        let firmware = deck.query_identity(streamlux_protocol::IdentityQuery::FirmwareVersion)?;
        let matches = device.serial.as_deref().is_none_or(|known| known == serial);
        println!(
            "{} · firmware {} · USB serial verified {}",
            device.spec().name,
            firmware,
            matches
        );
    }
    Ok(())
}

fn default_workspace() -> PathBuf {
    env::var_os("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .or_else(|| env::var_os("HOME").map(|home| PathBuf::from(home).join(".config")))
        .unwrap_or_else(|| PathBuf::from("."))
        .join("streamlux/workspace.json")
}
fn parse_control(value: &str) -> Result<streamlux_core::ControlAddress, Box<dyn Error>> {
    use streamlux_core::{ControlAddress, DialDirection};
    if let Some(key) = value.strip_prefix("key:") {
        let (column, row) = key.split_once(',').ok_or("Expected key:COLUMN,ROW")?;
        Ok(ControlAddress::Key {
            column: column.parse()?,
            row: row.parse()?,
        })
    } else if let Some(index) = value.strip_prefix("dial:") {
        Ok(ControlAddress::Dial {
            index: index.parse()?,
            direction: DialDirection::Press,
        })
    } else {
        Err("Expected key:COLUMN,ROW or dial:INDEX (zero-based)".into())
    }
}
fn main() -> Result<(), Box<dyn Error>> {
    let mut args = env::args_os().skip(1);
    let mut preview = false;
    let mut profile_import = None;
    let mut transfer = None;
    let mut control = None;
    let mut launch = None;
    let mut path = default_workspace();
    while let Some(arg) = args.next() {
        match arg.to_str() {
            Some("--source-commit") => {
                println!("{}", windows_dial_check::source());
                return Ok(());
            }
            Some("--create-windows-dial-check") => {
                let model = args.next().ok_or("Deck model required")?;
                let variant = args.next().ok_or("Check variant required")?;
                let path = args.next().ok_or("Output path required")?;
                return windows_dial_check::create(
                    model.to_str().ok_or("Invalid model")?,
                    windows_dial_check::Variant::parse(variant.to_str().ok_or("Invalid variant")?)?,
                    std::path::Path::new(&path),
                );
            }
            Some("--verify-windows-dial-check") => {
                let model = args.next().ok_or("Deck model required")?;
                let standard = args.next().ok_or("Standard profile required")?;
                let fitted = args.next().ok_or("Fitted profile required")?;
                let model = model.to_str().ok_or("Invalid model")?;
                windows_dial_check::verify(
                    model,
                    windows_dial_check::Variant::Standard,
                    std::path::Path::new(&standard),
                )?;
                return windows_dial_check::verify(
                    model,
                    windows_dial_check::Variant::Fitted,
                    std::path::Path::new(&fitted),
                );
            }
            Some("--verify-windows-volume-check") => {
                let model = args.next().ok_or("Deck model required")?;
                let profile = args.next().ok_or("Volume profile required")?;
                return windows_dial_check::verify(
                    model.to_str().ok_or("Invalid model")?,
                    windows_dial_check::Variant::Volume,
                    std::path::Path::new(&profile),
                );
            }
            Some("--install-desktop") => {
                let result = desktop_install::install()?;
                println!("Registered {}", result.entry.display());
                if let Some(backup) = result.backup {
                    println!("Previous launcher archived at {}", backup.display());
                }
                return Ok(());
            }
            Some("--check-updates") | Some("--check-preview-updates") => {
                let release =
                    streamlux_platform::releases::check(arg == "--check-preview-updates")?;
                println!(
                    "{}\n{}",
                    release.message(env!("CARGO_PKG_VERSION")),
                    release.url()
                );
                return Ok(());
            }
            Some("--version") => {
                println!("Streamlux {} (Rust)", env!("CARGO_PKG_VERSION"));
                return Ok(());
            }
            Some("--list-devices") => return list_devices(),
            Some("--claude-status") => {
                let sessions = streamlux_platform::claude::scan_sessions(
                    &streamlux_platform::claude::home(),
                    std::path::Path::new("/proc"),
                    std::time::SystemTime::now(),
                );
                let running = sessions.iter().filter(|session| session.running()).count();
                let waiting = sessions
                    .iter()
                    .filter(|session| {
                        session.running()
                            && session.state == streamlux_platform::claude::State::Waiting
                    })
                    .count();
                println!(
                    "{} recent Claude Code sessions · {running} running · {waiting} waiting",
                    sessions.len()
                );
                return Ok(());
            }
            Some("--audio-devices") => {
                let graph = streamlux_platform::audio::snapshot()?;
                println!(
                    "{} audio devices, {} playback applications",
                    graph.devices.len(),
                    graph.applications.len()
                );
                for device in &graph.devices {
                    println!(
                        "{:?} · {} · {}",
                        device.kind,
                        device.label,
                        graph
                            .reading(&streamlux_platform::audio::AudioTarget::Device {
                                kind: device.kind,
                                name: device.name.clone()
                            })
                            .unwrap_or_else(|| "Unknown".into())
                            .replace('\n', " · ")
                    );
                }
                return Ok(());
            }
            Some("--media-players") => {
                let controller = streamlux_platform::media::MediaController::connect()?;
                for player in controller.players()? {
                    println!("{} · {}", player.family, player.playback);
                }
                return Ok(());
            }
            Some("--probe") => return probe_devices(),
            Some("--doctor") => {
                println!("Streamlux {} (Rust)", env!("CARGO_PKG_VERSION"));
                println!("Device protocol · Streamlux native HID");
                println!("Source commit · {}", windows_dial_check::source());
                if let Some(appimage) = env::var_os("APPIMAGE") {
                    println!("AppImage · {}", PathBuf::from(appimage).display());
                }
                println!("Executable · {}", env::current_exe()?.display());
                return list_devices();
            }
            Some("--inspect-workspace") => {
                let workspace = streamlux_core::Workspace::open(
                    args.next()
                        .map(PathBuf::from)
                        .ok_or("workspace JSON path required")?,
                )?;
                println!("{} profiles", workspace.profiles().len());
                for profile in workspace.profiles() {
                    println!(
                        "{} · {} pages",
                        profile["name"].as_str().unwrap_or("Profile"),
                        profile["pages"].as_array().map(Vec::len).unwrap_or(0)
                    );
                }
                return Ok(());
            }
            Some("--preview") => preview = true,
            Some(option @ ("--panel" | "--toggle-panel" | "--mixer" | "--background")) => {
                if launch.is_some() {
                    return Err("Choose one launch action".into());
                }
                launch = Some(Request::parse(option)?);
            }
            Some("--import-classic" | "--import-profile" | "--import-streamcontroller") => {
                profile_import = Some(
                    args.next()
                        .map(PathBuf::from)
                        .ok_or("profile import path required")?,
                );
            }
            Some(
                option @ ("--export-backup"
                | "--export-profile"
                | "--restore-backup"
                | "--export-elgato"
                | "--export-elgato-compatible"
                | "--export-action"
                | "--export-elgato-action"
                | "--import-action"),
            ) => {
                transfer = Some((
                    option.to_owned(),
                    args.next()
                        .map(PathBuf::from)
                        .ok_or("archive path required")?,
                ));
            }
            Some("--control") => {
                let value = args.next().ok_or("Control address required")?;
                control = Some(parse_control(
                    value.to_str().ok_or("Invalid control address")?,
                )?);
            }
            Some("--config") => {
                path = args
                    .next()
                    .map(PathBuf::from)
                    .ok_or("workspace JSON path required")?
            }
            Some("--help") | Some("-h") => {
                println!(
                    "Streamlux {} (Rust)\n\n[FILE | streamdeck://plugins/message/PLUGIN/MESSAGE]  Open a local file or route a plugin callback\n--install-desktop      Register this copy in the application menu\n--preview              Virtual deck without USB access\n--panel                Open on-screen controls\n--mixer                Open application mixer\n--background           Start without opening an editor window\n--toggle-panel         Show or hide on-screen controls\n--config PATH          Open a workspace JSON file\n--list-devices         Discover Stream Deck USB devices\n--media-players        Discover native MPRIS media players\n--audio-devices        Discover PipeWire devices and playback applications\n--claude-status        Summarize local Claude Code sessions\n--probe                Query read-only USB identity and firmware\n--doctor               Show USB diagnostic inventory\n--source-commit        Report the build's source identity\n--check-updates        Check the latest stable release\n--check-preview-updates Include preview releases\n--verify-windows-dial-check MODEL STANDARD FITTED  Check Windows dial exports\n--verify-windows-volume-check MODEL PROFILE       Check Windows volume preset export\n--inspect-workspace    Read existing Streamlux workspace JSON\n--import-classic PATH Import a Stream Deck 1.0 .iic layout\n--import-profile PATH  Import Elgato, StreamController and Streamlux profiles\n--export-profile PATH  Share active Streamlux profile and linked profiles\n--export-elgato PATH   Export current profile for Windows Stream Deck\n--export-elgato-compatible PATH  Export supported controls and report omissions\n--export-action PATH   Share a key or complete dial (use --control key:0,0 or dial:0)\n--export-elgato-action PATH   Export selected control for Windows\n--import-action PATH   Import an action into the selected --control\n--export-backup PATH   Back up workspace and edit history\n--restore-backup PATH  Restore workspace with a recovery archive\n--version",
                    env!("CARGO_PKG_VERSION")
                );
                return Ok(());
            }
            Some(argument) if !argument.starts_with('-') => {
                if launch.is_some() {
                    return Err("Choose one file or plugin callback".into());
                }
                launch = Some(Request::parse(argument)?);
            }
            _ => return Err("unknown option; use --help".into()),
        }
    }
    if launch.is_some() && (transfer.is_some() || profile_import.is_some()) {
        return Err("Choose a desktop launch or an explicit command-line operation".into());
    }
    if let Some((option, archive)) = transfer {
        if profile_import.is_some() {
            return Err("Choose one import, export or restore operation".into());
        }
        let mut workspace = streamlux_core::Workspace::open(path)?;
        match option.as_str() {
            "--export-backup" => streamlux_core::export_backup(&workspace, &archive, true)?,
            "--export-profile" => streamlux_core::export_profile_bundle(&workspace, &archive)?,
            "--export-action" => streamlux_core::export_action(
                &workspace,
                control.ok_or("Specify --control key:COLUMN,ROW or dial:INDEX")?,
                &archive,
            )?,
            "--import-action" => {
                streamlux_core::import_action(
                    &mut workspace,
                    control.ok_or("Specify --control key:COLUMN,ROW or dial:INDEX")?,
                    &archive,
                )?;
                workspace.save()?;
            }
            "--export-elgato" | "--export-elgato-compatible" | "--export-elgato-action" => {
                let root = workspace
                    .path()
                    .parent()
                    .unwrap_or(std::path::Path::new("."))
                    .join("plugins");
                let catalog = streamlux_platform::sdk_package::Catalog::scan(&root);
                let plugins = export_plugin_catalog(&catalog);
                let export = if option == "--export-elgato-action" {
                    streamlux_core::prepare_elgato_action(
                        &workspace,
                        control.ok_or("Specify --control key:COLUMN,ROW or dial:INDEX")?,
                        &plugins,
                    )?
                } else {
                    streamlux_core::prepare_elgato_export(&workspace, &plugins)?
                };
                for omission in &export.omissions {
                    eprintln!("{omission}");
                }
                export.save(&workspace, &archive, option == "--export-elgato-compatible")?;
            }
            "--restore-backup" => {
                let report = streamlux_core::restore_backup(&mut workspace, &archive)?;
                workspace.save()?;
                println!(
                    "Recovery archive: {}{}",
                    report.recovery.display(),
                    if report.history_included {
                        ""
                    } else {
                        " (edit history omitted)"
                    }
                );
            }
            _ => unreachable!("parsed transfer option"),
        }
        println!("Completed {option}: {}", archive.display());
        return Ok(());
    }
    if let Some(source) = profile_import {
        let mut workspace = streamlux_core::Workspace::open(path)?;
        streamlux_core::import_profile(&mut workspace, &source)?;
        workspace.save()?;
        println!("Imported {}", workspace.profile_name());
        return Ok(());
    }
    if !preview && let Err(error) = desktop_install::repair_on_launch() {
        eprintln!("Desktop registration: {error}");
    }
    let request = launch.unwrap_or(Request::Activate);
    let visible = !request.passive();
    let Some(instance) = Instance::acquire(&path, request)? else {
        return Ok(());
    };
    gui::run(path, preview, instance, visible).map_err(|error| error.to_string().into())
}
