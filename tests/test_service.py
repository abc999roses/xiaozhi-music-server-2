"""Offline unit tests for settings, caching and provider data handling."""
import os
import unittest
from unittest.mock import Mock, patch

import app as service


class SettingsTests(unittest.TestCase):
    def test_invalid_integer_falls_back_to_default(self):
        for value in ("5m", "", "-1"):
            with self.subTest(value=value), patch.dict(os.environ, {"DEMO": value}), \
                    self.assertLogs(service.logger, "WARNING") as logs:
                self.assertEqual(service._int_env("DEMO", 300), 300)
                self.assertIn("DEMO", logs.output[0])

    def test_valid_integer_and_default(self):
        with patch.dict(os.environ, {"DEMO": " 60 "}):
            self.assertEqual(service._int_env("DEMO", 300), 60)
        self.assertEqual(service._int_env("DEMO_UNSET", 300), 300)

    def test_list_ignores_spaces_and_empty_items(self):
        with patch.dict(os.environ, {"DEMO": "https://a.example, https://b.example,"}):
            self.assertEqual(service._list_env("DEMO", "*"), ["https://a.example", "https://b.example"])
        self.assertEqual(service._list_env("DEMO_UNSET", "*"), ["*"])



class CacheTests(unittest.TestCase):
    def setUp(self):
        service._search_cache.clear()
        self.addCleanup(service._search_cache.clear)

    def test_distinct_searches_do_not_grow_without_limit(self):
        client = Mock()
        client.search.return_value = [{"videoId": "demo_123-xy", "title": "Demo"}]
        with patch.object(service, "music_client", return_value=client):
            for number in range(service.CACHE_ENTRIES + 50):
                service._search_sync(f"query {number}", 1)
            self.assertEqual(len(service._search_cache), service.CACHE_ENTRIES)
            calls = client.search.call_count
            service._search_sync(f"query {number}", 1)
            self.assertEqual(client.search.call_count, calls, "recent search was not cached")

    def test_expired_entry_is_removed(self):
        cache = service._TTLCache(2)
        cache.set("a", 1, 0)
        self.assertIsNone(cache.get("a"))
        self.assertEqual(len(cache), 0)

    def test_least_recently_used_entry_is_dropped(self):
        cache = service._TTLCache(2)
        cache.set("a", 1, 60)
        cache.set("b", 2, 60)
        cache.get("a")
        cache.set("c", 3, 60)
        self.assertEqual([cache.get(key) for key in "abc"], [1, None, 3])

    def test_cached_stream_reports_remaining_lifetime(self):
        self.addCleanup(service._stream_cache.clear)
        stream = service.StreamResponse(videoId="demo_123-xy", url="https://audio.invalid/demo", expiresIn=180)
        with patch.object(service.time, "monotonic", return_value=1000.0) as clock:
            service._stream_cache.set("demo_123-xy", stream, 180)
            clock.return_value = 1120.0
            self.assertEqual(service._cached_stream("demo_123-xy").expiresIn, 60)
        self.assertEqual(stream.expiresIn, 180, "cached value was modified")



class ProviderDataTests(unittest.TestCase):
    def test_null_metadata_does_not_break_a_track(self):
        track = service._track({"videoId": "demo_123-xy", "title": None, "artists": None, "album": None, "thumbnails": None})
        self.assertEqual(track.title, "Untitled")
        self.assertEqual(track.artists, [])
        self.assertIsNone(track.album)
        self.assertIsNone(track.thumbnail)

    def resolve(self, formats):
        service._stream_cache.clear()
        self.addCleanup(service._stream_cache.clear)
        with patch.object(service.yt_dlp, "YoutubeDL") as ydl:
            ydl.return_value.__enter__.return_value.extract_info.return_value = {"formats": formats}
            return service._resolve_stream_sync("demo_123-xy")

    def test_mime_type_follows_the_chosen_container(self):
        for ext, codec, expected in (("m4a", "mp4a.40.2", "audio/mp4"), ("webm", "opus", "audio/webm"), ("xyz", "other", None)):
            with self.subTest(ext=ext):
                stream = self.resolve([{"url": "https://audio.invalid/demo", "acodec": codec, "ext": ext}])
                self.assertEqual(stream.mimeType, expected)

    def test_default_player_clients_exist_in_the_pinned_extractor(self):
        try:
            from yt_dlp.extractor.youtube._base import INNERTUBE_CLIENTS
        except ImportError:
            self.skipTest("extractor internals moved or not installed")
        self.assertLessEqual(set(service.YOUTUBE_PLAYER_CLIENTS) - {"default"}, set(INNERTUBE_CLIENTS))


if __name__ == "__main__":
    unittest.main()
