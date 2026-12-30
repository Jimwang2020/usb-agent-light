import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from usb_agent_light.config import (
    DEFAULT_DND_END,
    DEFAULT_DND_START,
    ConfigError,
    default_config_path,
    dnd_window_start,
    is_in_dnd,
    load_config,
    normalize_config,
    parse_hhmm,
    parse_range,
    read_config,
    save_config,
)


def at(text: str) -> float:
    """把本地时间 HH:MM 换成固定日期（2026-12-14）的时间戳。"""
    return time.mktime(time.strptime(f"2026-12-14 {text}", "%Y-%m-%d %H:%M"))


class ParseTests(unittest.TestCase):
    def test_parse_hhmm_accepts_common_forms(self):
        self.assertEqual(parse_hhmm("23:00"), (23, 0))
        self.assertEqual(parse_hhmm("7:00"), (7, 0))
        self.assertEqual(parse_hhmm(" 07:05 "), (7, 5))
        # 中文输入法的全角冒号和全角数字
        self.assertEqual(parse_hhmm("７：０５"), (7, 5))
        self.assertEqual(parse_hhmm("23：00"), (23, 0))

    def test_parse_hhmm_rejects_bad_values(self):
        for bad in ("24:00", "12:60", "12", "ab:cd", 12, "12:00:00", "", "-1:00", None):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_hhmm(bad)

    def test_parse_range_accepts_common_forms(self):
        self.assertEqual(parse_range("23:00-07:00"), ("23:00", "07:00"))
        self.assertEqual(parse_range("22:30 至 06:30"), ("22:30", "06:30"))
        self.assertEqual(parse_range("23:00～7:00"), ("23:00", "07:00"))
        self.assertEqual(parse_range("23:00 — 07:00"), ("23:00", "07:00"))
        self.assertEqual(parse_range("２３：００－０７：００"), ("23:00", "07:00"))

    def test_parse_range_rejects_bad_values(self):
        for bad in (
            "23:00",
            "23:00-23:00",
            "23:00-",
            "-07:00",
            "25:00-07:00",
            "a-b",
            "23:00-07:00-08:00",
            "",
            None,
            2300,
        ):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_range(bad)


