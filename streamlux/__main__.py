import argparse
import sys
from pathlib import Path

from . import __version__


def main():
    parser = argparse.ArgumentParser(description="Configure and use Stream Deck on Linux")
    parser.add_argument("--version", action="version", version=f"Streamlux {__version__}")
    parser.add_argument("--preview", action="store_true", help="Run without opening USB devices")
    parser.add_argument("--background", action="store_true", help="Keep the deck active with the editor hidden")
    parser.add_argument("--config", type=Path, help="Use a separate workspace JSON file")
    parser.add_argument("--list-devices", action="store_true", help="List supported connected decks")
    args = parser.parse_args()
    if args.list_devices:
        from StreamDeck.DeviceManager import DeviceManager
        for deck in DeviceManager().enumerate():
            print(f"{deck.deck_type()}  {deck.vendor_id():04x}:{deck.product_id():04x}")
        return 0
    from .ui import Application
    return Application(args).run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
