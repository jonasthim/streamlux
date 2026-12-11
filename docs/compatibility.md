# Stream Deck 8.0 compatibility

The analysis target is Stream Deck for Windows 8.0.0.24582, published by Elgato on December 8, 2026. The extracted `StreamDeck.exe` is an x86-64 PE executable. Its imports include Qt 6 Widgets, WebSockets, and WebEngine, as well as Windows HID, libusb, and Win32 libraries. [Elgato release notes](https://help.elgato.com/hc/en-us/articles/53867545882385-Elgato-Stream-Deck-8-0-Release-Notes)

| File | SHA-256 |
| --- | --- |
| `Stream_Deck_8.0.0.24582.msi` | `ede4b856299933251208270f1184df3264175748a60c408f767505f0b6683574` |
| `StreamDeck.exe` | `cb4d731197280a612df9afeffbade97dd2fcab38d02e2c1f8a4cf05ae84c13dc` |

## Profiles

The installer ships ZIP-format `.streamDeckProfile` files. The `.sdProfile/manifest.json` stores the profile name, device model, and ordered page UUIDs. Page manifests are under `Profiles/<encoded-id>/manifest.json`. To match the observed directory names, encode the UUID's 16 bytes with base32hex, strip padding, translate the last two alphabet symbols `U` and `V` to `V` and `W`, and append `Z`. Some archives use uppercase UUID directory names. Streamlux normalizes both forms before resolving links.

REA decompiled the encoder at `0x140d10ad0`, bounded by the PE unwind table to file offsets `0xd0fed0` through `0xd10546`. The output shows five-bit indexes into two case-specific alphabets and a final `Z` or `z`. The uppercase table is at `0x141997100`. The extracted routine has SHA-256 `f30715f7bd6e439d56fa2526870efd95ec7d637f6a8dac7dfbfc698eaddf4425`. The local REA evidence ID is `ev_9844a3988dd8c3f42d6cfd73642e46293148db93410ea8cddae6a7dc1b8a9f02`.

A page manifest stores its bindings in typed controller records. Keypad and encoder actions have separate coordinate maps keyed by column and row. Folder links carry `Settings.ProfileUUID`. Action states carry presentation fields such as `Title` and relative `Image` paths. Streamlux preserves the page and folder relationships, reads the saved state for the key image and title, and translates supported built-in actions.

Every imported folder link was checked against its target in all 14 default profile archives packaged in the Windows installer. Some archives for other hardware contain control coordinates beyond the physical geometry of a Stream Deck +. Streamlux retains those bindings so they remain available on a layout with the required keys or dials.

Direct page jumps use the one-based `PageIndex` in the original page order. A missing destination leaves the action available for reassignment and preserves the original settings. The bundled Multimedia action schema identifies playback, stop, mute, and volume operations by `actionIdx`. Streamlux maps those operations to the host's MPRIS player and WirePlumber volume control. Relative deck brightness and the Stream Deck Plus System Volume dial use five-point steps. The bundled Action Trigger description orders the encoder's slots as counterclockwise, press, and clockwise. Streamlux imports supported native actions in each slot. For a routed encoder, Streamlux imports the active row selected by `Routers`. Inactive encoder rows, preset brightness levels, other platform-specific multimedia operations, and plug-in actions inside encoder slots remain outside this mapping.

The bundled Key Logic container stores its press, double press, and hold slots as child actions in `Actions`. Streamlux keeps empty slots and resolves direct navigation inside the container. Gesture slots run native actions. SDK plugins and nested containers are retained for reassignment. Streamlux uses a 250 ms double press window and a 550 ms hold threshold.

The built-in System Hotkey action schema names `press`, `rotate_left` and `rotate_right` separately. The legacy `Hotkeys` fixtures also show separate left and right turn slots. Streamlux maps supported keys and modifiers, including left and right modifiers where the profile specifies them. The 14 bundled default archives yielded 70 usable shortcut bindings. Empty or unsupported actions retain their original settings. Legacy encoder press slots with an unverified layout remain available for manual assignment. Linux delivery uses XTest on X11 and the desktop's consented Remote Desktop portal on supported Wayland compositors.

The built-in System Text action uses `text`, `typing_mode`, and `send_enter`. Older profiles use `pastedText`, `isTypingMode`, and `isSendingEnter`. Streamlux imported 118 paste bindings from the 14 bundled default archives. Character-by-character modes retain their settings for reassignment. X11 paste uses XTest and GDK clipboard formats. On supported Wayland desktops, paste uses the separately enabled Clipboard interface on the Remote Desktop portal. [Clipboard portal](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Clipboard.html)

The Elgato Open Application action can name an application and carry executable paths, arguments, and hold behavior from another operating system. Streamlux imports the name and settings and prompts for an installed Linux application. The selected desktop entry determines the launch behavior. Imported executable paths, arguments, and hold-to-close behavior require reassignment.

Soundboard Play Audio bindings link `Resources.file` to an entry in the `resources` map in `Resources/manifest.json`. Its `file` value points to an archive member under `Resources/`. Across the 14 bundled default archives, all 15 Play Audio bindings resolved to embedded files, with 11 distinct clips. Streamlux maps the playback mode, fades, volume, and Stop Audio action. Choose a PipeWire output in Streamlux to replace a device saved on Windows or macOS. Bindings with external audio need a local clip or folder. [Elgato Soundboard controls](https://help.elgato.com/hc/en-us/articles/360059017631-Elgato-Stream-Deck-Soundboard)

The bundled Volume Controller profiles contain 11 output dials, two input dials, and two input mute keys. Streamlux maps the 13 dials to separate clockwise, counterclockwise, and press bindings. It uses `volumeStep` for turns and maps `deviceId: default` to the corresponding WirePlumber system default. Bindings with a foreign device ID keep their original settings and ask for a Linux device before running. The import covers input and output device controls. Application volume and the Volume Controller's dynamic mixer retain their plugin assignments. [Elgato Volume Controller](https://help.elgato.com/hc/en-us/articles/10568396413965-Elgato-Stream-Deck-Volume-Controller-Plugin) · [WirePlumber `wpctl`](https://pipewire.pages.freedesktop.org/wireplumber/man/wpctl.html)

## SDK

The Windows binary contains the SDK launch arguments `-port`, `-pluginUUID`, `-registerEvent`, and `-info` next to references to `registerPlugin`. The Linux host implements the public JSON/WebSocket protocol over a loopback socket. It uses the SDK's runtime registration and action-context conventions. [Elgato plugin WebSocket reference](https://docs.elgato.com/streamdeck/sdk/references/websocket/plugin/)

REA 7.1.0 with Ghidra 12.2 decompiled the function at virtual address `0x140223390`. The PE unwind table bounds the function to file offsets `0x222790` through `0x222a71`. The pseudocode shows a sequence of values added to one list. Resolving the instructions' references against the full PE identifies the four launch flags above and the literal `registerPlugin` in that sequence. This focused result covers construction of the child process arguments. It leaves WebSocket handling and Qt imports outside the selected function. The local REA evidence ID is `ev_24edd0804569bdf8112fbbf9d8ec2c560bf823e1b40076962ffae041037c0f2d`.

The function bytes have SHA-256 `214b80f20d12d09b6cedea6655cd9470afa30cd2cc67bb71ed9f36cdffbd4375`. REA imported them as a raw x86-64 range at the original address. The full PE supplies the Windows calling convention, symbols for imported functions, and read-only string data that the raw range omits.

## Linux implementation

Streamlux uses GTK 4 for its interface, libsoup for loopback WebSockets, and the Python Stream Deck library for USB I/O. The Windows application supplies the compatibility evidence. Streamlux ships its own implementation, interface, and sample profile.

The native OBS integration switches program scenes and starts or stops recording through obs-websocket 5. It supports the server's password challenge and waits for recording state events. The packaged implementation was checked against OBS Studio 30.0.2 with obs-websocket 5.3.4 on Linux. Imported third-party OBS actions and other controls retain their existing compatibility behavior. [OBS WebSocket protocol](https://github.com/obsproject/obs-websocket/blob/5.3.4/docs/generated/protocol.md)

Application profiles link to Linux desktop entries. X11 observes EWMH active windows. KDE Plasma Wayland uses a temporary KWin script that reports the active window's desktop identity and class to Streamlux. The selected profile stays active when focus detection is unavailable. Recreate application links for imported Windows or macOS profiles using the Linux application picker. [EWMH active window](https://specifications.freedesktop.org/wm/latest/ar01s03.html) · [KWin scripting API](https://develop.kde.org/docs/plasma/kwin/api/)

On GNOME Shell 46 and 50 Wayland, the bundled per-user extension exposes the desktop identity and window class through a read-only session D-Bus method. Streamlux checks that the Shell reports the same Wayland display. Native Wayland windows and XWayland windows were exercised on both Shell versions. The observer uses the selected profile when the extension is disabled or the overview is visible. [GNOME extension lifecycle](https://gjs.guide/extensions/topics/extension.html)
