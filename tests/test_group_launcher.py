import io
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from stocks import group_launcher, ths_web


class TestGroupLauncher(unittest.TestCase):
    def test_parse_target_accepts_only_group_links(self):
        self.assertEqual(group_launcher.parse_target("omgweb://groups=002439.SZ"), "groups=002439.SZ")
        self.assertEqual(group_launcher.parse_target("OMGWEB://groups=920001.BJ#x"), "groups=920001.BJ")
        for url in (
            "",
            "http://127.0.0.1:8765/#groups=002439.SZ",
            "omgweb://groups=002439.XX",
            "omgweb://groups=002439",
            "omgweb://open?url=https://example.com",
        ):
            self.assertIsNone(group_launcher.parse_target(url), url)

    def test_running_workbench_is_reused(self):
        with (
            patch.object(group_launcher, "is_running", return_value=True) as running,
            patch.object(group_launcher, "_launch") as launch,
            patch.object(group_launcher, "default_port", return_value=9123),
        ):
            opener = Mock()
            self.assertTrue(group_launcher.handle_url("omgweb://groups=002439.SZ", opener=opener))
        launch.assert_not_called()
        running.assert_called_once_with(9123)
        opener.assert_called_once_with("http://127.0.0.1:9123/#groups=002439.SZ")

    def test_stopped_workbench_is_started_once(self):
        with (
            patch.object(group_launcher, "is_running", side_effect=[False, False, True]) as running,
            patch.object(group_launcher, "_launch") as launch,
        ):
            opener = Mock()
            ok = group_launcher.handle_url(
                "omgweb://groups=002439.SZ", port=8765, opener=opener, sleep=lambda _: None
            )
        self.assertTrue(ok)
        launch.assert_called_once_with(8765)
        self.assertEqual(running.call_count, 3)
        opener.assert_called_once_with("http://127.0.0.1:8765/#groups=002439.SZ")

    def test_start_timeout_does_not_open_browser(self):
        with (
            patch.object(group_launcher, "is_running", return_value=False),
            patch.object(group_launcher, "_launch") as launch,
        ):
            opener = Mock()
            ok = group_launcher.handle_url(
                "omgweb://groups=002439.SZ", port=8765, opener=opener, wait=0
            )
        self.assertFalse(ok)
        launch.assert_called_once_with(8765)
        opener.assert_not_called()

    def test_invalid_url_does_nothing(self):
        with patch.object(group_launcher, "is_running") as running:
            opener = Mock()
            self.assertFalse(group_launcher.handle_url("omgweb://evil", opener=opener))
        running.assert_not_called()
        opener.assert_not_called()

    def test_ensure_installed_skips_other_platforms(self):
        with (
            patch.object(group_launcher.sys, "platform", "linux"),
            patch.object(group_launcher, "install_macos_app") as install,
        ):
            self.assertFalse(group_launcher.ensure_installed())
        install.assert_not_called()

    def test_applescript_passes_url_to_launcher(self):
        script = group_launcher._applescript(
            Path("/tmp/omg root"), "/usr/bin/python3", Path("/tmp/omg data/group_launcher.log")
        )
        self.assertIn("on open location theURL", script)
        self.assertIn("cd '/tmp/omg root' && /usr/bin/python3 -m stocks.group_launcher", script)
        self.assertIn("quoted form of theURL", script)
        self.assertIn("'/tmp/omg data/group_launcher.log' 2>&1 &", script)
        self.assertTrue(script.rstrip().endswith("end open location"))

    def test_sync_runtime_copies_code_and_env_without_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            (project / "stocks" / "ai").mkdir(parents=True)
            (project / "stocks" / "__init__.py").write_text("")
            (project / "stocks" / "ths_web.py").write_text("code")
            (project / "stocks" / "stocks.db").write_text("big")
            (project / "stocks" / "ai" / "chat.py").write_text("unused")
            (project / "stocks" / ".serena").mkdir()
            (project / "stocks" / ".serena" / "project.yml").write_text("private")
            (project / "stocks" / "ths_web_assets").mkdir()
            (project / "stocks" / "ths_web_assets" / "index.html").write_text("web")
            settings = (
                "OMG_THS_USERNAME=test\nOMG_THS_PASSWORD='a=b'\n"
                "OMG_THS_COOKIES=userid=123; token=x\nOMG_THS_WEB_PORT=9123\n"
                f"OMG_DATA_DIR={root / 'data'}\n"
            )
            (project / ".env").write_text(
                settings + "OMG_LLM_API_KEY=private\nOMG_WENCAI_COOKIE=x\nOMG_THS_OTHER=unused\n"
            )
            with (
                patch.dict(os.environ, {"OMG_DATA_DIR": str(root / "data")}),
                patch.object(group_launcher, "_ROOT", project),
            ):
                runtime = group_launcher.sync_runtime()
            self.assertEqual(runtime, root / "data" / "runtime")
            self.assertTrue((runtime / "stocks" / "ths_web.py").is_file())
            self.assertTrue((runtime / "stocks" / "ths_web_assets" / "index.html").is_file())
            self.assertFalse((runtime / "stocks" / ".serena").exists())
            self.assertFalse((runtime / "stocks" / "stocks.db").exists())
            self.assertFalse((runtime / "stocks" / "ai").exists())
            self.assertEqual((runtime / ".env").read_text(), settings)
            self.assertEqual((runtime / ".env").stat().st_mode & 0o777, 0o600)

    @unittest.skipUnless(hasattr(os, "fchmod"), "需要 fchmod")
    def test_runtime_env_is_replaced_only_after_permission_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            (project / "stocks").mkdir(parents=True)
            env = project / ".env"
            with (
                patch.dict(os.environ, OMG_DATA_DIR=str(root / "data")),
                patch.object(group_launcher, "_ROOT", project),
            ):
                env.write_text("OMG_THS_COOKIES=old\n")
                dest = group_launcher.sync_runtime() / ".env"
                env.write_text("OMG_THS_COOKIES=new\n")
                with patch.object(os, "fchmod", side_effect=PermissionError), self.assertRaises(PermissionError):
                    group_launcher.sync_runtime()
                self.assertEqual(dest.read_text(), "OMG_THS_COOKIES=old\n")
                self.assertEqual(set(dest.parent.iterdir()), {dest, dest.parent / "stocks"})
                env.write_text("OMG_LLM_API_KEY=private\n")
                group_launcher.sync_runtime()
                self.assertFalse(dest.exists())

    def test_failed_registration_is_retried_even_after_forced_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "OMGWeb.app"
            registrations = []

            def run(args, *, check, **kwargs):
                self.assertTrue(check)
                if args[0] == "osacompile":
                    info = app / "Contents" / "Info.plist"
                    info.parent.mkdir(parents=True)
                    info.write_bytes(plistlib.dumps({}))
                else:
                    self.assertEqual(args, [group_launcher._LSREGISTER, "-f", str(app)])
                    registrations.append(args)
                    if len(registrations) == 2:
                        raise subprocess.CalledProcessError(1, args)

            with (
                patch.object(group_launcher.sys, "platform", "darwin"),
                patch.dict(os.environ, OMG_DATA_DIR=tmp),
                patch.object(group_launcher, "sync_runtime", return_value=root / "runtime"),
                patch.object(subprocess, "run", side_effect=run),
            ):
                self.assertTrue(group_launcher.ensure_installed())
                with self.assertRaises(subprocess.CalledProcessError):
                    group_launcher.install_macos_app(force=True)
                self.assertTrue(group_launcher.ensure_installed())
                self.assertTrue(group_launcher.ensure_installed())
                self.assertEqual(len(registrations), 3)

    def test_probe_identifies_workbench_without_exposing_api_data(self):
        client = ths_web.create_app().test_client()
        headers = {"Origin": "null"}
        result = client.get("/workbench-ping", headers=headers)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data, b"omg-ths-web")
        self.assertEqual(result.headers.get("Access-Control-Allow-Origin"), "null")
        self.assertEqual(client.get("/workbench-ping", headers={"Host": "example.org"}).status_code, 403)
        api = client.get("/api/status", headers=headers)
        self.assertEqual(api.status_code, 403)
        self.assertNotIn("Access-Control-Allow-Origin", api.headers)

    def test_add_url_scheme_registers_omgweb(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "OMGWeb.app"
            info = app / "Contents" / "Info.plist"
            info.parent.mkdir(parents=True)
            info.write_bytes(plistlib.dumps({"CFBundleName": "OMGWeb"}))
            group_launcher._add_url_scheme(app)
            data = plistlib.loads(info.read_bytes())
        self.assertEqual(data["CFBundleURLTypes"][0]["CFBundleURLSchemes"], ["omgweb"])

    def test_no_browser_flag_is_silent_on_start_reuse_and_bind_race(self):
        for running, bind_error in ((False, None), (True, None), (False, OSError())):
            with (
                self.subTest(running=running, bind_error=bind_error),
                patch.dict(os.environ, OMG_THS_WEB_PORT="8765"),
                patch.object(ths_web, "load_dotenv"),
                patch.object(ths_web, "_existing_workbench", side_effect=[running, True]),
                patch.object(ths_web, "make_server", side_effect=bind_error) as make_server,
                patch.object(ths_web.webbrowser, "open") as browser,
                redirect_stdout(io.StringIO()),
            ):
                ths_web.main(["--no-browser"])
                browser.assert_not_called()
                if not running and not bind_error:
                    make_server.return_value.serve_forever.assert_called_once_with()
                    make_server.return_value.server_close.assert_called_once_with()

    def test_default_main_opens_browser_for_existing_workbench(self):
        with (
            patch.dict(os.environ, {"OMG_THS_WEB_PORT": "8765"}),
            patch.object(ths_web, "load_dotenv"),
            patch.object(ths_web, "_existing_workbench", return_value=True),
            patch.object(ths_web.webbrowser, "open") as browser,
            patch.object(sys, "argv", ["omg"]),
            redirect_stdout(io.StringIO()),
        ):
            ths_web.main()
        browser.assert_called_once_with("http://127.0.0.1:8765")


if __name__ == "__main__":
    unittest.main()
