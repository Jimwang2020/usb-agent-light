import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("release_check", ROOT / "tools" / "release_check.py")
release_check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_check)


class ReleaseCheckTests(unittest.TestCase):
    def test_current_tree_passes(self):
        self.assertEqual(release_check.check(), [])

    def test_rejects_private_paths(self):
        errors = release_check.text_errors("README.md", "see /Users/" + "jim/file")
        self.assertTrue(any("private/legacy marker" in error for error in errors))

    def test_rejects_double_renamed_command(self):
        errors = release_check.text_errors("README.md", "run usb-" + "usb-command")
        self.assertTrue(any("private/legacy marker" in error for error in errors))

    def test_rejects_unresolved_placeholder(self):
        value = "{{" + "PERSON_abc123}}"
        errors = release_check.text_errors("README.md", value)
        self.assertTrue(any("unresolved placeholder" in error for error in errors))

    def test_correct_environment_variable_is_not_flagged(self):
        self.assertEqual(
            release_check.text_errors("README.md", "USB_AGENT_LIGHT_PORT=/dev/cu.test"),
            [],
        )


if __name__ == "__main__":
    unittest.main()