class NormalizeTests(unittest.TestCase):
    def test_empty_uses_defaults(self):
        cfg = normalize_config({})
        self.assertEqual(cfg["dnd"]["start"], DEFAULT_DND_START)
        self.assertEqual(cfg["dnd"]["end"], DEFAULT_DND_END)
        self.assertTrue(cfg["dnd"]["enabled"])

    def test_normalizes_single_digit_hour(self):
        cfg = normalize_config({"dnd": {"start": "7:00", "end": "23:00"}})
        self.assertEqual((cfg["dnd"]["start"], cfg["dnd"]["end"]), ("07:00", "23:00"))

    def test_rejects_invalid_shapes(self):
        for bad in (
            [],
            "x",
            {"version": 2},
            {"dnd": []},
            {"dnd": {"start": "23:00", "end": "23:00"}},
            {"dnd": {"start": "25:00", "end": "07:00"}},
            {"dnd": {"enabled": "yes"}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                normalize_config(bad)


class ReadSaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "cfg" / "config.json"

    def test_missing_file_returns_default_without_warning(self):
        cfg, warning = read_config(self.path)
        self.assertIsNone(warning)
        self.assertEqual(cfg, normalize_config({}))

    def test_corrupt_file_falls_back_with_warning(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("not json", encoding="utf-8")
        cfg, warning = read_config(self.path)
        self.assertEqual(cfg, normalize_config({}))
        self.assertIn("读不出来", warning)
        self.assertIn(str(self.path), warning)

    def test_invalid_file_falls_back_with_warning(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps({"dnd": {"start": "25:00", "end": "07:00"}}), encoding="utf-8"
        )
        cfg, warning = read_config(self.path)
        self.assertEqual(cfg["dnd"]["start"], "23:00")
        self.assertIn("有误", warning)

    def test_load_config_never_raises(self):
        self.path.parent.mkdir(parents=True)  # 路径是个目录，读取必然失败
        self.assertEqual(load_config(self.path), normalize_config({}))

    def test_save_then_read_round_trip_and_permissions(self):
        saved = save_config({"dnd": {"enabled": True, "start": "7:00", "end": "23:00"}}, self.path)
        self.assertEqual(saved, self.path)
        self.assertEqual(oct(os.stat(self.path.parent).st_mode & 0o777), "0o700")
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")
        cfg, warning = read_config(self.path)
        self.assertIsNone(warning)
        self.assertEqual(cfg["dnd"], {"enabled": True, "start": "07:00", "end": "23:00"})

    def test_save_rejects_invalid_without_writing(self):
        with self.assertRaises(ConfigError):
            save_config({"dnd": {"start": "23:00", "end": "23:00"}}, self.path)
        self.assertFalse(self.path.exists())

    def test_save_leaves_no_temp_files(self):
        save_config({"dnd": {}}, self.path)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["config.json"])

    def test_env_override_of_default_path(self):
        old = os.environ.get("USB_AGENT_LIGHT_CONFIG")
        os.environ["USB_AGENT_LIGHT_CONFIG"] = "/tmp/x/config.json"
        try:
            self.assertEqual(default_config_path(), Path("/tmp/x/config.json"))
        finally:
            if old is None:
                del os.environ["USB_AGENT_LIGHT_CONFIG"]
            else:
                os.environ["USB_AGENT_LIGHT_CONFIG"] = old


class DndWindowTests(unittest.TestCase):
    NIGHT = {"dnd": {"enabled": True, "start": "23:00", "end": "07:00"}}

    def test_cross_midnight_boundaries(self):
        self.assertFalse(is_in_dnd(self.NIGHT, at("22:59")))
        self.assertTrue(is_in_dnd(self.NIGHT, at("23:00")))
        self.assertTrue(is_in_dnd(self.NIGHT, at("23:59")))
        self.assertTrue(is_in_dnd(self.NIGHT, at("00:00")))
        self.assertTrue(is_in_dnd(self.NIGHT, at("03:30")))
        self.assertTrue(is_in_dnd(self.NIGHT, at("06:59")))
        self.assertFalse(is_in_dnd(self.NIGHT, at("07:00")))
        self.assertFalse(is_in_dnd(self.NIGHT, at("12:00")))

    def test_same_day_window_boundaries(self):
        cfg = {"dnd": {"enabled": True, "start": "13:00", "end": "14:00"}}
        self.assertFalse(is_in_dnd(cfg, at("12:59")))
        self.assertTrue(is_in_dnd(cfg, at("13:00")))
        self.assertTrue(is_in_dnd(cfg, at("13:59")))
        self.assertFalse(is_in_dnd(cfg, at("14:00")))

    def test_disabled_or_malformed_never_matches(self):
        self.assertFalse(is_in_dnd({"dnd": {"enabled": False}}, at("23:30")))
        self.assertFalse(is_in_dnd({"dnd": {}}, at("23:30")))
        self.assertFalse(is_in_dnd({}, at("23:30")))
        self.assertFalse(is_in_dnd(None, at("23:30")))
        equal = {"dnd": {"enabled": True, "start": "05:00", "end": "05:00"}}
        self.assertFalse(is_in_dnd(equal, at("05:00")))
        broken = {"dnd": {"enabled": True, "start": "xx", "end": "07:00"}}
        self.assertFalse(is_in_dnd(broken, at("23:30")))

    def test_defaults_to_now(self):
        # 不传时间时按当前时刻判断，且不抛异常。
        self.assertIsInstance(is_in_dnd(self.NIGHT), bool)

    def test_window_start_handles_midnight(self):
        # 23:30 的窗口开始于当天 23:00。
        self.assertEqual(dnd_window_start(self.NIGHT, at("23:30")), at("23:00"))
        # 凌晨 03:30 属于前一天 23:00 开始的窗口。
        self.assertEqual(dnd_window_start(self.NIGHT, at("03:30")), at("03:30") - 4.5 * 3600)
        # 白天 12:00 仍在 23:00–07:00 窗口内→窗口开始是当天 23:00 之前，
        # 按「最近一个已开始的窗口」回退到前一天 23:00。
        start = dnd_window_start(self.NIGHT, at("12:00"))
        self.assertEqual(start, at("12:00") - 13 * 3600)
        # 当天窗口（13:00–14:00）在 13:30 时开始于当天 13:00。
        day = {"dnd": {"enabled": True, "start": "13:00", "end": "14:00"}}
        self.assertEqual(dnd_window_start(day, at("13:30")), at("13:00"))
        # 配置不可用返回 None。
        self.assertIsNone(dnd_window_start({"dnd": {"start": "x"}}, at("23:30")))


class SafeReadTests(unittest.TestCase):
    """2026-12-14 审查收紧：异常文件类型/大小/嵌套都不能阻塞或弄炸读配置。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_directory_path_falls_back_with_warning(self):
        cfg, warning = read_config(self.base)
        self.assertEqual(cfg, normalize_config({}))
        self.assertIn("不是普通文件", warning)

    def test_fifo_does_not_block_and_falls_back(self):
        fifo = self.base / "config.json"
        os.mkfifo(fifo)
        started = time.monotonic()
        cfg, warning = read_config(fifo)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(cfg, normalize_config({}))
        self.assertIn("不是普通文件", warning)

    def test_oversize_file_falls_back_with_warning(self):
        path = self.base / "config.json"
        path.write_bytes(b" " * (70 * 1024))
        cfg, warning = read_config(path)
        self.assertEqual(cfg, normalize_config({}))
        self.assertIn("超过 64KB", warning)

    def test_deeply_nested_json_falls_back_with_warning(self):
        path = self.base / "config.json"
        path.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
        cfg, warning = read_config(path)
        self.assertEqual(cfg, normalize_config({}))
        # Python 3.9 的 JSON 解析器可能报嵌套过深；3.13 可解析后由配置校验拒绝。
        # 两条路径都必须安全回退，但不能把警告文案钉死在某一个 Python 版本。
        self.assertIsNotNone(warning)
        self.assertIn("暂按默认值", warning)

    def test_invalid_utf8_falls_back_with_warning(self):
        path = self.base / "config.json"
        path.write_bytes(b"\xff\xfe\x00")
        cfg, warning = read_config(path)
        self.assertEqual(cfg, normalize_config({}))
        self.assertIn("读不出来", warning)


if __name__ == "__main__":
    unittest.main()
