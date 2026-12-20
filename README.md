# Streamlux

Streamlux is a native GTK 4 application for configuring and using an Elgato Stream Deck on Linux. It has a virtual deck for editing profiles with no USB device attached.

## Install

Download a versioned package and its checksums from [GitHub Releases](https://github.com/jonasthim/streamlux/releases). **Settings → Streamlux** shows the running version and launcher, and can check for published stable or prerelease updates without installing them.

| Your system | Download and install |
| --- | --- |
| Arch, CachyOS, or Manjaro | Download the `.pkg.tar.zst` and pass its local path to `sudo pacman -U`. |
| Debian or Ubuntu | Download the `.deb` and pass its local path to `sudo apt install`. |
| Fedora | Download the `.rpm` and pass its local path to `sudo dnf install`. |

These packages add **Streamlux** to the desktop menu and install active-seat USB access rules. Reconnect the deck after installation if needed.

For the Arch `makepkg -si` workflow, download the **`streamlux-bin-…-aur.tar.gz`** asset. Extract it into an empty directory and run `makepkg -si` there. The recipe downloads the pinned Arch package and verifies its checksum. Use the copyable command in the current release notes. The portable `-linux.tar.gz` contains an executable tree, so running `makepkg` after extracting it uses any `PKGBUILD` already in your working directory.

For the AppImage, make the file executable and run it with `--install-desktop`. For the `-linux.tar.gz` portable build, unpack it into its own directory and run `./usr/bin/streamlux --install-desktop` there. This adds **Streamlux (Portable)** or uses the existing menu entry if your desktop already registered that AppImage. When started from a registered AppImage, Streamlux restores its profile and plugin file types if the desktop needs them. Keep the registered executable at that location.

When the installed app starts, it restores the native menu entry if an older Streamlux launcher overrides it. The recognized old entry is kept under `$XDG_DATA_HOME/streamlux/launcher-backups`.

If Streamlux is running during an upgrade, opening it from the menu brings that instance forward. Use **Ctrl Q** in the editor or **Quit Streamlux** from the tray, then reopen **Streamlux** to start the installed version. From a terminal in the same desktop session, `gapplication action dev.streamlux.Streamlux quit` also closes the running instance. If the menu still opens an older copy after quitting, run `/usr/bin/streamlux` to open the system package directly. [Release verification](docs/releases.md)

Run `streamlux --doctor` to see which copy your shell and app menu find, which supported USB decks are detected, and whether your user has read and write permission on each USB device node. The same option works with the AppImage and portable launcher and can run from a terminal without a display.

If a selected deck can’t connect, **Activity → USB connection** keeps the reason visible and offers **Retry USB connection**. The error clears when the device connects or the failed deck is unplugged.

## Run from source

Install Python 3.11 or later, GTK 4 and its introspection data, PyGObject, libsoup 3 and its introspection data, HIDAPI with the libusb backend, and DejaVu Sans. On Arch these are provided by `python gtk4 python-gobject libsoup3 hidapi ttf-dejavu`. On Debian 12 or later use `python3 python3-venv python3-gi gir1.2-gtk-4.0 gir1.2-soup-3.0 libhidapi-libusb0 fonts-dejavu-core`.

From this directory, create a virtual environment using the system Python so it can load the distro's PyGObject.

```sh
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install .
.venv/bin/streamlux
```

With `uv`, use `uv venv --system-site-packages --python /usr/bin/python3 .venv` and `uv pip install --python .venv/bin/python .`. A wheel built with `uv build --wheel` can also be installed in that environment.

- `streamlux --preview` opens the virtual editor without accessing USB.
- `streamlux --background` starts with the editor hidden. Launch Streamlux again to open the editor.
- `streamlux --list-devices` lists compatible detected devices.
- `streamlux --panel` opens the on-screen controls.
- `streamlux --toggle-panel` shows or hides the on-screen controls. Use this command for a shortcut in your desktop settings.
- `streamlux --mixer` opens the application mixer in the control window.
- `streamlux --config /path/to/workspace.json` opens a separate workspace. Later commands for that path reach its running instance.
- The first launch opens the first available deck. Later launches wait for the last selected deck or reopen **Virtual preview**, according to your toolbar selection. Choose **Auto-connect** from the preview to accept the first available deck again. If the USB connection drops, pending gestures and sequences started from that deck are canceled. Streamlux repaints the deck and restores its brightness on reconnect. Linux must grant your desktop session access to the USB device. See the [HIDAPI setup in the Stream Deck library documentation](https://python-elgato-streamdeck.readthedocs.io/en/stable/pages/installation.html#hid-backend-setup).

Enable **Settings → Runtime → Start Streamlux when I log in** from the default workspace to start the deck in the background when your desktop session begins. Open Streamlux from the menu to show the same editor. If you move a portable copy or an AppImage, open it from the new location to repair the enabled login entry. Streamlux keeps desktop-managed entries and the target of an installation that is still available. [Desktop autostart specification](https://specifications.freedesktop.org/autostart/latest/)

On desktops with a Status Notifier tray, click the Streamlux icon to open the editor. Use **Saved on-screen panels** in its tray menu to show or hide individual panels while the editor is closed. Check marks show which panels are open. The tray menu also opens the default controls or quits Streamlux. [Status Notifier specification](https://specifications.freedesktop.org/status-notifier-item/latest/)

Use **Settings → Runtime → On-screen controls shortcut → Set shortcut** to show or hide the controls from another app. Your desktop assigns the key in its Global Shortcuts dialog. Streamlux restores a saved binding when the default workspace starts. Portable users need to register the desktop launcher first. You can also assign `streamlux --toggle-panel` in your desktop's shortcut settings. [Global Shortcuts portal](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.GlobalShortcuts.html)

## Configure a deck

Use the toolbar picker to switch between USB decks. Each deck remembers its selected profile, page, and brightness across restarts. When two connected decks share a model name, the picker adds the end of their serial numbers or their USB paths so you can tell them apart. A workspace backup keeps these assignments.

Enable **Settings → Runtime → Keep multiple USB decks active** to leave configured decks running while you edit another deck or use **Virtual preview**. Select each new deck once to configure it. Each active deck routes input and SDK feedback to its own page, and can reconnect independently. The editor and **On-screen controls** follow the toolbar selection.

Use **Switch profile** to choose a destination deck, profile, and optional page. It works on a key, a dial, a gesture, or inside an action sequence. Use **Deck that runs this action** to switch the source deck, or name another active USB deck. Imported Elgato switches that target their source deck follow the deck running the action. Switches that target another Windows device ask you to select the corresponding Linux deck.

Open **Folder settings** on a folder page to return to its parent after a control runs. Set the delay to zero for an immediate return. An individual control can keep the folder open or use its own delay. A sequence completes before the delay begins. An SDK key or dial press sends its release before returning.

Select **Pin to profile** on a key or folder on a top-level page. The binding fills that position on other pages and inside folders wherever it is free. **Customize on this page** creates a local override, and **Restore pinned binding** removes that override. A pinned folder returns to the page that opened it during the deck session. Dials and dial stacks can be pinned as a unit. Set the Neo Infobar scope to **Across this profile** to share a display.

Select a key or dial, assign an action, and choose **Save binding**. Select an empty key to create a folder. Dials support independent press, clockwise, and counterclockwise bindings for native actions. On Stream Deck +, the touch strip shows dial labels, taps activate the underlying dial binding, and swipes switch pages. Choose **Load sample profile** for a working layout.

Select a dial with two free turns and choose **Set up volume dial**. Under **Volume target**, choose **System volume**, **Audio device**, or **Playback application**. Select the device or app if prompted, enter a positive step in percent, and choose **Save binding**. Turn clockwise to raise volume and counterclockwise to lower it by the same step. With a free press slot, the setup adds mute to a dial press or strip tap. On a dial stack, tap the strip to mute while the volume layer is active. If the dial already has a press action, the two volume turns keep it. For a dial that already adjusts volume in one direction, use **Add clockwise volume** or **Add counterclockwise volume** to fill the free turn.

When a dial shows separate actions, click a row in the deck editor to edit that turn or press. The highlighted row matches the **Trigger** field. On a dial stack, the row opens the trigger from the layer shown in the preview.

Drag a dial onto another position on the same page to move it or swap it with another dial. **Arrange dial** offers the same moves and can duplicate a complete dial into an empty position. The turns, press action, stack layers, and selected layer move together. Pinned positions stay in place, and you can duplicate a pinned dial into an empty position.

Use **Share action → Copy dial**, switch to another page or profile, and choose **Share action → Paste dial** on an empty dial. The paste includes the entire stack and copies any linked folders. A shortcut to a page outside the copied folders may need a new destination when you paste into a different profile.

Open **Title appearance** in the key editor to set its font family, style, underline, outline, position, size, and color. Shortcut switches, sequence switches, and two-state SDK keys can style each face independently. Streamlux keeps the requested font name in action shares, backups, and Windows exports, and uses an installed substitute if the family is missing on Linux. Reimport the Elgato profile to recover appearance settings from earlier imports.

Drag keys to rearrange them, or copy a binding and paste it onto another control. Use **Ctrl Z** and **Ctrl Shift Z** to undo and redo profile edits, including after restarting the app. Use **Ctrl K** to find pages and actions across the workspace. Search by an action name, a folder in its path, or a shortcut such as `Ctrl+Shift+F11`. Choosing an action opens its editor, including pinned controls, dial layers, Infobar assignments, and steps inside sequences. On **Activity**, enable **Monitor deck input** to see key, dial and touch events. The monitor lasts for the current session.

For troubleshooting, use **Activity → Pause actions and test input**. Streamlux logs USB input from the selected deck and pauses its bindings. Use **Resume deck actions** when you finish. Leaving Activity or selecting another deck also ends the test. Other decks and on-screen controls can keep running actions.

Use **Toggle on-screen controls** on a key, dial, gesture, or sequence step to show or hide the floating panel. In the editor, **Ctrl Shift K** does the same. The panel follows the active deck. Hiding it stops pending sequences launched from that panel and keeps the USB deck running.

To use a keypad plugin on a dial, select **Press or tap**, **Turn clockwise**, or **Turn counterclockwise**, then pick an action marked **Keypad**. Each turn detent sends a key press and release for that direction. Pressing the dial or briefly tapping its strip runs the press assignment. On a dial stack, press selects the layer and a short tap runs the layer's press assignment. Reimport an older Elgato Action Trigger to recover its keypad plugin assignments.

Select a key or dial and open **Share action** to export or import one control. Streamlux shares use `.streamlux-action`. You can also import an Elgato `.streamDeckAction` or drop either file on a matching key or dial in the editor. A share includes the selected folder and its nested folders, or all bindings in the selected dial or stack. Streamlux exports include artwork, attached plugin files, individual Soundboard clips, and custom timer alarms. Reassign links to external pages, profiles, or local folders when those targets are unavailable on the destination.

Use **Share action → Export for Elgato on Windows** for the `.streamDeckAction` export preview. It can write compatible keys, dials, stacks, folders, sequences, artwork, and embedded resources. If a binding cannot be translated, Streamlux identifies it before saving. For example, a Linux application or command has no automatic Windows target. An imported Windows path can be exported using its original value.

Use **Export profiles → Export Streamlux profiles** to bundle selected profiles, including their artwork, individual sounds, plugin resources, and preview settings. Select **Include destinations linked by Switch profile** to collect linked profiles automatically. Use **Import profile** to add the bundle to an existing workspace in one undoable edit. Switches between bundled profiles follow the new copies. The review lists destinations and application links that need reassignment.

Use **Export profiles → Export Elgato profile** for a complete `.streamDeckProfile` preview. Choose a target deck to preserve the layout, page order, internal jumps, folders, pinned controls, and compatible actions. Windows puts Back at the top-left of each folder. The export review shows any moves needed to keep the action from that key and lists omissions when a folder is full. The Windows export keeps supported original Open targets, including the bundled `notepad`, `calc`, and `mspaint` shortcuts. Review the changes before saving, then select a compatible deck in Elgato before opening the file.

Use **Export profiles → Export Elgato backup** to save selected profiles in a `.streamDeckProfilesBackup` file. Choose each profile's target deck. Include both ends of a same-deck profile switch to keep its destination. Review the profiles and any controls that need reassignment before saving. Restoring the backup in Elgato Stream Deck replaces its existing profiles. [Elgato backup and restore](https://help.elgato.com/hc/en-us/articles/360048424432-Elgato-Stream-Deck-How-to-Back-Up-and-Restore-Profiles)

When importing an Elgato backup into Streamlux, choose which profiles to add. Enable **Include profiles linked by Switch profile** to collect their destinations from the same backup. The review shows unresolved destinations before the profiles are added. One undo removes the imported group from the workspace.

Enable **Keep original Windows application** to return an imported Smart Profile to a Windows installation that uses the same executable path. The export review shows the path being included. Workspace backups preserve the original path. Streamlux profile bundles carry the application name for setup on another machine.

Enable **Fit extra keys and dials to the target deck** to move compatible assignments that fall outside the selected layout. Streamlux keeps page and folder shortcuts on their original page and can move ordinary keys or dial assignments into spare positions in existing folders or into new **More** folders. It can also fit a folder’s original top-left action when Windows needs that key for Back. Dial turns, presses, and stack layers move together. Pins and their page overrides move together when there is a position available across the profile. Streamlux can reserve that position first when a folder also needs to move its top-left action. The review lists the new positions and explains why any remaining dials could not be exported. The moves apply to the exported copy.

To adapt a profile for Linux, choose **Fit profile to deck** under **Profiles**, select a target, and review the new positions before creating a copy. Keys and dials use open positions and move into **More** folders when a page needs extra space. A dial moves with its turns, press action, stack, and selected layer. Page shortcuts stay on their original page. The review lists controls that still need a larger layout. **Undo edit** removes the fitted copy and returns to the previous selection.

Page icons appear beside page names in the editor. Open **Edit profile and page** above the deck to choose or remove an icon. Imported page artwork travels with Streamlux profile bundles, workspace backups, and Windows profile exports. Reimport an older Elgato archive to recover its page icons.

Open **Icon library** from a binding's image controls or **Edit profile and page**. Use **Add icon pack** to install an Elgato `.streamDeckIconPack`, then search by name or tag and select an icon. Save the binding or page to apply the selected artwork. Streamlux keeps installed packs locally and includes the assigned artwork in profile bundles and workspace backups. GIF, animated WebP, and animated PNG loop when assigned. Reselect any artwork saved in earlier versions to recover its original animation.

The Windows preview includes left-half, right-half, and maximize window actions, local or named-zone clocks, and volume steps, presets, or mute for default and imported audio devices. A dial can share a step in both directions and use a separate press action, such as a fixed volume preset. For an imported dial assigned to a specific device, choose a Linux device from the press binding and keep **Use this target for both turns and mute** checked. Windows export retains the imported device assignment. Custom volume steps and presets use Elgato's Volume Controller plugin on Windows. The standard five-point system dial with mute uses the built-in Multimedia action.

Elgato **Auto Software Detection** keys open Streamlux's application mixer. It starts with system volume and adds apps as they start playing audio. Turn a dial clockwise to raise volume, turn it counterclockwise to lower it, and press it to mute or unmute. The key's editor can change the volume step and show or hide system volume. Use **Exit mixer** to return to your profile. Older Streamlux workspaces upgrade supported Elgato volume keys and dials when they open.

The deck can follow the focused application on X11, KDE Plasma Wayland, and GNOME Shell 46 or 50 Wayland. Select a profile, open **Settings → Application profiles**, choose an installed application, and enable automatic switching. The profile selected in the editor is the fallback for unlinked apps. The editor keeps its selection and unsaved changes while the deck switches, and the bottom bar shows the deck's active profile. Switching continues when the editor is hidden if **Keep the deck active when I close the editor** is enabled. An automatic profile remembers its current deck page for that session.

On GNOME Wayland, use **Settings → Application profiles → Install GNOME integration**. Sign out and back in, then enable **Streamlux App Profiles** in GNOME Extensions or use `gnome-extensions enable streamlux-app-profiles@jonasthim.github.io`. The extension is installed for your user and reports the focused application's desktop ID and window class. The selected profile is used in the GNOME overview and when the extension is disabled.

An **Action sequence** runs ordered actions and waits. Choose whether a launched program should exit before proceeding. The activity panel records each step. The dock offers a stop control while a sequence runs. A failed awaited step stops the sequence.

Sequences, sequence switches, and random actions can use compatible keypad plugins. Choose a plugin in the step editor and select its state if it offers two. Streamlux continues after sending the SDK events. Add a delay after a plugin step if the next action depends on its external effect.

Open **On-screen controls** from the editor toolbar, press **Ctrl+Shift+K**, or use the Streamlux launcher’s **Open on-screen controls** action. The window follows the active deck profile and page and runs your keys and dials with or without a USB deck. The editor can stay hidden while the controls are open.

Use **Settings → Saved on-screen panels → Add panel** to open several panels at once. Each panel keeps its own profile, page, position and display options. The toolbar’s **Saved on-screen panels** menu can show or hide them individually. In the default workspace, open the keyboard menu next to a saved panel and select **Set shortcut**. Your desktop assigns the key and Streamlux restores it when it starts. **Copy shortcut command** also works with desktop launchers and other workspaces. Saved panels travel with workspace backups. Global key assignments belong to the desktop.

If you delete a panel’s profile, the panel keeps its name, appearance, and shortcuts. Undo the deletion to restore its original assignment or use **Choose profile…** to assign another one. A **Toggle on-screen controls** action with **Profile when opening** set can also assign that profile and reopen the panel.

Assign **Toggle on-screen controls** to a key or sequence step to open or hide a panel from another deck. Choose **This panel**, **Main controls**, or a saved panel by name. **Profile when opening** can switch the destination before it appears. Imported Elgato actions with a Windows device target can be assigned to a local panel in **Review profile setup**.

Open **Display options** in the on-screen controls to hide unassigned keys and choose a small, standard, or large key size. Assigned and pinned keys keep their layout and actions. Streamlux saves these display options with the workspace, including in workspace backups.

Set **Opacity** from 40% to 100% to see the desktop behind the controls. Transparency on X11 requires a compositor. Use **Frame color** to pick a color and **Reset frame color** to restore the theme’s frame.

On smaller displays, the panel fits its window to the available space and keeps the title bar and page navigation visible. Scroll to reach the rest of the keys, dials, or display options. Opening **Display options** scrolls to the settings. The selected key size remains in effect.

Use the search icon in a panel’s title bar to find an assigned key or dial by name, action, or page. The finder includes pinned keys and the active layer of each dial. Choose a result to open its page and highlight the control on that panel. On GTK 4.12 or later, use the up and down arrow keys from the search field and press Enter to choose the selected result.

Enable **Hide after running an action** in the same menu to dismiss the controls after use. Sequences finish and held keys release before the panel hides. Page navigation and dial layer selection keep the controls available for your next action. An action failure stays visible in the panel.

Enable **Hide when the pointer leaves** to dismiss the controls when you move off the panel. This starts after the pointer has entered the panel. Returning within a quarter second keeps it open, and the panel stays visible while you adjust Display options or finish a running sequence.

On X11 and Wayland desktops with GTK4 Layer Shell, use **Panel position** to dock the window near the top or bottom of a display. Pick a corner or the center, then choose a **Display** or leave it on **Automatic**. Streamlux saves the display connector in the workspace so it can return to that output when it is available. Standard Wayland windows use the compositor's placement. [GTK4 Layer Shell](https://github.com/wmww/gtk4-layer-shell#supported-wayland-compositors)

Choose **Near pointer** in **Panel position** to summon the controls next to the cursor whenever they open. It works on X11 and KDE Plasma Wayland with GTK4 Layer Shell. If that display is disconnected, moved, or resized while the controls are open, Streamlux checks the pointer again and places the controls in the current work area. The shortcut and launcher can both open the controls in this mode. [KWin scripting API](https://develop.kde.org/docs/plasma/kwin/api/)

The editor and on-screen controls expand to fit assignments across every page of the profile, including Neo Infobar controls. In **Virtual preview**, imported profiles use their recorded device model when available. Choose **Settings → Device preview** to save a different model for this profile, or return to **Use profile layout**. Virtual controls beyond the physical deck remain available in the editor and on-screen controls.

Use **Settings → Device preview → Custom key grid** to set between one and eight rows and columns per profile. Virtual preview uses that grid in the editor and on-screen controls, with the profile’s dials and Info Bar. When keys need to move to fit a smaller grid, review the changes before creating a fitted copy. Use **Reset grid** to restore the selected device layout.

On **Stream Deck Neo**, the two Touch Points change pages. The left Touch Point returns to the parent from the first page in a folder and exits the application mixer from its first page. Select the Infobar below the editor grid to choose a profile and page readout, a larger page number, a world clock, or an installed Neo plugin action. The deck, editor, and on-screen controls share the active Infobar. Reimport a Neo profile to recover its page indicator or plugin assignment.

On **Stream Deck Pedal**, assign actions to the left, center, and right pedals. Use **Stream Deck Pedal** in the profile preview picker to configure them without USB, or choose it as the target when exporting an Elgato profile for Windows. The Pedal can run alongside a visual deck in simultaneous USB mode. Its inputs stay active when a deck display sleeps.

On **Stream Deck Studio** over USB, the editor and on-screen controls use two rows of 16 keys and two dials. Assign **Control application audio** to a dial to show the application's level on its ring. Amber indicates some or all playback streams are muted, and the ring shows the highest stream level. Use a Streamlux profile bundle to share the Studio layout. Elgato's documented Studio workflow uses Bitfocus. [Elgato profile support](https://docs.elgato.com/stream-deck/profiles/getting-started/)

The **Galleon 100 SD** connects over USB. Streamlux configures its 12 LCD keys and two dials, and the upper display highlights the active dial layers. Assign **Control application audio** to a dial to show the application's volume in four steps on its LED ring. The ring turns amber if any playback stream is muted. Hold a dial for three seconds and release to switch layers, or use **Switch** in the on-screen controls. A tap runs the selected layer's press action. The 100 SD and PRO 80 SD also have their own preview layouts and Windows profile export targets. Packaged checks for 100 SD use simulated USB reports. [Elgato’s Galleon dial guide](https://www.elgato.com/us/en/explorer/products/stream-deck/galleon-100-sd-built-in-stream-deck/)

Focus the destination app before using an on-screen keyboard shortcut, typing or paste action, or window placement. X11 can keep that focus when you click the controls. On Wayland those actions require a compositor that supports Layer Shell and the optional GTK4 Layer Shell library, available as `gtk4-layer-shell` on Arch. [GTK4 Layer Shell](https://github.com/wmww/gtk4-layer-shell#supported-wayland-compositors)

An **Action sequence switch** alternates between two sequences on a key or a dial's press or tap binding. Edit the two sequences independently and give each its own title and image. The switch saves the next sequence after the current one completes. A failure or cancellation keeps the current sequence selected. Steps that already ran still take effect.

A **Random action** draws one item from an editable list on each key press or dial press or tap. Turn on **Avoid repeating the last choice** to exclude the last successfully run item when the list has at least two choices. Streamlux saves that choice with the binding.

**Key gestures** assigns a native action or keypad plugin to a press, double press, or hold on one key. Use **Edit gestures** to assign each slot and **Run gesture** to try a saved slot. The single press runs on release, with a 250 ms wait when a double press is assigned. A hold starts at 550 ms. A held plugin receives its release when you lift your finger, change pages, or lose the deck. Reimport older Elgato Key Logic actions to recover their plugin assignments.

**Launch application** lets you search the applications in your desktop menu, select one, and save it on a key or dial. It is also available in action sequences and key gestures. **Run program** takes an executable and arguments, with shell-style quoting for spaces. File and website actions use `xdg-open`. Volume and mute use WirePlumber's `wpctl`.

Use **Keyboard macro** to record or edit key presses and releases in the editor. A macro preserves held modifiers across multiple keys, and you can assign it to a key, dial, gesture, or sequence step. If an Elgato Stream Deck 1.0.0.708 Macro Key contains two supported event lists, Streamlux keeps both and plays the originally active list until you change **List to play** and save the binding. On Wayland, allow keyboard control in Settings before running a macro.

If an existing macro has a single list, use **Add list from Elgato layout…** and choose the original `.iic` file. Preview the saved events, add the list, and save the binding. The current list stays selected until you change **List to play**.

**Play / pause**, **Next track**, **Previous track**, and **Stop playback** control MPRIS players directly over the session bus. Choose a player for a key, dial, gesture, or sequence step, or leave it on **Automatic**. Automatic selection follows a running playerctld session when available, then prefers a playing or recently active player. Keys show the selected player's playing, paused, or stopped status. A Windows profile export uses the standard media action when the binding is set to **Automatic**. [MPRIS player interface](https://specifications.freedesktop.org/mpris/latest/Player_Interface.html)

On a key, enable **Hold to close this app’s windows** to launch on a tap and request a normal window close after a 550 ms hold. You can use it on the hardware or in **On-screen controls**. Elgato Open Application bindings with a normal quit on hold pick up this option, including in existing workspaces. Choose an installed Linux app if the imported binding is unassigned.

A green badge on an **Open application** key shows when Streamlux detects that app running. The app can be started from the deck or from the desktop. Enable **Bring an existing window to the front** to reuse an open application window, including a minimized one. Streamlux launches the app if it has no matching window. This option also works in action sequences, which wait for an existing window to gain focus before continuing. On GNOME Wayland, install or update **Streamlux App Profiles** from Settings and reload the extension.

**Close application windows** asks the desktop to close the selected application's normal windows, including windows on other workspaces. The application can present its usual save prompt. The action works on X11, KDE Plasma Wayland, and GNOME Shell 46 or 50 Wayland with the updated Streamlux GNOME integration. Imported Elgato **Close** actions show the original target and ask you to choose an installed Linux application. Exporting to Elgato preserves the saved Windows path and **Force quit** setting.

**Open website** uses **System default** or a browser you select from the installed web handlers. You can enter a full HTTP or HTTPS address or a hostname such as `example.org`. New hostname bindings use HTTPS. An imported Elgato binding keeps its original address and asks you to choose a Linux browser if the source profile specified one. An imported Edge shortcut becomes a **Launch application** binding with Microsoft Edge suggested in the app picker.

**Keyboard shortcut** sends a key combination to the focused app. Choose **Record shortcut** or type a value such as `Ctrl+Shift+S`. You can also record or type modifiers alone, such as `RightCtrl` or `LeftCtrl+RightShift`. Shortcuts work on keys, dials, key gestures, and sequence steps. On X11, Streamlux resolves symbols such as `@` through the active keyboard layout, including AltGr where required. On Wayland, open **Settings → Desktop input** and approve the desktop prompt before sending shortcuts. Permission lasts for the Streamlux session. Keyboard control requires a Wayland backend with the Remote Desktop portal or the XTest library on X11. For source and portable builds on X11, install `libxtst` on Arch, `libxtst6` on Debian or Ubuntu, or `libXtst` on Fedora.

Elgato exports preserve left and right modifiers and modifier-only chords. A dial with keyboard shortcuts and one shared appearance exports as an Elgato **Hotkey** dial. Dials with per-direction appearances use **Action Trigger** so each face is preserved.

Windows shortcut export keeps keypad Enter and keypad Clear distinct from the main Enter and Clear keys. Keypad Separator remains available for Linux shortcuts and requires reassignment for a Windows export.

**Keyboard shortcut switch** alternates between two shortcuts each time you press a key or press or tap a dial. Give each shortcut its own title and image to show which one is next. Streamlux saves the next shortcut after the desktop accepts delivery. A failed shortcut stays selected so you can retry it.

**Paste text** sends multiline text to the focused app. It defaults to `Ctrl+V`. Set a different **Paste shortcut** for apps such as terminals, and enable **Press Enter after pasting** if you want to submit the text. Streamlux restores the previous clipboard formats after the paste and keeps any new selection you copy in the meantime. On a Wayland desktop with clipboard portal support, use **Settings → Desktop input → Allow keyboard and clipboard control**. Copy something once after granting access if your desktop only reports clipboard changes. Keeping a restored selection after Streamlux exits depends on your desktop's clipboard manager.

Streamlux waits for a clipboard transfer before restoring the previous selection and sending the optional Enter. If nothing reads the temporary selection within 2.5 seconds, Streamlux restores the clipboard and skips Enter.

An original Elgato 1.0.0.708 **Paste String** key imports as **Paste text**, preserving Unicode, line breaks, and spaces. Enable **Press Enter after pasting** in the editor when you want to send Enter after delivery.

**Type text** sends keystrokes to the focused app and leaves the clipboard intact. Assign up to 4,096 characters and optionally send Enter at the end. On X11 the characters must be available in the active keyboard layout. On Wayland allow keyboard control in **Settings → Desktop input**. Supported characters depend on the desktop's Remote Desktop portal. Elgato profiles set to **Simulate typing** import as **Type text** and retain that mode on Windows export.

On X11 and when focus integration is available on Wayland, a paste checks that the original window still has focus before sending the paste shortcut and again before sending Enter. If Streamlux detects a focus change, it restores the clipboard and skips any remaining keystrokes. On KDE Plasma and GNOME Shell 46 or 50 Wayland, the same check stops queued typing after the current keystroke is released. On GNOME, update the optional extension in **Settings → Application profiles → Install GNOME integration**, then sign out and back in to load it.

**Mouse wheel** scrolls the application under the pointer. Choose a direction and the number of wheel steps per press or dial detent. Assign opposite directions to the two turn slots to make a scroll dial. Set **Direction while pressing the dial** in either turn slot to switch axis or direction without changing layers. Reimport an Elgato profile to recover its default Mouse Wheel dial. It scrolls vertically when turned and horizontally when pressed and turned. Wheel actions also work in key gestures and sequences. Keep the pointer over the app you want to scroll while using the physical deck. On supported Wayland desktops, select **Settings → Desktop input → Include mouse wheel control**, then choose **Allow keyboard control** or **Allow keyboard and clipboard control** and approve the desktop prompt.

**Play sound** plays a local clip or picks a random clip from a folder. Each binding has its own output, volume, fades, and playback mode. A sequence can wait for a clip to finish before proceeding. **Stop soundboard** stops audio started by Streamlux. Native packages include the GStreamer playback dependencies for WAV, FLAC, MP3, and AAC in M4A. Source and portable builds need the system's GStreamer playback, good, libav, and PipeWire plug-ins, the Gst introspection data, and the PipeWire utilities in a running PipeWire session.

When an imported sound names a Windows output, open its binding and choose a Linux output or **System default** before playing it. Streamlux keeps the Linux display name in the editor and uses the original Windows output when exporting the sound back to Elgato.

To set up a volume dial, select it, choose **Adjust volume** or an audio-device or application step, and save with **Use both turns and press to mute** enabled. With a positive step, clockwise turns raise the volume and counterclockwise turns lower it. Press the dial or tap its strip to mute. The control panel offers the same three inputs and shows **Mute** or **Unmute** on the strip. Scroll up or down directly over a volume dial in **On-screen controls** to turn it clockwise or counterclockwise. On a dial stack, pressing the dial cycles layers and tapping the strip mutes the active volume layer. Turn off the option to edit one trigger at a time.

If an existing dial has one volume direction assigned, select the dial and choose **Add counterclockwise volume** or **Add clockwise volume**. The added turn uses the saved step and audio target. Your press or tap action stays in place. The same buttons are available for individual layers in a dial stack.

For matching volume turns with a separate press or tap action, select either turn and save with **Use both volume turns** checked to edit their shared step.

When a dial uses several audio targets, each action shows its own level or mute state in the editor, on-screen controls, and the Plus or Plus XL touch strip.

A named audio device keeps the name shown in the picker when you save its binding. Open an older binding and select the device in the picker to replace a PipeWire ID with its display name. You can also give the action a custom title.

The audio device picker updates as inputs and outputs connect or disconnect. Devices with the same display name include their PipeWire IDs, and a saved device shows as unavailable until it returns.

A volume dial shows its current level and mute state in the editor, on-screen controls, and the Stream Deck + strip. A default-device dial follows the current Linux input or output. A dial assigned to a named device follows that device when it returns after disconnecting. When the actions address different audio targets, each turn shows its own target and state in the on-screen tooltip.

Imported Elgato **Manual Software Detection** volume dials and keys use the native Linux audio controls. To link an imported dial to a Linux playback application, open its press binding, choose the application, and save with **Use this target for both turns and mute** enabled. The picker updates as applications start or stop playback. Imported **System** volume actions use the default Linux playback output.

Rapid turns on the same volume control share a queue entry while the audio service catches up. Consecutive steps in one direction combine. Reversals, mute, and preset presses are applied in order, even when a turn reaches 0% or 100%.

**Control audio device** adjusts volume, sets a percentage, or changes mute for a playback output or recording input. Choose a named device to keep controlling it when the system default changes. If a named device is offline, Streamlux reports it in Activity. Audio device controls use WirePlumber.

**Control application audio** adjusts or mutes a selected app’s playback streams. Start playback in the app, select it in the binding editor, and choose a volume step, fixed percentage, or mute operation. You can use the action on keys, dials, or in sequences. The saved target works again after the app restarts and resumes playback. With multiple streams, **Toggle mute** mutes them together if any is unmuted and unmutes them together when all are muted.

**Control audio device** keys and dials show the selected input or output’s live level and mute state. **System default** follows the current default device. A binding assigned to a named device follows that device when it returns.

Application audio faces show live volume and mute status in the editor, on-screen controls, and on the deck. Streams with different levels show a range. **Some muted** means the app has both muted and unmuted streams. Changes in your desktop mixer update the faces too.

Assign **Cycle audio output** from **Audio and media** to switch between PipeWire outputs in name order. The key shows the current output. Assign it to both dial turns to step forward clockwise and backward counterclockwise. WirePlumber applies your choice as the desktop’s default playback device.

Open the **Application mixer** from the toolbar, the desktop launcher, or a key or dial assigned to **Open application mixer**. It finds apps with active playback streams and gives each a volume control and a mute control. On a device with dials, turn to adjust volume by five percentage points and press or tap to toggle mute. On keys-only decks, use **−**, the app key, and **+**. On a three-key Pedal, tap an outer pedal to adjust volume, double-tap it to change pages, or hold it to exit. App positions stay fixed until you exit the mixer, even if playback stops. **Exit mixer** returns to the current profile.

Enable **Show only apps with active playback** on a mixer key or dial to hide controls for apps with no running playback stream. Each app keeps its slot until you exit the mixer. Its controls return to that slot when playback resumes.

Open **Application channels** on an **Open application mixer** binding to pin an app at either edge of the mixer or hide it. Start playback in an app to add it to the list. Pinned apps keep their dial slots across pages while there is room, and other apps remain available in the page rotation. Hidden apps still follow the mixer’s solo and restore behavior. Apply the changes and save the binding to keep them in the profile.

Assign **Application mixer channel** to the press action of each dial you want to use on an existing page. Those dials adjust and mute playback as soon as the page opens, and the original keys remain available. Existing clockwise and counterclockwise assignments take priority for their own directions. With more than one mixer page, swipe the strip over the mixer dials or tap its bottom bar to page through apps.

**Place focused window** moves the active window to the left half or right half of its monitor, or maximizes it. It works on X11, KDE Plasma Wayland, and GNOME Shell 46 or 50 Wayland. On GNOME, use **Settings → Application profiles → Install GNOME integration**, then sign out and back in to load the installed extension.

**Dial stacks** let one dial control several things. Select a dial and choose **Create dial stack**. Add layers and assign clockwise, counterclockwise, and tap actions to each. Press the physical dial or the on-screen dial to switch layers. Tap the physical strip or use the action button above the on-screen dial to run the active layer's tap action. **Show layer position** displays the active layer on the strip and in the on-screen controls alongside live readings or plugin artwork.

**Action wheels** put several key actions on one dial. Choose **Create action wheel** and add actions. Assign still or animated artwork with **Choose image** or **Icon library**, then save the binding. The editor, on-screen dial, and supported USB display show the selected action's artwork. Turn the dial or tap the strip's side arrows to select an action. Press the dial or tap the center to run it. In the on-screen controls, scroll over the dial or click an arrow to select, then click the center to run the selected action. **Reverse dial rotation** applies to both the physical dial and the on-screen controls. Compatible keypad SDK plugins can run from a wheel.

**World clock** displays live time on a key or in a dial's touch-strip area. Enter one or more IANA time zones such as `Europe/Stockholm`, or use `Local` for the host's time. Choose a digital 12-hour or 24-hour face, or an analog face. Press a key to cycle its zones. On a dial, tap or turn to cycle zones when the dial has a free turn binding. Imported clocks keep their zones. Portable users need the host's `tzdata` package for named time zones.

Assign **CPU usage**, **Memory usage**, or **Network traffic** to keep an eye on the Linux host from your deck or its on-screen controls. Select an interface for the network key or use **All except loopback**. Its two lines show incoming and outgoing bytes per second. The keys refresh while visible, and pressing one shows the current reading in Activity. Digital clocks can show seconds. Streamlux maps a Monitor key from a 1.0.0.708 layout to the corresponding native display. [Linux procfs](https://docs.kernel.org/filesystems/proc.html) · [Linux interface statistics](https://docs.kernel.org/networking/statistics.html)

**Countdown timer** shows the time left on a key or the touch strip. Tap to start, pause, or resume. Hold the control or choose **Reset timer** to clear the run. Set a chime, a local audio file, or a silent alert. Timers keep running across page changes and while Streamlux is hidden. Editing a binding resets its timer. Workspaces and backups keep timer settings, and each run lasts for the current Streamlux session.

**Set deck brightness** applies a whole percentage from 0 to 100. Assign it to a key, a dial trigger, a key gesture, or a step in an action sequence. To adjust brightness in both directions, assign **Adjust brightness** to a dial and save with **Use both turns** enabled. A positive step raises brightness clockwise and lowers it counterclockwise. The dial’s press assignment stays in place. Use the mouse wheel over a brightness dial in **On-screen controls** to turn it.

An imported Elgato Brightness dial moves to the next 5% increment, and holding the center while turning adjusts by one percentage point. Save a custom step with **Use both turns** enabled to use fixed increments in both directions.

**Sleep deck** shows the configured screensaver or blanks the display. Choose **This deck**, **All connected decks**, or a specific deck. Sleep actions imported from Elgato can sleep all decks or be assigned to a local deck. The first key press, dial input, or touch wakes that deck and restores its brightness and layout without running a binding. You can also use **Wake deck** in the editor.

Set **Settings → Runtime → Sleep deck after inactivity** to start sleep automatically after a period without deck input. The setting is saved in the workspace and runs while the editor is hidden if background operation is enabled. It defaults to **Never**.

Open **Settings → Deck screensaver** to choose a PNG, JPEG, WebP or animated GIF. The artwork spans the keys and the touch strip or Neo Info Bar. Choose **Fill display** to crop or **Fit entire image** to keep the whole picture. Idle brightness is capped at the deck's current brightness. Use **Preview on deck** to try the screensaver. Workspace backups include the selected artwork.

Enable **Start when the session locks** to start the screensaver or blank the connected decks when Linux reports a lock through logind. Streamlux ignores deck input during a reported lock. Unlocking restores the decks that went to sleep because of the lock. A deck put to sleep manually or by the inactivity timer keeps its usual wake behavior after unlock.

After Linux resumes from suspend or hibernation, Streamlux refreshes the deck displays and keeps sleeping decks asleep. Connected SDK plugins receive a wake event and an appearance update for each active action. A key held through suspend can run again after you release it and press it again.

In OBS, open **Tools → WebSocket Server Settings** and enable the server. In Streamlux, open **Settings → OBS Studio**, enter the port and password, test the connection, and save. Streamlux keeps connection settings in a user-only file outside the workspace archive.

Use **OBS switch scene**, **OBS toggle input mute**, or **OBS toggle recording** to control the local OBS session. Assign **OBS start streaming** and **OBS stop streaming** to separate controls, or use **OBS toggle streaming** on one control. Start and Stop leave OBS alone when it is already in the requested state. OBS manages the destination in its own streaming settings. A sequence waits for OBS to confirm stream and recording changes before advancing.

On a recording or streaming toggle key, enable **Hold for 1 second to run** to require a deliberate press. This option also works on the floating controls. Recent Elgato profiles bring Record, Stream, Replay Buffer, and Replay Buffer Save into the native integration. Their Multi Actions keep explicit Start and Stop steps.

Use **OBS toggle Studio Mode** to switch between the standard OBS view and its separate Preview and Program views. **OBS enable Studio Mode** and **OBS disable Studio Mode** set a specific state. On keys, the live badge and optional separate appearances follow changes made in OBS itself. A sequence waits for OBS to confirm the new state before continuing.

In Studio Mode, use **OBS select Preview scene** to prepare a scene, then **OBS take Preview live** to send it to Program with the current transition. The Preview key shows which scene is staged. A sequence waits until the transition finishes and OBS confirms the expected scene is on Program.

Set **Return scene when already active** on an **OBS switch scene** action to use a second scene. The key picks the return scene when its main scene is already on air. It selects the main scene from every other scene. The same setting works on dials and sequence steps.

Enable **Replay Buffer** in the OBS output settings. Use **OBS toggle replay buffer** on one control, or assign **OBS start replay buffer**, **OBS save replay**, and **OBS stop replay buffer** separately. OBS sets the buffer length and recording destination. Streamlux shows the saved file after OBS confirms it and waits for that confirmation before advancing a sequence. **Review profile setup** shows the original duration of imported Game Capture Flashback keys.

Assign **OBS save scene screenshot** to capture the active program scene as a full-size PNG. Streamlux reports the saved file before a sequence continues. Set a destination under **Settings → OBS Studio → Screenshot folder**, or leave it blank to use the **Streamlux** folder in your Linux Pictures directory. For an imported Game Capture Screenshot key, open **Review profile setup** to find and reassign it.

Use **Choose OBS scene source** to select a scene or group and the specific source instance to control. Choose **Toggle**, **Show**, or **Hide**. Open the saved scene collection in OBS before running the action. If you rename or replace the source in OBS, choose it again in Streamlux.

Scene, input mute, and source visibility keys show live OBS status in the editor, floating controls, and on the deck. A filled badge means the scene is on air, the input is unmuted, or the source is visible. An outline shows the opposite state. An amber badge means Streamlux cannot confirm the state. Hover over the key on screen to read its status.

Recording, streaming, and replay keys also show live output status. A filled badge means the output is running, and an outline means it has stopped. Amber dots show a transition. A pause symbol shows that a recording is paused. Hover over an on-screen key to read the state.

Enable **Use separate OBS appearances** to give active and inactive states their own titles, images, and title styles. The editor starts both states from the key’s current appearance. Choose which state to show when OBS is unavailable. Turning off separate appearances keeps that fallback as the shared appearance.

Profiles from Elgato Stream Deck 5.2 can bring their standalone OBS keys into the native integration. Use **Review profile setup** to select local scenes, audio inputs, and scene sources. Recording and streaming use the outputs configured in your local OBS. A Windows profile export keeps the original Elgato OBS action and settings. Reimport the Elgato archive to convert OBS keys imported by an older Streamlux release.

For the original Elgato Stream Deck 1.0.0.708 app, export the layout from **Preferences → Layout → Export** and open the `.iic` file with Streamlux. The preview uses the original 15-key grid and restores folders, key titles, embedded images, website links, media keys, Hotkeys, and both faces of Hotkey Switch. Use **Review profile setup** to choose local files, applications, and OBS targets. The review shows the original numbered Game Capture scenes and takes you to the key editor, where you can select the suggested OBS action. Assign your commentary microphone and confirm the recording and streaming actions in the editor. Reimport a layout added in an earlier release to recover its original scene numbers.

If the original layout includes a saved OBS Scene, Mixer Audio, or Source target, open its scene collection in OBS and use **Match saved OBS target** in the binding editor. Review the match and save the binding to use it. If the names have changed or multiple source instances share a name, choose the local target manually. Reimport an older layout to recover the original OBS names.

When an original OBS key has two appearances, Streamlux keeps both titles, images, and title styles. Choose the appearance for each state in the binding editor. **Appearance when OBS is unavailable** sets what the key shows until its live state is confirmed. Reimport an earlier layout to recover its second appearance.

Original Game Capture Record and Stream keys also keep both appearances. Confirm their OBS replacements under **Review profile setup** to use them on Linux.

For a **TipeeeStream scene element**, enter your account API key under **Settings → TipeeeStream**, test the connection, and save. Choose a scene and an element with a trigger configured in TipeeeStream. Assign it to a key, dial, or sequence step. Streamlux reports when it has sent the trigger. TipeeeStream controls the effect on the scene. The API key stays in local settings outside workspace backups and shared profiles. For an imported Scene Element key, use **Review profile setup** to find and reassign it. [TipeeeStream remote actions](https://api.tipeeestream.com/api-doc/remote)

To display a live **Twitch viewers** count, register a Public app in the Twitch Developer Console using the redirect URL shown under **Settings → Twitch**. Enter its Client ID and complete sign-in in your browser. Leave the key’s **Twitch channel** field blank to display your channel, or enter another channel’s login. Streamlux refreshes visible keys about every 30 seconds. Press the key to refresh sooner. The display distinguishes zero viewers from an offline stream. Use **Review profile setup** to reassign an imported Viewers key. [Twitch app registration](https://dev.twitch.tv/docs/authentication/register-app/) · [Twitch stream counts](https://dev.twitch.tv/docs/api/reference/streams/#get-streams)

Use **Twitch chat message** to send a saved message. Enable **Send chat messages** when connecting your Twitch account. For **Twitch slow chat** and **Twitch subscriber-only chat**, enable **Change slow and subscriber-only chat**. The account must be the broadcaster or a moderator for the selected channel. Both actions read the channel’s current setting before toggling it. Slow chat can be set to 3–120 seconds. Leave **Twitch channel** blank to use the signed-in channel. Assign any of these actions to a key, dial, or sequence step. **Review profile setup** helps reassign the three original Elgato chat keys. [Twitch chat messages](https://dev.twitch.tv/docs/api/reference/chat/#send-chat-message) · [Twitch chat settings](https://dev.twitch.tv/docs/api/reference/chat/#update-chat-settings)

Slow chat and subscriber-only keys show the current channel setting on the deck and in the editor and floating controls. Status refreshes every ten seconds with a connected Twitch account. **Use separate Twitch appearances** lets you set the title and artwork for each state and choose the appearance when Twitch is unavailable. Reimport a 1.0.0.708 layout to recover both appearances of the original Slow Chat and Sub Chat keys. [Twitch chat status](https://dev.twitch.tv/docs/api/reference/chat/#get-chat-settings)

Assign **Compose post on X** to open a saved draft in your browser and choose when to post it. Use **Review profile setup** to carry over the text from an original Elgato Tweet key. [X Web Intent](https://docs.x.com/x-for-websites/post-button/guides/web-intent)

For **Publish post to X**, register an X Native App with write access and the exact callback shown under **Settings → X**. Enter its OAuth 2.0 client ID and sign in through your browser. Select the connected account in the assignment editor. Press the key, dial, or sequence control to publish the saved text to that account. The direct action waits for a post ID before a sequence continues. X charges API credits for requests according to your developer account. Credentials stay in local settings outside workspace backups and shared profiles. [X OAuth 2.0](https://docs.x.com/fundamentals/authentication/oauth-2-0/authorization-code) · [X API pricing](https://docs.x.com/x-api/getting-started/pricing)

**Import profile** reads Elgato `.streamDeckProfile` and `.streamDeckProfilesBackup` archives. Import a backup to add its profiles together and keep Switch Profile destinations that the backup contains. Streamlux imports pages, folders, key and dial assignments, settings, and supported raster images. Website links, direct page jumps, basic multimedia keys, keyboard shortcuts, and deck brightness steps and presets map to native actions. Supported dial actions import with separate clockwise, counterclockwise, and press bindings. Key Logic imports its supported native actions into the three gesture slots. Imported Open actions show their original target and let you select an installed Linux application, local file, or folder. Reopening an older workspace or backup upgrades previously imported Open bindings with configured targets. Platform-specific and other unsupported Elgato actions retain their titles, identifiers, and settings for reassignment. Previously imported brightness presets, clocks, and timers become available when you reopen the workspace. Reimport the original Elgato archive to recover its model and assignments skipped by older versions.

In your file manager, use **Open with Streamlux** on an Elgato profile, Elgato profile backup, or `.streamlux-profiles` bundle to review it in the editor. Each import waits for you to confirm before adding profiles. Portable registration uses the host's `shared-mime-info` package to make these file types available.

Open an Elgato download ZIP directly with **Import profile**. When it contains several profile files, select the device or platform variants you want before reviewing them. Adding the selected profiles is one undoable edit.

**Review Elgato import** shows the profile names, deck models, page and folder counts, and assignments that need setup. It identifies individual keys, dial inputs and layers, Infobar controls, and steps inside sequences. It also shows an original foreground application when the archive includes one. Choose **Add profiles** to import the reviewed profiles and their artwork, sounds, and plugin files in one edit.

Open **Review profile setup** under **Profiles** to see setup items for the selected profile. Choose an item to open its key, dial layer, Infobar action, or step editor. If the imported profile named a foreground application, use **Choose Linux application** to search for its equivalent and link the installed app you select. Reopen the checklist after saving to see which items still need setup.

Choose **Open Streamlux help** and a topic to put a short guide on a key or dial. Tutorial keys in Elgato’s bundled profiles open the matching Streamlux guides. Reopening an older workspace upgrades these tutorial keys in place. Windows export writes the Elgato tutorial action for the chosen topic.

Choose a key or dial and open **Action** to browse collapsible groups or search by action, category, or plugin. Installed SDK actions appear under their plugin's category. The picker offers actions compatible with the selected control, including when you edit a sequence or key gesture.

### Built-in deck controls

Choose **New profile → Stream Deck + starter** for an editable profile with Mixer, Media, Home Assistant, Claude Code, and Desktop pages. Each page has a Home key. Use **Review profile setup** to connect Home Assistant and choose a room for the four dials.

Assign **Go to page** to a key or dial, then choose **Create a page…** in the destination picker to create and link a page in one save. The new page starts with a Back key. When an imported StreamController link names a missing page, the editor suggests its original name.

- **Audio and media** includes **Open application mixer**. Turn for volume, press for mute, and hold an application dial or its touch strip to solo. The strip shows each channel’s volume and mute state. Swipe left or right on the deck to move through app pages, or use the on-screen arrows. The mixer marks the soloed app and mutes other apps that start playing. Hold again, close the mixer, or stop the soloed app’s playback stream to restore the previous mute states. Enable **Include system volume** or **Include microphone** to keep those controls in the same dial slots while paging through apps.
- Assign **Application mixer channel** to the press action of one or more Plus dials to put the mixer on your own page. Open any of those dials to set the page’s volume step, pin or hide apps, show active playback only, or include the microphone and system output.
- **Audio and media** also includes **Open media controls**, **Now playing**, **Album artwork**, **Seek in track**, **Toggle player mute**, shuffle, repeat, and transport. Choose Spotify or another running MPRIS player. Turn the Volume dial to adjust player volume and press to mute or restore it. Turn the Mode dial in either direction to cycle repeat modes and press to toggle shuffle. The Plus strip shows these states alongside playback progress when the player supplies them. The media controls binding lets you show the track title and artist independently and turn scrolling off. Turn the Seek dial to preview an offset and pause turning to apply it. The album artwork key shows the cover when available and toggles playback.
- Assign **Media player dial** to the press action of a Plus dial to build media controls on your own page. Choose a player and a Track, Seek, Volume, or Mode role. Dials for the same player share artwork and live feedback. Choose **Replace existing turn assignments** to use the role in both directions on a dial with saved turns. Reopen the press binding to change its role, player, or step.
- **Profiles and pages** includes **Go to page**, **Previous visited page**, and **Home page**. Each deck tracks its own history for each profile during the session.
- **Home Assistant** can turn entities on or off, toggle them, cycle light brightness, activate scenes, show sensor readings, and open room controls. Add any of the entity, scene, sensor, or room-toggle actions to a sequence. Each step waits for the server’s result, and a rejected step stops the sequence. Enter the server URL and a long-lived access token in **Settings → Home Assistant**. **Save connection** checks the token and any dashboard path before applying them. **Review profile setup** links to these settings when a profile uses Home Assistant and the workspace needs a connection. Use **Choose room** or **Choose entity** in the binding editor. Enter a dashboard path such as `dashboard-home/lights` to use the titled cards from that tab as rooms. Room controls use the cards’ entity order and display names. Hold a room key to toggle its lights and switches. A light’s key and strip show its current brightness while it is on. Turn its dial to adjust brightness, press to toggle, and hold for full brightness.
- **Claude Code** shows running and recently saved local sessions. A pink badge marks a session waiting for input, amber marks a session at work, and grey marks an idle or saved session. Pending questions scroll on the Plus strip and appear in the on-screen strip tooltip. Use **Choose session** in the binding editor to assign one by name. A session key raises an identified window on X11, KDE Wayland, or GNOME Wayland, and resumes a stopped session in a new terminal. On GNOME Wayland, install or update **Streamlux App Profiles** from Settings and reload the extension. **Claude Code usage** shows recent output, the latest measured input request among running sessions, and a waiting-session count. Use **Choose session** on the usage key to follow one running or recently saved session. Press or hover over the key on-screen to read the exact counts. Output comes from recent local transcript tails, including background agent output.
- **Deck and utilities** includes screen lock, blank screen, keep awake, suspend, log out, restart, and shut down. Blank screen supports X11 and KDE Wayland. Hold a suspend, log out, restart, or shut down key until its progress bar fills and it says **Release**. Releasing early or letting go outside an on-screen key cancels the action. **Open application** can raise an existing window when available.

These controls are part of Streamlux. [StreamController plugin references](https://github.com/jonasthim/streamcontroller-plugins)

To move an existing layout, use **Export All** in StreamController’s page manager and open the ZIP with **Import profile**. Streamlux also reads automatic StreamController page backup ZIPs, `.scpage` files, and legacy JSON page exports. It keeps key positions and links between the imported pages and converts the six built-in workflow plugins to native actions. On imported mixer and Spotify pages, the dials work alongside the existing keys. On the imported Spotify Seek dial, turn to preview a position, then press or pause turning to apply it. Press again to restart the track. Reimport older migrations to get the live mixer and Spotify strips. The imported Claude Code dials show running sessions on the page. A running session keeps its position when its status changes, and its slot can be reused after it closes. Press or tap a dial to focus its session, and use the bottom bar or swipe to see more sessions. With Home Assistant connected, room keys switch any **Home Assistant room channel** dials on the same page. Swipe or tap the bottom strip bar to browse additional entities. A room key on a page without room channels opens dedicated controls. The import review identifies missing page targets and unsupported assignments. Under **Import into**, choose an existing profile to add the incoming pages in one undoable edit. If an imported link still names a missing page, adding that page to the same profile restores the link when the name matches a single destination. Use StreamController’s bundle format to include key artwork. [StreamController’s export format](https://github.com/StreamController/StreamController-Store#pagesjson)

Use **Install plugin…** in the picker, **Settings → Install SDK plugin**, or open a `.streamDeckPlugin` file with Streamlux. **Browse Marketplace** opens the official catalog in your browser. The installer accepts a local ZIP containing a `.sdPlugin` directory with a JavaScript entry point, a Linux ELF executable, or a script with a shebang. JavaScript plugins use Node.js on your path or through `nvm`. Streamlux checks the runtime version requested by the plugin and looks in installed `nvm` versions if the desktop's `node` is missing or too old. An installed plugin runs as your Linux user when you bind one of its actions. SDK compatibility covers key and dial events, touch taps, action and global settings, key titles, raster key images, and status events. Neo Infobar and Plus dial layouts display live text, raster and SVG images, progress bars, and gauges. Plus dial actions can use SDK layout presets or a layout bundled with the plugin. Tap or hold the strip image in **On-screen controls** to send touch input. An SDK encoder that has yet to supply artwork shows **Tap strip**. Source and portable builds use the host GTK SVG loader for vector images.

Plugin authors can set `CodePathLinux` in the manifest to select a Linux entry point. Streamlux treats it as an extension to the SDK manifest and falls back to `CodePath` when the field is omitted. Executables must target the host Linux architecture. Scripts use their declared interpreter. The installer restores execute permissions for the native entry point and archived executable helpers. [Elgato manifest reference](https://docs.elgato.com/streamdeck/sdk/v1/references/manifest/#codepath)

Select an SDK dial action in the editor to see the plugin’s descriptions for turning, pressing, tapping, and holding the strip. The same descriptions appear in the **On-screen controls** tooltips and accessibility labels. The active dial can update them as the plugin’s state changes. Pressing a dial stack moves to its next layer.

A clockwise or counterclockwise binding runs for its own direction. An SDK dial action receives turns in directions left unassigned, plus its press and strip input. In **On-screen controls**, scroll up over the dial to turn it clockwise or down to turn it counterclockwise. Hold the dial's center button with the mouse while scrolling to send a pressed turn. The arrows also let you run individual turn assignments. The editor and controls show which action handles each turn. The Windows export review flags dials that combine an SDK Encoder with separate turn assignments.

SDK keys and dials show a temporary check or warning when the plugin reports an outcome. The badge appears on the deck, in the editor, and in **On-screen controls**. **Activity** keeps the result after the badge clears.

Plugins and their settings pages can open sign-in or help links in your default browser. The installed Streamlux launcher handles `streamdeck://plugins/message/…` callbacks for installed plugins, including callbacks that ask to keep the editor hidden. Register a portable copy with `--install-desktop` to make it available for these links. If your desktop already has a handler for `streamdeck://`, choose Streamlux when it asks which app to use.

Open **Settings → SDK plugins** to see installed plugin versions and connection status. Use **Start** for a stopped plugin or **Restart** to reload a running one. Its active controls reconnect with their saved settings. If its browser inspector was open, reopen **Open plugin settings** from the action.

To update an installed plugin, choose its replacement package through **Install SDK plugin**. Streamlux matches the plugin ID and shows both versions before replacing it. Existing bindings, settings, and attached files stay saved. If the replacement process exits or fails to connect within eight seconds during activation, Streamlux restores the previous package.

Use **Uninstall** in **Settings → SDK plugins** to remove a plugin. Streamlux stops it and moves the package into `plugins/removed` in the workspace. Its keys and dials show as unavailable. Reinstall the plugin to use the saved assignments, settings, and attached files again.

Choose **Logs** next to a plugin in **Settings → SDK plugins** to see startup output, errors, and SDK messages from the current Streamlux session. The **SDK log files** tab shows the ends of the plugin’s latest log files. Use **Refresh** to read new entries.

Streamlux holds input for up to two seconds while a plugin connects, then delivers it in order to the active controls. Leaving the page, closing the on-screen controls, sleeping the deck, or locking the session cancels the affected input. **Activity** reports when a plugin takes too long to connect.

Saving a title or appearance edit for an active SDK binding sends the plugin a `titleParametersDidChange` event. Title-only edits keep the existing plugin context and finish any held input on that context.

SDK plugins can set separate titles and images for each action state, and target the USB deck, the editor and on-screen controls, or both. SDK-driven state changes immediately show the corresponding feedback. Clearing an override restores the saved binding’s appearance or the plugin’s manifest default.

Streamlux brings the latest SDK image back for each state and display target when you return to a page during the same session. Animations release replaced frames once the displays finish using them. Actions that declare `DisableCaching` start with their current manifest artwork when they reappear.

Actions that a plugin reserves for profiles still run from imported and bundled profiles. The action picker leaves them out of new assignments. If the plugin owns a key’s title, its title and style control the display and the editor still lets you edit the artwork and plugin settings.

Two-state SDK keys switch faces on press. Plugins can manage the state themselves with `DisableAutomaticStates`. Each deck keeps its current key state when you leave a page and return during the same session.

For a two-state SDK key, choose its **Starting state** and expand either state to edit its title, image, visibility, and title appearance. Saving a different starting state activates it. On a key with separate faces, custom titles and images take priority over live plugin feedback. Clear a custom title or image to show plugin feedback again. Backups and Windows exports carry both faces. Reimport an older Elgato profile to recover artwork or a starting state missed by earlier versions.

Streamlux installs bundled plugin profiles according to the plugin manifest. A plugin can open its own profile for the active deck model and jump to a specific page. The editor keeps its selected profile while the deck and on-screen controls show the plugin layout. Use **Return to previous profile** in the footer or on-screen controls to leave that layout. Profiles marked read-only remain available for navigation.

SDK plugins receive launch and exit events for applications declared in their manifests. Streamlux supports Linux executable names and Windows names for Wine apps or matching native equivalents. An OBS plugin monitoring `obs64.exe` also receives updates for native OBS Studio. The plugin keeps receiving updates while its deck page is hidden.

Choose **Open plugin settings** on a saved action to use its bundled Property Inspector in your browser. The JSON settings field remains available. The inspector supports action and global settings, named files from the plugin package or action, and messages between the page and the plugin. Switching away from its deck page closes the settings session. Use **Plugin files** on a saved plugin action to attach a local file under the resource name expected by the plugin. Streamlux keeps a copy and includes it in workspace backups. Reimport an Elgato profile to recover any plugin files bundled in the source archive. Native Windows and macOS binaries and Marketplace sign-in require additional support.

Open **Settings → Workspace backup** to export or restore a portable `.streamlux` workspace with images, settings, attached plugin files, and audio embedded by imported profiles. **Include undo and redo history** also saves earlier edits and any embedded media they use. Clear the checkbox to export for older Streamlux builds. Audio files and folders you select for the native soundboard retain their local paths. Restore first saves a recovery archive alongside the current workspace and reports if its history could not be saved. Install the same plugin packages on the destination machine to use the restored actions. Backups contain plugin settings and attached files, so share them only with trusted recipients.

Streamlux writes its workspace, imported media, and installed plugins under `$XDG_CONFIG_HOME/streamlux`, defaulting to `~/.config/streamlux`. Enable **Keep the deck active when I close the editor** for background operation. **Ctrl Q** quits Streamlux and releases the deck.

## Verification

```sh
.venv/bin/python -m unittest discover -s tests -v
```

To check a connected Stream Deck + or + XL, open **Activity → USB device check**. Follow the prompts for a key press, both dial directions, a dial press, and a short touch-strip tap. The two columns show which controls registered before and after reconnect. Confirm **CHECK 1** on the deck, unplug it, and wait for Streamlux to ask you to reconnect it. Confirm **CHECK 2** and repeat the inputs after reconnecting. Check that the keys and touch strip show your profile at the brightness displayed in Activity. **Save test report** exports both input passes and the display confirmations as JSON. After reopening the app, use **Save last completed check** to export the most recent completed report.

An earlier Stream Deck + hands-on run verified both dial directions, key and strip input, physical reconnect, and brightness recovery. The packaged desktop tests simulate HID input and reconnect on the + and + XL. Hands-on testing of the current build remains open. [Hardware acceptance](docs/releases.md#acceptance)

A fixture using Elgato's Node SDK 3.0.8 exercises registration, key and dial events, settings, and title updates. [Stream Deck compatibility](docs/compatibility.md)

Original code is available under the [MIT license](LICENSE). The bundled Inter and JetBrains Mono fonts retain their OFL notices.
