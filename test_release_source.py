"""Offline contract checks. Every HTTP request is intercepted inside this suite."""

import asyncio
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import aiohttp

if __package__:
    from . import release_source as rs
else:
    import release_source as rs


SAMPLES = {rs.SHELL: b"sample shell", rs.LAUNCHER: b"sample launcher", rs.QQ: b"MZ sample QQ"}


def release():
    version = "v4.19.0"
    return {
        "tag_name": version,
        "draft": False,
        "prerelease": False,
        "assets": [
            {
                "name": name,
                "digest": "sha256:" + hashlib.sha256(SAMPLES[name]).hexdigest(),
                "state": "uploaded",
                "size": len(SAMPLES[name]),
                "browser_download_url": rs._url(rs.OFFICIAL, version, name),
            }
            for name in (rs.SHELL, rs.LAUNCHER)
        ],
    }


class Context:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass


class Reply(Context):
    def __init__(self, body=b"", code=200, **headers):
        self.body, self.status = body, code
        self.headers = headers
        self.content_length = len(body)
        self.content = self

    async def iter_chunked(self, _):
        yield self.body[:2]
        yield self.body[2:]

    async def readexactly(self, n):
        assert n == 2
        return self.body[:n]


class HTTP(Context):
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def get(self, url, *, allow_redirects, headers=None):
        assert not allow_redirects
        if url == rs.QQ_TENCENT and headers:
            assert headers == {"Range": "bytes=0-1"}
        self.calls.append(url)
        response = next(self.responses)
        if isinstance(response, BaseException):
            raise response
        return response


def quiet(*_):
    pass


class ReleaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name)
        self.client = self.enterContext(patch.object(rs.aiohttp, "ClientSession"))

    def small_choice(self):
        self.enterContext(patch.object(rs, "QQ_SIZE", len(SAMPLES[rs.QQ])))
        self.enterContext(
            patch.object(rs, "QQ_SHA256", hashlib.sha256(SAMPLES[rs.QQ]).hexdigest())
        )
        return rs._official_choice([release()])

    def responses(self, *items):
        self.client.return_value = HTTP(*items)
        return self.client.return_value

    async def catalog(self, value, qq):
        response = value if isinstance(value, Exception) else Reply(json.dumps(value).encode())
        http = self.responses(response, qq)
        with (
            patch.object(Path, "iterdir", side_effect=AssertionError),
            patch.object(Path, "open", side_effect=AssertionError),
        ):
            result = await rs.discover()
        self.assertEqual(http.calls, [rs.API, rs.QQ_TENCENT])
        return result

    async def test_official_priority_and_small_tencent_probe(self):
        valid = Reply(b"MZ", 206, **{"Content-Range": f"bytes 0-1/{rs.QQ_SIZE}"})
        catalog = await self.catalog([{"draft": True}, {"prerelease": True}, release()], valid)
        self.assertEqual(catalog["official_status"], "available")
        self.assertEqual(
            [(c["source"], c["qq_source"]) for c in catalog["choices"]],
            [("official", "tencent"), ("archive", "tencent")],
        )

    async def test_no_disk_discovery_or_automatic_archive_download(self):
        for value, reason in [([], "empty"), (TimeoutError(), "unreachable"), ([{}], "invalid")]:
            for failed in (Reply(code=404), Reply(b"XX", 206), TimeoutError()):
                catalog = await self.catalog(value, failed)
                self.assertEqual(catalog["official_status"], reason)
                self.assertIn("Rodert", catalog["note"])
                self.assertEqual(catalog["choices"], [rs._archive("archive")])

    async def test_bad_metadata_and_tampered_pins(self):
        for key, wrong in [
            ("size", 2**32),
            ("digest", None),
            ("digest", "md5:0"),
            ("browser_download_url", "https://other.invalid"),
        ]:
            item = release()
            item["assets"][0][key] = wrong
            self.assertEqual(
                (await self.catalog([item], Reply(code=404)))["official_status"], "invalid"
            )
        for name in rs.NAMES:
            choice = rs._archive("archive")
            choice["digests"][name] = "0" * 64
            with self.assertRaises(ValueError):
                await rs.obtain(choice, self.dest, quiet)

    async def test_offline_metadata_only(self):
        choice = rs.offline_choice()
        self.assertEqual((choice["source"], choice["qq_source"]), ("offline", "offline"))
        self.assertEqual(choice["size"], 351_543_369)
        self.assertEqual(choice["sizes"][rs.QQ], 314_581_680)
        self.assertEqual(
            choice["digests"][rs.QQ],
            "b25c0d3ce9df764074a9118d0ded927e1b2d7ebf60e306112e8df18a040ec492",
        )
        with self.assertRaises(ValueError):
            await rs.obtain(choice, self.dest, quiet)
        self.client.assert_not_called()

    async def test_fresh_download_per_request_with_selected_sources(self):
        choice = self.small_choice()
        for source, url in [("tencent", rs.QQ_TENCENT), ("archive", rs.QQ_ARCHIVE)]:
            folder = self.dest / source
            folder.mkdir()
            choice["qq_source"] = source
            progress = []
            http = self.responses(
                Reply(code=302, Location="https://release-assets.githubusercontent.com/bin"),
                *(Reply(b) for b in SAMPLES.values()),
            )
            path = await rs.obtain(choice, folder, lambda n, total: progress.append((n, total)))
            self.assertEqual(http.calls[-1], url)
            self.assertEqual(path, folder)
            self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, SAMPLES)
            self.assertEqual(progress, sorted(progress))
            self.assertEqual(progress[0], (0, choice["size"]))
            self.assertEqual(progress[-1], (choice["size"], choice["size"]))
            with self.assertRaises(ValueError):
                await rs.obtain(choice, folder, quiet)

    async def test_tencent_failure_does_not_switch_or_leave_partial_files(self):
        choice = self.small_choice()
        for failure, expected in [
            (Reply(code=404), RuntimeError),
            (Reply(code=302, Location=rs.QQ_ARCHIVE), RuntimeError),
            (Reply(b"short"), ValueError),
            (Reply(b"X" * len(SAMPLES[rs.QQ])), ValueError),
            (aiohttp.ClientConnectionError("signed-url-secret"), RuntimeError),
            (TimeoutError("signed-url-secret"), RuntimeError),
            (asyncio.CancelledError(), asyncio.CancelledError),
        ]:
            http = self.responses(Reply(SAMPLES[rs.SHELL]), Reply(SAMPLES[rs.LAUNCHER]), failure)
            with self.assertRaises(expected) as caught:
                await rs.obtain(choice, self.dest, quiet)
            if expected is not asyncio.CancelledError:
                self.assertIn("QQ.exe", str(caught.exception))
                self.assertNotIn("signed-url-secret", str(caught.exception))
            self.assertEqual(len(http.calls), 3)
            self.assertEqual(http.calls[-1], rs.QQ_TENCENT)
            self.assertFalse(list(self.dest.iterdir()))

    async def test_untrusted_redirects_and_redirect_limit(self):
        choice = self.small_choice()
        for bad in [
            "http://release-assets.githubusercontent.com/download",
            "https://objects.githubusercontent.com.evil.invalid/f",
            "https://objects.githubusercontent.com@other.invalid/f",
            "file:///tmp/abc",
        ]:
            http = self.responses(Reply(code=302, Location=bad))
            with self.assertRaisesRegex(ValueError, rs.SHELL):
                await rs.obtain(choice, self.dest, quiet)
            self.assertEqual(len(http.calls), 1)
        redirect = Reply(code=307, Location="https://objects.githubusercontent.com/o")
        http = self.responses(*([redirect] * 5))
        with self.assertRaises(ValueError):
            await rs.obtain(choice, self.dest, quiet)
        self.assertEqual(len(http.calls), 4)
        self.assertFalse(list(self.dest.iterdir()))

    def sample_recovery(self):
        # Tiny test payloads with the same validation and transport as the real release.
        choice = {
            **self.small_choice(),
            "source": "recovery",
            "qq_source": "offline",
            "version": "v4.18.42",
        }
        self.enterContext(patch.object(rs, "recovery_choice", return_value=choice))
        (self.dest / rs.QQ).write_bytes(SAMPLES[rs.QQ])
        return choice

    async def test_recovery_is_explicit_and_pinned(self):
        choice = rs.recovery_choice()
        self.assertEqual(choice, {**rs.offline_choice(), "source": "recovery"})
        self.assertEqual(choice["version"], "v4.18.42")
        self.assertEqual(
            choice["digests"][rs.SHELL],
            "02e5ff0f79916c1e04c81c1b4590056406fb4293f1f1300c955e71fd08b2829d",
        )
        self.assertEqual(
            choice["digests"][rs.LAUNCHER],
            "46c3ec155aa61f12e89bbf97013a21243d00b0019b5565992a88852d7627f39c",
        )
        with self.assertRaises(ValueError):
            await rs.obtain(choice, self.dest, quiet)
        for change in (
            {"url": "https://untrusted.invalid/pkg"},
            {"qq_source": "archive"},
            {"version": "v4.19.0"},
            {"digests": {**choice["digests"], rs.QQ: "0" * 64}},
        ):
            with self.assertRaisesRegex(ValueError, "备用归档"):
                await rs.obtain_recovery({**choice, **change}, self.dest, quiet)
        self.client.assert_not_called()

    async def test_recovery_requires_only_verified_upload_before_network(self):
        self.small_choice()
        qq = self.dest / rs.QQ
        for data in (None, b"short", b"x" * len(SAMPLES[rs.QQ]), SAMPLES[rs.QQ]):
            if data:
                qq.write_bytes(data)
            if data == SAMPLES[rs.QQ]:
                (self.dest / "extra").write_bytes(b"do not touch")
            with self.assertRaisesRegex(ValueError, "QQ.exe"):
                await rs.obtain_recovery(rs.recovery_choice(), self.dest, quiet)
            if data:
                self.assertEqual(qq.read_bytes(), data)
        self.client.assert_not_called()

    async def test_recovery_gets_two_files_only_and_counts_qq(self):
        choice = self.sample_recovery()
        http = self.responses(Reply(SAMPLES[rs.SHELL]), Reply(SAMPLES[rs.LAUNCHER]))
        progress = []
        dest = await rs.obtain_recovery(
            choice, self.dest, lambda n, total: progress.append((n, total))
        )
        self.assertEqual(dest, self.dest)
        self.assertEqual(
            http.calls,
            [
                "https://github.com/zjj1280637679-ship-it/napcatqq-archive/releases/download/v4.18.42/NapCat.Shell.zip",
                "https://github.com/zjj1280637679-ship-it/napcatqq-archive/releases/download/v4.18.42/NapCat.Shell.Windows.OneKey.zip",
            ],
        )
        self.assertEqual({p.name: p.read_bytes() for p in dest.iterdir()}, SAMPLES)
        self.assertEqual(progress[0], (rs.QQ_SIZE, choice["size"]))
        self.assertEqual(progress[-1], (choice["size"], choice["size"]))
        self.assertEqual(progress, sorted(progress))

    async def test_recovery_failure_preserves_only_user_qq(self):
        choice = self.sample_recovery()
        for bad, expected in [
            (Reply(code=404), RuntimeError),
            (Reply(b"X" * len(SAMPLES[rs.LAUNCHER])), ValueError),
            (asyncio.CancelledError(), asyncio.CancelledError),
        ]:
            http = self.responses(Reply(SAMPLES[rs.SHELL]), bad)
            with self.assertRaises(expected):
                await rs.obtain_recovery(choice, self.dest, quiet)
            self.assertEqual(len(http.calls), 2)
            self.assertEqual(
                {p.name: p.read_bytes() for p in self.dest.iterdir()}, {rs.QQ: SAMPLES[rs.QQ]}
            )

    async def test_total_timeout(self):
        class Slow(Reply):
            async def iter_chunked(self, _):
                await asyncio.sleep(5)
                yield self.body

        choice = self.small_choice()
        self.responses(Slow(SAMPLES[rs.SHELL]))
        with (
            patch.object(rs, "DOWNLOAD_LIMIT", 0.01),
            self.assertRaisesRegex(RuntimeError, rs.SHELL),
        ):
            await rs.obtain(choice, self.dest, quiet)
        self.assertFalse(list(self.dest.iterdir()))


if __name__ == "__main__":
    unittest.main()
