"""PaneConfigTests.swift 相当 + stores（原子書込・壊れた設定の退避）のテスト。"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.panes import ALL_PANES, PANE_CONFIGS, PaneConfig, PaneID, config_for


class PaneConfigTests(unittest.TestCase):
    def test_four_panes_in_order(self) -> None:
        self.assertEqual([p.value for p in ALL_PANES], [1, 2, 3, 4])
        self.assertEqual([p.account for p in PANE_CONFIGS],
                         ["kawai@muse.ai", "xaxa@muse.ai",
                          "takezou@muse.ai", "4go@muse.ai"])

    def test_dir_names_are_stable(self) -> None:
        """p1..p4 は macOS 版の固定 UUID に相当。変えるとログインが消える。"""
        self.assertEqual([p.dir_name for p in PANE_CONFIGS], ["p1", "p2", "p3", "p4"])

    def test_index_and_label(self) -> None:
        for config in PANE_CONFIGS:
            self.assertEqual(config.id.index, config.id.value - 1)
            self.assertEqual(config.id.label, f"{config.id.value}号")
            self.assertIs(config_for(config.id), config)

    def test_invalid_pane_id(self) -> None:
        with self.assertRaises(ValueError):
            PaneID(5)


class StoresTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="mm-stores-")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def _stores(self):
        import os
        from multimuse.paths import AppPaths
        from multimuse.stores import AppStores
        return AppStores(AppPaths(
            data=self.base / "data", cache=self.base / "cache",
            config=self.base / "config", state=self.base / "state",
            downloads=self.base / "downloads", profile="default",
            test_override=True))

    def test_presets_default_when_missing(self) -> None:
        stores = self._stores()
        self.assertEqual(len(stores.presets.presets), 3)

    def test_presets_roundtrip(self) -> None:
        stores = self._stores()
        stores.presets.presets[0].text = "更新された定型文"
        stores.presets.save()
        stores2 = self._stores()
        self.assertEqual(stores2.presets.presets[0].text, "更新された定型文")

    def test_broken_presets_quarantined(self) -> None:
        stores = self._stores()
        stores.presets.save()
        stores.presets.path.write_text("{broken json!!", encoding="utf-8")
        stores2 = self._stores()
        self.assertEqual(len(stores2.presets.presets), 3, "壊れていたら既定に戻す")
        broken = list(stores2.presets.path.parent.glob("presets.json.broken-*"))
        self.assertTrue(broken, "壊れたファイルは退避する")

    def test_settings_defaults_and_set(self) -> None:
        stores = self._stores()
        self.assertTrue(stores.settings.get("open_external_links_in_browser"))
        self.assertFalse(stores.settings.get("user_agent_safari_compat"))
        stores.settings.set("user_agent_safari_compat", True)
        stores2 = self._stores()
        self.assertTrue(stores2.settings.get("user_agent_safari_compat"))

    def test_settings_rejects_unknown_key(self) -> None:
        stores = self._stores()
        with self.assertRaises(KeyError):
            stores.settings.set("unknown_key", 1)

    def test_history_append_and_load(self) -> None:
        from multimuse.core.history import HistoryRecord
        stores = self._stores()
        stores.history_append(HistoryRecord.make_nudge(PaneID(1), "テスト送信"))
        stores2 = self._stores()
        stores2.history.load()
        self.assertEqual(len(stores2.history.records), 1)
        self.assertIn("テスト送信", stores2.history.records[0].summary())


if __name__ == "__main__":
    unittest.main()
