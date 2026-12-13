import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from gi.repository import GLib

from streamlux.doctor import desktop_command_status
from streamlux.launcher import desktop_exec_argument
from streamlux.usb import usb_device_permissions


class DoctorTest(unittest.TestCase):
    def test_desktop_command_handles_spaces_and_literal_percent(self):
        with TemporaryDirectory() as work:
            path = Path(work) / 'Streamlux "Demo" 50%.AppImage'
            path.touch(mode=0o755)
            command = f"env -- {desktop_exec_argument(path)} %u"
            entry = SimpleNamespace(should_show=lambda: True, get_commandline=lambda: command)
            self.assertEqual(desktop_command_status(entry, GLib), f"launches {path}")
            path.unlink()
            self.assertEqual(desktop_command_status(entry, GLib), f"command unavailable ({path})")
            entry.should_show = lambda: False
            self.assertEqual(desktop_command_status(entry, GLib), "hidden by the desktop")

    def test_usb_permissions_follow_the_matching_interface_without_opening_it(self):
        with TemporaryDirectory() as work:
            directory = Path(work)
            sysfs = directory / "sysfs"
            sysfs.mkdir()
            devices = directory / "dev"
            device = directory / "3-1"
            interface = device / "3-1:1.0"
            interface.mkdir(parents=True)
            (sysfs / interface.name).symlink_to(interface, target_is_directory=True)
            for name, value in (("idVendor", "0fd9"), ("idProduct", "0084"), ("busnum", "3"), ("devnum", "7")):
                (device / name).write_text(value + "\n")
            identity = (interface.name, 0x0FD9, 0x0084)
            node = devices / "003" / "007"
            self.assertEqual(usb_device_permissions(*identity, sysfs=sysfs, devices=devices),
                             (None, f"device node missing ({node})"))
            node.parent.mkdir(parents=True)
            node.touch()
            with patch("streamlux.usb.os.access", side_effect=[True, False]) as access:
                self.assertEqual(usb_device_permissions(*identity, sysfs=sysfs, devices=devices),
                                 (True, "read/write permissions present"))
                self.assertEqual(usb_device_permissions(*identity, sysfs=sysfs, devices=devices),
                                 (False, "read/write permissions denied"))
                access.assert_called_with(node, os.R_OK | os.W_OK)
            self.assertEqual(usb_device_permissions(interface.name, 0x0FD9, 0x00C6, sysfs=sysfs, devices=devices),
                             (None, "device node could not be located"))
