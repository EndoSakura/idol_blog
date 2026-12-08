"""Sakamichi-aware Japanese-to-Chinese blog translator with member/emoji protection and bilingual alignment."""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from .config import ConfigManager
from .http_client import HttpClient
from .models import MemberInfo
from .providers.base import split_text_to_blocks

logger = logging.getLogger(__name__)

# Curated Sakamichi idol blog glossary (longest terms matched first)
SAKAMICHI_GLOSSARY: list[tuple[str, str]] = [
    ("そこ曲がったら、櫻坂？", "《转角就是樱坂？》"),
    ("日向坂で会いましょう", "《在日向坂见面吧》"),
    ("乃木坂工事中", "《乃木坂工事中》"),
    ("乃木坂配信中", "《乃木坂配信中》"),
    ("真夏の全国ツアー", "盛夏全国巡演"),
    ("アンダーライブ", "Under Live"),
    ("オンラインミーグリ", "线上见面会"),
    ("リアルミーグリ", "线下见面会"),
    ("ミーグリ", "见面会"),
    ("櫻坂46", "樱坂46"),
    ("日向坂46", "日向坂46"),
    ("乃木坂46", "乃木坂46"),
    ("僕が見たかった青空", "僕が見たかった青空"),
    ("僕青", "仆青"),
    ("オンライン個別お話し会", "线上个别见面会"),
    ("青空組", "青空组"),
    ("雲組", "云组"),
    ("おひさま", "太阳公公"),
    ("そこさく", "转角就是樱坂"),
    ("ひなあい", "日向坂见面吧"),
    ("ひな誕祭", "日向诞祭"),
    ("アニラ", "周年演唱会"),
    ("卒コン", "毕业演唱会"),
    ("サイリウム", "应援棒"),
    ("ペンライト", "应援棒"),
    ("Buddies", "Buddies"),
]

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
# Match emoji clusters (including skin tone modifiers, variation selectors, ZWJ sequences)
_EMOJI_RE = re.compile(
    r"(?:[\U0001F1E6-\U0001F1FF]{2}|"
    r"[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U00002300-\U000023FF]"
    r"(?:[\U0001F3FB-\U0001F3FF\uFE0E\uFE0F]|\u200D[\U0001F300-\U0001FAFF\U00002600-\U000027BF])*)"
)
_JP_OR_CJK_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
_KANA_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF]")
_PLACEHOLDER_RE = re.compile(r"\[\s*\[\s*T\s*(\d+)\s*\]\s*\]")


def _needs_translation(text: str) -> bool:
    """Skip pure dates/numbers/punctuation/emojis (e.g. '11/14.15', '♡') so MT won't mangle them."""
    s = (text or "").strip()
    if not s:
        return False
    # Always translate if there is Japanese kana or kanji
    if _JP_OR_CJK_RE.search(s):
        return True
    # Translate natural English sentences with >= 2 alphabetic words (e.g. "Happy Birthday everyone"),
    # but keep short tags/dates/numbers untouched
    words = re.findall(r"[A-Za-z]{2,}", s)
    return len(words) >= 3


