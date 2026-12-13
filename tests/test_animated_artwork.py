import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from streamlux.backup import export_backup, read_backup
from streamlux.elgato_export import prepare_elgato_profile
from streamlux.image_animation import Animation, decode_animation
from streamlux.importer import normalize_image, read_profiles, store_image
from streamlux.model import Binding, DialStack, Store


class AnimatedArtworkTest(unittest.TestCase):
    def test_short_frames_keep_desktop_timing_and_get_a_full_usb_tick(self):
        animation = Animation(("red", "green", "blue"), (50, 350, 370))
        self.assertEqual(animation.sample(49), (0, "red", 1))
        self.assertEqual(animation.sample(50), (1, "green", 300))
        self.assertEqual(animation.sample(350), (2, "blue", 20))
        self.assertEqual(animation.sample(99, usb=True), (0, "red", 1))
        self.assertEqual(animation.sample(100, usb=True), (1, "green", 300))
        self.assertEqual(animation.sample(400, usb=True), (2, "blue", 100))
        self.assertEqual(animation.sample(500, usb=True), (0, "red", 100))

    def test_artwork_remains_animated_in_backups_and_windows_profiles(self):
        colors = ["red", "lime", "blue"]
        frames = [Image.new("RGBA", (40, 40)) for _ in colors]
        for frame, color in zip(frames, colors, strict=True):
            frame.paste(color, (10, 10, 30, 30))
        for image_format in ("GIF", "WEBP", "PNG"):
            with self.subTest(format=image_format), TemporaryDirectory() as work, io.BytesIO() as raw:
                options = {"lossless": True, "kmin": 1, "kmax": 1} if image_format == "WEBP" else {}
                frames[0].save(raw, image_format, save_all=True, append_images=frames[1:],
                               duration=[200, 360, 240], loop=0, **options)
                store = Store(Path(work) / "workspace.json")
                workspace = store.load()
                profile = workspace.profile
                data = raw.getvalue()
                artwork = store_image(store.images, data)
                with Image.open(io.BytesIO(normalize_image(data))) as thumbnail:
                    self.assertFalse(thumbnail.is_animated)
                profile.page.keys["0,0"] = Binding("paste_text", value="Animated", image=artwork)
                profile.page.dial_stacks["0"] = DialStack([
                    {"press": Binding("paste_text", value="Animated dial", image=artwork)},
                ], wheel=True)
                backup = Path(work) / "workspace.streamlux"
                export_backup(backup, workspace, store.images)
                recovered, media = read_backup(backup)
                self.assertEqual(recovered.profile.page.keys["0,0"].image, artwork)
                self.assertEqual(recovered.profile.page.dial_binding(0, "press").image, artwork)
                self.check_animation(media[artwork])
                profile_file = Path(work) / "animation.streamDeckProfile"
                prepare_elgato_profile(store, profile, "Stream Deck +").save(profile_file)
                restored, = read_profiles(profile_file, store.images)
                self.assertTrue(restored.page.dial_stacks["0"].wheel)
                self.check_animation((store.images / restored.page.keys["0,0"].image).read_bytes())
                self.check_animation((store.images / restored.page.dial_binding(0, "press").image).read_bytes())

    def check_animation(self, data):
        with Image.open(io.BytesIO(data)) as png:
            self.assertEqual(png.format, "PNG")
            animation = decode_animation(png)
        self.assertEqual(animation.ends, (200, 560, 800))
        for elapsed, color in [(0, (255, 0, 0)), (200, (0, 255, 0)), (560, (0, 0, 255)), (800, (255, 0, 0))]:
            _, frame, _ = animation.sample(elapsed)
            self.assertEqual(frame.getpixel((20, 20)), (*color, 255))
            self.assertEqual(frame.getpixel((0, 0))[3], 0)
