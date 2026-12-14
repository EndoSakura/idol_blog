from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class SiteInfo:
    site_id: str
    name_zh: str
    name_ja: str
    base_url: str
    blog_list_url: str
    theme_color: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MemberInfo:
    site_id: str
    member_id: str  # Official ct parameter, e.g. "69" or "25"
    name_ja: str    # Official name, e.g. "山下 瞳月"
    name_zh: str = ""
    avatar_url: str = ""
    latest_update_hint: str = ""  # e.g. "11.24 21:20" from dropdown
    latest_title_hint: str = ""
    blog_url: str = ""
    instagram_handle: str = ""
    latest_activity_at: str = ""  # Unified UTC+8 "YYYY-MM-DD HH:MM" for chronological sorting
    aliases: list[str] = field(default_factory=list)
    starred: bool = False
    is_active: bool = True
    birthday: str = ""
    height_cm: float = 0.0
    blood_type: str = ""
    birthplace: str = ""
    constellation: str = ""

    @property
    def member_key(self) -> str:
        return f"{self.site_id}:{self.member_id}"

    def to_dict(self) -> dict[str, Any]:
        from .aliases import get_member_generation

        d = asdict(self)
        d["member_key"] = self.member_key
        d["generation"] = get_member_generation(self.site_id, self.name_ja, self.name_zh)
        return d


@dataclass
class BlogSummary:
    site_id: str
    post_id: str
    url: str
    title: str
    published_at: str  # Normalized "YYYY-MM-DD HH:MM" or "YYYY-MM-DD"
    member_name_ja: str
    member_id: str = ""
    cover_url: str = ""
    excerpt: str = ""
    # Optional pre-parsed body/images (Hinatazaka list page includes full articles!)
    image_urls: list[str] = field(default_factory=list)
    body_text: str = ""
    content_blocks: list[dict[str, Any]] = field(default_factory=list)

    @property
    def post_key(self) -> str:
        return f"{self.site_id}:{self.post_id}"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["post_key"] = self.post_key
        return d


@dataclass
class ImageItem:
    site_id: str
    post_id: str
    idx: int
    url: str
    local_path: str = ""
    filename: str = ""
    size_bytes: int = 0
    downloaded: bool = False
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BlogPost:
    site_id: str
    post_id: str
    url: str
    title: str
    published_at: str
    member_id: str
    member_name_ja: str
    member_name_zh: str = ""
    body_text: str = ""
    image_urls: list[str] = field(default_factory=list)
    content_blocks: list[dict[str, Any]] = field(default_factory=list)
    title_zh: str = ""
    body_zh: str = ""
    translated_blocks: list[dict[str, Any]] = field(default_factory=list)
    translated_engine: str = ""
    translated_at: str = ""
    images: list[ImageItem] = field(default_factory=list)
    saved_dir: str = ""
    downloaded_count: int = 0
    is_new: bool = False

    @property
    def post_key(self) -> str:
        return f"{self.site_id}:{self.post_id}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "post_key": self.post_key,
            "site_id": self.site_id,
            "post_id": self.post_id,
            "url": self.url,
            "title": self.title,
            "title_zh": self.title_zh,
            "published_at": self.published_at,
            "member_id": self.member_id,
            "member_name_ja": self.member_name_ja,
            "member_name_zh": self.member_name_zh,
            "body_text": self.body_text,
            "body_zh": self.body_zh,
            "content_blocks": self.content_blocks,
            "translated_blocks": self.translated_blocks,
            "translated_engine": self.translated_engine,
            "translated_at": self.translated_at,
            "image_urls": self.image_urls,
            "image_count": len(self.image_urls),
            "images": [img.to_dict() for img in self.images],
            "saved_dir": self.saved_dir,
            "downloaded_count": self.downloaded_count,
            "is_new": self.is_new,
        }


@dataclass
class DownloadResult:
    post: BlogPost
    saved_dir: str
    total_images: int
    downloaded_now: int
    skipped_existing: int
    failed_count: int
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "post": self.post.to_dict(),
            "saved_dir": self.saved_dir,
            "total_images": self.total_images,
            "downloaded_now": self.downloaded_now,
            "skipped_existing": self.skipped_existing,
            "failed_count": self.failed_count,
            "errors": self.errors,
        }


