"""Command-line interface for instant blog image grabbing, member lookup, and background monitoring."""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from .config import DEFAULT_DATA_DIR
from .net_utils import build_access_urls
from .service import BlogService


def _setup_logging_and_streams(verbose: bool = False) -> None:
    """
    Ensure logging & stdout/stderr work safely under both console python.exe
    and windowless pythonw.exe (where sys.stdout / sys.stderr are None).
    """
    level = logging.DEBUG if verbose else logging.INFO
    fmt = "%(asctime)s [%(levelname)s] %(message)s"
    datefmt = "%H:%M:%S"

    if sys.stdout is None or sys.stderr is None:
        DEFAULT_DATA_DIR.mkdir(parents=True, exist_ok=True)
        log_path = DEFAULT_DATA_DIR / "web_bg.log"
        # Trim oversized background log on startup (keep under 5 MB)
        try:
            if log_path.exists() and log_path.stat().st_size > 5 * 1024 * 1024:
                log_path.write_text("", encoding="utf-8")
        except OSError:
            pass
        log_fp = log_path.open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_fp  # type: ignore[assignment]
        if sys.stderr is None:
            sys.stderr = log_fp  # type: ignore[assignment]
        logging.basicConfig(
            level=level,
            format=fmt,
            datefmt=datefmt,
            stream=log_fp,
            force=True,
        )
    else:
        for stream in (sys.stdout, sys.stderr):
            reconf = getattr(stream, "reconfigure", None)
            if callable(reconf):
                try:
                    reconf(errors="replace")
                except Exception:
                    pass
        logging.basicConfig(
            level=level,
            format=fmt,
            datefmt=datefmt,
        )


