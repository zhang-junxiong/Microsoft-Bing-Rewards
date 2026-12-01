from __future__ import annotations

import random
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Callable

import requests

from .logger import Logger

_CACHE_LOCK = threading.Lock()
_CACHE_TTL = timedelta(hours=1)
_HOT_CACHE: list[str] = []
_HOT_CACHE_AT: datetime | None = None
_EN_CACHE: list[str] = []
_EN_CACHE_AT: datetime | None = None
_USED_WORDS: set[str] = set()

LOCAL_WORDS = [
    "人工智能发展", "量子计算机", "5G技术应用", "区块链", "物联网",
    "自动驾驶技术", "机器学习", "云计算", "大数据分析", "虚拟现实",
    "增强现实", "边缘计算", "网络安全", "人工智能伦理", "深度学习",
    "神经网络", "机器人技术", "无人机技术", "智能家居", "数字孪生",
    "黑洞研究", "基因编辑", "火星探测", "气候变化", "量子纠缠",
    "暗物质探索", "纳米技术", "生物技术", "干细胞研究", "基因测序",
    "蛋白质折叠", "量子力学", "相对论", "宇宙起源", "粒子物理",
    "健康饮食", "运动健身", "心理健康", "营养搭配", "睡眠质量",
    "减肥方法", "养生之道", "中医养生", "瑜伽练习", "冥想技巧",
    "维生素补充", "健身器材", "家庭护理", "疾病预防", "免疫力提升",
    "旅游景点", "传统文化", "世界遗产", "民俗文化", "历史古迹",
    "美食文化", "民族风情", "古镇旅游", "自然风光", "文化遗产",
    "博物馆之旅", "艺术展览", "摄影技巧", "旅行攻略", "民宿体验",
    "在线教育", "学习方法", "技能提升", "编程学习", "外语学习",
    "考试技巧", "读书笔记", "知识管理", "思维导图", "终身学习",
    "职业技能", "证书考试", "学术研究", "论文写作", "图书馆资源",
    "数字货币", "股票投资", "基金理财", "房地产投资", "保险规划",
    "经济趋势", "货币政策", "国际贸易", "创业机会", "商业模式",
    "财务管理", "税收政策", "银行业务", "投资策略", "财富管理",
    "电影推荐", "音乐欣赏", "游戏攻略", "电视剧推荐", "综艺节目",
    "体育赛事", "明星资讯", "动漫推荐", "小说阅读", "短视频制作",
    "直播平台", "电竞比赛", "体育锻炼", "户外运动", "极限运动",
]

EN_LOCAL_WORDS = [
    "artificial intelligence", "climate change", "space exploration", "quantum computing",
    "machine learning", "renewable energy", "electric vehicles", "world news today",
    "best travel destinations", "healthy recipes", "personal finance tips", "home workouts",
    "technology trends", "history of rome", "modern art", "cycling for beginners",
    "python programming", "online learning", "coffee brewing methods", "weekend hiking",
    "stock market basics", "future of work", "smart home devices", "ocean conservation",
    "electric guitar guide", "film classics", "board games", "gardening tips",
    "meditation benefits", "weather forecast", "local elections", "science discoveries",
    "space telescope", "wildlife photography", "budget travel", "language learning",
    "data science", "startup ideas", "book recommendations", "cooking for beginners",
    "fitness motivation", "sleep science", "digital privacy", "5g technology",
    "robot automation", "virtual reality", "global economy", "sustainable fashion",
    "music production", "photo editing tips", "road trip ideas", "museum exhibitions",
]