class BlogTranslator:
    """
    Translates official Sakurazaka46 & Hinatazaka46 blog posts from Japanese to Simplified Chinese:
    - Preserves original text + image block interleaving (46log-style bilingual reading).
    - Protects active member names, Sakamichi terminology, URLs, and emojis from MT corruption.
    - Default zero-key engine: Google Translate batch array endpoint (`clients5.google.com`) with `gtx` fallback.
    - Optional high-precision LLM engine: any OpenAI-compatible Chat Completions endpoint.
    """

    def __init__(self, http: HttpClient, config: ConfigManager) -> None:
        self.http = http
        self.config = config

    def _build_glossary(self, members: list[MemberInfo]) -> list[tuple[str, str]]:
        pairs: dict[str, str] = {}
        for ja, zh in SAKAMICHI_GLOSSARY:
            pairs[ja] = zh
        for m in members:
            zh = (m.name_zh or "").strip()
            ja = (m.name_ja or "").strip()
            if not zh or not ja:
                continue
            compact_ja = re.sub(r"[\s\u3000]+", "", ja)
            pairs[ja] = zh
            if compact_ja and compact_ja != ja:
                pairs[compact_ja] = zh
            # Also match single-space variant if original had full-width space
            sp_ja = re.sub(r"[\s\u3000]+", " ", ja)
            if sp_ja != ja:
                pairs[sp_ja] = zh
        # Longest-first prevents partial overwrite
        return sorted(pairs.items(), key=lambda kv: len(kv[0]), reverse=True)

    @staticmethod
    def _protect_text(text: str, glossary: list[tuple[str, str]]) -> tuple[str, list[str]]:
        """Replace URLs, emojis, and known Sakamichi member/glossary terms with safe placeholders."""
        tokens: list[str] = []

        def _store(val: str) -> str:
            idx = len(tokens)
            tokens.append(val)
            return f"[[T{idx}]]"

        out = _URL_RE.sub(lambda m: _store(m.group(0)), text)
        out = _EMOJI_RE.sub(lambda m: _store(m.group(0)), out)
        for ja_term, zh_term in glossary:
            if ja_term in out:
                out = out.replace(ja_term, _store(zh_term))
        return out, tokens

    @staticmethod
    def _restore_text(text: str, tokens: list[str]) -> str:
        if not tokens:
            return text

        def _repl(m: re.Match[str]) -> str:
            idx = int(m.group(1))
            return tokens[idx] if 0 <= idx < len(tokens) else m.group(0)

        restored = _PLACEHOLDER_RE.sub(_repl, text)
        # Clean stray spaces MT sometimes inserts next to restored CJK names
        restored = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", restored)
        return restored.strip()

    def _google_clients5_chunk(self, texts: list[str]) -> list[str]:
        session = self.http._get_session()
        resp = session.post(
            "https://clients5.google.com/translate_a/t",
            params={"client": "dict-chrome-ex", "sl": "ja", "tl": "zh-CN"},
            data=[("q", t) for t in texts],
            timeout=20.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, list):
            raise ValueError("Unexpected clients5 response format")
        out: list[str] = []
        for item in payload:
            if isinstance(item, list) and item:
                out.append(str(item[0]))
            else:
                out.append(str(item))
        if len(out) != len(texts):
            raise ValueError(f"clients5 count mismatch: {len(out)} != {len(texts)}")
        return out

    def _google_gtx_single(self, text: str) -> str:
        session = self.http._get_session()
        resp = session.post(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "ja", "tl": "zh-CN", "dt": "t"},
            data={"q": text},
            timeout=20.0,
        )
        resp.raise_for_status()
        data = resp.json()
        segs = data[0] if isinstance(data, list) and data else []
        return "".join(seg[0] for seg in segs if isinstance(seg, list) and seg and seg[0]).strip()

    def _google_gtx_chunk(self, texts: list[str]) -> list[str]:
        if len(texts) == 1:
            return [self._google_gtx_single(texts[0])]
        joined = "\n\n".join(texts)
        translated = self._google_gtx_single(joined)
        parts = [p.strip() for p in translated.split("\n\n")]
        if len(parts) == len(texts):
            return parts
        # Fallback per-line if paragraph count shifted
        return [self._google_gtx_single(t) for t in texts]

    def _translate_batch_google(self, texts: list[str], glossary: list[tuple[str, str]]) -> list[str]:
        results = list(texts)
        pending: list[tuple[int, str, list[str]]] = []

        for idx, orig in enumerate(texts):
            protected, tokens = self._protect_text(orig, glossary)
            # If after replacing member names & emojis nothing Japanese/translatable remains, restore directly!
            stripped = _PLACEHOLDER_RE.sub("", protected).strip()
            if not _needs_translation(stripped):
                results[idx] = self._restore_text(protected, tokens)
            else:
                pending.append((idx, protected, tokens))

        if not pending:
            return results

        # Pack into polite chunks (<= 22 items and <= 2600 chars)
        chunks: list[list[tuple[int, str, list[str]]]] = []
        cur: list[tuple[int, str, list[str]]] = []
        cur_chars = 0
        for item in pending:
            ln = len(item[1])
            if cur and (len(cur) >= 22 or cur_chars + ln > 2600):
                chunks.append(cur)
                cur = []
                cur_chars = 0
            cur.append(item)
            cur_chars += ln
        if cur:
            chunks.append(cur)

        for chunk in chunks:
            raw_inputs = [c[1] for c in chunk]
            try:
                tr_list = self._google_clients5_chunk(raw_inputs)
            except Exception as exc:
                logger.debug("clients5 translate failed (%s), falling back to gtx", exc)
                tr_list = self._google_gtx_chunk(raw_inputs)

            for (orig_idx, _, tokens), tr_text in zip(chunk, tr_list):
                results[orig_idx] = self._restore_text(tr_text, tokens)

        return results

    def _translate_batch_openai(
        self,
        texts: list[str],
        glossary: list[tuple[str, str]],
        cfg: dict[str, Any],
    ) -> list[str]:
        api_key = str(cfg.get("openai_api_key") or "").strip()
        base_url = str(cfg.get("openai_base_url") or "https://api.openai.com/v1").strip().rstrip("/")
        model = str(cfg.get("openai_model") or "gpt-4o-mini").strip()
        if not api_key:
            raise ValueError("未配置 OpenAI 兼容翻译 API Key")

        results = list(texts)
        pending_indices: list[int] = []
        pending_texts: list[str] = []
        for idx, t in enumerate(texts):
            if _needs_translation(t):
                pending_indices.append(idx)
                pending_texts.append(t)
        if not pending_texts:
            return results

        # Include only glossary terms that actually appear in this post to keep prompt tiny & accurate
        joined_all = "\n".join(pending_texts)
        relevant_terms = [f"{ja}={zh}" for ja, zh in glossary if ja in joined_all][:30]
        terms_hint = ("；参考人名/专有名词：" + "、".join(relevant_terms)) if relevant_terms else ""

        sys_prompt = (
            "你是资深坂道系日本女生偶像（日向坂46/樱坂46/乃木坂46）专属中文翻译。"
            "请将输入的 JSON 字符串数组逐条翻译为自然、元气、有少女感、像日本女生偶像在手机 Message 里跟粉丝亲切聊天/撒娇口吻的简体中文：\n"
            "1. 口语化、柔和可爱：善用「呀、呢、哦、啦、嘛、～、！」等自然语气词，体现原文的拖音（如「〜」「ー」「ぅ」）、撒娇感与情绪起伏，切忌生硬书面语或机器翻译腔；\n"
            "2. 贴合偶像日常语境：例如「えらい」翻成「好棒/真棒呀」，「よろしく」翻成「请多关照呀/多多指教哦」，称呼前辈/成员保持亲近自然的「〇〇前辈 / 〇〇桑 / 〇〇酱」；\n"
            "3. 完整保留所有 emoji、颜文字、日期、人名与断句节奏。\n"
            f"{terms_hint}\n"
            "必须只返回一个 JSON 对象：{\"translations\": [...]}，数组长度与顺序必须与输入完全一致。"
        )

        # Chunk to <= 45 lines per LLM call
        for start in range(0, len(pending_texts), 45):
            sub_texts = pending_texts[start : start + 45]
            sub_indices = pending_indices[start : start + 45]
            payload = {
                "model": model,
                "temperature": 0.35,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": json.dumps(sub_texts, ensure_ascii=False)},
                ],
            }
            resp = self.http.post_json(
                f"{base_url}/chat/completions",
                payload,
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=45.0,
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"LLM 翻译接口返回 HTTP {resp.status_code}: {resp.text[:200]}")
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            # Strip optional markdown code fences
            content_clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
            parsed = json.loads(content_clean)
            tr_arr = parsed.get("translations") if isinstance(parsed, dict) else parsed
            if not isinstance(tr_arr, list) or len(tr_arr) != len(sub_texts):
                raise ValueError("LLM 返回的译文段落数量与原文不匹配")
            for idx, tr in zip(sub_indices, tr_arr):
                results[idx] = str(tr).strip()

        return results

    def translate_post(
        self,
        *,
        title: str,
        body_text: str,
        content_blocks: list[dict[str, Any]] | None,
        members: list[MemberInfo],
    ) -> dict[str, Any]:
        """
        Translate blog title and all text blocks (keeping image blocks in exact original order).
        Returns {title_zh, body_zh, translated_blocks, engine}.
        """
        tr_cfg = self.config.get("translation", default={}) or {}
        engine_pref = str(tr_cfg.get("engine") or "auto").strip().lower()
        has_openai_key = bool(str(tr_cfg.get("openai_api_key") or "").strip())

        if engine_pref == "openai" or (engine_pref == "auto" and has_openai_key):
            chosen_engine = "openai"
        else:
            chosen_engine = "google"

        blocks = list(content_blocks) if content_blocks else split_text_to_blocks(body_text)
        glossary = self._build_glossary(members)

        # Collect title + all text blocks into ONE aligned batch!
        batch_texts: list[str] = []
        has_title = bool((title or "").strip())
        if has_title:
            batch_texts.append(title.strip())

        text_block_positions: list[int] = []
        for b_idx, blk in enumerate(blocks):
            if blk.get("type") == "text" and (blk.get("text") or "").strip():
                text_block_positions.append(b_idx)
                batch_texts.append(str(blk["text"]).strip())

        if not batch_texts:
            return {
                "title_zh": "",
                "body_zh": "",
                "translated_blocks": blocks,
                "engine": chosen_engine,
            }

        used_engine = chosen_engine
        if chosen_engine == "openai":
            try:
                translated_all = self._translate_batch_openai(batch_texts, glossary, tr_cfg)
            except Exception as exc:
                if engine_pref == "auto":
                    logger.warning("OpenAI translation failed (%s); falling back to Google Translate", exc)
                    translated_all = self._translate_batch_google(batch_texts, glossary)
                    used_engine = "google"
                else:
                    raise
        else:
            translated_all = self._translate_batch_google(batch_texts, glossary)

        cursor = 0
        title_zh = ""
        if has_title:
            title_zh = translated_all[0]
            cursor = 1

        # Build aligned blocks keeping images in exact original order
        out_blocks: list[dict[str, Any]] = [dict(b) for b in blocks]
        zh_lines: list[str] = []
        for b_idx in text_block_positions:
            zh_text = translated_all[cursor] if cursor < len(translated_all) else out_blocks[b_idx].get("text", "")
            cursor += 1
            out_blocks[b_idx]["text_zh"] = zh_text
            if out_blocks[b_idx].get("gap") and zh_lines:
                zh_lines.append("")
            zh_lines.append(zh_text)

        return {
            "title_zh": title_zh,
            "body_zh": "\n".join(zh_lines).strip(),
            "translated_blocks": out_blocks,
            "engine": used_engine,
        }
