# Streamlux 2.0 Rust migration

The new executable is a Rust workspace. Its device protocol is implemented in `streamlux-protocol`, with USB discovery and device sessions in `streamlux-platform`. `streamlux-core` reads the existing version-one workspace format, including unknown fields, pinned controls, active dial layers and edit history. The `streamlux` binary contains the native editor and runtime.

## Building the migration branch

Install Rust 1.95 or newer, the system's libusb development files, and the Linux desktop development libraries required by eframe. Run:

```sh
cargo test --workspace --locked
cargo run --locked -- --doctor
cargo run --locked -- --preview --config /tmp/streamlux-rust-preview.json
```

The `--probe` option opens an idle supported USB device, requests its identity and primary firmware version, and releases its handle. The protocol is owned by Streamlux. The generic Rust `hidapi` transport uses libusb; the Rust binary has no dependency on the Python Stream Deck package or Python interpreter. The desktop editor uses the Rust eframe stack, consistent with Razinux.

The native GUI can load and edit existing workspace profiles, choose existing pages and actions, preserve opaque plugin settings for future runtime support, and preview basic key and encoder actions. It also imports original 1.0.0.708 `.iic` files through the native editor or `--import-classic PATH --config WORKSPACE`. The importer checks the original Qt checksum, reconstructs folder and key coordinates, imports embedded PNG artwork, and preserves unmigrated actions as unavailable records with their source settings. All 15 retained original-application layout fixtures were read successfully. Action conversion and execution parity remain in progress. Save is explicit and detects a file changed by another editor. USB display and input control require connecting the selected device in the editor. Keep development testing in a disposable workspace until the feature migration is accepted.

Native MPRIS media control uses the session bus for player discovery and playback, signed seeking and volume, mute restoration, shuffle, repeat, and now-playing metadata. Player preferences are retained in the existing binding format. A private D-Bus fixture tests the same native transport without controlling the real desktop. Album artwork, full media rack control and complete integration parity remain in progress.

The built-in Rust audio integration discovers PipeWire devices and grouped playback applications through the desktop's `pw-dump` and `wpctl` utilities. Relative controls accept signed dial detents in both directions. The transient application mixer provides per-channel level and mute controls, pagination, device channels, and live feedback. `dbus-run-session -- bash crates/streamlux-platform/tests/private-audio.sh` verifies real signed adjustments, grouped volume and mute, and default-output cycling on isolated virtual sinks and two playback streams. The physical Plus deck has not yet been operated with this mixer.

Home Assistant is built into the Rust application using its authenticated WebSocket API, verified TLS roots and the existing private `home-assistant.json` settings format. Entity controls, sensor readings, signed light brightness, brightness cycling, area and dashboard room discovery, room toggling and temporary or in-page room dial controls are implemented. A replacement connection is tested before it replaces saved credentials. Loopback fixtures verify authentication, command payloads, state events, and preservation of the old session on rejected credentials. The virtual Plus room UI was also exercised against an isolated server, including live brightness and switch feedback. Physical hardware and each remaining integration still require acceptance.

Claude Code session discovery now reads bounded local transcript tails and validates recorded interactive process IDs against the Linux process start time. The native session browser, stable running-session dial slots, input/output token readings, waiting-question marquee and independent strip indicators are implemented. The application opens or resumes a selected session using the desktop's normal terminal launch path and can focus a verified running window through X11, KDE or the existing GNOME extension protocol. X11 activation messages and actual KDE Wayland focus were tested on isolated displays. The reproducible focus fixtures use `STREAMLUX_PRIVATE_FOCUS_FIXTURE=1 xvfb-run -a cargo test -p streamlux-platform private_x11_focus -- --ignored` and `dbus-run-session -- bash crates/streamlux-platform/tests/private-claude-focus.sh`. The latter uses a GTK test window fixture, independent of the Rust executable. GNOME extension packaging, real hardware input and remaining integrations still require acceptance.

Profile and page creation, linking a new destination in a single undoable edit, sibling navigation, pinned-folder return destinations, and per-profile previous-page history are native workspace operations. Existing profile switches can select a target page. The editor uses those operations for key, dial and touch navigation.

The desktop launcher discovers installed XDG desktop entries, filters by desktop environment and locale, and shows a running indicator based on application units and uniquely identifiable executables. It launches desktop entries through GIO, supports graceful window closing and focus requests through KDE, X11 and the existing GNOME extension protocol, and retains the original launch action's focus and hold-to-close preferences. The isolated KDE fixture confirms focus and close of a selected window while preserving an unrelated window. A separate disposable desktop entry verifies quoted launch arguments. Run `dbus-run-session -- bash crates/streamlux-platform/tests/private-app-focus.sh` and `cargo test -p streamlux-platform launches_desktop_entry -- --ignored` to repeat these checks. GNOME extension installation and broader desktop acceptance are pending.

System actions use native logind D-Bus calls for locking, suspend, logout, restart and poweroff. Keep-awake holds a logind inhibitor while active, with a session screensaver inhibitor where available. Screen blanking uses the desktop's X11 or KDE command. Suspend, logout, restart and shutdown require a 1.6-second physical hold followed by release on the same binding and page. Tests verify the confirmation gate and cancellation behavior without invoking actual power actions.

## Protocol evidence

The original layout and signed turn interpretation follow the existing reverse-engineering records, including the REA 7.1.0 decompilation of the encoder input routine at `0x140f32910`, evidence `ev_1c3c1765f3e11d85e746c94b6eb437c0cb5f97e72da921a97ce374e44aea7971`. The 2017 model uses mirrored key addressing and two BMP chunks. The modern device families use their documented JPEG packet headers and signed encoder input reports. [Original protocol capture notes](https://gist.github.com/cliffrowley/d18a9c4569537b195f2b1eb6c68469e0) · [Elgato HID API](https://docs.elgato.com/streamdeck/hid/general/) · [Plus protocol](https://docs.elgato.com/streamdeck/hid/stream-deck-plus/) · [Mini protocol](https://docs.elgato.com/streamdeck/hid/mini/)

## Release acceptance

The migration is complete when the Rust app replaces the Python application and its packaged dependency, preserves existing workspace data and behavior, and passes equivalent package and desktop acceptance. The stable 1.1 release remains available throughout development.

- Native device protocol and generic USB transport, including Studio and Galleon-specific commands, reconnect behavior, and hardware verification.
- Native Rust profile editing, workspace backup/import/export, original Elgato and StreamController profile import and compatibility, key gestures, dial stacks and on-screen controls.
- Native Linux actions, the six built-in integrations, audio and media feedback, application profile switching and platform input.
- Stream Deck SDK plugin installation, runtime, browser property inspectors, feedback and lifecycle settings.
- Rust-only AppImage, Arch, Debian and RPM packaging, desktop registration, upgrades, update discovery and product-site release publication.
- Existing automated acceptance workflows, original layout replay, official SDK sample verification and hardware checks.
