"""XDG ベースのパス解決とテスト用ガード（設計 §3.2/§3.3）。

- 既定: XDG_DATA/CACHE/CONFIG/STATE_HOME 配下の multimuse/
- MULTIMUSE_PROFILE=<name>: 実利用向けの並行プロファイル（既定 default では挟まない）
- MULTIMUSE_DATA_DIR=<絶対パス>: data / cache / config / state / downloads を
  すべて <path>/… に差し替える（テスト・検証専用）。
- ガード: --selftest-* / --smoke-seconds / --snapshot は MULTIMUSE_DATA_DIR が未設定なら拒否。
  実データの既定パス（DATA/CACHE/CONFIG/STATE）や $HOME と一致・包含関係にある場合も
  拒否する（.. / シンボリックリンクを resolve() してから比較）。
  --snapshot の出力先も実データ既定パス配下なら拒否する。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "multimuse"


@dataclass(frozen=True)
class AppPaths:
    data: Path        # セッション・プリセット等（$XDG_DATA_HOME/multimuse）
    cache: Path       # $XDG_CACHE_HOME/multimuse
    config: Path      # settings.json / presets.json
    state: Path       # history.jsonl
    downloads: Path   # 既定のダウンロード保存先
    profile: str
    test_override: bool  # MULTIMUSE_DATA_DIR が設定されているか

    def pane_data_dir(self, dir_name: str) -> Path:
        return self.data / "panes" / dir_name

    def pane_cache_dir(self, dir_name: str) -> Path:
        return self.cache / "panes" / dir_name

    @property
    def settings_file(self) -> Path:
        return self.config / "settings.json"

    @property
    def presets_file(self) -> Path:
        return self.config / "presets.json"

    @property
    def history_file(self) -> Path:
        return self.state / "history.jsonl"

    @property
    def crash_reports_dir(self) -> Path:
        """異常レポートの保存先（state 配下。0700・中身は 0600）。"""
        return self.state / "crash-reports"


def _xdg(name: str, default: str) -> Path:
    value = os.environ.get(name)
    if value and value.startswith("/"):
        return Path(value)
    return Path.home() / default


def _profile_suffix(profile: str) -> str:
    if profile and profile != "default":
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in profile)
        return f"/profiles/{safe}"
    return ""


def _downloads_dir() -> Path:
    # XDG DOWNLOAD（ユーザ特殊ディレクトリ）。GLib に依存したくないので
    # xdg-user-dir があれば使う。取れなければ ~/Downloads。
    try:
        import subprocess
        out = subprocess.run(["xdg-user-dir", "DOWNLOAD"], capture_output=True,
                             text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip().startswith("/"):
            return Path(out.stdout.strip())
    except Exception:
        pass
    d = Path.home() / "Downloads"
    return d if d.is_dir() else Path.home() / "ダウンロード"


def resolve_paths() -> AppPaths:
    """パスを解決する（ディレクトリ作成はしない: テストからも呼ぶため）。"""
    profile = os.environ.get("MULTIMUSE_PROFILE", "default")
    override = os.environ.get("MULTIMUSE_DATA_DIR", "")
    if override:
        base = Path(override).expanduser()
        if not base.is_absolute():
            raise SystemExit("MULTIMUSE_DATA_DIR は絶対パスで指定してください")
        return AppPaths(data=base / "data", cache=base / "cache",
                        config=base / "config", state=base / "state",
                        downloads=base / "downloads", profile=profile,
                        test_override=True)
    suffix = _profile_suffix(profile)
    data = _xdg("XDG_DATA_HOME", ".local/share") / APP_NAME
    cache = _xdg("XDG_CACHE_HOME", ".cache") / APP_NAME
    config = _xdg("XDG_CONFIG_HOME", ".config") / APP_NAME
    state = _xdg("XDG_STATE_HOME", ".local/state") / APP_NAME
    if suffix:
        data = data.parent / (data.name + suffix)
        cache = cache.parent / (cache.name + suffix)
        config = config.parent / (config.name + suffix)
        state = state.parent / (state.name + suffix)
    return AppPaths(data=data, cache=cache, config=config, state=state,
                    downloads=_downloads_dir(), profile=profile,
                    test_override=False)


def ensure_dirs(paths: AppPaths) -> None:
    dirs = [paths.data, paths.cache, paths.config, paths.state]
    from .crash_reports import disabled_by_env
    if not disabled_by_env():
        # 異常レポート無効化時は crash-reports ディレクトリも作らない
        # （ドキュメントの「送信も保存もしない」と完全一致させる）
        dirs.append(paths.crash_reports_dir)
    for d in dirs:
        if d.is_symlink():
            # シンボリックリンクされたディレクトリは触らない（リンク先を 0700 に
            # chmod したりリンク先を読み書きしない。実書込側
            # （crash_reports._persist など）でも symlink なら拒否する）
            continue
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            d.chmod(0o700)
        except OSError:
            pass


def _contains(a: Path, b: Path) -> bool:
    """a が b を含む（または等しい）。"""
    try:
        b.relative_to(a)
        return True
    except ValueError:
        return False


def guard_test_paths(paths: AppPaths) -> None:
    """selftest / snapshot 用のガード。違反なら SystemExit（非 0）。"""
    if not paths.test_override:
        raise SystemExit(
            "selftest/snapshot は MULTIMUSE_DATA_DIR=<絶対パス> を設定して"
            "テスト用データディレクトリで実行してください（実データを保護するため）")
    # .. やシンボリックリンクで抜けられないよう、比較はすべて resolve() 後に行う
    base = Path(os.environ["MULTIMUSE_DATA_DIR"]).expanduser().resolve()
    home = Path.home().resolve()
    if _contains(base, home) or _contains(home, base):
        raise SystemExit(f"MULTIMUSE_DATA_DIR が $HOME と包含関係です: {base}")
    for r in _real_data_roots():
        if _contains(base, r) or _contains(r, base):
            raise SystemExit(f"MULTIMUSE_DATA_DIR が実データ既定パスと包含関係です: {base} vs {r}")


def _real_data_roots() -> list[Path]:
    """実データの既定パス（DATA/CACHE/CONFIG/STATE の multimuse/。resolve 済み）。
    プロファイル別のディレクトリはこの配下に入る。"""
    return [(_xdg(env, default) / APP_NAME).resolve() for env, default in (
        ("XDG_DATA_HOME", ".local/share"), ("XDG_CACHE_HOME", ".cache"),
        ("XDG_CONFIG_HOME", ".config"), ("XDG_STATE_HOME", ".local/state"))]


def guard_output_path(path: Path) -> Path:
    """selftest/snapshot の出力先ファイルを検査し、resolve 済みパスを返す。
    実データ既定パス配下なら SystemExit。"""
    target = path.expanduser().resolve()
    for r in _real_data_roots():
        if _contains(r, target):
            raise SystemExit(f"出力先が実データ既定パス配下です: {target} (in {r})")
    return target
