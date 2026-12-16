# Releases

The release pipeline follows the Razinux and Logilux pattern. Build once from a successful main commit, test the exact packaged payloads, and keep the checksummed candidate immutable through publication.

## Acceptance

Streamlux 1.0 uses these gates:

| Gate | Expected evidence |
| --- | --- |
| Profile editing and recovery | Persistent undo and redo, movement and copy, verified backup restore and pre-restore recovery with edit history and historical media |
| Action execution | Ordered and stoppable sequences, clear failure feedback, key and dial triggers |
| Desktop | Normal and compact windows on X11 and Wayland, optional hidden runtime that reopens the same editor |
| Packages | Portable, Debian, Arch, RPM, AppImage and pinned binary AUR recipe from one staged payload, plus an installed upgrade from RC 12 |
| Hardware | Real input and output on the supported release model, reconnect and brightness recovery |
| Compatibility | Shipped profile and SDK coverage documented explicitly, with pending scope called out |

For a hands-on Stream Deck + or + XL run, open **Activity → USB device check**. The check shows the key number, dial number and detents, and touch tap for each input pass. Confirm **CHECK 1** on the deck before unplugging it and **CHECK 2** after reconnecting. If Streamlux detects the deck and cannot reopen it immediately, the check shows the error and retries. Use **Retry connection** to try again immediately. After the second set of inputs, confirm that your profile has returned on the keys and touch strip at the brightness shown in Activity. Streamlux keeps the latest completed report locally. Export it with **Save test report**, or use **Save last completed check** after reopening the app. Verify it with the packaged release named in the report.

```sh
streamlux --verify-device-check streamlux-device-check.json
```

The verifier checks the release version and source commit, the USB model, both sets of inputs, display confirmations, reconnect, and brightness recovery. The test pattern uses 80% brightness when the saved setting is below 60%, and 40% otherwise. The report keeps the recorded observations alongside the tester’s hands-on result. Other connected decks can keep running their own actions and following the foreground application. The checked deck shows its original page for the final confirmation and follows the current application when the check ends. A profile switch targeting the deck under test needs to wait until the check finishes. Hosted package acceptance exercises the report and verifier with simulated HID input.

