"""ThemeManager and the palette table (pure Python, no Qt)."""

import unittest

from chrysa.ui_apple.theme_manager import ThemeManager
from chrysa.ui_apple.themes import DEFAULT_THEME, THEMES

ORDER = ["apple_dark", "apple_light", "neon_grid", "deep_cosmos", "solarized_amber", "boreal_forest"]
KEYS = {"key", "display_name", "bg_base", "bg_surface", "border", "accent", "accent_alt", "text_primary", "text_muted", "scheme", "flat"}


class Palettes(unittest.TestCase):
    def test_signature_is_the_only_active_palette(self):
        self.assertEqual(list(THEMES), ["signature"])
        self.assertEqual(DEFAULT_THEME, "signature")
        self.assertEqual(set(THEMES[DEFAULT_THEME]), KEYS)


class Manager(unittest.TestCase):
    def test_migrates_each_saved_theme_once(self):
        for previous in [*ORDER, "unknown"]:
            with self.subTest(previous=previous):
                store = {"ui.theme": previous, "volume": "42"}
                writes = []
                manager = ThemeManager()
                for _ in range(2):
                    manager.bind_storage(
                        lambda: store["ui.theme"],
                        lambda key: (writes.append(key), store.update({"ui.theme": key})),
                    )
                self.assertEqual(writes, ["signature"])
                self.assertEqual(manager.current_theme_key, "signature")
                self.assertEqual(store["volume"], "42")

    def test_migration_write_failure_keeps_signature(self):
        def fail(_key):
            raise OSError("disk full")

        manager = ThemeManager()
        with self.assertLogs("chrysa.ui_apple.theme_manager", level="ERROR"):
            manager.bind_storage(lambda: "apple_light", fail)
        self.assertEqual(manager.current_theme_key, "signature")


class Readability(unittest.TestCase):
    @unittest.skipUnless(__import__("importlib").util.find_spec("PyQt6"), "PyQt6 not installed")
    def test_contrast(self):
        from chrysa.ui_apple import theme

        for palette in THEMES.values():
            theme._install(palette)
            for fg, bg, minimum in (
                (theme.TEXT, theme.BG, 7.0),
                (theme.TEXT, theme.SURFACE, 7.0),
                (theme.TEXT_MUTED, theme.BG, 4.5),
                (theme.TEXT_MUTED, theme.SURFACE, 4.5),
                (theme.ON_ACCENT, theme.ACCENT, 4.0),
                (theme.ACCENT, theme.BG, 3.0),
            ):
                with self.subTest(theme=palette["key"], fg=fg, bg=bg):
                    self.assertGreaterEqual(theme.contrast_ratio(fg, bg), minimum)
        theme._install(THEMES[theme.manager.current_theme_key])


if __name__ == "__main__":
    unittest.main()
