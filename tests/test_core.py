"""Automated unit & integration tests for Sakamichi Blog Grabber & Monitor."""
from __future__ import annotations

import base64
import gzip
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from html import escape as html_escape
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from sakamichi_blog.aliases import enrich_member, search_members
from sakamichi_blog.cache import DiskCache
from sakamichi_blog.config import ConfigManager, resolve_project_path
from sakamichi_blog.downloader import ImageDownloader, _is_valid_image_bytes, sanitize_filename
from sakamichi_blog.html_dom import parse_html
from sakamichi_blog.http_client import HttpClient
from sakamichi_blog.models import BlogPost, BlogSummary, MemberInfo
from sakamichi_blog.net_utils import build_access_urls, make_qr_svg
from sakamichi_blog.providers.bokuao import BokuaoProvider
from sakamichi_blog.providers.hinatazaka import HinatazakaProvider
from sakamichi_blog.providers.nogizaka import NogizakaProvider
from sakamichi_blog.providers.sakurazaka import SakurazakaProvider
from sakamichi_blog.service import BlogService
from sakamichi_blog.storage import Storage
from sakamichi_blog.tiktok import (
    TikTokClient,
    extract_hashtags,
    extract_tiktok_timestamp,
    match_members_in_caption,
)
from sakamichi_blog.web_server import start_server_in_background


class FakeHttp(HttpClient):
    def __init__(
        self,
        responses: dict[str, str],
        binary_map: dict[str, tuple[bytes, str]] | None = None,
        post_status: int = 200,
        post_json_body: dict | None = None,
    ):
        super().__init__()
        self._responses = responses
        self._binary_map = binary_map or {}
        self._post_status = post_status
        self._post_json_body = post_json_body if post_json_body is not None else {"ok": True, "code": 200}

    def get_text(self, url: str, referer: str = "", timeout: float | None = None, **kwargs) -> str:
        for key, val in self._responses.items():
            if key in url:
                return val
        raise KeyError(f"Unmocked URL: {url}")

    def get_bytes(
        self,
        url: str,
        referer: str = "",
        timeout: float | None = None,
        allow_redirects: bool = True,
        max_bytes: int | None = None,
        **kwargs,
    ) -> tuple[bytes, str]:
        if url in self._binary_map:
            return self._binary_map[url]
        return b"\xff\xd8\xff\xe0\x00\x10JFIFMOCKJPEGDATA", "image/jpeg"

    def get_bytes_with_meta(
        self,
        url: str,
        referer: str = "",
        timeout: float | None = None,
        allow_redirects: bool = True,
        max_bytes: int | None = None,
        **kwargs,
    ) -> tuple[bytes, str, bool]:
        data, ct = self.get_bytes(url, referer=referer, timeout=timeout, allow_redirects=allow_redirects, max_bytes=max_bytes)
        return data, ct, False

    def post_json(self, url: str, payload: dict, headers: dict | None = None, timeout: float = 12.0):
        body = self._post_json_body
        return SimpleNamespace(status_code=self._post_status, json=lambda: body)


SAMPLE_SAKURA_LIST = """
<html><body>
<select>
  <option value="/s/s46/diary/blog/list?ima=0000&ct=69">山下 瞳月(11.24 21:20 更新) | こんばんは</option>
  <option value="/s/s46/diary/blog/list?ima=0000&ct=50">森田 ひかる(11.11 21:12 更新) | OPERA</option>
</select>
<ul class="com-blog-part">
  <li class="box"><a href="/s/s46/diary/detail/71971?ima=0000&cd=blog">
    <span class="img" style="background-image: url(/files/14/diary/s46/blog/moblog/202611/mob1.jpg);"></span>
    <p class="name">山下 瞳月</p>
    <p class="date wf-a">2026/11/24</p>
    <h3 class="title">　</h3>
    <p class="lead">こんばんは！</p>
  </a></li>
</ul>
</body></html>
"""

SAMPLE_SAKURA_DETAIL = """
<html><body>
<article>
  <h1 class="title">こんばんは</h1>
  <div class="box-article">
    <p>テスト本文<br/><img src="/files/14/diary/s46/blog/moblog/202611/mob1.jpg"/><img src="/files/14/diary/s46/blog/moblog/202611/mob2.jpg"/></p>
  </div>
  <div class="blog-foot">
    <p class="name">山下 瞳月</p>
    <p class="date">2026/11/24 21:20</p>
  </div>
  <div class="blog-foot-nav">
    <a href="/s/s46/diary/blog/list?ima=0000&ct=69">一覧</a>
  </div>
  <img src="/files/14/app/sakurazaka46_app_icon.png"/>
</article>
</body></html>
"""

SAMPLE_HINATA_MEMBER_LIST = """
<html><body>
<select>
  <option value="/s/official/diary/member/list?ima=0000&ct=12">金村 美玖(11.16 16:24 更新) | </option>
  <option value="/s/official/diary/member/list?ima=0000&ct=14">小坂 菜緒(9.30 21:16 更新) | </option>
</select>
<div class="p-blog-article">
  <div class="p-blog-article__head">
    <div class="c-blog-article__title">おすしだよ</div>
    <div class="c-blog-article__date">2026.11.16 16:24</div>
    <div class="c-blog-article__name">金村 美玖</div>
  </div>
  <div class="c-blog-article__text">
    <p>こんにちは！<br/><img src="https://cdn.hinatazaka46.com/files/14/diary/official/member/moblog/202611/mobA.jpg"/></p>
  </div>
  <a class="c-button-blog-detail" href="/s/official/diary/detail/71500?ima=0000&cd=member">個別ページ</a>
</div>
</body></html>
"""