@dataclass
class IgImageItem:
    site_id: str
    shortcode: str
    idx: int
    url: str
    b64_url: str = ""
    is_video: bool = False
    video_url: str = ""
    video_b64: str = ""
    local_path: str = ""
    filename: str = ""
    size_bytes: int = 0
    downloaded: bool = False
    video_local_path: str = ""
    video_filename: str = ""
    video_size_bytes: int = 0
    video_downloaded: bool = False
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class IgPost:
    site_id: str
    shortcode: str
    handle: str
    url: str
    post_type: str = "image"  # "image" | "sidecar" | "video" | "story"
    caption: str = ""
    caption_zh: str = ""
    translated_blocks: list[dict[str, Any]] = field(default_factory=list)
    translated_engine: str = ""
    translated_at: str = ""
    published_at: str = ""
    member_id: str = ""
    member_name_ja: str = ""
    member_name_zh: str = ""
    cover_url: str = ""
    cover_b64: str = ""
    image_urls: list[str] = field(default_factory=list)
    image_b64s: list[str] = field(default_factory=list)
    video_url: str = ""
    video_b64: str = ""
    video_local_path: str = ""
    video_filename: str = ""
    video_size_bytes: int = 0
    video_downloaded: bool = False
    video_count: int = 0
    likes_count: int = 0
    comments_count: int = 0
    images: list[IgImageItem] = field(default_factory=list)
    saved_dir: str = ""
    downloaded_count: int = 0
    is_new: bool = False

    @property
    def post_key(self) -> str:
        return f"{self.site_id}:{self.shortcode}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "post_key": self.post_key,
            "site_id": self.site_id,
            "shortcode": self.shortcode,
            "handle": self.handle,
            "url": self.url,
            "post_type": self.post_type,
            "is_story": self.post_type == "story",
            "caption": self.caption,
            "caption_zh": self.caption_zh,
            "translated_blocks": self.translated_blocks,
            "translated_engine": self.translated_engine,
            "translated_at": self.translated_at,
            "translated": bool(self.caption_zh or self.translated_blocks),
            "published_at": self.published_at,
            "member_id": self.member_id,
            "member_name_ja": self.member_name_ja,
            "member_name_zh": self.member_name_zh,
            "cover_url": self.cover_url,
            "cover_b64": self.cover_b64,
            "image_urls": self.image_urls,
            "image_b64s": self.image_b64s,
            "image_count": len(self.image_urls),
            "video_url": self.video_url,
            "video_b64": self.video_b64,
            "video_local_path": self.video_local_path,
            "video_filename": self.video_filename,
            "video_size_bytes": self.video_size_bytes,
            "video_downloaded": self.video_downloaded,
            "video_count": self.video_count or (1 if (self.video_url or self.video_b64 or self.post_type == "video") else 0),
            "likes_count": self.likes_count,
            "comments_count": self.comments_count,
            "images": [img.to_dict() for img in self.images],
            "saved_dir": self.saved_dir,
            "downloaded_count": self.downloaded_count,
            "is_new": self.is_new,
        }


@dataclass
class IgDownloadResult:
    post: IgPost
    saved_dir: str
    total_images: int
    downloaded_now: int
    skipped_existing: int
    failed_count: int
    total_videos: int = 0
    videos_downloaded_now: int = 0
    videos_skipped_existing: int = 0
    videos_failed_count: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "post": self.post.to_dict(),
            "saved_dir": self.saved_dir,
            "total_images": self.total_images,
            "downloaded_now": self.downloaded_now,
            "skipped_existing": self.skipped_existing,
            "failed_count": self.failed_count,
            "total_videos": self.total_videos,
            "videos_downloaded_now": self.videos_downloaded_now,
            "videos_skipped_existing": self.videos_skipped_existing,
            "videos_failed_count": self.videos_failed_count,
            "errors": self.errors,
        }


@dataclass
class XImageItem:
    site_id: str
    tweet_id: str
    idx: int
    url: str
    local_path: str = ""
    filename: str = ""
    size_bytes: int = 0
    downloaded: bool = False
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class XPost:
    site_id: str
    tweet_id: str
    handle: str
    url: str
    author_name: str = ""
    author_avatar: str = ""
    source_type: str = "tag"  # "account" | "tag" | "url"
    source_key: str = ""      # e.g. "@sakurazaka46" or "#櫻坂46"
    source_label: str = ""
    source_thread_title: str = ""
    source_thread_url: str = ""
    text: str = ""
    text_zh: str = ""
    translated_blocks: list[dict[str, Any]] = field(default_factory=list)
    translated_engine: str = ""
    translated_at: str = ""
    published_at: str = ""
    hashtags: list[str] = field(default_factory=list)
    matched_member_keys: list[str] = field(default_factory=list)
    matched_member_names: list[str] = field(default_factory=list)
    image_urls: list[str] = field(default_factory=list)
    has_video: bool = False
    video_url: str = ""
    likes_count: int = 0
    retweets_count: int = 0
    images: list[XImageItem] = field(default_factory=list)
    saved_dir: str = ""
    downloaded_count: int = 0
    is_new: bool = False

    @property
    def post_key(self) -> str:
        return f"{self.site_id}:{self.tweet_id}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "post_key": self.post_key,
            "site_id": self.site_id,
            "tweet_id": self.tweet_id,
            "handle": self.handle,
            "url": self.url,
            "author_name": self.author_name,
            "author_avatar": self.author_avatar,
            "source_type": self.source_type,
            "source_key": self.source_key,
            "source_label": self.source_label,
            "source_thread_title": self.source_thread_title,
            "source_thread_url": self.source_thread_url,
            "text": self.text,
            "text_zh": self.text_zh,
            "translated_blocks": self.translated_blocks,
            "translated_engine": self.translated_engine,
            "translated_at": self.translated_at,
            "translated": bool(self.text_zh or self.translated_blocks),
            "published_at": self.published_at,
            "hashtags": self.hashtags,
            "matched_member_keys": self.matched_member_keys,
            "matched_member_names": self.matched_member_names,
            "image_urls": self.image_urls,
            "image_count": len(self.image_urls),
            "has_video": self.has_video,
            "video_url": self.video_url,
            "likes_count": self.likes_count,
            "retweets_count": self.retweets_count,
            "images": [img.to_dict() for img in self.images],
            "saved_dir": self.saved_dir,
            "downloaded_count": self.downloaded_count,
            "is_new": self.is_new,
        }


@dataclass
class XDownloadResult:
    post: XPost
    saved_dir: str
    total_images: int
    downloaded_now: int
    skipped_existing: int
    failed_count: int
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "post": self.post.to_dict(),
            "saved_dir": self.saved_dir,
            "total_images": self.total_images,
            "downloaded_now": self.downloaded_now,
            "skipped_existing": self.skipped_existing,
            "failed_count": self.failed_count,
            "errors": self.errors,
        }
