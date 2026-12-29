"""stocks.util 单元测试。"""

import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import requests
from adata.common.utils.sunrequests import sun_requests

from stocks import util
from stocks.util import fmt_chg, force_direct_http, supports_color


class TestFmtChg(unittest.TestCase):
    def test_formats_finite_numeric_values(self):
        self.assertEqual(fmt_chg(1.234), "+1.23%")
        self.assertEqual(fmt_chg("-0.5"), "-0.50%")

    def test_rejects_nonfinite_and_nonnumeric_values(self):
        for value in (
            float("nan"),
            float("inf"),
            float("-inf"),
            None,
            "bad",
            True,
        ):
            with self.subTest(value=value):
                self.assertEqual(fmt_chg(value), "-")


class TestSupportsColor(unittest.TestCase):
    class Stream:
        def __init__(self, is_tty):
            self.is_tty = is_tty

        def isatty(self):
            return self.is_tty

    def test_requires_tty(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(supports_color(self.Stream(True)))
            self.assertFalse(supports_color(self.Stream(False)))

    def test_no_color_presence_disables_color_even_when_empty(self):
        with patch.dict(os.environ, {"NO_COLOR": ""}, clear=True):
            self.assertFalse(supports_color(self.Stream(True)))


class TestForceDirectHttp(unittest.TestCase):
    def test_adata_retry_overrides_do_not_rewrite_another_threads_arguments(self):
        url = "https://q.10jqka.com.cn/gn/"
        with patch.object(sun_requests, "request") as original:
            with force_direct_http(), ThreadPoolExecutor(max_workers=1) as pool:
                sun_requests.request("get", url, times=4, retry_wait_time=500)
                direct = original.call_args.kwargs
                self.assertEqual((direct["times"], direct["retry_wait_time"]), (2, 0))
                pool.submit(sun_requests.request, "get", url, times=4).result()
                original.assert_called_with("get", url, times=4)
            self.assertIs(sun_requests.request, original)

    def test_adata_guard_only_applies_to_direct_callers_and_restores_after_error(self):
        url = "https://q.10jqka.com.cn/gn/"
        original = sun_requests.request
        with patch("requests.request", return_value=MagicMock(status_code=200)) as send:
            with self.assertRaisesRegex(RuntimeError, "boom"):
                with force_direct_http(), ThreadPoolExecutor(max_workers=1) as pool:
                    with force_direct_http():
                        sun_requests.request(url=url, timeout=3)
                    sun_requests.request(url=url)
                    pool.submit(sun_requests.request, url=url).result()
                    raise RuntimeError("boom")
            sun_requests.request(url=url)

        self.assertEqual([call.kwargs.get("timeout") for call in send.call_args_list], [3, 8, None, None])
        self.assertEqual(sun_requests.request, original)

    def test_only_direct_ths_failures_start_cooldown(self):
        url = "https://d.10jqka.com.cn/v6/line/example"
        blocked = requests.Response()
        blocked.status_code = 403
        with (
            patch.object(util, "_THS_BLOCKED_UNTIL", 0.0),
            patch.object(requests.Session, "send", return_value=blocked) as send,
            force_direct_http(fail_on_limit=True),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            self.assertEqual(pool.submit(requests.get, url).result().status_code, 403)
            with self.assertRaises(requests.HTTPError):
                sun_requests.request(url=url)
            with self.assertRaisesRegex(RuntimeError, "同花顺行情接口暂时不可用"):
                sun_requests.request(url=url)
            send.return_value = MagicMock(status_code=200)
            self.assertEqual(pool.submit(sun_requests.request, url=url).result().status_code, 200)
            self.assertEqual(send.call_count, 3)

    def test_keeps_proxy_env_and_forces_session_direct(self):
        proxy = "http://127.0.0.1:7897"
        seen = {}

        def fake_send(self, request, **kwargs):
            seen["proxies"] = kwargs.get("proxies")
            seen["timeout"] = kwargs.get("timeout")
            seen["http_proxy"] = os.environ.get("http_proxy")
            seen["HTTPS_PROXY"] = os.environ.get("HTTPS_PROXY")
            resp = MagicMock()
            resp.status_code = 200
            return resp

        with patch.dict(
            os.environ,
            {"http_proxy": proxy, "HTTPS_PROXY": proxy, "ALL_PROXY": proxy},
            clear=True,
        ):
            with patch.object(requests.Session, "send", fake_send):
                with force_direct_http():
                    self.assertEqual(os.environ.get("http_proxy"), proxy)
                    self.assertEqual(os.environ.get("HTTPS_PROXY"), proxy)
                    requests.Session().get("https://82.push2.eastmoney.com/")

        self.assertEqual(dict(seen["proxies"]), {"http": "", "https": "", "all": ""})
        self.assertEqual(seen["timeout"], 15)
        self.assertEqual(seen["http_proxy"], proxy)
        self.assertEqual(seen["HTTPS_PROXY"], proxy)

    def test_restores_env_and_request_on_exception(self):
        proxy = "http://127.0.0.1:7897"
        with patch.dict(os.environ, {"http_proxy": proxy}, clear=True):
            original = requests.Session.request
            with self.assertRaises(RuntimeError):
                with force_direct_http():
                    self.assertEqual(os.environ.get("http_proxy"), proxy)
                    raise RuntimeError("boom")
            self.assertEqual(os.environ.get("http_proxy"), proxy)
            self.assertIs(requests.Session.request, original)

    def test_nested_same_thread_restores_once(self):
        proxy = "http://127.0.0.1:7897"
        with patch.dict(os.environ, {"https_proxy": proxy}, clear=True):
            original = requests.Session.request
            with force_direct_http():
                with force_direct_http():
                    self.assertEqual(os.environ.get("https_proxy"), proxy)
                self.assertEqual(os.environ.get("https_proxy"), proxy)
            self.assertEqual(os.environ.get("https_proxy"), proxy)
            self.assertIs(requests.Session.request, original)

    def test_concurrent_enter_exit_leaves_request_intact(self):
        original = requests.Session.request
        errors: list[BaseException] = []

        def worker():
            try:
                for _ in range(20):
                    with force_direct_http():
                        pass
            except BaseException as exc:  # noqa: BLE001 — collect for assertion
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
            self.assertFalse(t.is_alive())
        self.assertEqual(errors, [])
        self.assertIs(requests.Session.request, original)

    def test_concurrent_direct_requests_are_not_serialized(self):
        rendezvous = threading.Barrier(2)
        errors: list[BaseException] = []

        def fake_request(self, method, url, **kwargs):
            rendezvous.wait(timeout=1)
            return MagicMock(status_code=200)

        def worker():
            try:
                with force_direct_http():
                    requests.Session().request("GET", "https://example.com/")
            except BaseException as exc:  # noqa: BLE001 — collect for assertion
                errors.append(exc)

        with patch.object(requests.Session, "request", fake_request):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())

        self.assertEqual(errors, [])

    def test_fail_on_limit_raises_for_403(self):
        response = requests.Response()
        response.status_code = 403
        with patch.object(requests.Session, "send", return_value=response):
            with self.assertRaises(requests.HTTPError):
                with force_direct_http(fail_on_limit=True):
                    requests.Session().get("https://example.com/")

    def test_context_does_not_disable_proxy_in_another_thread(self):
        proxy = "http://127.0.0.1:7897"
        entered = threading.Event()
        release = threading.Event()
        seen = {}

        def holder():
            with force_direct_http():
                entered.set()
                release.wait(timeout=3)

        def fake_send(self, request, **kwargs):
            seen["proxies"] = kwargs.get("proxies")
            return MagicMock(status_code=200)

        with patch.dict(os.environ, {"HTTPS_PROXY": proxy}, clear=True):
            with patch.object(requests.Session, "send", fake_send):
                thread = threading.Thread(target=holder)
                thread.start()
                self.assertTrue(entered.wait(timeout=1))
                requests.Session().get("https://example.com/")
                release.set()
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())

        self.assertEqual(seen["proxies"].get("https"), proxy)


if __name__ == "__main__":
    unittest.main()