def _print_result(res: dict) -> None:
    if not res.get("ok"):
        print(f"[!] {res.get('message', '抓取失败')}")
        candidates = res.get("candidates") or []
        if candidates:
            print("\n候选成员列表：")
            for idx, c in enumerate(candidates, 1):
                m = c["member"]
                aliases = ", ".join(m.get("aliases", [])[:6])
                print(
                    f"  {idx}. [{m['site_id']}] {m['name_zh']} ({m['name_ja']})  "
                    f"ID={m['member_key']}  别名: {aliases}"
                )
        return

    m = res["member"]
    print(f"\n[OK] 成员：{m['name_zh']} ({m['name_ja']}) [{m['site_id']}]")
    for item in res["results"]:
        p = item["post"]
        title = p["title"] or "(无标题)"
        print(f"  - 文章：{title}")
        print(f"    时间：{p['published_at']}  |  链接：{p['url']}")
        print(
            f"    图片：共 {item['total_images']} 张 "
            f"(新下载 {item['downloaded_now']} / 已存在 {item['skipped_existing']} / 失败 {item['failed_count']})"
        )
        print(f"    保存目录：{item['saved_dir']}")
        if item["errors"]:
            for e in item["errors"]:
                print(f"    [错误] {e}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="blog_tool.py",
        description="坂道 & 仆青全媒体抓图与监控工具（樱坂46 / 日向坂46 / 乃木坂46 / 仆青 · 支持 PC & 手机局域网访问）",
    )
    parser.add_argument("--verbose", "-v", action="store_true", help="输出详细日志")
    sub = parser.add_subparsers(dest="command")

    # web
    p_web = sub.add_parser("web", help="启动 Web 控制台（同时支持 PC 与 iOS 手机局域网访问）")
    p_web.add_argument("--host", default=None, help="监听地址（默认 0.0.0.0，支持手机局域网访问）")
    p_web.add_argument("--port", type=int, default=None, help="端口（默认 8765）")
    p_web.add_argument("--open", dest="open_browser", action="store_true", help="启动后自动打开本地浏览器")
    p_web.add_argument("--no-monitor", action="store_true", help="启动时不自动开启后台监控")
    p_web.add_argument("--replace", action="store_true", help="若端口被本工具旧进程占用，自动停止旧进程并接管")

    # grab
    p_grab = sub.add_parser("grab", help="用中文名/简称/外号快速抓取成员最新博客的所有图片")
    p_grab.add_argument("query", help="成员中文名、简称、外号、日文名或 site:id（如：瞳月、小光、寿司、小鱼）")
    p_grab.add_argument("-n", "--count", type=int, default=1, help="抓取最新 N 篇博客（默认 1）")
    p_grab.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None, help="限定团体")
    p_grab.add_argument("--translate", "-t", action="store_true", help="抓取后同时翻译博客文字为中文并保存 post_zh.txt")
    p_grab.add_argument("--open", dest="open_folder", action="store_true", help="抓取完成后自动打开本地保存目录")

    # translate
    p_tr = sub.add_parser("translate", help="将成员最新博客或指定博客翻译为中文（支持双语对照并缓存）")
    p_tr.add_argument("target", help="成员中文名/简称（如：瞳月、果步）或文章键（如：sakurazaka46:71971）")
    p_tr.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)
    p_tr.add_argument("--force", action="store_true", help="忽略本地已有译文，强制重新翻译")

    # watch
    p_watch = sub.add_parser("watch", help="仅运行终端后台实时监控与自动抓图通知")
    p_watch.add_argument("-i", "--interval", type=int, default=None, help="轮询间隔秒数（默认读取配置，最低15秒）")

    # latest
    p_latest = sub.add_parser("latest", help="查看最新更新的博客列表")
    p_latest.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)
    p_latest.add_argument("-l", "--limit", type=int, default=15)

    # search / members
    p_search = sub.add_parser("search", help="按中文名/简称搜索成员")
    p_search.add_argument("query", nargs="?", default="", help="搜索关键词")
    p_search.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)

    # sync
    sub.add_parser("sync", help="从官网同步最新现役成员名单与头像")

    # alias
    p_alias = sub.add_parser("alias", help="为成员添加自定义中文简称/外号")
    p_alias.add_argument("query", help="成员名字或 site:id")
    p_alias.add_argument("aliases", nargs="+", help="要添加的简称（可一次传多个）")

    # tiktok
    p_tk = sub.add_parser("tiktok", help="TikTok 官方账号视频收集与 tiksave.io HD 原视频下载")
    tk_sub = p_tk.add_subparsers(dest="tk_cmd")

    p_tk_sync = tk_sub.add_parser("sync", help="收集樱坂46/日向坂46官方 TikTok 视频、封面并自动识别成员标签")
    p_tk_sync.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)
    p_tk_sync.add_argument("-p", "--pages", type=int, default=2, help="每个账号抓取页数（默认2页）")

    p_tk_list = tk_sub.add_parser("list", help="查看已收集的 TikTok 视频列表")
    p_tk_list.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)
    p_tk_list.add_argument("-m", "--member", default="", help="按成员中文名/简称筛选")
    p_tk_list.add_argument("-l", "--limit", type=int, default=20)

    p_tk_grab = tk_sub.add_parser("grab", help="用成员中文名/简称或 TikTok 链接下载 HD 最高清原视频")
    p_tk_grab.add_argument("target", help="成员中文名/简称（如：桃实、果步、爱季）或 TikTok 视频链接")
    p_tk_grab.add_argument("-n", "--count", type=int, default=1, help="下载最新 N 条视频（默认 1）")
    p_tk_grab.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)
    p_tk_grab.add_argument("--open", dest="open_folder", action="store_true", help="下载完成后打开保存目录")

    # youtube
    p_yt = sub.add_parser("youtube", help="官方 YouTube 频道视频收集与浏览（樱坂46 / 日向坂46 / 乃木坂46 / 仆青）")
    yt_sub = p_yt.add_subparsers(dest="yt_cmd")
    p_yt_sync = yt_sub.add_parser("sync", help="同步四团 7 个官方 YouTube 频道最新视频并识别成员标签")
    p_yt_sync.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)
    p_yt_sync.add_argument("--force", action="store_true", help="忽略缓存强制刷新")
    p_yt_list = yt_sub.add_parser("list", help="查看已收集的官方 YouTube 视频列表")
    p_yt_list.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)
    p_yt_list.add_argument("-m", "--member", default="", help="按成员中文名/简称或关键词筛选")
    p_yt_list.add_argument("-l", "--limit", type=int, default=20)

    # instagram
    p_ig = sub.add_parser("ig", help="成员个人 Instagram 原图抓取、账号自动发现与中文双语翻译（与博客同体验）")
    ig_sub = p_ig.add_subparsers(dest="ig_cmd")

    p_ig_sh = ig_sub.add_parser("sync-handles", help="从四团官网个人页自动发现并登记成员官方 Instagram 账号")
    p_ig_sh.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)
    p_ig_sh.add_argument("--force", action="store_true", help="忽略缓存重新扫描官网")

    p_ig_ac = ig_sub.add_parser("accounts", help="查看已发现的成员官方 Instagram 账号列表")
    p_ig_ac.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)

    p_ig_sync = ig_sub.add_parser("sync", help="拉取成员最新 Instagram 动态列表")
    p_ig_sync.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)
    p_ig_sync.add_argument("--starred", action="store_true", help="仅拉取 ★ 已关注成员")
    p_ig_sync.add_argument("-l", "--limit", type=int, default=10, help="本次最多刷新多少位成员（默认10）")
    p_ig_sync.add_argument("--force", action="store_true", help="忽略缓存强制刷新")

    p_ig_latest = ig_sub.add_parser("latest", help="查看已收集的最新 Instagram 动态")
    p_ig_latest.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)
    p_ig_latest.add_argument("-m", "--member", default="", help="按成员中文名/简称或 @handle 筛选")
    p_ig_latest.add_argument("-l", "--limit", type=int, default=20)

    p_ig_grab = ig_sub.add_parser("grab", help="用成员中文名/简称、@IG账号或帖子链接抓取最新全部原图")
    p_ig_grab.add_argument("target", help="成员中文名/简称（如：寿司、保乃、贺喜、仁爱）、@handle 或 instagram.com/p/... 链接")
    p_ig_grab.add_argument("-n", "--count", type=int, default=1, help="抓取最新 N 条动态（默认 1）")
    p_ig_grab.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)
    p_ig_grab.add_argument("--translate", "-t", action="store_true", help="抓取后同时翻译 IG 配文为中文并保存 post_zh.txt")
    p_ig_grab.add_argument("--open", dest="open_folder", action="store_true", help="抓取完成后打开保存目录")

    p_ig_tr = ig_sub.add_parser("translate", help="将成员最新或指定 Instagram 动态配文翻译为中文")
    p_ig_tr.add_argument("target", help="成员中文名/简称 或 site:shortcode")
    p_ig_tr.add_argument("-s", "--site", choices=["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"], default=None)
    p_ig_tr.add_argument("--force", action="store_true", help="忽略缓存强制重译")

    # cache
    p_cache = sub.add_parser("cache", help="查看或管理本地磁盘缓存（默认上限 10 GB，避免过度请求官网）")
    cache_sub = p_cache.add_subparsers(dest="cache_cmd")
    cache_sub.add_parser("stats", help="查看当前缓存占用、命中率与节省的官网请求次数")
    p_cache_clear = cache_sub.add_parser("clear", help="清理过期或全部缓存（不会删除已保存的图片和视频）")
    p_cache_clear.add_argument("--expired-only", action="store_true", help="仅清理已过期的缓存条目")
    p_cache_clear.add_argument(
        "--category",
        choices=["image", "html", "api"],
        default=None,
        help="仅清理指定类别缓存",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    _setup_logging_and_streams(verbose=bool(args.verbose))

    # Default command: launch Web UI (PC + iOS accessible)
    cmd = args.command or "web"
    service = BlogService()

    try:
        if cmd == "sync":
            print("正在从樱坂46与日向坂46官网同步现役成员与头像...")
            mems = service.sync_members(fetch_avatars=True)
            print(f"[OK] 同步完成，共 {len(mems)} 位成员。")
            return 0

        if cmd == "search":
            matches = service.search_member(args.query, site_id=args.site, limit=60)
            if not matches:
                print("未找到匹配成员。")
                return 1
            for c in matches:
                m = c.member
                star = "★" if m.starred else " "
                aliases = " / ".join(m.aliases[:6])
                print(
                    f"{star} [{m.site_id:<12}] {m.name_zh:<8} ({m.name_ja:<10}) "
                    f"ct={m.member_id:<3} 更新:{m.latest_update_hint:<12} 别名:{aliases}"
                )
            return 0

        if cmd == "alias":
            member, candidates = service.resolve_member_strict(args.query)
            if not member:
                print(f"[!] 无法唯一定位成员「{args.query}」，候选：")
                for c in candidates[:6]:
                    print(f"  - {c.member.name_zh} ({c.member.member_key})")
                return 1
            existing = list((service.config.get("custom_aliases", default={}) or {}).get(member.member_key, []))
            merged = existing + list(args.aliases)
            saved = service.set_member_aliases(member.member_key, merged)
            print(f"[OK] 已更新 {member.name_zh} ({member.member_key}) 的自定义别名：{', '.join(saved)}")
            return 0

        if cmd == "latest":
            print("正在拉取官网最新博客列表...")
            service.ensure_members_loaded()
            service.refresh_latest(site_id=args.site)
            posts = service.storage.list_posts(site_id=args.site, limit=args.limit)
            for p in posts:
                title = p["title"] or "(无标题)"
                dl = f"已存{p['downloaded_count']}图" if p["downloaded_count"] > 0 else "未下载"
                print(
                    f"[{p['site_id']:<12}] {p['published_at']:<16} "
                    f"{(p['member_name_zh'] or p['member_name_ja']):<8} | {title} ({dl})"
                )
            return 0

        if cmd == "grab":
            print(f"正在查找「{args.query}」并抓取最新 {args.count} 篇博客图片...")
            res = service.grab_member_latest(query=args.query, site_id=args.site, count=args.count)
            _print_result(res)
            if res.get("ok") and getattr(args, "translate", False):
                for item in res.get("results") or []:
                    p = item["post"]
                    print(f"\n正在翻译：{p['title'] or p['post_id']} ...")
                    tr = service.translate_post(p["site_id"], p["post_id"])
                    tp = tr["post"]
                    print(f"[译文标题] {tp.get('title_zh') or tp.get('title')}")
                    print((tp.get("body_zh") or "")[:500])
            if res.get("ok") and args.open_folder and res["results"]:
                service.open_local_folder(res["results"][0]["saved_dir"])
            return 0 if res.get("ok") else 1

        if cmd == "translate":
            target = args.target.strip()
            if ":" in target and target.split(":", 1)[0] in service.providers:
                sid, pid = target.split(":", 1)
            else:
                member, candidates = service.resolve_member_strict(target, site_id=args.site)
                if not member:
                    print(f"[!] 无法定位成员「{target}」")
                    for c in candidates[:6]:
                        print(f"  - {c.member.name_zh} ({c.member.member_key})")
                    return 1
                prov = service.providers[member.site_id]
                batch = prov.fetch_member_posts(member.member_id, page=0)
                if not batch:
                    print(f"[!] 未找到 {member.name_zh} 的博客文章")
                    return 1
                service.storage.upsert_summary(batch[0], member_name_zh=member.name_zh)
                sid, pid = member.site_id, batch[0].post_id
            print(f"正在翻译博客 {sid}:{pid} ...")
            res = service.translate_post(sid, pid, force=bool(args.force))
            p = res["post"]
            print(f"\n[OK] {p.get('member_name_zh') or p.get('member_name_ja')} | {p.get('published_at')} ({'命中本地缓存' if res['cached'] else p.get('translated_engine')})")
            print(f"中文标题: {p.get('title_zh') or p.get('title') or '(无标题)'}")
            if p.get("title"):
                print(f"日文标题: {p['title']}")
            print("=" * 48)
            print(p.get("body_zh") or "(无正文)")
            return 0

        if cmd == "watch":
            if args.interval:
                service.update_config({"monitor": {"interval_seconds": max(15, args.interval)}})
            print("已启动坂道博客实时监控（按 Ctrl+C 退出）...")
            service.monitor.start()
            while True:
                time.sleep(1)

        if cmd == "tiktok":
            tk_cmd = getattr(args, "tk_cmd", None) or "list"
            if tk_cmd == "sync":
                print(f"正在收集官方 TikTok 视频与封面（每个账号 {args.pages} 页）...")
                res = service.sync_tiktok(site_id=args.site, pages=args.pages, download_covers=True)
                print(
                    f"[OK] 同步完成：共拉取 {res['fetched']} 条（新增 {res['new_count']} 条，"
                    f"自动识别出成员标签 {res['matched_count']} 条）"
                )
                for err in res.get("errors") or []:
                    print(f"  [警告] {err}")
                return 0
            if tk_cmd == "list":
                vids = service.list_tiktok_videos(site_id=args.site, query=args.member, limit=args.limit)
                if not vids:
                    print("暂无 TikTok 视频记录，请先运行: python blog_tool.py tiktok sync")
                    return 0
                for v in vids:
                    mems = ", ".join(v.get("matched_member_names") or []) or "团体/未标注"
                    dl = f"已存{v['quality_label']}({v['hd_size_bytes']/(1024*1024):.1f}MB)" if v["downloaded"] else "未下载"
                    print(f"[{v['site_id']:<12}] {v['published_at']:<16} [{mems:<14}] {dl:<14} | {v['title'][:50]}")
                return 0
            if tk_cmd == "grab":
                target = args.target.strip()
                if target.startswith(("http://", "https://")) and "tiktok.com" in target.lower():
                    print(f"正在通过 tiksave.io 解析并下载 HD 原视频：{target}")
                    res = service.download_tiktok_url(target)
                    if not res.get("ok"):
                        print(f"[!] {res.get('message', '下载失败')}")
                        return 1
                    v = res["video"]
                    print(f"[OK] 已下载 {v['quality_label']} 原视频 ({v['hd_size_bytes']/(1024*1024):.2f} MB)")
                    print(f"     文件：{v['hd_local_path']}")
                    if args.open_folder and v.get("saved_dir"):
                        service.open_local_folder(v["saved_dir"])
                    return 0
                print(f"正在查找「{target}」的 TikTok 视频并通过 tiksave.io 下载 HD 原视频...")
                res = service.download_tiktok_member(query=target, site_id=args.site, count=args.count)
                if not res.get("ok"):
                    print(f"[!] {res.get('message', '下载失败')}")
                    return 1
                m = res["member"]
                print(f"[OK] 成员：{m['name_zh']} ({m['name_ja']})")
                for v in res["videos"]:
                    print(f"  - [{v['quality_label']}] {v['hd_size_bytes']/(1024*1024):.2f} MB | {v['title'][:60]}")
                    print(f"    路径：{v['hd_local_path']}")
                if args.open_folder and res["videos"] and res["videos"][0].get("saved_dir"):
                    service.open_local_folder(res["videos"][0]["saved_dir"])
                return 0
            return 0

        if cmd == "youtube":
            yt_cmd = getattr(args, "yt_cmd", None) or "list"
            if yt_cmd == "sync":
                print("正在同步官方 YouTube 频道最新视频...")
                res = service.sync_youtube(site_id=args.site, force_refresh=bool(getattr(args, "force", False)))
                print(
                    f"[OK] YouTube 同步完成：共 {res['channel_count']} 个频道，拉取 {res['fetched']} 条"
                    f"（新增 {res['new_count']} 条，自动识别成员标签 {res['matched_count']} 条）"
                )
                for err in res.get("errors") or []:
                    print(f"  [警告] {err}")
                return 0
            vids = service.list_youtube_videos(site_id=args.site, query=args.member, limit=args.limit)
            if not vids:
                print("暂无 YouTube 视频记录，请先运行: python blog_tool.py youtube sync")
                return 0
            for v in vids:
                mems = ", ".join(v.get("matched_member_names") or []) or "团体/综合"
                print(f"[{v['channel_name']:<10}] {v['published_at']:<16} [{mems:<12}] | {v['title'][:52]}  {v['video_url']}")
            return 0

        if cmd == "ig":
            ig_cmd = getattr(args, "ig_cmd", None) or "latest"
            if ig_cmd == "sync-handles":
                print("正在扫描四团官网成员个人页，自动发现官方 Instagram 账号...")
                res = service.sync_instagram_handles(site_id=args.site, force_refresh=bool(getattr(args, "force", False)))
                print(f"[OK] 扫描 {res['total_members']} 位现役成员，共发现 {res['discovered_count']} 个官方个人 IG 账号：")
                for sid_k, cnt in sorted((res.get("by_site") or {}).items()):
                    print(f"  - {sid_k}: {cnt} 个")
                return 0
            if ig_cmd == "accounts":
                accts = service.list_instagram_accounts(site_id=args.site)
                if not accts:
                    print("尚未登记成员 IG 账号，请先运行: python blog_tool.py ig sync-handles")
                    return 0
                for a in accts:
                    star = "★" if a["starred"] else " "
                    print(f"{star} [{a['site_id']:<12}] {a['name_zh']:<8} ({a['name_ja']:<10}) -> @{a['instagram_handle']}")
                return 0
            if ig_cmd == "sync":
                print("正在拉取成员最新 Instagram 动态...")
                res = service.refresh_instagram_posts(
                    site_id=args.site,
                    starred_only=bool(getattr(args, "starred", False)),
                    limit_members=int(getattr(args, "limit", 10)),
                    force_refresh=bool(getattr(args, "force", False)),
                )
                print(
                    f"[OK] 已刷新 {res['checked_members']} 位成员 IG，共拉取 {res['fetched']} 条动态（新增 {res['new_count']} 条）"
                )
                for err in res.get("errors") or []:
                    print(f"  [警告] {err}")
                return 0
            if ig_cmd == "latest":
                posts = service.list_ig_posts(site_id=args.site, query=getattr(args, "member", ""), limit=args.limit)
                if not posts:
                    print("暂无 Instagram 动态记录，可运行: python blog_tool.py ig grab 寿司")
                    return 0
                for p in posts:
                    dl = f"已存{p['downloaded_count']}/{p['image_count']}图" if p["downloaded_count"] > 0 else f"共{p['image_count']}图"
                    cap = ((p.get("caption_zh") or p.get("caption") or "").replace("\n", " "))[:42]
                    print(
                        f"[{p['site_id']:<12}] {p['published_at']:<16} "
                        f"{(p['member_name_zh'] or '@' + p['handle']):<8} ({dl:<10}) | {cap}"
                    )
                return 0
            if ig_cmd == "grab":
                print(f"正在查找「{args.target}」并抓取最新 {args.count} 条 Instagram 原图...")
                res = service.grab_member_ig_latest(query=args.target, site_id=args.site, count=args.count)
                if not res.get("ok"):
                    print(f"[!] {res.get('message', '抓取失败')}")
                    for idx, c in enumerate(res.get("candidates") or [], 1):
                        m = c["member"]
                        print(f"  {idx}. [{m['site_id']}] {m['name_zh']} ({m['name_ja']}) @{m.get('instagram_handle') or '无IG'}")
                    return 1
                m = res.get("member")
                label = f"{m['name_zh']} ({m['name_ja']})" if m else f"@{res.get('handle')}"
                print(f"\n[OK] 成员：{label}  @{res.get('handle')}")
                for item in res["results"]:
                    p = item["post"]
                    cap = (p.get("caption") or "").splitlines()[0][:55] if (p.get("caption") or "").strip() else "(无配文)"
                    print(f"  - 动态：{cap}")
                    print(f"    时间：{p['published_at']}  |  链接：{p['url']}")
                    print(
                        f"    图片：共 {item['total_images']} 张 "
                        f"(新下载 {item['downloaded_now']} / 已存在 {item['skipped_existing']} / 失败 {item['failed_count']})"
                    )
                    print(f"    保存目录：{item['saved_dir']}")
                    if getattr(args, "translate", False) and (p.get("caption") or "").strip():
                        tr = service.translate_ig_post(p["site_id"], p["shortcode"])
                        print(f"    [中文译文] {(tr['post'].get('caption_zh') or '')[:300]}")
                if getattr(args, "open_folder", False) and res.get("results"):
                    service.open_local_folder(res["results"][0]["saved_dir"])
                return 0
            if ig_cmd == "translate":
                target = args.target.strip()
                if ":" in target:
                    sid, sc = target.split(":", 1)
                else:
                    posts = service.list_ig_posts(site_id=args.site, query=target, limit=1)
                    if not posts:
                        grab_res = service.grab_member_ig_latest(query=target, site_id=args.site, count=1)
                        if not grab_res.get("ok") or not grab_res.get("results"):
                            print(f"[!] {grab_res.get('message', '未找到该成员的 IG 动态')}")
                            return 1
                        p0 = grab_res["results"][0]["post"]
                        sid, sc = p0["site_id"], p0["shortcode"]
                    else:
                        sid, sc = posts[0]["site_id"], posts[0]["shortcode"]
                res = service.translate_ig_post(sid, sc, force=bool(args.force))
                p = res["post"]
                print(f"\n[OK] {p.get('member_name_zh') or '@' + p.get('handle', '')} | {p.get('published_at')}")
                print("=" * 48)
                print(p.get("caption_zh") or "(无配文)")
                return 0
            return 0

        if cmd == "cache":
            c_cmd = getattr(args, "cache_cmd", None) or "stats"
            if c_cmd == "clear":
                res = service.clear_cache(
                    category=getattr(args, "category", None),
                    expired_only=bool(getattr(args, "expired_only", False)),
                )
                freed_mb = res["removed_bytes"] / (1024 * 1024)
                print(f"[OK] 已清理 {res['removed_entries']} 条缓存，释放 {freed_mb:.2f} MB。")
                return 0
            st = service.get_cache_stats()
            used_mb = st["used_bytes"] / (1024 * 1024)
            saved_mb = st["saved_bytes"] / (1024 * 1024)
            print("=" * 56)
            print(f"  本地缓存目录 : {st['cache_dir']}")
            print(f"  缓存状态/上限: {'已启用' if st['enabled'] else '已停用'} | {used_mb:.2f} MB / {st['max_size_gb']:.1f} GB ({st['used_percent']}%)")
            print(f"  缓存条目总数 : {st['entry_count']} 条（其中已过期 {st['expired_count']} 条）")
            by_g = st.get("by_group") or {}
            for label, key in (("图片缓存", "image"), ("网页缓存", "html"), ("接口缓存", "api")):
                g = by_g.get(key) or {"count": 0, "bytes": 0}
                print(f"    - {label}: {g['count']} 条 ({g['bytes'] / (1024 * 1024):.2f} MB)")
            print(
                f"  命中与省流   : 命中率 {st['hit_rate']}% | 节省官网请求 {st['saved_requests']} 次 "
                f"(直接命中 {st['hits']} / 304复用 {st['revalidated_304']} / 故障兜底 {st['stale_fallbacks']}) | "
                f"节省流量 {saved_mb:.2f} MB"
            )
            print("=" * 56)
            return 0

        if cmd == "web":
            import os
            from .web_server import run_server

            host = (
                getattr(args, "host", None)
                or os.environ.get("SAKAMICHI_HOST")
                or service.config.get("web", "host", default="0.0.0.0")
            )
            env_port = os.environ.get("SAKAMICHI_PORT", "").strip()
            port = (
                getattr(args, "port", None)
                or (int(env_port) if env_port.isdigit() else None)
                or int(service.config.get("web", "port", default=8765))
            )
            urls = build_access_urls(host, port)
            service.monitor.set_web_base_url(urls["primary_lan_url"])
            should_monitor = (
                not getattr(args, "no_monitor", False)
                and bool(service.config.get("monitor", "enabled", default=True))
            )
            return run_server(
                service,
                host=host,
                port=port,
                open_browser=bool(getattr(args, "open_browser", False)),
                replace_existing=bool(getattr(args, "replace", False)),
                start_monitor=should_monitor,
            )

        parser.print_help()
        return 0
    except KeyboardInterrupt:
        print("\n已停止。")
        return 0
    finally:
        service.close()


if __name__ == "__main__":
    sys.exit(main())
