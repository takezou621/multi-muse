"""パス解決とテストガードのテスト（設計 §3.3）。"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.paths import (ensure_dirs, guard_output_path, guard_test_paths,
                             resolve_paths)


def _with_env(env: dict, fn) -> None:
    old = {k: os.environ.get(k) for k in env}
    try:
        for k, v in env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        fn()
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class ResolvePathsTests(unittest.TestCase):
    def test_default_xdg(self) -> None:
        def run() -> None:
            paths = resolve_paths()
            self.assertFalse(paths.test_override)
            self.assertEqual(paths.data, Path.home() / ".local/share/multimuse")
            self.assertEqual(paths.cache, Path.home() / ".cache/multimuse")
            self.assertEqual(paths.config, Path.home() / ".config/multimuse")
            self.assertEqual(paths.state, Path.home() / ".local/state/multimuse")
            self.assertEqual(paths.pane_data_dir("p3"),
                             Path.home() / ".local/share/multimuse/panes/p3")
        _with_env({"MULTIMUSE_DATA_DIR": None, "MULTIMUSE_PROFILE": None,
                   "XDG_DATA_HOME": None, "XDG_CONFIG_HOME": None,
                   "XDG_CACHE_HOME": None, "XDG_STATE_HOME": None}, run)

    def test_data_dir_override(self) -> None:
        def run() -> None:
            paths = resolve_paths()
            self.assertTrue(paths.test_override)
            self.assertEqual(paths.data, Path("/tmp/mm-work/testdata/data"))
            self.assertEqual(paths.cache, Path("/tmp/mm-work/testdata/cache"))
            self.assertEqual(paths.downloads,
                             Path("/tmp/mm-work/testdata/downloads"))
            self.assertEqual(paths.history_file,
                             Path("/tmp/mm-work/testdata/state/history.jsonl"))
        _with_env({"MULTIMUSE_DATA_DIR": "/tmp/mm-work/testdata",
                   "MULTIMUSE_PROFILE": None}, run)

    def test_profile_suffix(self) -> None:
        def run() -> None:
            paths = resolve_paths()
            self.assertIn("profiles/experiment", str(paths.data))
            self.assertEqual(paths.profile, "experiment")
        _with_env({"MULTIMUSE_DATA_DIR": None, "MULTIMUSE_PROFILE": "experiment"},
                  run)

    def test_profile_default_has_no_suffix(self) -> None:
        def run() -> None:
            paths = resolve_paths()
            self.assertNotIn("profiles", str(paths.data))
        _with_env({"MULTIMUSE_DATA_DIR": None, "MULTIMUSE_PROFILE": "default"}, run)


class GuardTests(unittest.TestCase):
    def test_guard_requires_data_dir(self) -> None:
        def run() -> None:
            with self.assertRaises(SystemExit):
                guard_test_paths(resolve_paths())
        _with_env({"MULTIMUSE_DATA_DIR": None}, run)

    def test_guard_rejects_home(self) -> None:
        def run() -> None:
            with self.assertRaises(SystemExit):
                guard_test_paths(resolve_paths())
        _with_env({"MULTIMUSE_DATA_DIR": str(Path.home())}, run)

    def test_guard_rejects_default_data_path(self) -> None:
        def run() -> None:
            with self.assertRaises(SystemExit):
                guard_test_paths(resolve_paths())
        _with_env({"MULTIMUSE_DATA_DIR":
                   str(Path.home() / ".local/share/multimuse")}, run)

    def test_guard_accepts_tmp(self) -> None:
        def run() -> None:
            guard_test_paths(resolve_paths())   # 例外が出なければ OK
        _with_env({"MULTIMUSE_DATA_DIR": "/tmp/mm-selftest-accept"}, run)

    # ---- N1: .. / symlink / STATE・CACHE 配下で抜けられないこと ----

    def test_guard_rejects_dotdot_escape_into_home(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mm-guard-") as tmp:
            real_tmp = Path(tmp).resolve()
            ups = "/".join([".."] * (len(real_tmp.parts) - 1))
            home_rel = Path.home().resolve().relative_to("/")
            sneaky = f"{real_tmp}/{ups}/{home_rel}/mm-sneaky"
            self.assertEqual(Path(sneaky).resolve(),
                             Path.home().resolve() / "mm-sneaky")

            def run() -> None:
                with self.assertRaises(SystemExit):
                    guard_test_paths(resolve_paths())
            _with_env({"MULTIMUSE_DATA_DIR": sneaky}, run)

    def test_guard_rejects_symlink_into_home(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mm-guard-") as tmp:
            link = Path(tmp) / "home-link"
            link.symlink_to(Path.home())

            def run() -> None:
                with self.assertRaises(SystemExit):
                    guard_test_paths(resolve_paths())
            _with_env({"MULTIMUSE_DATA_DIR": str(link / "mm-x")}, run)

    def test_guard_rejects_state_and_cache_default(self) -> None:
        # $HOME の外に XDG_STATE/CACHE_HOME を置き、$HOME 判定ではなく
        # STATE / CACHE の実データ判定で拒否されることを確かめる
        with tempfile.TemporaryDirectory(prefix="mm-guard-") as tmp:
            for env in ("XDG_STATE_HOME", "XDG_CACHE_HOME"):
                root = Path(tmp).resolve() / env.lower()

                def run() -> None:
                    with self.assertRaises(SystemExit) as cm:
                        guard_test_paths(resolve_paths())
                    self.assertIn("実データ", str(cm.exception.code))
                _with_env({env: str(root),
                           "HOME": str(Path(tmp).resolve() / "fakehome"),
                           "MULTIMUSE_DATA_DIR": str(root / "multimuse" / "sub")}, run)

    def test_guard_rejects_symlink_into_state_default(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mm-guard-") as tmp:
            state_home = Path(tmp).resolve() / "state"
            (state_home / "multimuse").mkdir(parents=True)
            link = Path(tmp) / "state-link"
            link.symlink_to(state_home / "multimuse")

            def run() -> None:
                with self.assertRaises(SystemExit):
                    guard_test_paths(resolve_paths())
            _with_env({"XDG_STATE_HOME": str(state_home),
                       "MULTIMUSE_DATA_DIR": str(link)}, run)

    def test_output_path_rejects_real_data_dir(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mm-guard-") as tmp:
            data_home = Path(tmp).resolve() / "data"
            (data_home / "multimuse").mkdir(parents=True)
            link = Path(tmp) / "data-link"
            link.symlink_to(data_home / "multimuse")

            def run() -> None:
                with self.assertRaises(SystemExit):
                    guard_output_path(data_home / "multimuse" / "shot.png")
                with self.assertRaises(SystemExit):
                    guard_output_path(link / "shot.png")
                with self.assertRaises(SystemExit):
                    guard_output_path(Path(tmp) / "x" / ".." / "data"
                                      / "multimuse" / "shot.png")
                ok = guard_output_path(Path(tmp) / "out" / "shot.png")
                self.assertEqual(ok, Path(tmp).resolve() / "out" / "shot.png")
            _with_env({"XDG_DATA_HOME": str(data_home)}, run)

    def test_ensure_dirs_creates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mm-paths-") as tmp:
            def run() -> None:
                paths = resolve_paths()
                ensure_dirs(paths)
                self.assertTrue(paths.data.is_dir())
                self.assertTrue(paths.config.is_dir())
            _with_env({"MULTIMUSE_DATA_DIR": tmp}, run)


if __name__ == "__main__":
    unittest.main()