The published RC 203 Debian package verified a completed Stream Deck + report recorded on Wayland. The report records both turn directions, a key press, a dial press, and a strip tap before and after the USB disconnect. It records confirmation of both display patterns and restoration of the saved 100% brightness after the 40% test pattern. The Linux kernel journal independently shows the deck disappearing and re-enumerating on the same USB port during the run. [RC 203](https://github.com/jonasthim/streamlux/releases/tag/v1.0.0-rc.203)

The published RC 217 Debian build also ran against a physical Stream Deck + in an Ubuntu 24.04 guest. The guided check sent its key and strip pattern at 40% and restored the original frame and 64% brightness on cancellation. After removal and reattachment through USB passthrough, the app reopened the same deck in a new USB session and resent the same eight key images, strip image, and saved brightness command. [RC 217](https://github.com/jonasthim/streamlux/releases/tag/v1.0.0-rc.217)

The published RC 239 Plus and Plus XL profiles ran in Elgato Stream Deck for Windows with simulated USB. This verified both turn directions, presses, strip taps, nested navigation, and the fitted profiles' pins and overrides. The Plus XL exports from Elgato also ran in the RC 239 Debian and AppImage payloads. The current-build hands-on check remains open. [RC 239 Windows runtime results](windows-dial-check.md#rc-239-windows-runtime-results)

Local development can use `scripts/fetch_release_tools.py`, `scripts/package_release.py`, and `scripts/validate_packages.sh`. The AppImage uses the exact verified Razinux runtime and its accompanying source and relink materials. No vendor application or private analysis artifacts are included. The portable builds depend on the host's Python and GTK libraries.

Hosted CI checks installed upgrades from RC 12 on Debian and Arch. The Arch check builds the old and candidate `streamlux-bin` recipes from their checksummed downloads and installs them into a temporary package root. Both checks create a workspace with a folder, a cue with media, settings, and edit history. After upgrading, they compare the saved files byte for byte and open and edit the workspace with the new app. The Arch check verifies the installed launcher and profile file association. The Debian check starts the upgraded app and verifies that it backs up the old per-user menu entry on launch. CI also installs the candidate RPM in a clean Fedora container and opens the editor with the installed launcher on X11. Validation runs each packaged launcher and checks that every extracted application payload contains source files in place of build-time Python bytecode.

A local 1.0.0 rehearsal upgraded the published RC 241 Debian package while it was running in the background. Opening the installed launcher brought the existing editor forward. After a normal Quit, a new process opened the same workspace byte for byte, and undo and redo still worked. Upgrades in isolated Arch and Fedora package roots also preserved the workspace, including the linked volume and brightness turns and their press actions. The fresh and upgraded Arch menu entries both opened the 1.0.0 editor. [RC 241](https://github.com/jonasthim/streamlux/releases/tag/v1.0.0-rc.241)

### Native Arch rehearsal

The local 1.0.0 candidate from `d3f50ad96d351d9a0e2a930b4536ac604b81d711` installed in a clean Arch container with normal package dependency resolution. Its registered app-menu entry opened the editor, and the X11 suite passed with Arch's Python 3.14 and GTK 4.24. The test also upgraded the published RC 237 binary recipe to the stable recipe while RC 237 was running. The app-menu entry brought the existing instance forward. After quitting it, 1.0 opened the same workspace with its saved volume and brightness controls, media, and undo history. [RC 237](https://github.com/jonasthim/streamlux/releases/tag/v1.0.0-rc.237)

The upgraded Arch package replayed the same Elgato volume profile under Weston with simulated Plus XL USB. Both nine-point turns and the separate 45% preset ran, and a shared edit changed both steps to eleven points. A separate headless Sway check used the optional GTK4 Layer Shell package. The controls kept keyboard mode set to `NONE` and restored their dock position after reopening. [Elgato volume profile test](windows-dial-check.md#action-trigger-volume-preset)

A newer local 1.0.0 candidate from `1d02be3e72b8f3dcba036d5188df66b29121eeef` carried the volume setup from RC 245. The native Arch upgrade installed RC 237, then RC 245, then 1.0.0 in the same disposable workspace. Both upgrades reopened the existing background process from the app-menu entry and loaded the same workspace after Quit. Undo and redo still worked. [RC 245](https://github.com/jonasthim/streamlux/releases/tag/v1.0.0-rc.245)

RC 245 saved an eleven-point dial alongside a separate 39% brightness preset and a seven-point dial with mute. On the upgraded 1.0.0 build, both turns of each dial ran through simulated Plus XL USB on Weston. Press kept its assigned behavior, and a strip tap unmuted the output. The AppImage controls panel used the same saved workspace with mouse wheel turns and center clicks on Wayland.

The upgraded Arch package also retained 194 controls across 28 action types through import, backup, and restore of 15 layouts re-exported by Elgato 1.0.0.708. [Original 1.0 compatibility](compatibility.md#original-10-release)

The local candidate from `6f95d4a4d503b9741bf0ee26e0d2f0ca99b8e750` included the volume target picker from RC 247. The Arch package upgrade preserved the saved application and named-output dials. On first start, Streamlux recorded the previously implicit default profile and page IDs and preserved all other workspace data. [RC 247](https://github.com/jonasthim/streamlux/releases/tag/v1.0.0-rc.247)

A fresh private PipeWire session assigned new IDs to the playback streams and output. On Weston with simulated Plus XL USB, the application dial stayed idle when only an unrelated app with the same display name was playing. When the intended app opened two playback streams, the dial raised both from 50% to 57% and restored 50%. Press muted both streams, and a strip tap unmuted them. The named-output dial moved from 50% to 59% and back and kept its independent 39% brightness press.

### Native Fedora rehearsal

The earlier local 1.0.0 candidate from `d3f50ad96d351d9a0e2a930b4536ac604b81d711` installed with DNF in a clean Fedora 45 container. The registered app-menu entry opened the installed editor on X11, and Quit closed its process. The guided USB check completed with a simulated Stream Deck + on X11 and a simulated Stream Deck + XL on Weston. It recovered from a failed reopen and restored the saved 40% brightness after sending the 80% test pattern in both USB sessions. The installed verifier accepted both reports with the candidate's source marker. The recorded inputs and display confirmations came from the fixture.

On Wayland, the installed RPM replayed the Windows export against a private WirePlumber output. Clockwise raised it from 50% to 59%, counterclockwise restored 50%, and press set it to 45%. Editing the shared step to eleven points kept the preset. The RPM also imported 15 layouts exported by Elgato 1.0.0.708 and retained 194 controls across 28 action types through backup and restore. On X11, both lists of an imported macro ran through simulated USB, and Undo restored the original list. [Elgato volume profile test](windows-dial-check.md#action-trigger-volume-preset)

For the volume dial check, hosted CI sends pointer, wheel, and click events through a private Weston compositor. The packaged Wayland controls must apply the saved steps in both directions and the separate press preset to a private PipeWire output. The check also exercises a dial without a press assignment and verifies that the panel scrolls when the pointer is over the keys.

## Publication

1. Set the matching version in `pyproject.toml` and `streamlux/__init__.py`, then add `docs/releases/vVERSION.md`. Main CI builds, extracts, compares, and tests the distribution set. It uploads the package acceptance receipt with the exact source SHA and seals the output with `SHA256SUMS`.
2. Download `streamlux-candidate` from the exact successful main run you reviewed. Run `sha256sum SHA256SUMS` to obtain the accepted digest.
3. Run **Release packages** using that CI run ID and digest. Select the channel matching the build version. Versions such as `1.0.0rc138` use **prerelease** and versions such as `1.0.0` use **stable**. Leave **Publish** clear to create the checked download preview.
4. To publish, run with **Publish** selected. The workflow binds the digest to an annotated tag, uploads the draft, checks GitHub's stored asset hashes, and publishes it in the chosen channel. A stable publication becomes GitHub's latest release.

For the hands-on checks, download the verified preview artifact from the **Release packages** run. Install the native package directly from the extracted artifact. On Arch, pass its `.pkg.tar.zst` file to `sudo pacman -U`. The built-in device check and Windows ZIP then use the same release version and source marker as the candidate selected for publication.

If publication is interrupted, rerun the workflow with the same CI run ID, digest, and channel. The publisher checks the existing tag against the source commit and digest. It resumes a workflow draft only when its channel, release notes, and uploaded assets match, then uploads the missing files. An already published match finishes without changing the release. A mismatched tag, draft, or asset stops publication for review. Each workflow attempt stores its own preview.

The binary AUR recipe pins the released Arch artifact. The packager adds a command for that exact recipe to the release notes, and package validation checks that the public and installed notes match. Registry publication is a separate operation.

Before publishing stable 1.0, review the Linux hardware evidence and the remaining compatibility scope. For 1.0.0, the release notes record the physical Linux check from the preview and list the [hands-on Windows dial check](windows-dial-check.md) as pending. The release ZIP includes a standard, fitted, and optional volume preset profile for each Plus model, generated from the packaged Python files. Each profile contains a source marker checked by the packaged Streamlux verifier. Set the version to `1.0.0` and build that commit through main CI to obtain the stable artifacts and digest.
