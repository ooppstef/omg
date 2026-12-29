"""macOS 通过 omgweb://groups=002439.SZ 按需启动本机工作台并打开分组页。"""

from __future__ import annotations

import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from pathlib import Path

from stocks import paths
from stocks.util import env_int, load_dotenv

SCHEME = "omgweb"
APP_NAME = "OMGWeb.app"
DEFAULT_PORT = 8765
_ROOT = Path(__file__).resolve().parents[1]
_TARGET = re.compile(r"groups=\d{6}\.(?:SH|SZ|BJ)")
_WEB_SETTINGS = {
    "OMG_THS_USERNAME", "OMG_THS_PASSWORD", "OMG_THS_COOKIES",
    "OMG_THS_WEB_PORT", paths.DATA_DIR_ENV,
}
_RUNTIME_FILES = {
    "__init__.py", "group_launcher.py", "paths.py", "util.py",
    "ths_web.py", "ths_sync.py", "ths_bridge.py", "ths_quotes.py",
    "db.py", "stock_models.py", "etf_universe.csv",
    "ths_web_assets", "index.html", "styles.css", "app.js",
}
_LSREGISTER = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)


def default_port() -> int:
    load_dotenv()
    return env_int("OMG_THS_WEB_PORT", DEFAULT_PORT)


def base_url(port: int | None = None) -> str:
    return f"http://127.0.0.1:{port or default_port()}"


def parse_target(url: str) -> str | None:
    """从 omgweb://groups=002439.SZ 提取并校验要打开的 hash。"""
    prefix = f"{SCHEME}://"
    text = (url or "").strip()
    if not text.lower().startswith(prefix):
        return None
    target = text[len(prefix):].split("#", 1)[0].strip("/")
    return target if _TARGET.fullmatch(target) else None


def is_running(port: int | None = None) -> bool:
    from stocks.ths_web import _existing_workbench

    return _existing_workbench(base_url(port))


def _launch(port: int) -> subprocess.Popen:
    env = dict(os.environ, OMG_THS_WEB_PORT=str(port))
    log_path = paths.data_file("ths_web.log")
    kwargs = {"cwd": str(_ROOT), "env": env, "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    else:
        kwargs["start_new_session"] = True
    with log_path.open("ab") as log:
        return subprocess.Popen(
            [sys.executable, "-m", "stocks.ths_web", "--no-browser"],
            stdout=log, stderr=log, **kwargs,
        )


def handle_url(
    url: str,
    *,
    port: int | None = None,
    opener=webbrowser.open,
    wait: float = 10.0,
    sleep=time.sleep,
) -> bool:
    """打开工作台分组页；未启动时先拉起工作台。已运行时不重启。"""
    target = parse_target(url)
    if target is None:
        return False
    port = port or default_port()
    if not is_running(port):
        _launch(port)
        deadline = time.monotonic() + wait
        while not is_running(port):
            if time.monotonic() >= deadline:
                return False
            sleep(0.2)
    opener(f"{base_url(port)}/#{target}")
    return True


def runtime_dir() -> Path:
    return paths.user_data_dir() / "runtime"


def _sync_settings(target: Path) -> None:
    source = _ROOT / ".env"
    dest = target / ".env"
    settings = []
    if source.is_file():
        for line in source.read_text(encoding="utf-8").splitlines(keepends=True):
            key, separator, _ = line.partition("=")
            if separator and key.strip() in _WEB_SETTINGS:
                settings.append(line)
    if not settings:
        dest.unlink(missing_ok=True)
        return
    with paths.private_writer(dest) as handle:
        handle.writelines(settings)


def sync_runtime() -> Path:
    """把运行工作台所需的代码同步到应用支持目录，避免启动器读取桌面目录被系统拦截。"""
    target = runtime_dir()
    if target == _ROOT:
        return target
    shutil.copytree(
        _ROOT / "stocks", target / "stocks",
        ignore=lambda _, names: set(names) - _RUNTIME_FILES,
        dirs_exist_ok=True,
    )
    _sync_settings(target)
    return target


def _applescript(root: Path, python: str, log: Path) -> str:
    command = (
        f"cd {shlex.quote(str(root))} && {shlex.quote(str(python))} "
        f"-m stocks.group_launcher "
    )
    escaped = command.replace("\\", "\\\\").replace('"', '\\"')
    log_path = shlex.quote(str(log))
    return (
        "on open location theURL\n"
        f'    do shell script "{escaped}" & quoted form of theURL & " >> {log_path} 2>&1 &"\n'
        "end open location\n"
    )


def _add_url_scheme(app: Path) -> None:
    info = app / "Contents" / "Info.plist"
    data = plistlib.loads(info.read_bytes())
    data["CFBundleURLTypes"] = [{
        "CFBundleURLName": "omg.workbench",
        "CFBundleURLSchemes": [SCHEME],
    }]
    data["LSBackgroundOnly"] = True
    data.setdefault("CFBundleIdentifier", "local.omg.workbench")
    info.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_XML))


def install_macos_app(*, force: bool = False) -> Path:
    """安装/更新 omgweb:// 启动器（幂等）。"""
    if sys.platform != "darwin":
        raise RuntimeError("仅支持 macOS")
    data = paths.user_data_dir()
    app = data / APP_NAME
    runtime = sync_runtime()
    log = data / "group_launcher.log"
    config = {"version": 3, "root": str(runtime), "python": sys.executable}
    config_file = data / "group_launcher.json"
    if not force and app.is_dir() and config_file.is_file():
        try:
            if json.loads(config_file.read_text(encoding="utf-8")) == config:
                return app
        except (OSError, ValueError):
            pass
    config_file.unlink(missing_ok=True)
    if app.exists():
        shutil.rmtree(app)
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "launcher.applescript"
        source.write_text(_applescript(runtime, sys.executable, log), encoding="utf-8")
        subprocess.run(
            ["osacompile", "-s", "-o", str(app), str(source)],
            check=True, capture_output=True, timeout=30,
        )
    _add_url_scheme(app)
    subprocess.run([_LSREGISTER, "-f", str(app)], check=True, capture_output=True, timeout=15)
    config_file.write_text(json.dumps(config), encoding="utf-8")
    return app


def ensure_installed() -> bool:
    """归档复盘时自动安装启动器；失败不影响报告生成。"""
    if sys.platform != "darwin":
        return False
    try:
        install_macos_app()
        return True
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if "--install" in args:
        install_macos_app(force=True)
        return 0
    url = next((arg for arg in args if not arg.startswith("--")), "")
    return 0 if handle_url(url) else 1


if __name__ == "__main__":
    raise SystemExit(main())
