import argparse
import sys
from pathlib import Path

from . import __version__


def main():
    parser = argparse.ArgumentParser(description="Configure and use Stream Deck on Linux")
    parser.add_argument("--version", action="version", version=f"Streamlux {__version__}")
    parser.add_argument("--preview", action="store_true", help="Run without opening USB devices")
    parser.add_argument("--background", action="store_true", help="Keep the deck active with the editor hidden")
    parser.add_argument("--panel", action="store_true", help="Open the on-screen deck controls")
    parser.add_argument("--toggle-panel", action="store_true", help="Show or hide the on-screen deck controls")
    parser.add_argument("--panel-id", help="Target a saved panel with --panel or --toggle-panel")
    parser.add_argument("--mixer", action="store_true", help="Open the application mixer")
    parser.add_argument("--config", type=Path, help="Use a separate workspace JSON file")
    parser.add_argument("--list-devices", action="store_true", help="List supported connected decks")
    parser.add_argument("--doctor", action="store_true", help="Report the active launcher, menu entries, and USB access")
    parser.add_argument("--verify-device-check", type=Path, metavar="REPORT",
                        help="Verify a saved USB device check report for this release")
    windows_checks = parser.add_mutually_exclusive_group()
    windows_checks.add_argument("--verify-windows-dial-check", nargs=3, metavar=("MODEL", "STANDARD", "FITTED"),
                                help="Verify the two Windows dial check exports for plus or plus-xl")
    windows_checks.add_argument("--verify-windows-volume-check", nargs=2, metavar=("MODEL", "PROFILE"),
                                help="Verify a Windows volume preset export for plus or plus-xl")
    parser.add_argument("--install-desktop", action="store_true", help="Register this copy in the application menu")
    parser.add_argument("target", nargs="?", help="Open a local profile or plugin package, or a Stream Deck plugin link")
    args = parser.parse_args()
    if args.panel_id is not None and (not args.panel_id or not (args.panel or args.toggle_panel) or args.mixer
                                      or args.target is not None):
        parser.error("--panel-id requires --panel or --toggle-panel")
    if args.doctor:
        from .doctor import run_doctor
        return run_doctor()
    if args.install_desktop:
        from .launcher import install_desktop
        try:
            path, backup = install_desktop()
        except (OSError, ValueError) as error:
            parser.exit(1, f"Could not add Streamlux to the application menu. {error}\n")
        print(f"Streamlux menu entry is available at {path}")
        if backup is not None:
            print(f"Previous menu entry saved to {backup}")
        return 0
    if args.list_devices:
        from .usb import USBDeviceManager
        for deck in USBDeviceManager().enumerate():
            print(f"{deck.deck_type()}  {deck.vendor_id():04x}:{deck.product_id():04x}")
        return 0
    if args.verify_device_check is not None:
        from .device_check import verify_report_file
        try:
            verify_report_file(args.verify_device_check)
        except (OSError, TypeError, ValueError) as error:
            parser.exit(1, f"Could not verify the device check. {error}\n")
        return 0
    if args.verify_windows_dial_check is not None:
        from .windows_dial_check import verify_exports
        model, standard, fitted = args.verify_windows_dial_check
        try:
            results = verify_exports(model, Path(standard), Path(fitted))
        except ValueError as error:
            parser.exit(1, f"Could not verify the Windows dial check. {error}\n")
        for result in results:
            print(result)
        print(f"Verified both profiles with Streamlux {__version__}.")
        return 0
    if args.verify_windows_volume_check is not None:
        from zipfile import BadZipFile

        from .windows_dial_check import verify
        model, profile = args.verify_windows_volume_check
        try:
            print(verify(Path(profile), model, volume=True))
        except (BadZipFile, OSError, TypeError, ValueError) as error:
            parser.exit(1, f"Could not verify the Windows volume preset. {Path(profile).name} · {error}\n")
        return 0
    from .ui import Application
    options = [flag for flag, enabled in (("--panel", args.panel), ("--toggle-panel", args.toggle_panel),
                                          ("--mixer", args.mixer), ("--background", args.background)) if enabled]
    if args.panel_id is not None:
        options.append(f"--panel-id={args.panel_id}")
    if args.target is not None:
        options.append(f"./{args.target}" if args.target.startswith("-") else args.target)
    return Application(args).run([sys.argv[0], *options])


if __name__ == "__main__":
    raise SystemExit(main())