class WordProvider:
    """Fetch hot words from public endpoints, with a local word bank fallback."""

    def __init__(self, logger: Logger | None = None) -> None:
        self.logger = logger
        self._cache: list[str] = []
        self._cache_time: datetime | None = None
        self._cache_ttl = _CACHE_TTL

    def _log(self, level: str, msg: str) -> None:
        if self.logger:
            getattr(self.logger, level.lower())(msg)

    def _valid(self, word: str) -> bool:
        return bool(word) and 2 <= len(word) <= 30 and not word.isdigit()

    def _sources(self) -> list[tuple[str, str, Callable[[str], list[str]]]]:
        return [
            (
                "今日头条",
                "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc",
                self._parse_toutiao,
            ),
            (
                "百度热搜",
                "https://top.baidu.com/api/board?tab=realtime",
                self._parse_baidu,
            ),
            (
                "腾讯新闻",
                "https://r.inews.qq.com/gw/event/hot_ranking_list?page_size=50",
                self._parse_tencent,
            ),
        ]

    def _parse_toutiao(self, text: str) -> list[str]:
        import json

        data = json.loads(text)
        return [
            item["Title"].strip()
            for item in data.get("data", [])
            if "Title" in item and self._valid(item["Title"].strip())
        ]

    def _parse_baidu(self, text: str) -> list[str]:
        import json

        data = json.loads(text)
        cards = data.get("data", {}).get("cards", [])
        if not cards:
            return []
        return [
            item["word"].strip()
            for item in cards[0].get("content", [])
            if "word" in item and self._valid(item["word"].strip())
        ]

    def _parse_tencent(self, text: str) -> list[str]:
        import json

        data = json.loads(text)
        groups = data.get("idlist", [])
        if not groups:
            return []
        return [
            item["title"].strip()
            for item in groups[0].get("newslist", [])
            if "title" in item and self._valid(item["title"].strip())
        ]

    def fetch_hot_words(self) -> list[str]:
        global _HOT_CACHE, _HOT_CACHE_AT
        with _CACHE_LOCK:
            if (_HOT_CACHE and _HOT_CACHE_AT
                    and datetime.now() - _HOT_CACHE_AT < _CACHE_TTL):
                self._log("info", "使用缓存的热词")
                return list(_HOT_CACHE)

        words: set[str] = set()

        def fetch(source):
            name, url, parser = source
            resp = requests.get(url, timeout=5)
            resp.raise_for_status()
            return name, parser(resp.text)

        sources = self._sources()
        with ThreadPoolExecutor(max_workers=len(sources)) as pool:
            futures = {pool.submit(fetch, source): source[0] for source in sources}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    label, found = future.result()
                    words.update(found)
                    self._log("info", f"{label} 获取 {len(found)} 个热词")
                except Exception as exc:
                    self._log("warn", f"{name} 获取失败：{exc}")

        result = list(words)
        if result:
            with _CACHE_LOCK:
                _HOT_CACHE = result
                _HOT_CACHE_AT = datetime.now()
            self._cache = result
            self._cache_time = _HOT_CACHE_AT
        return result

    def english_hot_words(self) -> list[str]:
        """Fetch English trends from Google Trends RSS (US)."""
        global _EN_CACHE, _EN_CACHE_AT
        with _CACHE_LOCK:
            if (_EN_CACHE and _EN_CACHE_AT
                    and datetime.now() - _EN_CACHE_AT < _CACHE_TTL):
                self._log("info", "使用缓存的英文热词")
                return list(_EN_CACHE)
        try:
            resp = requests.get(
                "https://trends.google.com/trending/rss?geo=US",
                timeout=5,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            resp.raise_for_status()
            import xml.etree.ElementTree as ET

            root = ET.fromstring(resp.text)
            words = []
            for item in root.findall(".//item/title"):
                title = (item.text or "").strip()
                if 2 <= len(title) <= 60:
                    words.append(title)
            with _CACHE_LOCK:
                _EN_CACHE = words
                _EN_CACHE_AT = datetime.now()
            self._log("info", f"Google Trends 获取 {len(words)} 个英文热词")
            return words
        except Exception as exc:
            self._log("warn", f"英文热词获取失败：{exc}")
            return []

    def local_words(self, language: str = "zh") -> list[str]:
        words = list(EN_LOCAL_WORDS if language == "en" else LOCAL_WORDS)
        random.shuffle(words)
        return words

    def generate(
        self, count: int, source: str = "mixed", language: str = "zh"
    ) -> list[str]:
        count = max(1, int(count))
        words: list[str] = []

        if source in ("hot", "mixed"):
            words = (
                self.english_hot_words()
                if language == "en"
                else self.fetch_hot_words()
            )

        if not words or source == "local":
            words = self.local_words(language)
        elif len(words) < count:
            local = self.local_words(language)
            for word in local:
                if word not in words:
                    words.append(word)
                if len(words) >= count:
                    break

        with _CACHE_LOCK:
            used = set(_USED_WORDS)
        pool = [word for word in words if word not in used]
        if len(pool) < count:
            for word in self.local_words(language):
                if word not in used and word not in pool:
                    pool.append(word)
                if len(pool) >= count:
                    break
        if len(pool) < count:
            with _CACHE_LOCK:
                _USED_WORDS.clear()
            for word in words:
                if word not in pool:
                    pool.append(word)
        random.shuffle(pool)
        result = pool[:count]
        with _CACHE_LOCK:
            _USED_WORDS.update(result)
        self._log(
            "info",
            f"准备好 {len(result)} 个搜索词（来源：{source}，语言：{language}）",
        )
        return result