class CoreTests(unittest.TestCase):
    def test_dom_parser_and_sakura_provider(self) -> None:
        http = FakeHttp({
            "diary/blog/list": SAMPLE_SAKURA_LIST,
            "diary/detail/71971": SAMPLE_SAKURA_DETAIL,
        })
        prov = SakurazakaProvider(http)
        summaries, members = prov.fetch_latest_posts()
        self.assertEqual(len(members), 2)
        self.assertEqual(members[0].member_id, "69")
        self.assertEqual(members[0].latest_update_hint, "11.24 21:20")
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0].post_id, "71971")
        self.assertEqual(summaries[0].title, "")  # full-width space trimmed cleanly
        self.assertEqual(summaries[0].published_at, "2026-11-24 21:20")

        post = prov.fetch_post_detail("71971")
        self.assertEqual(post.member_id, "69")
        self.assertEqual(post.published_at, "2026-11-24 21:20")
        # Must strictly exclude app_icon outside box-article!
        self.assertEqual(
            post.image_urls,
            [
                "https://sakurazaka46.com/files/14/diary/s46/blog/moblog/202611/mob1.jpg",
                "https://sakurazaka46.com/files/14/diary/s46/blog/moblog/202611/mob2.jpg",
            ],
        )

    def test_hinata_provider_member_list_includes_images(self) -> None:
        http = FakeHttp({"diary/member/list": SAMPLE_HINATA_MEMBER_LIST})
        prov = HinatazakaProvider(http)
        posts = prov.fetch_member_posts("12")
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].post_id, "71500")
        self.assertEqual(posts[0].published_at, "2026-11-16 16:24")
        self.assertEqual(len(posts[0].image_urls), 1)

    def test_chinese_name_and_nickname_resolution(self) -> None:
        raw_members = [
            MemberInfo("sakurazaka46", "69", "山下 瞳月"),
            MemberInfo("sakurazaka46", "50", "森田 ひかる"),
            MemberInfo("sakurazaka46", "51", "山﨑 天"),
            MemberInfo("sakurazaka46", "53", "遠藤 光莉"),
            MemberInfo("sakurazaka46", "60", "遠藤 理子"),
            MemberInfo("sakurazaka46", "64", "中嶋 優月"),
            MemberInfo("hinatazaka46", "12", "金村 美玖"),
            MemberInfo("hinatazaka46", "14", "小坂 菜緒"),
            MemberInfo("hinatazaka46", "22", "髙橋 未来虹"),
            MemberInfo("hinatazaka46", "32", "平岡 海月"),
            MemberInfo("hinatazaka46", "33", "藤嶌 果歩"),
            MemberInfo("hinatazaka46", "25", "石塚 瑶季"),
            MemberInfo("hinatazaka46", "34", "宮地 すみれ"),
            MemberInfo("hinatazaka46", "36", "渡辺 莉奈"),
        ]
        custom = {"sakurazaka46:69": ["我的小月亮"]}
        members = [enrich_member(m, custom_aliases=custom) for m in raw_members]

        cases = [
            ("瞳月", "69"),
            ("山下瞳月", "69"),
            ("我的小月亮", "69"),
            ("小光", "50"),
            ("森田光", "50"),
            ("天酱", "51"),
            ("山崎天", "51"),
            ("柚子", "64"),
            ("寿司", "12"),
            ("小鱼", "14"),
            ("高桥未来虹", "22"),
            ("水母", "32"),
            ("果步", "33"),
            ("藤岛果步", "33"),
            ("石冢瑶季", "25"),
            ("宫地堇", "34"),
            ("莉奈", "36"),
        ]
        for q, expected_id in cases:
            matches = search_members(q, members)
            self.assertTrue(matches, f"No match for {q}")
            self.assertEqual(matches[0].member.member_id, expected_id, f"Wrong top match for {q}")

        # Ambiguous surname returns both Endos
        endo_matches = search_members("远藤", members)
        self.assertEqual({m.member.member_id for m in endo_matches[:2]}, {"53", "60"})

    def test_storage_downloader_and_web_api(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / "config.json"
            db_path = root / "test.db"
            dl_dir = root / "downloads"

            svc = BlogService(config_path=cfg_path, db_path=db_path)
            try:
                svc.update_config({"download_dir": str(dl_dir)})
                # Inject fake HTTP
                fake_http = FakeHttp({
                    "diary/blog/list": SAMPLE_SAKURA_LIST,
                    "diary/detail/71971": SAMPLE_SAKURA_DETAIL,
                    "diary/member/list": SAMPLE_HINATA_MEMBER_LIST,
                })
                svc.http = fake_http
                svc.downloader.http = fake_http
                for p in svc.providers.values():
                    p.http = fake_http

                # Sync sakura members from mocked list
                mems = [enrich_member(MemberInfo("sakurazaka46", "69", "山下 瞳月"))]
                svc.storage.upsert_members(mems)

                res = svc.grab_member_latest(query="瞳月", count=1)
                self.assertTrue(res["ok"])
                self.assertEqual(res["total_images"], 2)
                self.assertEqual(res["downloaded_now"], 2)

                # Second grab should skip existing files (dedup!)
                res2 = svc.grab_member_latest(query="瞳月", count=1)
                self.assertEqual(res2["downloaded_now"], 0)
                self.assertEqual(res2["skipped_existing"], 2)

                # Test ZIP packaging
                zip_res = svc.get_post_zip("sakurazaka46", "71971")
                self.assertIsNotNone(zip_res)
                assert zip_res is not None
                self.assertGreater(len(zip_res[0]), 50)

                # Test Web API server
                httpd, _ = start_server_in_background(svc, host="127.0.0.1", port=0)
                port = httpd.server_address[1]
                try:
                    with urlopen(f"http://127.0.0.1:{port}/api/bootstrap", timeout=5) as r:
                        boot = json.loads(r.read().decode("utf-8"))
                        self.assertIn("sites", boot)
                        self.assertEqual(boot["stats"]["downloaded_images"], 2)
                    with urlopen(f"http://127.0.0.1:{port}/api/image/sakurazaka46/71971/1", timeout=5) as r:
                        self.assertEqual(r.status, 200)
                        self.assertTrue(r.read().startswith(b"\xff\xd8"))
                    with urlopen(f"http://127.0.0.1:{port}/manifest.json", timeout=5) as r:
                        self.assertEqual(r.status, 200)
                    with urlopen(f"http://127.0.0.1:{port}/api/quick-grab?q=%E7%9E%B3%E6%9C%88", timeout=5) as r:
                        qg = json.loads(r.read().decode("utf-8"))
                        self.assertTrue(qg["ok"])
                finally:
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                svc.close()

    def test_qr_and_sanitize(self) -> None:
        self.assertEqual(sanitize_filename('a/b:c*d?"<>|'), "a_b_c_d_____")
        self.assertEqual(sanitize_filename("CON"), "_CON")
        self.assertEqual(sanitize_filename("nul"), "_nul")
        svg = make_qr_svg("http://192.0.2.10:8765")
        self.assertIn("<svg", svg)
        urls = build_access_urls("0.0.0.0", 8765)
        self.assertEqual(urls["local_url"], "http://127.0.0.1:8765")

    def test_regression_edge_cases_and_security(self) -> None:
        # 1. Reject HTML disguised as HTTP 200 image
        self.assertFalse(_is_valid_image_bytes(b"<html><body>Error 503</body></html>", "text/html"))
        self.assertTrue(_is_valid_image_bytes(b"\x89PNG\r\n\x1a\n00000000", "image/png"))

        # 2. Fuzzy matcher should not false-match repeated ASCII letters or prefix member IDs
        members = [
            enrich_member(MemberInfo("sakurazaka46", "69", "山下 瞳月")),
            enrich_member(MemberInfo("hinatazaka46", "12", "金村 美玖")),
            enrich_member(MemberInfo("hinatazaka46", "14", "小坂 菜緒")),
        ]
        # "1" should not match ct=12 or ct=14 via prefix
        self.assertEqual(search_members("1", members), [])
        # Exact ct="12" still matches
        self.assertEqual(search_members("12", members)[0].member.member_id, "12")
        # "zzz" should match nothing; "ii" should not match single-'i' miku
        self.assertEqual([m.member.member_id for m in search_members("ii", members)], [])

        # 3. Sakurazaka page=1 must NOT falsely apply page-0 dropdown HH:MM
        prov = SakurazakaProvider(FakeHttp({"diary/blog/list": SAMPLE_SAKURA_LIST}))
        p1_posts, _ = prov.fetch_latest_posts(page=1)
        self.assertEqual(p1_posts[0].published_at, "2026-11-24")

        # 4. Downloader: reject HTML 200, dedup changed extension (.png), concurrent grab lock, empty download_dir guard, webhook failure check
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = BlogService(config_path=root / "cfg.json", db_path=root / "db.sqlite")
            try:
                svc.update_config({"download_dir": str(root / "dl")})
                # Empty download_dir patch must NOT overwrite download_dir with ""
                svc.update_config({"download_dir": "", "monitor": {"interval_seconds": 3}})
                self.assertEqual(Path(svc.config.get("download_dir")), root / "dl")
                self.assertEqual(svc.config.get("monitor", "interval_seconds"), 15)

                # Bad image response vs PNG with mismatched URL extension
                fake_http = FakeHttp(
                    {
                        "diary/blog/list": SAMPLE_SAKURA_LIST,
                        "diary/detail/71971": SAMPLE_SAKURA_DETAIL,
                    },
                    binary_map={
                        "https://sakurazaka46.com/files/14/diary/s46/blog/moblog/202611/mob1.jpg": (
                            b"\x89PNG\r\n\x1a\nPNGPAYLOADBYTES",
                            "image/png",
                        ),
                        "https://sakurazaka46.com/files/14/diary/s46/blog/moblog/202611/mob2.jpg": (
                            b"<html><body>Not an image</body></html>",
                            "text/html",
                        ),
                    },
                    post_status=404,
                    post_json_body={"ok": False},
                )
                svc.http = fake_http
                svc.downloader.http = fake_http
                svc.notifier.http = fake_http
                for p in svc.providers.values():
                    p.http = fake_http

                # Concurrent grabs of same post serialize safely without .part crash
                with ThreadPoolExecutor(max_workers=4) as pool:
                    futs = [pool.submit(svc.grab_post, "sakurazaka46", "71971") for _ in range(4)]
                    results = [f.result() for f in futs]
                # Every run should see 1 valid PNG downloaded/skipped and 1 HTML rejected
                self.assertTrue(all(r.failed_count == 1 for r in results))
                self.assertEqual(sum(r.downloaded_now for r in results), 1)
                self.assertEqual(sum(r.skipped_existing for r in results), 3)

                # Webhook HTTP 404 must report warning rather than claiming success
                svc.update_config({
                    "notifications": {
                        "windows_toast": False,
                        "webhook_type": "discord",
                        "webhook_url": "https://discord.example/invalid",
                    }
                })
                test_notif = svc.notifier.send_test_notification()
                self.assertNotIn("discord", test_notif["channels"])
                self.assertTrue(test_notif["warning"])

                # Web server malformed params & invalid site return 400/200 safely (never 500)
                httpd, _ = start_server_in_background(svc, host="127.0.0.1", port=0)
                port = httpd.server_address[1]
                try:
                    with urlopen(f"http://127.0.0.1:{port}/api/posts?limit=abc&offset=-5", timeout=5) as r:
                        self.assertEqual(r.status, 200)
                    with self.assertRaises(HTTPError) as ctx:
                        urlopen(f"http://127.0.0.1:{port}/api/posts/invalid_site/123", timeout=5)
                    self.assertEqual(ctx.exception.code, 400)
                finally:
                    httpd.shutting_down.set()
                    svc.event_bus.close_all()
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                svc.close()

    def test_tiktok_parsing_member_tags_tiksave_hd_and_range_stream(self) -> None:
        # 1. Snowflake timestamp decode
        ts_str = extract_tiktok_timestamp("7712099891664768274")
        self.assertTrue(ts_str.startswith("2026-11-"))

        # 2. Member tag matching across Kanji, Romaji CamelCase, and multi-member captions
        members = [
            enrich_member(MemberInfo("sakurazaka46", "63", "谷口 愛季")),
            enrich_member(MemberInfo("sakurazaka46", "71", "稲熊 ひな")),
            enrich_member(MemberInfo("sakurazaka46", "74", "中川 智尋")),
            enrich_member(MemberInfo("sakurazaka46", "78", "山田 桃実")),
            enrich_member(MemberInfo("sakurazaka46", "47", "藤吉 夏鈴")),
            enrich_member(MemberInfo("sakurazaka46", "51", "山﨑 天")),
            enrich_member(MemberInfo("hinatazaka46", "21", "上村 ひなの")),
            enrich_member(MemberInfo("hinatazaka46", "33", "藤嶌 果歩")),
            enrich_member(MemberInfo("hinatazaka46", "34", "宮地 すみれ")),
        ]

        cap1 = "#You_re_Under_Arrest #TaniguchiAiri #櫻坂46"
        m1 = match_members_in_caption("sakurazaka46", cap1, extract_hashtags(cap1), members)
        self.assertEqual([m.member_id for m in m1], ["63"])

        cap2 = "1番かわいい子 #InagumaHina #NakagawaChihiro #櫻坂46"
        m2 = match_members_in_caption("sakurazaka46", cap2, extract_hashtags(cap2), members)
        self.assertEqual({m.member_id for m in m2}, {"71", "74"})

        cap3 = "愛MUST BE 藤吉夏鈴 ＆ 山﨑天 Ver. #櫻坂46"
        m3 = match_members_in_caption("sakurazaka46", cap3, extract_hashtags(cap3), members)
        self.assertEqual({m.member_id for m in m3}, {"47", "51"})

        cap4 = "#イブの夜何してる？ 上村ひなの×藤嶌果歩 #日向坂46"
        m4 = match_members_in_caption("hinatazaka46", cap4, extract_hashtags(cap4), members)
        self.assertEqual({m.member_id for m in m4}, {"21", "33"})

        # 3. Parse savetikpro profile HTML & tiksave.io HD link priority
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = BlogService(config_path=root / "cfg.json", db_path=root / "db.sqlite")
            try:
                svc.update_config({"download_dir": str(root / "dl")})
                prof_html = """
                <div class="video-item">
                  <div class="pro-thumbnail"><img src="https://p16.example/c1.jpg"/>
                    <div class="view-text"><span>12.3K</span></div>
                  </div>
                  <p class="text-title">Hello #山田桃実 #櫻坂46</p>
                  <p class="text-channel"><span>櫻坂46</span></p>
                  <a class="pro-dl-link" data-name="SaveTikPro.com_7712099891664768274.mp4" href="https://pro.snapcdn.app/sd">DL</a>
                </div>
                """
                vids = svc.tiktok.parse_profile_html("sakurazaka46", "sakurazaka46.officialtk", prof_html)
                self.assertEqual(len(vids), 1)
                self.assertEqual(vids[0].video_id, "7712099891664768274")
                self.assertEqual(vids[0].views_text, "12.3K")

                tiksave_html = """
                <div class="tik-video">
                  <div class="image-tik"><img src="https://p16.example/cov.jpg"/></div>
                  <h3>Hello #山田桃実</h3>
                  <div class="dl-action">
                    <p><a href="https://dl.snapcdn.app/sd1" class="tik-button-dl">Download MP4 [1]</a></p>
                    <p><a href="https://dl.snapcdn.app/hd_best" class="tik-button-dl">Download MP4 HD</a></p>
                    <p><a href="https://dl.snapcdn.app/audio" class="tik-button-dl">Download MP3</a></p>
                  </div>
                </div>
                """
                links = svc.tiktok.parse_tiksave_html(vids[0].video_url, tiksave_html)
                self.assertEqual(links.hd_url, "https://dl.snapcdn.app/hd_best")
                self.assertEqual(links.sd_urls, ["https://dl.snapcdn.app/sd1"])
                self.assertEqual(links.mp3_url, "https://dl.snapcdn.app/audio")

                # 4. Verify HTTP 206 Partial Content video range streaming (essential for iOS Safari!)
                fake_mp4 = root / "dl" / "sample_HD.mp4"
                fake_mp4.parent.mkdir(parents=True, exist_ok=True)
                mp4_payload = b"\x00\x00\x00\x18ftypmp42" + (b"X" * 8000)
                fake_mp4.write_bytes(mp4_payload)
                v = vids[0]
                v.hd_local_path = str(fake_mp4)
                v.hd_filename = fake_mp4.name
                v.hd_size_bytes = len(mp4_payload)
                v.quality_label = "HD"
                v.downloaded = True
                svc.storage.upsert_tiktok_video(v)

                httpd, _ = start_server_in_background(svc, host="127.0.0.1", port=0)
                port = httpd.server_address[1]
                try:
                    req = Request(
                        f"http://127.0.0.1:{port}/api/tiktok/video/sakurazaka46/7712099891664768274",
                        headers={"Range": "bytes=0-15"},
                    )
                    with urlopen(req, timeout=5) as r:
                        self.assertEqual(r.status, 206)
                        self.assertEqual(r.headers.get("Accept-Ranges"), "bytes")
                        self.assertTrue((r.headers.get("Content-Range") or "").startswith("bytes 0-15/"))
                        self.assertEqual(r.read(), mp4_payload[:16])
                finally:
                    httpd.shutting_down.set()
                    svc.event_bus.close_all()
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                svc.close()

    def test_disk_cache_lru_eviction_singleflight_304_stale_and_api(self) -> None:
        import time

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. DiskCache bounded quota + expired-first & LRU eviction
            cache = DiskCache(root / "cache1", max_bytes=3000)
            try:
                self.assertTrue(cache.put("k1", "https://sakurazaka46.com/1.jpg", b"A" * 1000, category="image", ttl_seconds=60))
                time.sleep(0.02)
                self.assertTrue(cache.put("k2", "https://sakurazaka46.com/2.jpg", b"B" * 1000, category="image", ttl_seconds=60))
                time.sleep(0.02)
                # Touch k1 so k2 becomes Least Recently Used!
                e1 = cache.get("k1")
                self.assertIsNotNone(e1)
                self.assertEqual(e1.data, b"A" * 1000)
                time.sleep(0.02)
                # Insert k3 (1000 bytes -> total 3000 ok) and k4 (1000 bytes -> triggers eviction down to <= 2700!)
                self.assertTrue(cache.put("k3", "https://sakurazaka46.com/3.jpg", b"C" * 1000, category="image", ttl_seconds=60))
                self.assertTrue(cache.put("k4", "https://sakurazaka46.com/4.jpg", b"D" * 1000, category="image", ttl_seconds=60))

                st = cache.stats()
                self.assertLessEqual(st["used_bytes"], 3000)
                self.assertGreaterEqual(st["evicted_entries"], 1)
                # k2 was LRU and must have been evicted before recently-touched k1 & brand-new k4
                self.assertIsNone(cache.get("k2"))
                self.assertIsNotNone(cache.get("k4"))
            finally:
                cache.close()

            # 2. HttpClient cache hit, single-flight coalescing, 304 revalidation, and stale-on-error fallback
            cache2 = DiskCache(root / "cache2", max_bytes=10 * 1024 * 1024)
            try:
                calls = {"count": 0, "mode": "ok", "last_headers": {}}

                class InstrumentedHttp(HttpClient):
                    def _request(self, method, url, referer="", timeout=None, allow_redirects=True, stream=False, extra_headers=None, accept_304=False):
                        calls["count"] += 1
                        calls["last_headers"] = dict(extra_headers or {})
                        time.sleep(0.05)  # amplify concurrency overlap
                        if calls["mode"] == "304" and accept_304:
                            return SimpleNamespace(
                                status_code=304,
                                headers={"ETag": '"v1"'},
                                content=b"",
                                text="",
                                encoding="utf-8",
                                close=lambda: None,
                            )
                        if calls["mode"] == "fail":
                            raise RuntimeError("Simulated upstream 503")
                        return SimpleNamespace(
                            status_code=200,
                            headers={"Content-Type": "text/html; charset=utf-8", "ETag": '"v1"'},
                            content=b"<html>cached-page</html>",
                            text="<html>cached-page</html>",
                            encoding="utf-8",
                            close=lambda: None,
                        )

                client = InstrumentedHttp(
                    cache=cache2,
                    cache_config={"min_host_interval_ms": 0, "stale_on_error": True},
                )
                url = "https://sakurazaka46.com/s/s46/diary/blog/list?ima=0000"

                # Single-flight: 6 concurrent threads hit same uncached URL -> only 1 upstream call!
                with ThreadPoolExecutor(max_workers=6) as pool:
                    results = list(pool.map(lambda _: client.get_text(url, cache_ttl=10), range(6)))
                self.assertEqual(calls["count"], 1)
                self.assertTrue(all(r == "<html>cached-page</html>" for r in results))

                # 304 Not Modified revalidation on bypass/recheck
                calls["mode"] = "304"
                text_304 = client.get_text(url, cache_ttl=10, bypass_cache=True)
                self.assertEqual(text_304, "<html>cached-page</html>")
                self.assertEqual(calls["last_headers"].get("If-None-Match"), '"v1"')
                self.assertEqual(cache2.stats()["revalidated_304"], 1)

                # Stale-on-error fallback when upstream fails
                calls["mode"] = "fail"
                text_fb = client.get_text(url, cache_ttl=10, bypass_cache=True)
                self.assertEqual(text_fb, "<html>cached-page</html>")
                self.assertEqual(cache2.stats()["stale_fallbacks"], 1)
            finally:
                cache2.close()

            # 3. End-to-end BlogService SQLite detail reuse + Web /api/proxy-image & /api/cache/* endpoints
            svc = BlogService(config_path=root / "cfg.json", db_path=root / "db.sqlite", cache_dir=root / "svc_cache")
            try:
                svc.update_config({"download_dir": str(root / "dl"), "cache": {"min_host_interval_ms": 0}})
                detail_hits = {"n": 0}
                img_hits = {"n": 0}

                class CountingHttp(HttpClient):
                    def _request(self, method, url, referer="", timeout=None, allow_redirects=True, stream=False, extra_headers=None, accept_304=False):
                        if "diary/detail/71971" in url:
                            detail_hits["n"] += 1
                            body = SAMPLE_SAKURA_DETAIL
                            ct = "text/html; charset=utf-8"
                            raw = body.encode("utf-8")
                        elif "diary/blog/list" in url:
                            body = SAMPLE_SAKURA_LIST
                            ct = "text/html; charset=utf-8"
                            raw = body.encode("utf-8")
                        else:
                            img_hits["n"] += 1
                            raw = b"\xff\xd8\xff\xe0\x00\x10JFIFCACHEDIMGDATA"
                            body = ""
                            ct = "image/jpeg"
                        return SimpleNamespace(
                            status_code=200,
                            headers={"Content-Type": ct},
                            content=raw,
                            text=body,
                            encoding="utf-8",
                            iter_content=lambda chunk_size=65536: [raw],
                            close=lambda: None,
                        )

                chttp = CountingHttp(cache=svc.cache, cache_config={"min_host_interval_ms": 0})
                svc.http = chttp
                svc.downloader.http = chttp
                for p in svc.providers.values():
                    p.http = chttp

                # First detail fetch hits upstream once; second reuses SQLite (0 upstream hits!)
                svc.fetch_and_store_post("sakurazaka46", "71971")
                svc.fetch_and_store_post("sakurazaka46", "71971")
                self.assertEqual(detail_hits["n"], 1)

                # Web API proxy-image: 1st request MISS (stores in cache), 2nd request HIT (0 upstream hits!)
                httpd, _ = start_server_in_background(svc, host="127.0.0.1", port=0)
                port = httpd.server_address[1]
                try:
                    proxy_url = f"http://127.0.0.1:{port}/api/proxy-image?url=https%3A%2F%2Fsakurazaka46.com%2Ffiles%2F14%2Fportrait.jpg"
                    with urlopen(proxy_url, timeout=5) as r1:
                        self.assertEqual(r1.headers.get("X-Cache"), "MISS")
                        self.assertTrue(r1.read().startswith(b"\xff\xd8"))
                    with urlopen(proxy_url, timeout=5) as r2:
                        self.assertEqual(r2.headers.get("X-Cache"), "HIT")
                        self.assertTrue(r2.read().startswith(b"\xff\xd8"))
                    self.assertEqual(img_hits["n"], 1)

                    # Cache stats & clear endpoints
                    with urlopen(f"http://127.0.0.1:{port}/api/cache/stats", timeout=5) as rs:
                        cst = json.loads(rs.read().decode("utf-8"))
                        self.assertEqual(cst["max_size_gb"], 10.0)
                        self.assertGreaterEqual(cst["hits"], 1)
                        self.assertGreater(cst["used_bytes"], 0)

                    clear_req = Request(
                        f"http://127.0.0.1:{port}/api/cache/clear",
                        data=json.dumps({"expired_only": False}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(clear_req, timeout=5) as rc:
                        cres = json.loads(rc.read().decode("utf-8"))
                        self.assertTrue(cres["ok"])
                        self.assertEqual(cres["stats"]["used_bytes"], 0)
                finally:
                    httpd.shutting_down.set()
                    svc.event_bus.close_all()
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                svc.close()

    def test_blog_content_blocks_and_chinese_translation(self) -> None:
        from sakamichi_blog.translator import BlogTranslator

        # 1. Verify interleaved text & photo content_blocks extraction
        interleaved_html = """
        <html><body><article>
          <h1 class="title">こんばんは</h1>
          <div class="box-article">
            <p>山下瞳月です！🌸<br/>11/14.15<br/>
            <img src="/files/14/diary/s46/blog/moblog/202611/mob1.jpg"/>
            <br/>ライブありがとうございました！<br/>
            <img src="/files/14/diary/s46/blog/moblog/202611/mob2.jpg"/>
            <br/>またね！</p>
          </div>
          <div class="blog-foot"><p class="name">山下 瞳月</p><p class="date">2026/11/24 21:20</p></div>
        </article></body></html>
        """
        prov = SakurazakaProvider(FakeHttp({"diary/detail/88888": interleaved_html}))
        post = prov.fetch_post_detail("88888")
        block_types = [b["type"] for b in post.content_blocks]
        self.assertEqual(block_types, ["text", "text", "image", "text", "image", "text"])
        self.assertEqual(post.content_blocks[2]["idx"], 1)
        self.assertEqual(post.content_blocks[4]["idx"], 2)

        # 2. Verify member/emoji protection, pure-date skipping, SQLite persistence, post_zh.txt & REST API
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = BlogService(config_path=root / "cfg.json", db_path=root / "db.sqlite", cache_dir=root / "cache")
            try:
                svc.update_config({"download_dir": str(root / "dl"), "cache": {"min_host_interval_ms": 0}})
                fake_http = FakeHttp({"diary/detail/88888": interleaved_html})
                svc.http = fake_http
                svc.downloader.http = fake_http
                for p in svc.providers.values():
                    p.http = fake_http

                mem = enrich_member(MemberInfo("sakurazaka46", "69", "山下 瞳月"))
                svc.storage.upsert_members([mem])
                svc.grab_post("sakurazaka46", "88888")

                tr_calls = {"n": 0}

                def fake_clients5(texts):
                    tr_calls["n"] += 1
                    mapping = {
                        "こんばんは": "晚上好",
                        "[[T1]]です！[[T0]]": "我是[[T1]]！[[T0]]",
                        "ライブありがとうございました！": "非常感谢大家来看演唱会！",
                        "またね！": "回头见！",
                    }
                    return [mapping.get(t, f"ZH:{t}") for t in texts]

                svc.translator._google_clients5_chunk = fake_clients5  # type: ignore[method-assign]

                res1 = svc.translate_post("sakurazaka46", "88888")
                self.assertTrue(res1["ok"])
                self.assertFalse(res1["cached"])
                self.assertEqual(tr_calls["n"], 1)
                tp = res1["post"]
                self.assertEqual(tp["title_zh"], "晚上好")
                # Member name & emoji preserved, pure date '11/14.15' untouched!
                self.assertIn("山下瞳月", tp["body_zh"])
                self.assertIn("🌸", tp["body_zh"])
                self.assertIn("11/14.15", tp["body_zh"])
                self.assertIn("非常感谢大家来看演唱会！", tp["body_zh"])
                # post_zh.txt written alongside post.txt
                zh_file = Path(tp["saved_dir"]) / "post_zh.txt"
                self.assertTrue(zh_file.exists())
                self.assertIn("山下瞳月", zh_file.read_text(encoding="utf-8"))

                # Second translate hits SQLite cache (0 external calls!)
                res2 = svc.translate_post("sakurazaka46", "88888")
                self.assertTrue(res2["cached"])
                self.assertEqual(tr_calls["n"], 1)

                # Test POST /api/posts/translate endpoint
                httpd, _ = start_server_in_background(svc, host="127.0.0.1", port=0)
                port = httpd.server_address[1]
                try:
                    req = Request(
                        f"http://127.0.0.1:{port}/api/posts/translate",
                        data=json.dumps({"site_id": "sakurazaka46", "post_id": "88888", "force": False}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(req, timeout=5) as r:
                        data = json.loads(r.read().decode("utf-8"))
                        self.assertTrue(data["ok"])
                        self.assertTrue(data["cached"])
                        self.assertEqual(data["post"]["title_zh"], "晚上好")
                finally:
                    httpd.shutting_down.set()
                    svc.event_bus.close_all()
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                svc.close()

    def test_bokuao_provider_aliases_and_tiktok(self) -> None:
        sample_list = """
        <html><body>
          <select>
            <option value="/blog/list/1/0/">ALL</option>
            <option value="/blog/list/1/0/?writer=12">安納 蒼衣</option>
            <option value="/blog/list/1/0/?writer=29">八木 仁愛</option>
          </select>
          <ul class="list--contents">
            <li><a href="/blog/detail/21698">
              <figure class="thumb">
                <img src="/static/common/global-image/blank_thumb.gif" style="background-image:url(https://s3-aop.plusmember.jp/prod/blog/397/1/product/cover1.jpg)">
                <p class="writer">安納 蒼衣</p>
              </figure>
              <time class="date" datetime="2026.11.25">2026.11.25</time>
              <p class="tit">埼玉まみれな幸せ</p>
            </a></li>
          </ul>
        </body></html>
        """
        sample_profile = """
        <html><body>
          <ul class="list--profile">
            <li><a href="/feature/profile_anno_aoi">
              <figure class="ph"><img src="/static/common/global-image/dummy.gif" style="background-image: url(https://bokuao.com/image/profile/anno_aoi_top.jpg);"></figure>
              <p class="name">安納 蒼衣<span class="rubi">ANNO AOI</span></p>
            </a></li>
            <li><a href="/feature/profile_yagi_toa">
              <figure class="ph"><img src="/static/common/global-image/dummy.gif" style="background-image: url(https://bokuao.com/image/profile/yagi_toa_top.jpg);"></figure>
              <p class="name">八木 仁愛<span class="rubi">YAGI TOA</span></p>
            </a></li>
          </ul>
        </body></html>
        """
        sample_detail = """
        <html><body>
          <div class="info--sub"><p class="writer">安納 蒼衣</p></div>
          <section class="section--detail">
            <p class="tit">埼玉まみれな幸せ</p>
            <p class="date">2026.11.25</p>
            <div class="txt nologin">
              <p>今日もお疲れ様です♪</p>
              <p><img src="https://s3-aop.plusmember.jp/prod/blog/397/1/product/pic1.jpg"><br/>楽しかった✨</p>
              <p><img src="https://s3-aop.plusmember.jp/prod/blog/397/1/product/pic2.jpg"></p>
            </div>
          </section>
        </body></html>
        """
        http = FakeHttp({
            "bokuao.com/blog/list/1/0/": sample_list,
            "bokuao.com/feature/profile": sample_profile,
            "bokuao.com/blog/detail/21698": sample_detail,
        })
        prov = BokuaoProvider(http)
        mems = prov.sync_members(fetch_avatars=True)
        self.assertEqual(len(mems), 2)
        self.assertEqual(mems[0].member_id, "12")
        self.assertEqual(mems[0].avatar_url, "https://bokuao.com/image/profile/anno_aoi_top.jpg")

        summaries, _ = prov.fetch_latest_posts()
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0].post_id, "21698")
        self.assertEqual(summaries[0].member_id, "12")
        self.assertEqual(summaries[0].published_at, "2026-11-25")
        self.assertEqual(summaries[0].cover_url, "https://s3-aop.plusmember.jp/prod/blog/397/1/product/cover1.jpg")

        post = prov.fetch_post_detail("21698")
        self.assertEqual(len(post.image_urls), 2)
        self.assertEqual([b["type"] for b in post.content_blocks], ["text", "image", "text", "image"])

        enriched = [enrich_member(m) for m in mems]
        self.assertEqual(search_members("苍衣", enriched)[0].member.member_id, "12")
        self.assertEqual(search_members("八木仁爱", enriched)[0].member.member_id, "29")
        self.assertEqual(search_members("toa", enriched)[0].member.member_id, "29")

        cap = "#YUMEKI さんと一緒に #僕は味方だ #八木仁愛 #僕が見たかった青空"
        matched = match_members_in_caption("bokuao", cap, extract_hashtags(cap), enriched)
        self.assertEqual([m.member_id for m in matched], ["29"])

    def test_nogizaka_provider_and_youtube_collector(self) -> None:
        from sakamichi_blog.youtube import YOUTUBE_CHANNELS_BY_KEY

        sample_nogi_members = 'res({"count":"3","data":[' \
            '{"code":"48006","name":"遠藤 さくら","english_name":"endo sakura","img":"/images/46/endo.jpg","graduation":"NO"},' \
            '{"code":"55389","name":"井上 和","english_name":"nagi inoue","img":"/images/46/inoue.jpg","graduation":"NO"},' \
            '{"code":"10001","name":"運営スタッフ","english_name":"staff","img":"","graduation":"NO"},' \
            '{"code":"11111","name":"卒業メンバー","english_name":"grad","img":"","graduation":"YES"}' \
            ']});'
        sample_nogi_blogs = 'res({"count":"1","data":[{' \
            '"code":"105031","arti_code":"55389","name":"井上 和","date":"2026/11/25 21:54:31",' \
            '"title":"冬の空","img":"/files/46/diary/n46/mob1.jpg","link":"/s/n46/diary/detail/105031?ima=0000",' \
            '"text":"<p>こんにちは！<br/><img src=\\"/files/46/diary/n46/mob1.jpg\\"/><br/>井上和です。</p>"' \
            '}]});'
        prov = NogizakaProvider(FakeHttp({
            "api/list/member": sample_nogi_members,
            "api/list/blog": sample_nogi_blogs,
        }))
        mems = prov.sync_members(fetch_avatars=True)
        self.assertEqual(len(mems), 2)
        self.assertEqual({m.member_id for m in mems}, {"48006", "55389"})
        summaries, hints = prov.fetch_latest_posts()
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0].post_id, "105031")
        self.assertEqual(summaries[0].published_at, "2026-11-25 21:54")
        self.assertEqual(len(summaries[0].image_urls), 1)
        self.assertEqual([b["type"] for b in summaries[0].content_blocks], ["text", "image", "text"])

        enriched = [enrich_member(m) for m in mems]
        self.assertEqual(search_members("小樱", enriched)[0].member.member_id, "48006")
        self.assertEqual(search_members("阿和", enriched)[0].member.member_id, "55389")

        # Test YouTube RSS 2.0 & Atom parsing + SQLite storage + REST API
        sample_rss = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>乃木坂配信中</title>
          <item>
            <title><![CDATA[【Vlog】井上和の休日]]></title>
            <link>https://www.youtube.com/watch?v=RjKcMVGvorU</link>
            <pubDate>Wed, 25 Nov 2026 12:00:00 GMT</pubDate>
            <description><![CDATA[<iframe src="https://www.youtube-nocookie.com/embed/RjKcMVGvorU"></iframe><br>乃木坂46 井上和の休日動画です！]]></description>
          </item>
        </channel></rss>"""

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = BlogService(config_path=root / "cfg.json", db_path=root / "db.sqlite", cache_dir=root / "cache")
            try:
                svc.storage.upsert_members(enriched)
                ch = YOUTUBE_CHANNELS_BY_KEY["nogizaka_haishinchu"]
                vids = svc.youtube.parse_feed_xml(sample_rss, ch)
                self.assertEqual(len(vids), 1)
                self.assertEqual(vids[0].video_id, "RjKcMVGvorU")
                self.assertEqual(vids[0].published_at, "2026-11-25 20:00")
                self.assertNotIn("<iframe", vids[0].description)

                matched = match_members_in_caption("nogizaka46", vids[0].title, [], enriched)
                vids[0].matched_member_keys = [m.member_key for m in matched]
                vids[0].matched_member_names = [m.name_zh for m in matched]
                self.assertEqual(vids[0].matched_member_names, ["井上和"])
                svc.storage.upsert_youtube_video(vids[0])

                listed = svc.list_youtube_videos(query="阿和")
                self.assertEqual(len(listed), 1)
                self.assertEqual(listed[0]["video_id"], "RjKcMVGvorU")
            finally:
                svc.close()

    def test_instagram_discovery_grab_translation_zip_and_api(self) -> None:
        import base64
        from sakamichi_blog.instagram import (
            extract_member_instagram_handle,
            normalize_ig_datetime,
            parse_ig_post_url,
        )

        # 1. Official IG handle extraction must skip group footer handles & pick personal handle
        sample_artist_html = """
        <html><body>
          <a href="https://www.instagram.com/hinatazaka46/">Official Group</a>
          <div class="profile-sns"><a href="https://instagram.com/miku_osushi/">Member IG</a></div>
        </body></html>
        """
        self.assertEqual(extract_member_instagram_handle(sample_artist_html), "miku_osushi")
        self.assertEqual(
            parse_ig_post_url("https://www.instagram.com/miku_osushi/p/Df9UKxvEZsm/?img_index=1"),
            ("miku_osushi", "Df9UKxvEZsm"),
        )
        self.assertEqual(normalize_ig_datetime("20 November 2026 09:17:49"), "2026-11-20 17:17")

        # 2. End-to-end on-demand discovery, pinned-post chronological sorting, carousel download, translation & Web API
        b64_img1 = base64.b64encode(b"https://scontent.example/p1.jpg").decode("ascii")
        b64_img2 = base64.b64encode(b"https://scontent.example/p2.jpg").decode("ascii")
        b64_old = base64.b64encode(b"https://scontent.example/old.jpg").decode("ascii")
        raw_posts = [
            {
                "id": "OLD_PINNED1",
                "type": "image",
                "isVideo": False,
                "caption": "ピン留め投稿",
                "likesCount": 100,
                "commentsCount": 5,
                "createdTime": "28 August 2026 13:03:55",
                "thumbnailUrl": b64_old,
                "sidecarItems": [],
            },
            {
                "id": "NEW_CARO123",
                "type": "sidecar",
                "isVideo": False,
                "caption": "ライブ楽しかった！🌸\n#日向坂46 #金村美玖",
                "likesCount": 9800,
                "commentsCount": 120,
                "createdTime": "20 November 2026 09:17:49",
                "thumbnailUrl": b64_img1,
                "sidecarItems": [
                    {"display_url": b64_img1, "is_video": False},
                    {"display_url": b64_img2, "is_video": False},
                ],
            },
        ]

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = BlogService(config_path=root / "cfg.json", db_path=root / "db.sqlite", cache_dir=root / "cache")
            try:
                svc.update_config({"download_dir": str(root / "dl"), "cache": {"min_host_interval_ms": 0}})
                fake_http = FakeHttp({
                    "hinatazaka46.com/s/official/artist/12": sample_artist_html,
                })
                svc.http = fake_http
                svc.instagram.http = fake_http

                mem = enrich_member(MemberInfo("hinatazaka46", "12", "金村 美玖"))
                svc.storage.upsert_members([mem])

                # Stub storynavigation POST API cleanly
                svc.instagram._sn_post_json = lambda ep, payload, referer_handle="": (  # type: ignore[method-assign]
                    {
                        "found": True,
                        "isPrivate": False,
                        "accountInfo": {"username": "miku_osushi"},
                        "posts": raw_posts,
                    }
                    if ep == "/get-user-profile"
                    else raw_posts
                )
                svc.instagram._insnoop_request_json = lambda method, path, payload=None: (  # type: ignore[method-assign]
                    {"code": 1, "data": []}
                    if "/api/stories/" in path
                    else {"code": 1, "info": {"pk": "12", "storyRequestID": "req"}}
                )

                # Grab by Chinese nickname ("寿司") — must auto-discover @miku_osushi AND pick NEW_CARO123 over OLD_PINNED1!
                res = svc.grab_member_ig_latest(query="寿司", count=1)
                self.assertTrue(res["ok"])
                self.assertEqual(res["handle"], "miku_osushi")
                self.assertEqual(res["results"][0]["post"]["shortcode"], "NEW_CARO123")
                self.assertEqual(res["total_images"], 2)
                self.assertEqual(res["downloaded_now"], 2)

                # Second grab skips existing carousel files (dedup!)
                res2 = svc.grab_member_ig_latest(query="寿司", count=1)
                self.assertEqual(res2["downloaded_now"], 0)
                self.assertEqual(res2["skipped_existing"], 2)

                # Translate IG caption & verify post_zh.txt written
                svc.translator._google_clients5_chunk = lambda texts: [  # type: ignore[method-assign]
                    t.replace("ライブ楽しかった！", "演唱会超开心！") for t in texts
                ]
                tr = svc.translate_ig_post("hinatazaka46", "NEW_CARO123")
                self.assertTrue(tr["ok"])
                self.assertIn("演唱会超开心！", tr["post"]["caption_zh"])
                self.assertIn("金村美玖", tr["post"]["caption_zh"])
                zh_file = Path(tr["post"]["saved_dir"]) / "post_zh.txt"
                self.assertTrue(zh_file.exists())

                # ZIP packaging
                zip_res = svc.get_ig_post_zip("hinatazaka46", "NEW_CARO123")
                self.assertIsNotNone(zip_res)
                assert zip_res is not None
                self.assertTrue(zip_res[1].startswith("IG_"))
                self.assertGreater(len(zip_res[0]), 50)

                # REST API endpoints
                httpd, _ = start_server_in_background(svc, host="127.0.0.1", port=0)
                port = httpd.server_address[1]
                try:
                    with urlopen(f"http://127.0.0.1:{port}/api/ig/accounts", timeout=5) as r:
                        ac = json.loads(r.read().decode("utf-8"))
                        self.assertEqual(ac["total"], 1)
                        self.assertEqual(ac["accounts"][0]["instagram_handle"], "miku_osushi")
                    with urlopen(f"http://127.0.0.1:{port}/api/ig/posts?q=%E5%AF%BF%E5%8F%B8", timeout=5) as r:
                        pl = json.loads(r.read().decode("utf-8"))
                        self.assertEqual(len(pl["posts"]), 2)
                        self.assertEqual(pl["posts"][0]["shortcode"], "NEW_CARO123")
                    with urlopen(f"http://127.0.0.1:{port}/api/ig/image/hinatazaka46/NEW_CARO123/1", timeout=5) as r:
                        self.assertEqual(r.status, 200)
                        self.assertTrue(r.read().startswith(b"\xff\xd8"))
                    with urlopen(f"http://127.0.0.1:{port}/api/ig/preview/hinatazaka46/NEW_CARO123/2", timeout=5) as r:
                        self.assertEqual(r.status, 200)
                        self.assertEqual(r.headers.get("X-Cache"), "LOCAL-DOWNLOAD")
                    with urlopen(f"http://127.0.0.1:{port}/api/ig/zip/hinatazaka46/NEW_CARO123", timeout=5) as r:
                        self.assertEqual(r.status, 200)
                        self.assertTrue(r.read().startswith(b"PK"))
                    with urlopen(f"http://127.0.0.1:{port}/api/ig/quick-grab?q=%E5%AF%BF%E5%8F%B8", timeout=5) as r:
                        qg = json.loads(r.read().decode("utf-8"))
                        self.assertTrue(qg["ok"])

                    # Dedicated Member Hub API: aggregates blog, IG, photos, TikTok, YouTube cleanly
                    with urlopen(f"http://127.0.0.1:{port}/api/members/hinatazaka46/12/hub", timeout=5) as r:
                        hub = json.loads(r.read().decode("utf-8"))
                        self.assertEqual(hub["member"]["name_zh"], "金村美玖")
                        self.assertEqual(hub["member"]["instagram_handle"], "miku_osushi")
                        self.assertEqual(hub["counts"]["ig_posts"], 2)
                        self.assertEqual(hub["counts"]["ig_images"], 2)
                        self.assertEqual(hub["counts"]["total_images"], 2)
                        self.assertEqual(hub["images"][0]["source"], "ig")

                    # Dedicated member blog sync API
                    fake_http._responses["diary/member/list"] = SAMPLE_HINATA_MEMBER_LIST
                    for p in svc.providers.values():
                        p.http = fake_http
                    sync_req = Request(
                        f"http://127.0.0.1:{port}/api/members/hinatazaka46/12/sync-blog",
                        data=json.dumps({"pages": 1}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(sync_req, timeout=5) as rs:
                        sres = json.loads(rs.read().decode("utf-8"))
                        self.assertTrue(sres["ok"])
                        self.assertEqual(sres["fetched"], 1)
                    with urlopen(f"http://127.0.0.1:{port}/api/members/hinatazaka46/12/hub", timeout=5) as r2:
                        hub2 = json.loads(r2.read().decode("utf-8"))
                        self.assertEqual(hub2["counts"]["posts"], 1)

                    # Unified auto-sync endpoint (blogs + IG in parallel, returning updated hub)
                    auto_req = Request(
                        f"http://127.0.0.1:{port}/api/members/hinatazaka46/12/auto-sync",
                        data=json.dumps({"force_refresh": False}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(auto_req, timeout=5) as ra:
                        ares = json.loads(ra.read().decode("utf-8"))
                        self.assertTrue(ares["ok"])
                        self.assertEqual(ares["hub"]["counts"]["posts"], 1)
                        self.assertEqual(ares["hub"]["counts"]["ig_posts"], 2)
                finally:
                    httpd.shutting_down.set()
                    svc.event_bus.close_all()
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                svc.close()


    def test_ig_video_clipboard_sorting_and_stealth_monitors(self) -> None:
        import base64
        from sakamichi_blog import service as svc_mod
        from sakamichi_blog.clipboard import _build_dropfiles_bytes
        from sakamichi_blog.models import BlogSummary
        from sakamichi_blog.tiktok import TikTokVideo
        from sakamichi_blog.youtube import YouTubeVideo

        # 1. Verify Windows CF_HDROP DROPFILES binary structure (20-byte header + UTF-16LE double-NUL)
        drop_bytes = _build_dropfiles_bytes([r"C:\demo\downloads\01.jpg", r"C:\demo\downloads\02.jpg"])
        self.assertEqual(drop_bytes[:4], b"\x14\x00\x00\x00")  # pFiles == 20
        self.assertEqual(drop_bytes[16:20], b"\x01\x00\x00\x00")  # fWide == 1
        self.assertTrue(drop_bytes.endswith(b"\x00\x00\x00\x00"))
        self.assertIn("01.jpg", drop_bytes[20:].decode("utf-16le"))

        # 2. Verify IG video + mixed sidecar video download, Range streaming, copy-for-QQ API,
        #    chronological sorting across all "全部" views, and stealth multi-platform monitor checks!
        b64_img = base64.b64encode(b"https://scontent.example/cover.jpg").decode("ascii")
        b64_vid = base64.b64encode(b"https://scontent.example/reel.mp4").decode("ascii")
        fake_mp4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00" + (b"\x11" * 8192)

        raw_ig = [
            {
                "id": "VID_POST1",
                "type": "video",
                "isVideo": True,
                "caption": "ダンス動画🎬",
                "createdTime": "26 November 2026 09:00:00",  # 17:00 UTC+8
                "thumbnailUrl": b64_img,
                "videoUrl": b64_vid,
                "sidecarItems": [],
            },
            {
                "id": "MIX_CARO1",
                "type": "sidecar",
                "isVideo": False,
                "caption": "写真と動画",
                "createdTime": "25 November 2026 08:00:00",  # 16:00 UTC+8
                "thumbnailUrl": b64_img,
                "sidecarItems": [
                    {"display_url": b64_img, "is_video": False},
                    {"display_url": b64_img, "is_video": True, "video_url": b64_vid},
                ],
            },
        ]

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = BlogService(config_path=root / "cfg.json", db_path=root / "db.sqlite", cache_dir=root / "cache")
            try:
                svc.update_config({
                    "download_dir": str(root / "dl"),
                    "cache": {"min_host_interval_ms": 0},
                    "monitor": {"stealth_jitter": False},
                    "notifications": {"windows_toast": False},
                })
                fake_http = FakeHttp({})
                svc.http = fake_http
                svc.instagram.http = fake_http

                # Stub IG video download to write valid fake_mp4 without hitting network
                def fake_dl_video(*, video_url="", video_b64="", target_path: Path, timeout=60.0) -> int:
                    target_path.write_bytes(fake_mp4)
                    return len(fake_mp4)

                svc.instagram.download_video_file = fake_dl_video  # type: ignore[method-assign]
                svc.instagram._sn_post_json = lambda ep, payload, referer_handle="": {  # type: ignore[method-assign]
                    "found": True,
                    "isPrivate": False,
                    "accountInfo": {"username": "yagitoa_bokuao"},
                    "posts": raw_ig,
                }

                m_bokuao = enrich_member(MemberInfo("bokuao", "29", "八木 仁愛", instagram_handle="yagitoa_bokuao"))
                m_sakura = enrich_member(MemberInfo("sakurazaka46", "69", "山下 瞳月", latest_update_hint="11.24 21:20"))
                m_hinata = enrich_member(MemberInfo("hinatazaka46", "12", "金村 美玖", latest_update_hint="11.25 22:56"))
                svc.storage.upsert_members([m_bokuao, m_sakura, m_hinata])

                # Grab both standalone video post and mixed photo+video carousel
                grab_res = svc.grab_member_ig_latest(handle="yagitoa_bokuao", count=2)
                self.assertTrue(grab_res["ok"])
                r_vid, r_mix = grab_res["results"][0], grab_res["results"][1]
                self.assertEqual(r_vid["total_videos"], 1)
                self.assertEqual(r_vid["videos_downloaded_now"], 1)
                self.assertTrue(Path(r_vid["post"]["video_local_path"]).exists())
                self.assertEqual(r_mix["total_images"], 2)
                self.assertEqual(r_mix["total_videos"], 1)
                self.assertEqual(r_mix["videos_downloaded_now"], 1)
                self.assertTrue(r_mix["post"]["images"][1]["is_video"])
                self.assertTrue(Path(r_mix["post"]["images"][1]["video_local_path"]).exists())

                # Add a blog post for Sakura (older than IG video) and Bokuao date-only post
                svc.storage.upsert_summary(
                    BlogSummary("sakurazaka46", "9001", "https://sakurazaka46.com/s/s46/diary/detail/9001", "S1", "2026-11-24 21:20", "山下 瞳月", member_id="69"),
                    member_name_zh="山下瞳月",
                )
                svc.storage.upsert_summary(
                    BlogSummary("bokuao", "21698", "https://bokuao.com/blog/detail/21698", "B1", "2026-11-25", "八木 仁愛", member_id="29"),
                    member_name_zh="八木仁爱",
                )

                # Verify members "全部成员" sorted chronologically by latest activity DESC:
                # 八木仁爱 (IG 11-26 17:00) > 金村美玖 (11-25 21:56 UTC+8) > 山下瞳月 (11-24 20:20 UTC+8)
                ordered_mems = svc.list_members()
                self.assertEqual([m.name_zh for m in ordered_mems], ["八木仁爱", "金村美玖", "山下瞳月"])

                # Verify combined Gallery (source=all) & IG Video Range endpoint & Copy-for-QQ API
                orig_copy = svc_mod.copy_files_to_clipboard
                copied_calls: list[list[str]] = []

                def fake_clip(paths):
                    lst = [str(Path(p).resolve()) for p in paths]
                    copied_calls.append(lst)
                    return True, f"已复制 {len(lst)} 张原图", lst

                svc_mod.copy_files_to_clipboard = fake_clip
                try:
                    httpd, _ = start_server_in_background(svc, host="127.0.0.1", port=0)
                    port = httpd.server_address[1]
                    try:
                        # IG video streaming with Range header
                        vreq = Request(f"http://127.0.0.1:{port}/api/ig/video/bokuao/VID_POST1", headers={"Range": "bytes=0-15"})
                        with urlopen(vreq, timeout=5) as vr:
                            self.assertEqual(vr.status, 206)
                            self.assertEqual(vr.read(), fake_mp4[:16])

                        # Mixed sidecar slide #2 video endpoint
                        with urlopen(f"http://127.0.0.1:{port}/api/ig/video/bokuao/MIX_CARO1/2", timeout=5) as vr2:
                            self.assertEqual(vr2.status, 200)
                            self.assertEqual(len(vr2.read()), len(fake_mp4))

                        # Combined gallery endpoint (source=all)
                        with urlopen(f"http://127.0.0.1:{port}/api/gallery?source=all", timeout=5) as gr:
                            gdata = json.loads(gr.read().decode("utf-8"))
                            self.assertGreaterEqual(len(gdata["images"]), 3)
                            self.assertEqual(gdata["images"][0]["shortcode"], "VID_POST1")

                        # Copy IG post images for QQ endpoint
                        creq = Request(
                            f"http://127.0.0.1:{port}/api/ig/posts/copy-images",
                            data=json.dumps({"site_id": "bokuao", "shortcode": "MIX_CARO1"}).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urlopen(creq, timeout=5) as cr:
                            cres = json.loads(cr.read().decode("utf-8"))
                            self.assertTrue(cres["ok"])
                            self.assertEqual(cres["count"], 2)
                            self.assertEqual(len(copied_calls[-1]), 2)
                    finally:
                        httpd.shutting_down.set()
                        svc.event_bus.close_all()
                        httpd.shutdown()
                        httpd.server_close()
                finally:
                    svc_mod.copy_files_to_clipboard = orig_copy

                # 3. Verify stealth TikTok & YouTube background update seeding + new item detection
                tk_batch = [
                    TikTokVideo(
                        site_id="sakurazaka46",
                        video_id="7712441357323013394",
                        handle="sakurazaka46.officialtk",
                        video_url="https://www.tiktok.com/@sakurazaka46.officialtk/video/7712441357323013394",
                        title="山下瞳月ダンス #山下瞳月",
                        published_at="2026-11-26 19:31",
                    )
                ]
                svc.tiktok.fetch_profile_videos = lambda sid, pages=1, bypass_cache=False: (  # type: ignore[method-assign]
                    list(tk_batch) if sid == "sakurazaka46" else []
                )
                r_tk_seed = svc.check_tiktok_updates(force=True)
                self.assertEqual(len(r_tk_seed["new_videos"]), 0)  # First seed stays quiet!

                tk_batch.insert(
                    0,
                    TikTokVideo(
                        site_id="sakurazaka46",
                        video_id="7712499999999999999",
                        handle="sakurazaka46.officialtk",
                        video_url="https://www.tiktok.com/@sakurazaka46.officialtk/video/7712499999999999999",
                        title="新動画 #山下瞳月",
                        published_at="2026-11-26 20:10",
                    ),
                )
                r_tk_new = svc.check_tiktok_updates(force=True)
                self.assertEqual(len(r_tk_new["new_videos"]), 1)
                self.assertEqual(r_tk_new["new_videos"][0]["video_id"], "7712499999999999999")

                yt_batch = [
                    YouTubeVideo(
                        site_id="sakurazaka46",
                        video_id="AbCdEfGhIj1",
                        channel_key="sakurazaka_channel",
                        channel_id="UC123",
                        channel_name="櫻坂チャンネル",
                        video_url="https://www.youtube.com/watch?v=AbCdEfGhIj1",
                        title="【Vlog】山下瞳月",
                        published_at="2026-11-26 18:00",
                    )
                ]
                svc.youtube.fetch_channel_videos = lambda ch, bypass_cache=False: (  # type: ignore[method-assign]
                    list(yt_batch) if ch["channel_key"] == "sakurazaka_channel" else []
                )
                r_yt_seed = svc.check_youtube_updates(force=True)
                self.assertEqual(len(r_yt_seed["new_videos"]), 0)  # First seed stays quiet!

                yt_batch.insert(
                    0,
                    YouTubeVideo(
                        site_id="sakurazaka46",
                        video_id="AbCdEfGhIj2",
                        channel_key="sakurazaka_channel",
                        channel_id="UC123",
                        channel_name="櫻坂チャンネル",
                        video_url="https://www.youtube.com/watch?v=AbCdEfGhIj2",
                        title="【最新】山下瞳月 第2弾",
                        published_at="2026-11-26 20:15",
                    ),
                )
                r_yt_new = svc.check_youtube_updates(force=True)
                self.assertEqual(len(r_yt_new["new_videos"]), 1)
                self.assertEqual(r_yt_new["new_videos"][0]["video_id"], "AbCdEfGhIj2")

                # 4. Verify contiguous global blog frontier & on-demand cached Load More (+10 older across all members)
                # Seed isolated old posts for one member (like 金村美玖 from Aug/Sep) + recent page-0 global posts
                svc.storage.upsert_summary(
                    BlogSummary("hinatazaka46", "50001", "https://www.hinatazaka46.com/s/official/diary/detail/50001", "Old Miku", "2026-08-20 17:15", "金村 美玖", member_id="12"),
                    member_name_zh="金村美玖",
                )
                svc.storage.upsert_summary(
                    BlogSummary("hinatazaka46", "71975", "https://www.hinatazaka46.com/s/official/diary/detail/71975", "Rio Top", "2026-11-26 10:23", "清水 理央", member_id="31"),
                    member_name_zh="清水理央",
                )
                svc.storage.upsert_summary(
                    BlogSummary("hinatazaka46", "71974", "https://www.hinatazaka46.com/s/official/diary/detail/71974", "Nano Top", "2026-11-26 10:19", "上村 ひなの", member_id="21"),
                    member_name_zh="上村雏乃",
                )
                svc.record_global_blog_frontier(
                    "hinatazaka46",
                    [
                        BlogSummary("hinatazaka46", "71975", "u", "t", "2026-11-26 10:23", "清水 理央", member_id="31"),
                        BlogSummary("hinatazaka46", "71974", "u", "t", "2026-11-26 10:19", "上村 ひなの", member_id="21"),
                    ],
                )
                # Global Hinatazaka feed MUST NOT leak 金村美玖's isolated 08-20 post ahead of unfetched global pages!
                feed0 = svc.get_blog_feed(site_id="hinatazaka46", limit=16, offset=0)
                self.assertEqual([p["post_id"] for p in feed0["posts"]], ["71975", "71974"])
                self.assertTrue(feed0["has_more"])
                # Member-specific view STILL shows 金村美玖's historical post immediately!
                miku_feed = svc.get_blog_feed(site_id="hinatazaka46", member_id="12", limit=16, offset=0)
                self.assertEqual([p["post_id"] for p in miku_feed["posts"]], ["50001"])

                # Stub Hinatazaka archive page 0 with 12 posts from other members (Nov 25 -> Nov 23)
                arch_pages_called: list[int] = []

                def fake_hina_archive(page: int = 0, bypass_cache: bool = False, cache_ttl=None):
                    arch_pages_called.append(page)
                    if page == 0:
                        items = [
                            BlogSummary(
                                "hinatazaka46",
                                str(71970 - i),
                                f"https://www.hinatazaka46.com/s/official/diary/detail/{71970 - i}",
                                f"Post {i}",
                                f"2026-11-{25 - (i // 5):02d} {20 - (i % 5):02d}:00",
                                f"Member {i}",
                                member_id=str(40 + i),
                            )
                            for i in range(12)
                        ]
                        return items, []
                    return [], []

                svc.providers["hinatazaka46"].fetch_archive_page = fake_hina_archive  # type: ignore[method-assign]
                lm1 = svc.load_more_posts(site_id="hinatazaka46", offset=2, count=10)
                self.assertEqual(arch_pages_called, [0])
                self.assertEqual(len(lm1["posts"]), 10)
                self.assertEqual(lm1["new_count"], 12)
                # All 10 newly loaded posts are strictly chronological across other members (NOT 50001 from Aug!)
                self.assertNotIn("50001", [p["post_id"] for p in lm1["posts"]])
                self.assertEqual(lm1["posts"][0]["post_id"], "71970")
                self.assertEqual(lm1["posts"][-1]["post_id"], "71961")
            finally:
                svc.close()

    def test_x_third_party_parsing_storage_api_and_tab_refresh_guard(self) -> None:
        import time
        from sakamichi_blog.x_client import (
            decode_posfie_used_image,
            parse_fxtwitter_tweet_json,
            parse_posfie_tag_page,
            parse_posfie_thread_html,
        )
        from sakamichi_blog.service import BlogService
        from sakamichi_blog.web_server import start_server_in_background
        import sakamichi_blog.monitor as mon_mod

        # 1. Pure parser checks
        self.assertEqual(
            decode_posfie_used_image("p1316037376167170048/QnAYD6QT_normal.jpg"),
            "https://pbs.twimg.com/profile_images/1316037376167170048/QnAYD6QT_normal.jpg",
        )
        self.assertEqual(
            decode_posfie_used_image("mHYCZViMaQAAFU8X.jpg:medium"),
            "https://pbs.twimg.com/media/HYCZViMaQAAFU8X.jpg?name=orig",
        )
        self.assertEqual(decode_posfie_used_image("https://s.tgstc.com/static/web/img/noicon.png"), "")

        tag_html = """
        <a href="/@u1/p/Old111">2026-10-01</a>
        <a href="/@u2/p/New222">2026-11-26</a>
        <a href="https://posfie.com/@u2/p/New222">dup</a>
        """
        threads = parse_posfie_tag_page(tag_html)
        self.assertEqual([t["path"] for t in threads], ["/@u2/p/New222", "/@u1/p/Old111"])

        thread_html = """
        <html><head><title>櫻坂46 最新まとめ - posfie</title></head><body>
        <script>
        var usedImages = [
          "https://s.tgstc.com/static/web/img/noicon.png",
          "p1316037376167170048/QnAYD6QT_normal.jpg",
          "mHYCZViMaQAAFU8X.jpg:medium",
          "mHAAA111BBB222.png:thumb"
        ];
        </script>
        <div class='list_box type_tweet' data-id='2125879957624947134' data-user='sakurazaka46'>
          <span class="name"><a class="user_link"><img data-s="1" src="https://s.tgstc.com/static/web/p.gif" /><strong>櫻坂46</strong><span>@sakurazaka46</span></a></span>
          <p class='tweet'>今夜のライブ！ #櫻坂46 #山下瞳月 pic.x.com/AbCd123</p>
          <span class='status'><a class="link" href="https://x.com/sakurazaka46/status/2125879957624947134">2026-11-26 20:30:00</a></span>
          <div class="list_photo_box"><img data-s="2" src="https://s.tgstc.com/static/web/p.gif" /></div>
        </div>
        <div class='list_box type_tweet' data-id='2125877228399415621' data-user='media_news'>
          <span class="name"><a class="user_link"><img data-s="0" src="https://s.tgstc.com/static/web/p.gif" /><strong>Media</strong><span>@media_news</span></a></span>
          <p class='tweet'>特集写真公開 #櫻坂46</p>
          <span class='status'><a class="link" href="https://x.com/media_news/status/2125877228399415621">2026-11-26 18:00:02</a></span>
          <div class="list_photo_box"><img data-s="3" src="https://s.tgstc.com/static/web/p.gif" /></div>
        </div>
        </body></html>
        """
        parsed = parse_posfie_thread_html(
            thread_html,
            site_id="sakurazaka46",
            thread_url="https://posfie.com/@u2/p/New222",
            default_tag="櫻坂46",
            account_map={"sakurazaka46": {"handle": "sakurazaka46", "label": "樱坂46 官方"}},
        )
        self.assertEqual(len(parsed), 2)
        p0, p1 = parsed[0], parsed[1]
        self.assertEqual(p0.source_type, "account")
        self.assertEqual(p0.source_key, "@sakurazaka46")
        self.assertEqual(p0.published_at, "2026-11-26 19:30")  # JST 20:30 -> UTC+8 19:30
        self.assertEqual(p0.image_urls, ["https://pbs.twimg.com/media/HYCZViMaQAAFU8X.jpg?name=orig"])
        self.assertNotIn("pic.x.com", p0.text)
        self.assertEqual(p1.source_type, "tag")
        self.assertEqual(p1.source_key, "#櫻坂46")
        self.assertEqual(p1.published_at, "2026-11-26 17:00")

        fx_payload = {
            "code": 200,
            "tweet": {
                "id": "2125890000000000001",
                "url": "https://x.com/nogizaka46/status/2125890000000000001",
                "text": "乃木坂46 新規カット公开 #乃木坂46",
                "created_timestamp": 1795694400,
                "author": {"name": "乃木坂46", "screen_name": "nogizaka46", "avatar_url": "https://pbs.twimg.com/profile_images/1/a.jpg"},
                "likes": 1234,
                "retweets": 456,
                "media": {"photos": [{"url": "https://pbs.twimg.com/media/TEST_FX_PHOTO.jpg"}]},
            },
        }
        fx_post = parse_fxtwitter_tweet_json(fx_payload, site_id="nogizaka46")
        self.assertIsNotNone(fx_post)
        assert fx_post is not None
        self.assertEqual(fx_post.image_urls, ["https://pbs.twimg.com/media/TEST_FX_PHOTO.jpg?name=orig"])
        self.assertEqual(fx_post.likes_count, 1234)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            svc = BlogService(config_path=tmp_path / "config.json", db_path=tmp_path / "test.db")
            try:
                svc.storage.upsert_members([
                    MemberInfo("sakurazaka46", "69", "山下 瞳月", "山下瞳月"),
                    MemberInfo("nogizaka46", "36", "賀喜 遥香", "贺喜遥香"),
                ])

                # 2. Custom X source add / remove & persistence
                add_res = svc.add_x_source("sakurazaka46", "account", "@custom_sakura_acc", label="自定义官号")
                self.assertTrue(add_res["ok"])
                accts = svc.get_x_sources("sakurazaka46")["accounts"]
                self.assertTrue(any(a["handle"] == "custom_sakura_acc" for a in accts))
                svc.remove_x_source("sakurazaka46", "account", "custom_sakura_acc", is_preset=False)
                accts2 = svc.get_x_sources("sakurazaka46")["accounts"]
                self.assertFalse(any(a["handle"] == "custom_sakura_acc" for a in accts2))

                # 3. Storage upsert, chronological ordering, filtering, & stats
                svc._enrich_and_store_x_posts("sakurazaka46", parsed, svc.list_members())
                svc.storage.upsert_x_post(fx_post)
                x_all = svc.list_x_posts(limit=20)
                self.assertEqual(len(x_all), 3)
                dates = [p["published_at"] for p in x_all]
                self.assertEqual(dates, sorted(dates, reverse=True))
                self.assertEqual(svc.storage.stats()["x_posts"], 3)
                acct_only = svc.list_x_posts(site_id="sakurazaka46", source_type="account")
                self.assertEqual(len(acct_only), 1)
                self.assertEqual(acct_only[0]["tweet_id"], "2125879957624947134")

                # 4. Verify BlogMonitor never polls X
                mon_src = Path(mon_mod.__file__).read_text(encoding="utf-8")
                self.assertNotIn("sync_x", mon_src)

                # 5. Tab-refresh governor: first run -> cooldown -> global throttle -> concurrent in-flight -> force bypass
                refresh_calls: list[str] = []
                gate = threading.Event()

                def fake_sync_x(**kwargs):
                    refresh_calls.append(f"x:{kwargs.get('site_id')}")
                    return {"ok": True, "fetched": 2, "new_count": 1, "errors": []}

                def fake_refresh_latest(**kwargs):
                    refresh_calls.append("feed")
                    if not gate.is_set():
                        gate.wait(timeout=1.5)
                    return {"fetched": 1, "new_count": 0, "errors": []}

                def fake_sync_tiktok(**kwargs):
                    refresh_calls.append("tiktok")
                    return {"ok": True, "fetched": 1, "new_count": 0, "errors": []}

                svc.sync_x = fake_sync_x  # type: ignore[method-assign]
                svc.refresh_latest = fake_refresh_latest  # type: ignore[method-assign]
                svc.sync_tiktok = fake_sync_tiktok  # type: ignore[method-assign]

                r1 = svc.trigger_tab_refresh("x", site_id="sakurazaka46")
                self.assertEqual(r1["status"], "refreshed")
                self.assertFalse(r1["skipped"])
                # Immediate repeat hits cooldown!
                r2 = svc.trigger_tab_refresh("x", site_id="sakurazaka46")
                self.assertTrue(r2["skipped"])
                self.assertEqual(r2["status"], "cooldown")
                # Immediate cross-tab switch hits min_global_gap_seconds=3 throttle!
                r3 = svc.trigger_tab_refresh("tiktok")
                self.assertTrue(r3["skipped"])
                self.assertEqual(r3["status"], "throttled")
                # Force bypasses cooldown & global throttle!
                r4 = svc.trigger_tab_refresh("x", site_id="sakurazaka46", force=True)
                self.assertEqual(r4["status"], "refreshed")
                self.assertFalse(r4["skipped"])

                # In-flight dedup check
                svc._tab_refresh_global_ts = 0.0
                holder: list[dict[str, Any]] = []
                t = threading.Thread(target=lambda: holder.append(svc.trigger_tab_refresh("feed")))
                t.start()
                time.sleep(0.08)
                r_busy = svc.trigger_tab_refresh("feed")
                self.assertTrue(r_busy["skipped"])
                self.assertEqual(r_busy["status"], "in_flight")
                gate.set()
                t.join(timeout=3)
                self.assertEqual(holder[0]["status"], "refreshed")

                # 6. HTTP Server API checks for X + /api/tabs/refresh
                httpd, _ = start_server_in_background(svc, host="127.0.0.1", port=0)
                port = httpd.server_address[1]
                try:
                    with urlopen(f"http://127.0.0.1:{port}/api/x/sources?site_id=sakurazaka46", timeout=5) as sr:
                        sdata = json.loads(sr.read().decode("utf-8"))
                        self.assertGreaterEqual(len(sdata["accounts"]), 2)
                        self.assertGreaterEqual(len(sdata["tags"]), 2)

                    with urlopen(f"http://127.0.0.1:{port}/api/x/posts?site_id=sakurazaka46", timeout=5) as pr:
                        pdata = json.loads(pr.read().decode("utf-8"))
                        self.assertEqual(len(pdata["posts"]), 2)

                    treq = Request(
                        f"http://127.0.0.1:{port}/api/tabs/refresh",
                        data=json.dumps({"tab": "x", "site_id": "sakurazaka46"}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(treq, timeout=5) as tr:
                        tdata = json.loads(tr.read().decode("utf-8"))
                        self.assertTrue(tdata["skipped"])
                        self.assertEqual(tdata["status"], "cooldown")
                finally:
                    httpd.shutting_down.set()
                    svc.event_bus.close_all()
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                svc.close()

    def test_portable_paths_gzip_and_etag_304(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            resolved = resolve_project_path("downloads", "downloads")
            self.assertTrue(resolved.is_absolute())
            self.assertEqual(resolved.name, "downloads")

            custom_dl = (root / "custom_dl").resolve()
            with patch.dict(os.environ, {"SAKAMICHI_DOWNLOAD_DIR": str(custom_dl)}):
                cfg = ConfigManager(root / "cfg.json")
                self.assertEqual(cfg.download_dir, custom_dl)

            svc = BlogService(config_path=root / "cfg2.json", db_path=root / "test.db")
            try:
                httpd, _ = start_server_in_background(svc, host="127.0.0.1", port=0)
                port = httpd.server_address[1]
                try:
                    req = Request(
                        f"http://127.0.0.1:{port}/app.js",
                        headers={"Accept-Encoding": "gzip"},
                    )
                    with urlopen(req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.headers.get("Content-Encoding"), "gzip")
                        etag = resp.headers.get("ETag")
                        self.assertTrue(etag)
                        raw_js = gzip.decompress(resp.read()).decode("utf-8")
                        self.assertIn("renderSkeletonGrid", raw_js)

                    req_304 = Request(
                        f"http://127.0.0.1:{port}/app.js",
                        headers={"If-None-Match": str(etag)},
                    )
                    with self.assertRaises(HTTPError) as cm:
                        urlopen(req_304, timeout=5)
                    self.assertEqual(cm.exception.code, 304)
                finally:
                    httpd.shutting_down.set()
                    svc.event_bus.close_all()
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                svc.close()

    def test_instagram_stories_parsing_storage_download_and_api(self) -> None:
        from sakamichi_blog.instagram import normalize_ig_datetime, parse_ig_story_url
        from sakamichi_blog.models import IgImageItem, IgPost
        from sakamichi_blog.web_server import _POST_ID_RE

        # 1. Millisecond timestamp normalization & Story URL parsing
        dt1 = normalize_ig_datetime(1795688223000)
        dt2 = normalize_ig_datetime("1795688223000")
        self.assertRegex(dt1, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
        self.assertEqual(dt1, dt2)
        self.assertEqual(
            parse_ig_story_url("https://www.instagram.com/stories/satsukisugawara_official/4037636440790937645/"),
            ("satsukisugawara_official", "4037636440790937645"),
        )
        self.assertEqual(parse_ig_story_url("https://www.instagram.com/stories/highlights/12345/"), ("", ""))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = ConfigManager(root / "config.json")
            svc = BlogService(config_path=root / "config.json", db_path=root / "blog.db")
            try:
                svc.update_config({"download_dir": str(root / "downloads")})
                mem = MemberInfo(
                    site_id="nogizaka46",
                    member_id="36",
                    name_ja="菅原咲月",
                    name_zh="菅原咲月",
                    instagram_handle="satsukisugawara_official",
                    aliases=["小吉"],
                    starred=True,
                )
                svc.storage.upsert_members([mem], mark_missing_inactive=False)

                # 2. parse_insnoop_stories (photo + video without id + mentioned_users)
                raw_stories = [
                    {
                        "id": "4037636440790937645",
                        "media_type": 1,
                        "image_url": "https://p-w.insnoop.com/photo1",
                        "taken_at": 1795683406000,
                        "mentioned_users": [{"username": "nogizaka46_official"}],
                    },
                    {
                        "media_type": 2,
                        "cover_url": "https://p-w.insnoop.com/cover2",
                        "download_video_url": "https://p-w.insnoop.com/dl_vid2",
                        "video_url": "https://p-w.insnoop.com/v/redir2",
                        "taken_at": 1795688223000,
                    },
                ]
                stories = svc.instagram.parse_insnoop_stories(
                    raw_stories,
                    site_id="nogizaka46",
                    handle="satsukisugawara_official",
                    member_id="36",
                    member_name_ja="菅原咲月",
                    member_name_zh="菅原咲月",
                )
                self.assertEqual(len(stories), 2)
                for s_item in stories:
                    self.assertEqual(s_item.post_type, "story")
                    self.assertTrue(_POST_ID_RE.match(s_item.shortcode))
                # Newest first: video (1795688223000) before photo (1795683406000)
                vid_story, img_story = stories[0], stories[1]
                self.assertEqual(vid_story.video_count, 1)
                self.assertEqual(vid_story.video_url, "https://p-w.insnoop.com/dl_vid2")
                self.assertIn("@nogizaka46_official", img_story.caption)

                # 3. fetch_image_bytes normalizes p-w.insnoop.com application/download -> image/jpeg
                jpeg_bytes = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"0" * 64

                class FakeMediaHttp:
                    def __init__(self) -> None:
                        self.calls: list[str] = []

                    def get_bytes_with_meta(self, url: str, referer: str = "", timeout: float = 20.0, cache_category: str = "image"):
                        self.calls.append(url)
                        return jpeg_bytes, "application/download", False

                    def _get_session(self, url: str | None = None):
                        return FakeVideoSess()

                mp4_bytes = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 5000

                class FakeResp:
                    def __init__(self, status_code: int, content: bytes = b"", headers: dict[str, str] | None = None) -> None:
                        self.status_code = status_code
                        self._content = content
                        self.headers = headers or {}

                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        return False

                    def raise_for_status(self) -> None:
                        if self.status_code >= 400:
                            raise RuntimeError(f"HTTP {self.status_code}")

                    def iter_content(self, chunk_size: int = 131072):
                        if self._content:
                            yield self._content

                seen_video_urls: list[str] = []

                class FakeVideoSess:
                    def get(self, url: str, **kwargs):
                        seen_video_urls.append(url)
                        if "redir" in url:
                            return FakeResp(301, headers={"Location": "https://scontent.cdninstagram.com/story.mp4"})
                        return FakeResp(200, content=mp4_bytes, headers={"Content-Type": "application/download"})

                svc.instagram.http = FakeMediaHttp()  # type: ignore[assignment]
                data_img, ct_img, _ = svc.instagram.fetch_image_bytes(img_url="https://p-w.insnoop.com/photo1")
                self.assertEqual(data_img, jpeg_bytes)
                self.assertEqual(ct_img, "image/jpeg")

                v_path1 = root / "direct.mp4"
                sz1 = svc.instagram.download_video_file(video_url="https://p-w.insnoop.com/dl_vid2", target_path=v_path1)
                self.assertEqual(sz1, len(mp4_bytes))
                self.assertTrue(v_path1.exists())

                v_path2 = root / "redir.mp4"
                sz2 = svc.instagram.download_video_file(video_url="https://p-w.insnoop.com/v/redir", target_path=v_path2)
                self.assertEqual(sz2, len(mp4_bytes))
                self.assertTrue(any("cdn.storynavigation.com/?" in u for u in seen_video_urls))

                # 4. Storage segregation (content_kind) + regular post alongside stories
                reg_post = IgPost(
                    site_id="nogizaka46",
                    shortcode="REGPOST01",
                    handle="satsukisugawara_official",
                    url="https://www.instagram.com/p/REGPOST01/",
                    post_type="image",
                    caption="通常投稿",
                    published_at="2026-11-26 10:00",
                    member_id="36",
                    member_name_ja="菅原咲月",
                    member_name_zh="菅原咲月",
                    cover_url="https://p-w.insnoop.com/reg1",
                    image_urls=["https://p-w.insnoop.com/reg1"],
                    images=[IgImageItem(site_id="nogizaka46", shortcode="REGPOST01", idx=1, url="https://p-w.insnoop.com/reg1")],
                )
                svc.storage.upsert_ig_post(reg_post)

                # Mock fetch_user_stories on client
                svc.instagram.fetch_user_stories = lambda handle, **kw: svc.instagram.parse_insnoop_stories(raw_stories, site_id=kw.get("site_id", "nogizaka46"), handle=handle, member_id=kw.get("member_id", "36"), member_name_ja="菅原咲月", member_name_zh="菅原咲月")  # type: ignore[method-assign]

                grab_res = svc.grab_member_ig_stories(query="小吉")
                self.assertTrue(grab_res["ok"])
                self.assertFalse(grab_res["empty"])
                self.assertEqual(grab_res["total_stories"], 2)
                self.assertEqual(grab_res["new_count"], 2)
                saved_dir = Path(grab_res["results"][0]["saved_dir"])
                self.assertEqual(saved_dir.parent.name, "Stories")

                self.assertEqual(len(svc.storage.list_ig_posts(content_kind="stories")), 2)
                self.assertEqual(len(svc.storage.list_ig_posts(content_kind="posts")), 1)
                self.assertEqual(len(svc.storage.list_ig_posts(content_kind="all")), 3)
                self.assertEqual(svc.storage.stats()["ig_stories"], 2)

                # 5. HTTP Server Story API endpoints
                httpd, _ = start_server_in_background(svc, host="127.0.0.1", port=0)
                port = httpd.server_address[1]
                try:
                    with urlopen(f"http://127.0.0.1:{port}/api/ig/stories", timeout=5) as r:
                        st_data = json.loads(r.read().decode("utf-8"))
                        self.assertEqual(len(st_data["stories"]), 2)
                        self.assertEqual(st_data["stats"]["ig_stories"], 2)

                    with urlopen(f"http://127.0.0.1:{port}/api/ig/posts?content_kind=stories", timeout=5) as r:
                        flt_data = json.loads(r.read().decode("utf-8"))
                        self.assertEqual(len(flt_data["posts"]), 2)
                        self.assertTrue(all(x["is_story"] for x in flt_data["posts"]))

                    greq = Request(
                        f"http://127.0.0.1:{port}/api/ig/stories/grab-member",
                        data=json.dumps({"query": "小吉"}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(greq, timeout=5) as gr:
                        g_res = json.loads(gr.read().decode("utf-8"))
                        self.assertTrue(g_res["ok"])
                        self.assertEqual(g_res["total_stories"], 2)

                    rreq = Request(
                        f"http://127.0.0.1:{port}/api/ig/stories/refresh",
                        data=json.dumps({"site_id": "nogizaka46", "limit_members": 2}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(rreq, timeout=5) as rr:
                        r_res = json.loads(rr.read().decode("utf-8"))
                        self.assertTrue(r_res["ok"])
                        self.assertEqual(r_res["checked_members"], 1)
                finally:
                    httpd.shutting_down.set()
                    svc.event_bus.close_all()
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                svc.close()

    def test_ig_refresh_rotation_covers_every_member(self) -> None:
        """Force-refreshing N members must advance a cursor, not re-check the same N forever."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ConfigManager(root / "config.json")
            svc = BlogService(config_path=root / "config.json", db_path=root / "blog.db")
            try:
                svc.update_config({"download_dir": str(root / "downloads")})
                mems = [
                    MemberInfo(
                        site_id="bokuao",
                        member_id=str(i),
                        name_ja=f"メンバー{i}",
                        name_zh=f"成员{i}",
                        instagram_handle=f"member_{i}",
                    )
                    for i in range(1, 7)
                ]
                svc.storage.upsert_members(mems, mark_missing_inactive=False)

                checked: list[str] = []

                def fake_fetch(handle: str, **_kwargs):
                    checked.append(handle)
                    return []

                svc.instagram.fetch_user_posts = fake_fetch  # type: ignore[method-assign]

                for _ in range(3):
                    res = svc.refresh_instagram_posts(
                        site_id="bokuao",
                        limit_members=2,
                        force_refresh=True,
                    )
                    self.assertEqual(res["checked_members"], 2)

                self.assertEqual(len(checked), 6)
                self.assertEqual(sorted(checked), [f"member_{i}" for i in range(1, 7)])
                # Cursor wrapped around: the 4th round starts again from the first member
                res4 = svc.refresh_instagram_posts(site_id="bokuao", limit_members=2, force_refresh=True)
                self.assertEqual(res4["checked_members"], 2)
                self.assertEqual(len(checked), 8)
            finally:
                svc.close()

    def test_ig_profile_page_posts_are_fresher_than_json_api(self) -> None:
        """A post visible only on the profile HTML page must be returned first (API lags)."""
        from sakamichi_blog.instagram import parse_profile_html_posts

        def b64(url: str) -> str:
            return base64.b64encode(url.encode("utf-8")).decode("ascii")

        old_item = {
            "id": "OLDPOST1234",
            "type": "image",
            "caption": "old",
            "createdTime": "26 November 2026 10:00:00",
            "thumbnailUrl": b64("https://scontent.example/old.jpg"),
        }
        new_item = {
            "id": "NEWPOST1234",
            "type": "image",
            "caption": "new",
            "createdTime": "27 November 2026 09:09:00",
            "thumbnailUrl": b64("https://scontent.example/new.jpg"),
        }

        # 1. Pure parser: v-bind:posts-prop carries HTML-escaped JSON
        page_html = (
            '<div v-bind:posts-prop="'
            + html_escape(json.dumps([new_item, old_item]))
            + '"></div>'
        )
        parsed = parse_profile_html_posts(page_html)
        self.assertEqual([p["id"] for p in parsed], ["NEWPOST1234", "OLDPOST1234"])
        self.assertEqual(parse_profile_html_posts("<html>nothing here</html>"), [])

        # 2. fetch_user_posts merges the page-only post ahead of the (stale) JSON API list
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ConfigManager(root / "config.json")
            svc = BlogService(config_path=root / "config.json", db_path=root / "blog.db")
            try:
                svc.update_config({"download_dir": str(root / "downloads")})
                ig = svc.instagram

                def fake_sn(endpoint: str, _payload, referer_handle: str = ""):
                    if endpoint == "/get-user-profile":
                        return {
                            "found": True,
                            "accountInfo": {"username": "some_member"},
                            "posts": [dict(old_item)],
                        }
                    return []

                ig._sn_post_json = fake_sn  # type: ignore[method-assign]
                ig.fetch_profile_page_posts = lambda _h, **_kw: [dict(new_item), dict(old_item)]  # type: ignore[method-assign]

                posts = ig.fetch_user_posts(
                    "some_member",
                    site_id="bokuao",
                    bypass_cache=True,
                )
                self.assertEqual([p.shortcode for p in posts], ["NEWPOST1234", "OLDPOST1234"])
                self.assertEqual(posts[0].published_at, "2026-11-27 17:09")
                self.assertEqual(posts[0].image_urls, ["https://scontent.example/new.jpg"])
            finally:
                svc.close()

    def test_ig_user_medias_beats_stale_profile_api(self) -> None:
        """A member whose /get-user-profile is frozen for days must still surface her newest post."""
        def b64(url: str) -> str:
            return base64.b64encode(url.encode("utf-8")).decode("ascii")

        stale_post = {
            "id": "STALEPOST01",
            "type": "sidecar",
            "isVideo": False,
            "caption": "",
            "createdTime": "12 November 2026 09:55:36",
            "thumbnailUrl": b64("https://scontent.example/old1.jpg"),
            "sidecarItems": [{"display_url": b64("https://scontent.example/old1.jpg"), "is_video": False}],
        }
        fresh_post = {
            "id": "FRESHPOST1",
            "type": "sidecar",
            "isVideo": False,
            "caption": "",
            "createdTime": "27 November 2026 08:56:39",
            "thumbnailUrl": b64("https://scontent.example/new1.jpg"),
            "sidecarItems": [
                {"display_url": b64("https://scontent.example/new1.jpg"), "is_video": False},
                {"display_url": b64("https://scontent.example/new2.jpg"), "is_video": False},
            ],
        }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ConfigManager(root / "config.json")
            svc = BlogService(config_path=root / "config.json", db_path=root / "blog.db")
            try:
                svc.update_config({"download_dir": str(root / "downloads")})
                ig = svc.instagram

                def fake_sn(endpoint: str, _payload, referer_handle: str = ""):
                    if endpoint == "/get-user-profile":
                        # Profile API frozen 15 days behind and reports the account as found
                        return {
                            "found": True,
                            "accountInfo": {"username": "frozen_member"},
                            "posts": [dict(stale_post)],
                        }
                    if endpoint == "/get-user-medias":
                        return [dict(fresh_post), dict(stale_post)]
                    return []

                ig._sn_post_json = fake_sn  # type: ignore[method-assign]
                ig.fetch_profile_page_posts = lambda _h, **_kw: [dict(stale_post)]  # type: ignore[method-assign]

                posts = ig.fetch_user_posts("frozen_member", site_id="nogizaka46", bypass_cache=True)
                self.assertEqual([p.shortcode for p in posts], ["FRESHPOST1", "STALEPOST01"])
                self.assertEqual(posts[0].published_at, "2026-11-27 16:56")
                self.assertEqual(len(posts[0].image_urls), 2)
                self.assertFalse(posts[0].url.startswith("https://www.instagram.com/p/STALE"))

                # Second call is served from the profile cache, but the medias probe must still
                # notice a brand-new post and force a refetch instead of returning stale data.
                with tempfile.TemporaryDirectory() as tmp2:
                    svc2 = BlogService(config_path=root / "config.json", db_path=root / "db2.sqlite")
                    try:
                        svc2.update_config({"download_dir": str(root / "downloads2")})
                        ig2 = svc2.instagram
                        newer_post = dict(fresh_post)
                        newer_post["id"] = "NEWERPOST2"
                        newer_post["createdTime"] = "27 November 2026 10:30:00"
                        state = {"medias": [dict(fresh_post), dict(stale_post)]}

                        def fake_sn2(endpoint: str, _payload, referer_handle: str = ""):
                            if endpoint == "/get-user-profile":
                                return {
                                    "found": True,
                                    "accountInfo": {"username": "frozen_member"},
                                    "posts": [dict(stale_post)],
                                }
                            if endpoint == "/get-user-medias":
                                return list(state["medias"])
                            return []

                        ig2._sn_post_json = fake_sn2  # type: ignore[method-assign]
                        ig2.fetch_profile_page_posts = lambda _h, **_kw: [dict(stale_post)]  # type: ignore[method-assign]
                        first = ig2.fetch_user_posts("frozen_member", site_id="nogizaka46")
                        self.assertEqual(first[0].shortcode, "FRESHPOST1")

                        state["medias"] = [dict(newer_post)] + state["medias"]
                        ig2._medias_cache.clear()  # bypass the 60s in-memory memo
                        second = ig2.fetch_user_posts("frozen_member", site_id="nogizaka46")
                        self.assertEqual(second[0].shortcode, "NEWERPOST2")
                    finally:
                        svc2.close()
            finally:
                svc.close()


    def test_ig_latest_link_resolver_picks_freshest_source(self) -> None:
        """The fallback resolver must query every mirror endpoint and return the newest shortcode."""
        def b64(url: str) -> str:
            return base64.b64encode(url.encode("utf-8")).decode("ascii")

        stale = {"id": "STALE_0001", "type": "image", "createdTime": "10 November 2026 10:00:00",
                 "thumbnailUrl": b64("https://scontent.example/a.jpg")}
        mid = {"id": "MID_00001", "type": "image", "createdTime": "20 November 2026 10:00:00",
               "thumbnailUrl": b64("https://scontent.example/b.jpg")}
        newest = {"id": "NEW_00001", "type": "image", "createdTime": "27 November 2026 09:00:00",
                  "thumbnailUrl": b64("https://scontent.example/c.jpg")}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ConfigManager(root / "config.json")
            svc = BlogService(config_path=root / "config.json", db_path=root / "blog.db")
            try:
                svc.update_config({"download_dir": str(root / "downloads")})
                ig = svc.instagram

                # /get-user-medias lags, the rendered page is in the middle, profile API is oldest
                ig.fetch_user_medias = lambda *a, **k: [dict(mid), dict(stale)]  # type: ignore[method-assign]
                ig.fetch_profile_page_posts = lambda *a, **k: [dict(newest), dict(mid)]  # type: ignore[method-assign]

                def fake_sn(endpoint: str, _payload, referer_handle: str = ""):
                    if endpoint == "/get-user-profile":
                        return {"found": True, "accountInfo": {"username": "some_member"},
                                "posts": [dict(stale)]}
                    return []

                ig._sn_post_json = fake_sn  # type: ignore[method-assign]

                res = ig.resolve_latest_post("some_member", bypass_cache=True)
                self.assertTrue(res["ok"])
                self.assertEqual(res["shortcode"], "NEW_00001")
                self.assertEqual(res["source"], "profile-page")
                self.assertEqual(res["url"], "https://www.instagram.com/p/NEW_00001/")
                self.assertEqual(res["published_at"], "2026-11-27 17:00")
                reported = {s["name"]: s["newest"] for s in res["sources"]}
                self.assertEqual(reported["get-user-medias"], "MID_00001")
                self.assertEqual(reported["profile-page"], "NEW_00001")

                # One broken endpoint must not sink the whole lookup
                def boom(*_a, **_k):
                    raise RuntimeError("mirror exploded")

                ig.fetch_user_medias = boom  # type: ignore[method-assign]
                res2 = ig.resolve_latest_post("some_member", bypass_cache=True)
                self.assertTrue(res2["ok"])
                self.assertEqual(res2["shortcode"], "NEW_00001")
                self.assertTrue(any(not s["ok"] for s in res2["sources"]))
                self.assertTrue(any("mirror exploded" in e for e in res2["errors"]))

                # Everything down -> ok False with a usable message, no exception
                ig.fetch_profile_page_posts = boom  # type: ignore[method-assign]
                ig._sn_post_json = boom  # type: ignore[method-assign]
                res3 = ig.resolve_latest_post("some_member", bypass_cache=True)
                self.assertFalse(res3["ok"])
                self.assertEqual(res3["shortcode"], "")

                # Service layer: reports whether the resolved link is newer than the archive
                ig.fetch_user_medias = lambda *a, **k: [dict(newest), dict(mid)]  # type: ignore[method-assign]
                svc.storage.upsert_members(
                    [MemberInfo(site_id="nogizaka46", member_id="77", name_ja="テスト",
                                name_zh="测试", instagram_handle="some_member")],
                    mark_missing_inactive=False,
                )
                svc.storage.upsert_ig_post(
                    ig.parse_storynav_posts([dict(mid)], site_id="nogizaka46", handle="some_member")[0]
                )
                link = svc.latest_ig_link(handle="some_member")
                self.assertTrue(link["ok"])
                self.assertEqual(link["shortcode"], "NEW_00001")
                self.assertTrue(link["is_new"])
                self.assertEqual(link["stored_shortcode"], "MID_00001")
            finally:
                svc.close()


    def test_load_more_gradually_crawls_history(self) -> None:
        """Each "加载更多" click must pull a little history upstream, even when local rows suffice."""
        from sakamichi_blog.models import IgPost
        from sakamichi_blog.tiktok import TikTokVideo
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ConfigManager(root / "config.json")
            svc = BlogService(config_path=root / "config.json", db_path=root / "blog.db")
            try:
                svc.update_config({
                    "download_dir": str(root / "downloads"),
                    "monitor": {"stealth_jitter": False},
                    "instagram": {"backfill_batch_size": 2, "backfill_min_revisit_seconds": 0},
                    "tiktok": {"max_backfill_pages": 20, "backfill_pages_per_click": 1},
                })

                # ---- Instagram: rotation across members on every click ----
                mems = [
                    MemberInfo(site_id="bokuao", member_id=str(i), name_ja=f"メン{i}",
                               name_zh=f"成员{i}", instagram_handle=f"member_{i}")
                    for i in range(1, 6)
                ]
                svc.storage.upsert_members(mems, mark_missing_inactive=False)
                for i in range(1, 6):
                    svc.storage.upsert_ig_post(
                        IgPost(site_id="bokuao", shortcode=f"SC{i}00001", handle=f"member_{i}",
                               url="", post_type="image", published_at="2026-11-20 10:00",
                               image_urls=["https://scontent.example/x.jpg"],
                               image_b64s=[base64.b64encode(b"https://scontent.example/x.jpg").decode()])
                    )

                crawled: list[str] = []

                def fake_fetch(handle, **_kw):
                    crawled.append(handle)
                    return []

                svc.instagram.fetch_user_posts = fake_fetch  # type: ignore[method-assign]

                first = svc.load_more_ig_posts(offset=0, count=1)
                self.assertEqual(first["checked_members"], 2)
                self.assertTrue(first["has_more"])
                second = svc.load_more_ig_posts(offset=0, count=1)
                self.assertEqual(second["checked_members"], 2)
                # Local rows (5) already exceeded count(1), yet upstream crawls still happened
                self.assertEqual(len(crawled), 4)
                self.assertEqual(len(set(crawled)), 4, "rotation must not re-crawl the same pair")

                third = svc.load_more_ig_posts(offset=0, count=1)
                self.assertGreaterEqual(third["checked_members"], 1)
                self.assertEqual(len(set(crawled)), 5, "all five members should be covered")

                # ---- TikTok: each click advances one mirror page ----
                advanced: list[tuple[str, int]] = []

                def fake_sync(site_id=None, pages=1, **_kw):
                    advanced.append((str(site_id), int(pages)))
                    return {"fetched": 1, "new_count": 0, "errors": []}

                svc.sync_tiktok = fake_sync  # type: ignore[method-assign]
                for i in range(6):
                    svc.storage.upsert_tiktok_video(
                        TikTokVideo(site_id="sakurazaka46", video_id=f"77{i}", handle="h",
                                    video_url="", title="t", hashtags=[], channel_name="",
                                    published_at="2026-11-20 10:00")
                    )
                for _ in range(4):
                    svc.load_more_tiktok_videos(offset=0, count=2)
                self.assertEqual(len(advanced), 4, "every click should hit the mirror")
                # Each click deepens some account; per account the depth never goes backwards
                depth: dict[str, int] = {}
                for sid, pages in advanced:
                    self.assertGreaterEqual(pages, depth.get(sid, 0))
                    depth[sid] = pages
                self.assertTrue(any(p >= 3 for _s, p in advanced), "at least one account must deepen")
            finally:
                svc.close()


    def test_proxy_master_switch_and_host_allowlist(self) -> None:
        """The proxy master switch must take effect immediately; hosts outside the list stay direct."""
        from sakamichi_blog.service import BlogService as _Svc

        self.assertEqual(_Svc._effective_proxy("http://127.0.0.1:7897", False), "")
        self.assertEqual(_Svc._effective_proxy("http://127.0.0.1:7897", True), "http://127.0.0.1:7897")
        # Legacy configs (no switch key) keep using the address they already have
        self.assertEqual(_Svc._effective_proxy("http://127.0.0.1:7897", None), "http://127.0.0.1:7897")
        self.assertEqual(_Svc._effective_proxy("", True), "")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ConfigManager(root / "config.json")
            svc = BlogService(config_path=root / "config.json", db_path=root / "blog.db")
            try:
                svc.update_config({
                    "download_dir": str(root / "downloads"),
                    "http_proxy": "http://127.0.0.1:7897",
                    "proxy_enabled": True,
                    "proxy_hosts": ["instagram.com", "youtube.com", "ytimg.com"],
                })
                self.assertEqual(svc.http.proxy, "http://127.0.0.1:7897")
                self.assertTrue(svc.http._use_proxy_for("https://www.instagram.com/p/x/"))
                self.assertTrue(svc.http._use_proxy_for("https://i.ytimg.com/vi/x/hq.jpg"))
                self.assertFalse(svc.http._use_proxy_for("https://sakurazaka46.com/s/s46/diary/blog/list"))
                self.assertFalse(svc.http._use_proxy_for("https://storynavigation.com/user/x"))
                # Mirror/API calls made without a URL never get tunnelled when a list is set
                self.assertFalse(svc.http._use_proxy_for(None))

                # Turning the switch off must clear the effective proxy at once
                svc.update_config({"proxy_enabled": False})
                self.assertEqual(svc.http.proxy, "")
                self.assertFalse(svc.http._use_proxy_for("https://www.instagram.com/p/x/"))

                # ...and turning it back on restores it without re-entering the address
                svc.update_config({"proxy_enabled": True})
                self.assertEqual(svc.http.proxy, "http://127.0.0.1:7897")
                self.assertTrue(svc.http._use_proxy_for("https://www.instagram.com/p/x/"))

                diag = svc.test_proxy.__self__ is svc
                self.assertTrue(diag)
            finally:
                svc.close()


if __name__ == "__main__":
    unittest.main()
