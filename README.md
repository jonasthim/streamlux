# Streamlux

Streamlux is a native Rust application for configuring and using Elgato Stream Deck devices on Linux. It supports a virtual deck, physical keys, encoders and touch displays, profiles, native Linux integrations and Stream Deck SDK plugins.

The Rust migration is currently in development on the 2.0 branch. [Streamlux 1.1.0](https://github.com/jonasthim/streamlux/releases/tag/v1.1.0) is the published stable release. The [migration status](docs/rust-migration.md) documents implemented functionality and remaining acceptance checks. The [1.1.0 user guide](https://github.com/jonasthim/streamlux/blob/v1.1.0/README.md) remains available for the stable application.

## Install

Use [GitHub Releases](https://github.com/jonasthim/streamlux/releases) or the [product site](https://streamlux.thim.dev/) to choose the published Linux package and verify its checksums. Native Rust candidates support x86-64 Linux with glibc 2.39 or newer.

| Distribution | Install the downloaded package |
| --- | --- |
| Arch, CachyOS, Manjaro | `sudo pacman -U ./streamlux-…-x86_64.pkg.tar.zst` |
| Debian 13, Ubuntu 24.04 or newer | `sudo apt install ./streamlux_…_amd64.deb` |
| Fedora | `sudo dnf install ./streamlux-…-1.x86_64.rpm` |

For Arch `makepkg -si`, download the **`streamlux-bin-…-aur.tar.gz`** asset. Each release includes a command that downloads that recipe into a fresh directory, including when using Fish. The recipe verifies its pinned package checksum. In CachyOS Package Installer, choose **From GitHub** and enter `https://github.com/jonasthim/streamlux` to find the latest stable AppImage.

The native packages install the desktop entry, profile/plugin MIME types, icon and active-seat USB access rules. Reconnect the deck after installation if needed. If a running copy is already open during an upgrade, quit it before launching the new executable. Select the version button in the editor to check for stable or preview updates, or run `streamlux --check-updates`. The check links to the published release and installation instructions.

### AppImage and portable installation

Make the AppImage executable and launch it. To register it in your application menu, run:

```sh
./Streamlux-…-x86_64.AppImage --install-desktop
```

The portable `-linux.tar.gz` is an executable tree. Extract it to its own directory, then run `./usr/bin/streamlux --install-desktop`. Keep the registered executable at that location. Streamlux reuses an existing managed AppImage launcher when possible and preserves older managed native entries in the user launcher backup directory.

Portable packages rely on the host's Linux graphics stack, libusb, systemd/udev libraries, PipeWire tools for audio and a current time-zone database. JavaScript SDK plugins use Node.js installed on the host. Native Linux SDK executables run directly.

If a portable copy cannot access a connected deck, install the included `usr/lib/udev/rules.d/70-streamlux.rules` as a system udev rule and reconnect the device.

## Build the Rust application

Install Rust 1.95 or newer, a C compiler, pkg-config, libusb and the Linux graphics development libraries. On Ubuntu 24.04 the build prerequisites are `build-essential`, `cmake`, `pkg-config`, `libusb-1.0-0-dev`, `libudev-dev`, `libx11-dev`, `libxkbcommon-dev`, `libwayland-dev`, `libgl1-mesa-dev` and `libegl1-mesa-dev`.

```sh
cargo build --release --locked -p streamlux
target/release/streamlux --preview
```

Run without `--preview` to discover USB decks. The editor provides device selection, profile and page management, categorized actions, SDK plugin management, and backup and import/export tools. Use `--panel` for on-screen controls, `--mixer` for the application mixer or `--background` to start the runtime without mapping an editor window. Use `--doctor` to list the supported USB devices and `--probe` for read-only identity and firmware queries.

The app keeps the existing Streamlux workspace in `${XDG_CONFIG_HOME:-$HOME/.config}/streamlux/workspace.json`. Use `--config PATH` for a separate workspace. Run `streamlux --help` for CLI profile, action, archive, and Windows verification commands.

## Verification and release building

```sh
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
```

The release workflow builds the native binary on Ubuntu 24.04, verifies the package payloads, and retains an exact candidate for the existing reviewed release process. The [migration documentation](docs/rust-migration.md) contains private hardware, compositor and SDK test instructions. The legacy application and its dependencies are available at the `v1.1.0` tag for compatibility research. Current application code and tests use the Rust workspace. The packaging tools use Python’s standard library, and the upgrade fixture uses the previously released package to generate authentic 1.1.0 data.

## License

Streamlux's original code is MIT-licensed. Distributed native packages include the Inter font license and notices for the resolved Rust dependencies and standard library.
