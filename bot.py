import asyncio
import html
import json
import logging
import math
import os
import random
import re
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import quote, urlparse

import httpx
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.types import BufferedInputFile, CallbackQuery, InputMediaPhoto, KeyboardButton, Message, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from bs4 import BeautifulSoup
from dotenv import load_dotenv

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
logger = logging.getLogger("autopost-bot")

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
AUTO_PUBLISH = os.getenv("AUTO_PUBLISH", "false").lower() == "true"
POST_INCLUDE_SOURCE_URL = os.getenv("POST_INCLUDE_SOURCE_URL", "false").lower() == "true"
PROXY_URL_RAW = os.getenv("PROXY_URL", "").strip()
TELEGRAM_PROXY_URL_RAW = os.getenv("TELEGRAM_PROXY_URL", "").strip()


def parse_int_env(name: str, default: int, min_value: int, max_value: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning("Invalid %s=%r, using %s", name, raw, default)
        return default
    return max(min_value, min(max_value, value))


POST_MAX_PHOTOS = parse_int_env("POST_MAX_PHOTOS", 10, 1, 10)
DESCRIPTION_MAX_CHARS = parse_int_env("DESCRIPTION_MAX_CHARS", 320, 80, 900)
WB_BASKET_HOST_LIMIT = parse_int_env("WB_BASKET_HOST_LIMIT", 12, 1, 12)
START_BUTTON_TEXT = "Старт"

if not BOT_TOKEN or not CHANNEL_ID:
    raise RuntimeError("Set BOT_TOKEN and CHANNEL_ID in .env")

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
]

WB_BASKET_HOSTS = [
    "basket-01.wbbasket.ru",
    "basket-02.wbbasket.ru",
    "basket-03.wbbasket.ru",
    "basket-04.wbbasket.ru",
    "basket-05.wbbasket.ru",
    "basket-06.wbbasket.ru",
    "basket-07.wbbasket.ru",
    "basket-08.wbbasket.ru",
    "basket-09.wbbasket.ru",
    "basket-10.wbbasket.ru",
    "basket-11.wbbasket.ru",
    "basket-12.wbbasket.ru",
]

PENDING_POSTS: dict[str, dict[str, Any]] = {}
MANUAL_PENDING: dict[int, dict[str, str]] = {}
EDIT_PENDING: dict[int, dict[str, str]] = {}
FETCH_TIMEOUT_SECONDS = 8
DOM_INGEST_HOST = "127.0.0.1"
DOM_INGEST_PORT = 8787
LAST_ACTIVE_CHAT_ID: Optional[int] = None


@dataclass
class ProductData:
    title: str
    description: str
    source_price: Optional[float]
    source_url: str
    platform: str
    image_url: Optional[str] = None
    image_urls: list[str] | None = None
    size: Optional[str] = None


@dataclass
class DownloadedImage:
    data: bytes
    filename: str

    def as_input_file(self) -> BufferedInputFile:
        return BufferedInputFile(self.data, filename=self.filename)


def normalize_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def ensure_sentence_end(text: str) -> str:
    text = normalize_spaces(text)
    if not text:
        return ""
    if text[-1] in ".!?":
        return text
    return text + "."


def parse_price_number(raw: str) -> Optional[float]:
    if not raw:
        return None
    cleaned = re.sub(r"[^0-9,\.]", "", raw)
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    else:
        cleaned = cleaned.replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


def format_price(value: float) -> str:
    as_int = int(round(value))
    return f"{as_int:,}".replace(",", " ") + " ₽"


def marketplace_label(platform: str) -> str:
    platform_upper = (platform or "").upper()
    if platform_upper == "WB":
        return "WB"
    if platform_upper == "OZON":
        return "Ozon"
    return "маркетплейсе"


def normalize_image_url(url: str) -> str:
    normalized = (url or "").strip()
    if normalized.startswith("//"):
        normalized = f"https:{normalized}"
    return normalized


def canonical_image_key(url: str) -> str:
    normalized = normalize_image_url(url)
    if not normalized:
        return ""

    parsed = urlparse(normalized)
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").lower()
    path = re.sub(r"/images/(?:tm|big|c\d+x\d+)/", "/images/", path)
    path = re.sub(r"/(?:wc|c)\d+/", "/", path)
    return f"{host}{path}"


def is_product_image_url(platform: str, url: str) -> bool:
    normalized = normalize_image_url(url).lower()
    if not normalized:
        return False
    if any(marker in normalized for marker in ["logo", "icon", "sprite", "seller", "avatar", "badge", "payment", "banner"]):
        return False
    if normalized.endswith(".svg") or "wb-og-win" in normalized:
        return False

    platform_upper = platform.upper()
    if platform_upper == "OZON":
        return ("ozone.ru" in normalized or "ozonusercontent.com" in normalized) and "/s3/multimedia" in normalized
    if platform_upper == "WB":
        return ("wbbasket" in normalized or "wbcontent" in normalized or "geobasket" in normalized) and "/images/" in normalized
    return True


def wb_nm_id_from_image_url(url: str) -> Optional[str]:
    parsed = urlparse(normalize_image_url(url))
    parts = [part for part in (parsed.path or "").split("/") if part]
    if "images" not in parts:
        return None
    images_index = parts.index("images")
    if images_index <= 0:
        return None
    nm_id = parts[images_index - 1]
    return nm_id if nm_id.isdigit() else None


def filter_product_image_urls(platform: str, image_urls: list[str], source_url: str = "") -> list[str]:
    filtered: list[str] = []
    seen: set[str] = set()
    current_wb_nm_id = str(extract_nm_id(source_url) or "") if platform.upper() == "WB" else ""

    for raw in image_urls:
        normalized = normalize_image_url(str(raw or ""))
        if not normalized or not is_product_image_url(platform, normalized):
            continue
        if current_wb_nm_id:
            image_nm_id = wb_nm_id_from_image_url(normalized)
            if image_nm_id and image_nm_id != current_wb_nm_id:
                continue
        key = canonical_image_key(normalized)
        if not key or key in seen:
            continue
        seen.add(key)
        filtered.append(normalized)
    return filtered


def image_filter_reason(platform: str, url: str, source_url: str, seen: set[str]) -> Optional[str]:
    normalized = normalize_image_url(str(url or ""))
    if not normalized:
        return "empty_url"
    if not is_product_image_url(platform, normalized):
        return "not_product_image"

    platform_upper = platform.upper()
    if platform_upper == "WB":
        current_wb_nm_id = str(extract_nm_id(source_url) or "")
        image_nm_id = wb_nm_id_from_image_url(normalized)
        if current_wb_nm_id and image_nm_id and image_nm_id != current_wb_nm_id:
            return "other_wb_product"

    key = canonical_image_key(normalized)
    if not key:
        return "empty_canonical_key"
    if key in seen:
        return "duplicate"

    seen.add(key)
    return None


def image_filter_reason_counts(platform: str, image_urls: list[str], source_url: str = "") -> dict[str, int]:
    counts: dict[str, int] = {}
    seen: set[str] = set()
    for raw in image_urls:
        reason = image_filter_reason(platform, raw, source_url, seen)
        if reason:
            counts[reason] = counts.get(reason, 0) + 1
    return counts


def format_reason_counts(counts: dict[str, int]) -> str:
    if not counts:
        return "-"
    return ", ".join(f"{reason}={count}" for reason, count in sorted(counts.items()))


def log_image_filter_diagnostic(context: str, platform: str, raw_image_urls: list[str], filtered_image_urls: list[str], source_url: str) -> None:
    raw_count = len(raw_image_urls)
    filtered_count = len(filtered_image_urls)
    if raw_count == 0:
        logger.warning("%s: no image URLs collected platform=%s url=%s", context, platform, source_url)
        return

    reason_counts = image_filter_reason_counts(platform, raw_image_urls, source_url)
    if filtered_count == 0:
        logger.warning(
            "%s: all image URLs were rejected platform=%s raw=%s reasons=%s url=%s first_raw=%r",
            context,
            platform,
            raw_count,
            format_reason_counts(reason_counts),
            source_url,
            raw_image_urls[0] if raw_image_urls else None,
        )
        return

    rejected_count = raw_count - filtered_count
    if rejected_count > 0:
        logger.info(
            "%s: filtered product images platform=%s raw=%s kept=%s rejected=%s reasons=%s",
            context,
            platform,
            raw_count,
            filtered_count,
            rejected_count,
            format_reason_counts(reason_counts),
        )


def extract_first_url(text: str) -> Optional[str]:
    match = re.search(r"https?://\S+", text)
    return match.group(0).strip() if match else None


def extract_nm_id(url: str) -> Optional[int]:
    patterns = [
        r"/catalog/(\d+)/",
        r"[?&]nm=(\d+)",
        r"[?&]nmId=(\d+)",
        r"/(\d+)(?:\?|$)",
    ]
    for pattern in patterns:
        m = re.search(pattern, url)
        if m:
            return int(m.group(1))
    return None


def detect_platform(url: str) -> Optional[str]:
    host = (urlparse(url).netloc or "").lower()
    if "wildberries" in host or host.endswith("wb.ru"):
        return "wb"
    if "ozon" in host:
        return "ozon"
    return None




def normalize_proxy_url(proxy_raw: str) -> Optional[str]:
    if not proxy_raw:
        return None
    proxy_raw = proxy_raw.strip()
    if "://" in proxy_raw:
        return proxy_raw

    # Supports host:port:user:pass format from provider dashboards.
    parts = proxy_raw.split(":")
    if len(parts) >= 4:
        host = parts[0].strip()
        port = parts[1].strip()
        user = parts[2].strip()
        password = ":".join(parts[3:]).strip()
        if host and port and user and password:
            return f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"

    return proxy_raw


def safe_proxy_log(proxy_url: Optional[str]) -> str:
    if not proxy_url:
        return "disabled"
    try:
        parsed = urlparse(proxy_url)
        host = parsed.hostname or "unknown-host"
        port = parsed.port or ""
        return f"{parsed.scheme}://{host}{':' + str(port) if port else ''}"
    except Exception:
        return "configured"


PROXY_URL = normalize_proxy_url(PROXY_URL_RAW)
TELEGRAM_PROXY_URL = normalize_proxy_url(TELEGRAM_PROXY_URL_RAW)



def build_playwright_proxy(proxy_url: Optional[str]) -> Optional[dict[str, str]]:
    if not proxy_url:
        return None
    parsed = urlparse(proxy_url)
    if not parsed.scheme or not parsed.hostname:
        return None
    server = f"{parsed.scheme}://{parsed.hostname}"
    if parsed.port:
        server += f":{parsed.port}"
    proxy_cfg: dict[str, str] = {"server": server}
    if parsed.username:
        proxy_cfg["username"] = parsed.username
    if parsed.password:
        proxy_cfg["password"] = parsed.password
    return proxy_cfg

def parse_user_input(text: str) -> tuple[Optional[str], Optional[str]]:
    url = extract_first_url(text)
    if not url:
        return None, None
    text_wo_url = text.replace(url, " ")
    m = re.search(r"(\d+[\d\s]*)", text_wo_url)
    if m:
        manual = re.sub(r"\D", "", m.group(1))
        if manual:
            return url, manual
    return url, None




def parse_manual_post_input(text: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    # Expected format: Title | Description | Price
    parts = [x.strip() for x in text.split("|", 2)]
    if len(parts) != 3:
        return None, None, None
    title, description, price_raw = parts
    digits = re.sub(r"\D", "", price_raw)
    if not title or not digits:
        return None, None, None
    return title, description, digits

class RobustFetcher:
    def __init__(self) -> None:
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(FETCH_TIMEOUT_SECONDS), follow_redirects=True, proxy=PROXY_URL or None)

    async def close(self) -> None:
        await self.client.aclose()

    async def get_json(self, url: str, *, headers: Optional[dict[str, str]] = None, retries: int = 3) -> Optional[dict[str, Any]]:
        last_error: Optional[Exception] = None
        for attempt in range(1, retries + 1):
            try:
                merged_headers = {"User-Agent": random.choice(USER_AGENTS), "Accept": "application/json, text/plain, */*"}
                if headers:
                    merged_headers.update(headers)
                r = await self.client.get(url, headers=merged_headers)
                if r.status_code == 200:
                    return r.json()
                logger.warning("JSON request failed %s (%s)", url, r.status_code)
            except Exception as e:
                last_error = e
                logger.warning("JSON request error attempt=%s url=%s err=%r", attempt, url, e)
            await asyncio.sleep(0.7 * attempt)
        if last_error:
            logger.error("JSON failed: %s", last_error)
        return None

    async def get_text(self, url: str, retries: int = 3) -> Optional[str]:
        last_error: Optional[Exception] = None
        for attempt in range(1, retries + 1):
            try:
                headers = {
                    "User-Agent": random.choice(USER_AGENTS),
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
                    "Cache-Control": "no-cache",
                }
                r = await self.client.get(url, headers=headers)
                if r.status_code == 200 and r.text:
                    return r.text
                logger.warning("HTML request failed %s (%s)", url, r.status_code)
            except Exception as e:
                last_error = e
                logger.warning("HTML request error attempt=%s url=%s err=%r", attempt, url, e)
            await asyncio.sleep(0.8 * attempt)
        if last_error:
            logger.error("HTML failed: %s", last_error)
        return None


async def fetch_with_playwright(url: str) -> Optional[str]:
    if PROXY_URL:
        logger.info("Skip Playwright fallback when proxy is enabled")
        return None
    try:
        from playwright.async_api import async_playwright
    except Exception:
        return None

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(user_agent=random.choice(USER_AGENTS), locale="ru-RU", proxy=build_playwright_proxy(PROXY_URL))
            page = await context.new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=12000)
            await page.wait_for_timeout(3500)
            html = await page.content()
            await context.close()
            await browser.close()
            return html
    except Exception as e:
        logger.warning("Playwright fallback failed: %s", e)
        return None


class ProductExtractor:
    def __init__(self, fetcher: RobustFetcher) -> None:
        self.fetcher = fetcher

    async def extract(self, url: str) -> ProductData:
        platform = detect_platform(url)
        if platform == "wb":
            return await self.extract_wb(url)
        if platform == "ozon":
            return await self.extract_ozon(url)
        raise ValueError("Only WB and Ozon links are supported")

    async def extract_wb(self, url: str) -> ProductData:
        nm_id = extract_nm_id(url)
        if not nm_id:
            raise ValueError("Could not parse WB nmId from URL")

        card = None
        for host in WB_BASKET_HOSTS[:WB_BASKET_HOST_LIMIT]:
            api = f"https://{host}/vol{nm_id // 100000}/part{nm_id // 1000}/{nm_id}/info/ru/card.json"
            data = await self.fetcher.get_json(api, retries=1)
            if data and data.get("imt_name"):
                card = data
                break

        title = ""
        description = ""
        source_price = None

        if card:
            title = normalize_spaces(card.get("imt_name") or card.get("subj_name") or "")
            description = normalize_spaces(card.get("description") or "")

        query_price = (
            "https://card.wb.ru/cards/v4/detail?curr=rub&dest=-1257786&hide_dtype=13"
            f"&nm={nm_id}"
        )
        price_json = await self.fetcher.get_json(query_price, retries=1)
        if price_json:
            products = (price_json.get("data") or {}).get("products") or []
            if products:
                p = products[0]
                for key in ["salePriceU", "priceU"]:
                    if p.get(key):
                        source_price = float(p[key]) / 100
                        break

        if not title:
            html = await self.fetcher.get_text(url, retries=2)
            if not html:
                html = await fetch_with_playwright(url)
            if html:
                soup = BeautifulSoup(html, "lxml")
                title = normalize_spaces((soup.title.text if soup.title else "").replace("| Wildberries", ""))
                desc_meta = soup.find("meta", attrs={"name": "description"})
                if desc_meta and not description:
                    description = normalize_spaces(desc_meta.get("content", ""))
                if not source_price:
                    price_meta = soup.find("meta", attrs={"itemprop": "price"})
                    if price_meta:
                        source_price = parse_price_number(price_meta.get("content", ""))

        if not title:
            raise ValueError("Could not parse WB card even with fallback")

        if not description:
            logger.warning("WB extractor: no description parsed nm_id=%s url=%s", nm_id, url)
        logger.warning("WB extractor: no image URLs collected in server mode nm_id=%s url=%s", nm_id, url)

        return ProductData(title=title, description=description, source_price=source_price, source_url=url, platform="WB")

    async def extract_ozon(self, url: str) -> ProductData:
        html = await self.fetcher.get_text(url, retries=4)
        if not html:
            html = await fetch_with_playwright(url)
        if not html:
            raise ValueError("Could not load Ozon page")

        soup = BeautifulSoup(html, "lxml")
        title = ""
        description = ""
        price = None
        image_urls: list[str] = []

        ld_nodes = soup.find_all("script", attrs={"type": "application/ld+json"})
        for node in ld_nodes:
            raw = (node.string or node.text or "").strip()
            if not raw:
                continue
            try:
                parsed = json.loads(raw)
            except Exception:
                continue
            entries = parsed if isinstance(parsed, list) else [parsed]
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                if entry.get("@type") == "Product":
                    title = title or normalize_spaces(entry.get("name", ""))
                    description = description or normalize_spaces(entry.get("description", ""))
                    image_value = entry.get("image")
                    images = image_value if isinstance(image_value, list) else [image_value]
                    for image in images:
                        normalized_image = str(image or "").strip()
                        if normalized_image and normalized_image not in image_urls:
                            image_urls.append(normalized_image)
                    offers = entry.get("offers")
                    if isinstance(offers, dict):
                        price = price or parse_price_number(str(offers.get("price", "")))

        if not title:
            meta_og_title = soup.find("meta", attrs={"property": "og:title"})
            if meta_og_title:
                title = normalize_spaces(meta_og_title.get("content", ""))
        if not description:
            meta_desc = soup.find("meta", attrs={"name": "description"})
            if meta_desc:
                description = normalize_spaces(meta_desc.get("content", ""))
        meta_og_image = soup.find("meta", attrs={"property": "og:image"})
        if meta_og_image:
            normalized_image = str(meta_og_image.get("content", "")).strip()
            if normalized_image and normalized_image not in image_urls:
                image_urls.append(normalized_image)

        if not price:
            state_script = soup.find("script", attrs={"id": "state-webProduct"})
            if state_script:
                try:
                    state = json.loads(state_script.text)
                    offer = (((state.get("product") or {}).get("price") or {}).get("cardPrice") or {}).get("price")
                    price = parse_price_number(str(offer))
                except Exception:
                    pass

        if not title:
            raise ValueError("Could not parse Ozon card")

        raw_image_urls = list(image_urls)
        image_urls = filter_product_image_urls("OZON", raw_image_urls, url)
        log_image_filter_diagnostic("Ozon extractor", "OZON", raw_image_urls, image_urls, url)
        return ProductData(
            title=title,
            description=description,
            source_price=price,
            source_url=url,
            platform="Ozon",
            image_url=image_urls[0] if image_urls else None,
            image_urls=image_urls,
        )


LOCAL_SHORTENER_KEYWORDS = [
    "материал",
    "ткан",
    "хлоп",
    "полиэстер",
    "эластан",
    "вискоз",
    "шерст",
    "состав",
    "мягк",
    "дыша",
    "удоб",
    "износостой",
    "растяж",
    "тепл",
    "легк",
    "плотн",
    "комплект",
    "набор",
    "подходит",
    "повседнев",
    "спорт",
    "лет",
    "зим",
    "демисезон",
    "принт",
    "застеж",
    "карман",
    "капюшон",
    "резинк",
    "посадк",
    "крой",
    "уход",
]

LOCAL_SHORTENER_DROP_PATTERNS = [
    r"\bартикул\b",
    r"\bsku\b",
    r"\bразмерн\w*\s+сетк",
    r"\bтаблиц\w*\s+размер",
    r"\bстрана[-\s]*изготовител",
    r"\bсертификат",
    r"\bгаранти",
    r"\bдоставк",
    r"\bотзыв",
    r"\bвопрос",
    r"\bмагазин",
    r"\bozon\b",
    r"\bwildberries\b",
    r"\bкупит",
    r"\bпокупайт",
    r"\bцена\b",
    r"\bскидк",
    r"\bакци",
    r"\bкэшб",
    r"\bрассроч",
    r"\bбонус",
]


def split_description_segments(text: str) -> list[str]:
    normalized = normalize_spaces(text)
    if not normalized:
        return []

    raw_segments = re.split(r"(?<=[.!?])\s+|[;\n\r]+", normalized)
    segments: list[str] = []
    for segment in raw_segments:
        segment = normalize_spaces(segment)
        if not segment:
            continue
        if len(segment) > 220 and "," in segment:
            segments.extend(normalize_spaces(part) for part in segment.split(",") if normalize_spaces(part))
        else:
            segments.append(segment)

    return segments


def is_bad_local_segment(segment: str) -> bool:
    lowered = segment.lower()
    if len(lowered) < 18:
        return True
    if re.fullmatch(r"[\W\d_]+", lowered):
        return True
    if sum(ch.isdigit() for ch in lowered) > max(8, len(lowered) // 3):
        return True
    return any(re.search(pattern, lowered) for pattern in LOCAL_SHORTENER_DROP_PATTERNS)


def local_segment_score(segment: str) -> int:
    lowered = segment.lower()
    score = 0
    for keyword in LOCAL_SHORTENER_KEYWORDS:
        if keyword in lowered:
            score += 3
    if 35 <= len(segment) <= 140:
        score += 2
    if "," in segment:
        score += 1
    if len(segment) > 180:
        score -= 2
    return score


def shorten_description_local(text: str, max_chars: int = 500) -> str:
    text = normalize_spaces(text)
    if not text:
        return ""
    if len(text) <= max_chars:
        return ensure_sentence_end(text)

    segments = split_description_segments(text)
    candidates: list[tuple[int, int, str]] = []
    fallback: list[tuple[int, int, str]] = []

    for index, segment in enumerate(segments):
        cleaned = normalize_spaces(segment.strip(" -–—:"))
        if not cleaned:
            continue
        score = local_segment_score(cleaned)
        if is_bad_local_segment(cleaned):
            continue
        fallback.append((index, score, cleaned))
        if score > 0:
            candidates.append((index, score, cleaned))

    chosen_source = candidates or fallback
    if not chosen_source:
        return ensure_sentence_end(text[: max_chars - 1].strip())[:max_chars]

    best = sorted(chosen_source, key=lambda item: (-item[1], item[0]))[:5]
    selected = sorted(best, key=lambda item: item[0])

    result_parts: list[str] = []
    for _, _, segment in selected:
        candidate = ensure_sentence_end(segment)
        next_text = normalize_spaces(" ".join(result_parts + [candidate]))
        if len(next_text) <= max_chars:
            result_parts.append(candidate)
        elif not result_parts:
            result_parts.append(ensure_sentence_end(candidate[: max_chars - 1].strip()))
            break

    result = normalize_spaces(" ".join(result_parts))
    if len(result) > max_chars:
        result = result[: max_chars - 1].rstrip(" ,.;:") + "..."
    return ensure_sentence_end(result)


def looks_like_characteristics_blob(text: str) -> bool:
    compact = re.sub(r"\s+", "", normalize_spaces(text)).lower()
    if not compact:
        return False

    labels = [
        "характеристики",
        "артикул",
        "сезон",
        "материал",
        "составматериала",
        "коллекция",
        "тип",
        "цвет",
        "размер",
        "пол",
        "страна-изготовитель",
        "декоративныеэлементы",
        "типупаковки",
        "количествовупаковке",
        "уходзавещами",
    ]
    hits = sum(1 for label in labels if label in compact)
    sentence_marks = sum(text.count(mark) for mark in ".!?")

    return (compact.startswith("характеристики") and hits >= 4) or (hits >= 7 and sentence_marks <= 1)


def is_generic_marketplace_description(text: str) -> bool:
    lowered = normalize_spaces(text).lower()
    if not lowered:
        return True

    bad_phrases = [
        "покупайте на ozon",
        "быстрая и бесплатная доставка",
        "реальные отзывы покупателей",
        "успейте купить по выгодной цене",
        "добро пожаловать в мой магазин",
        "надеюсь вы сможете найти понравившийся товар",
        "коллекции женской, мужской и детской одежды",
        "информация о доставке и оплате",
        "таблицы размеров",
        "советы по уходу за вещами",
        "интернет-магазин wildberries",
    ]
    return any(phrase in lowered for phrase in bad_phrases)


def description_skip_reason(text: str, platform: str) -> Optional[str]:
    cleaned = normalize_spaces(text)
    if not cleaned:
        return "empty"
    if is_generic_marketplace_description(cleaned):
        return "generic_marketplace_text"
    if platform.upper() == "OZON" and looks_like_characteristics_blob(cleaned):
        return "characteristics_blob"
    return None


def clean_description_for_post(text: str, platform: str) -> str:
    cleaned = normalize_spaces(text)
    if description_skip_reason(cleaned, platform):
        return ""

    return cleaned


async def prepare_short_description(product: ProductData) -> str:
    reason = description_skip_reason(product.description, product.platform)
    if reason:
        logger.warning(
            "Description skipped: platform=%s reason=%s raw_len=%s title=%r url=%s",
            product.platform,
            reason,
            len(product.description or ""),
            product.title[:100],
            product.source_url,
        )
        return ""

    cleaned = clean_description_for_post(product.description, product.platform)
    if not cleaned:
        return ""

    shortened = shorten_description_local(cleaned, DESCRIPTION_MAX_CHARS)
    if not shortened:
        logger.warning(
            "Description shortener returned empty: platform=%s cleaned_len=%s title=%r url=%s",
            product.platform,
            len(cleaned),
            product.title[:100],
            product.source_url,
        )
    return shortened


def build_post_text(product: ProductData, final_price: float, short_desc: str) -> str:
    safe_title = html.escape(product.title)
    parts = [f"<b>{safe_title}</b>"]

    if product.size:
        parts.append(f"<b>Размер: {html.escape(product.size)}</b>")

    if short_desc:
        safe_desc = html.escape(short_desc)
        parts.append(f"<b>Описание:</b>\n<blockquote>{safe_desc}</blockquote>")

    if product.source_price and product.source_price > 0:
        label = marketplace_label(product.platform)
        parts.append(f"<b>🤢 Цена на {label}: <s>{format_price(product.source_price)}</s> 🤢</b>")

    parts.append(f"<b>🔥 Наша цена: {format_price(final_price)} 🔥</b>")

    if POST_INCLUDE_SOURCE_URL and product.source_url:
        parts.append(html.escape(product.source_url))

    return "\n\n".join(parts)


def pick_final_price(product_price: Optional[float], manual_price_digits: Optional[str]) -> float:
    if manual_price_digits:
        return float(int(manual_price_digits))
    if product_price and product_price > 0:
        return max(1, math.floor(product_price / 2))
    raise ValueError("Could not detect price. Send manual price after URL")


def build_preview_text(platform: str, post_text: str) -> str:
    return f"Preview ({platform})\n\n{post_text}"


def build_preview_markup(post_id: str, editable: bool = True):
    kb = InlineKeyboardBuilder()
    kb.button(text="Опубликовать", callback_data=f"pub:{post_id}")
    kb.button(text="Отмена", callback_data=f"cancel:{post_id}")
    if editable:
        kb.button(text="Изменить цену", callback_data=f"edit:price:{post_id}")
        kb.button(text="Изменить размер", callback_data=f"edit:size:{post_id}")
        kb.button(text="Изменить описание", callback_data=f"edit:desc:{post_id}")
        kb.adjust(2, 2, 1)
    else:
        kb.adjust(2)
    return kb.as_markup()


async def download_image(url: str) -> Optional[DownloadedImage]:
    normalized = (url or '').strip()
    if not normalized:
        return None
    if normalized.startswith('//'):
        normalized = f"https:{normalized}"

    headers = {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Referer": "https://www.wildberries.ru/",
    }

    async def _try_download(proxy_url: Optional[str]) -> Optional[DownloadedImage]:
        try:
            async with httpx.AsyncClient(timeout=8, follow_redirects=True, proxy=proxy_url) as client:
                r = await client.get(normalized, headers=headers)
                ctype = (r.headers.get("content-type") or "").lower()
                if r.status_code != 200 or not r.content:
                    return None
                if "image" not in ctype:
                    return None

                ext = "jpg"
                if "webp" in ctype:
                    ext = "webp"
                elif "png" in ctype:
                    ext = "png"
                elif "jpeg" in ctype or "jpg" in ctype:
                    ext = "jpg"

                return DownloadedImage(r.content, filename=f"product.{ext}")
        except Exception as e:
            logger.warning("image download failed for %s via proxy=%s: %r", normalized, bool(proxy_url), e)
            return None

    # DOM mode already has image URLs from the browser.
    # First try direct (without proxy), then fallback to configured data proxy.
    direct = await _try_download(None)
    if direct:
        return direct

    if PROXY_URL:
        return await _try_download(PROXY_URL)

    return None


def trim_caption(text: str, max_len: int = 1024) -> str:
    clean = text.strip()
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1].rstrip() + "..."


def wb_card_urls_from_image_urls(image_urls: list[str]) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for raw in image_urls:
        normalized = (raw or "").strip()
        if not normalized:
            continue
        if normalized.startswith("//"):
            normalized = f"https:{normalized}"

        parsed = urlparse(normalized)
        host = (parsed.netloc or "").lower()
        if "wbcontent" not in host and "wbbasket" not in host:
            continue

        parts = [part for part in parsed.path.split("/") if part]
        if "images" not in parts:
            continue

        images_index = parts.index("images")
        if images_index < 3:
            continue

        base_path = "/".join(parts[:images_index])
        card_url = f"{parsed.scheme or 'https'}://{parsed.netloc}/{base_path}/info/ru/card.json"
        if card_url not in seen:
            seen.add(card_url)
            urls.append(card_url)
    return urls


def wb_card_urls_from_nm_id(nm_id: Optional[int]) -> list[str]:
    if not nm_id:
        return []
    return [
        f"https://{host}/vol{nm_id // 100000}/part{nm_id // 1000}/{nm_id}/info/ru/card.json"
        for host in WB_BASKET_HOSTS[:WB_BASKET_HOST_LIMIT]
    ]


async def get_wb_card_json_direct(url: str) -> Optional[dict[str, Any]]:
    headers = {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
        "Referer": "https://www.wildberries.ru/",
    }

    async def _try(proxy_url: Optional[str], timeout: float) -> tuple[Optional[dict[str, Any]], Optional[int], Optional[Exception]]:
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, proxy=proxy_url) as client:
                r = await client.get(url, headers=headers)
                if r.status_code == 200 and r.content:
                    return r.json(), r.status_code, None
                if r.status_code != 404:
                    logger.warning("WB card description request failed %s (%s)", url, r.status_code)
                return None, r.status_code, None
        except Exception as e:
            logger.warning("WB card description request error url=%s proxy=%s err=%r", url, bool(proxy_url), e)
            return None, None, e

    direct, status_code, error = await _try(None, 5)
    if direct:
        return direct

    # A direct 404 means this basket URL does not exist; retrying it through proxy only adds long delays.
    if status_code == 404:
        return None

    if PROXY_URL and (error is not None or status_code in {403, 429, 498, 500, 502, 503, 504}):
        proxied, _, _ = await _try(PROXY_URL, 8)
        return proxied

    return None


async def download_images(image_url: Optional[str] = None, image_urls: Optional[list[str]] = None) -> list[DownloadedImage]:
    candidates: list[str] = []
    seen: set[str] = set()
    for raw in list(image_urls or []) + ([image_url] if image_url else []):
        url = normalize_image_url(raw or "")
        key = canonical_image_key(url)
        if not url or not key or key in seen:
            continue
        seen.add(key)
        candidates.append(url)

    files: list[DownloadedImage] = []
    for url in candidates[:POST_MAX_PHOTOS]:
        downloaded = await download_image(url)
        if downloaded:
            files.append(downloaded)

    if not candidates:
        logger.warning("Image download skipped: no image candidates after normalization")
    elif not files:
        logger.warning("Image download produced no files: candidates=%s first=%r", len(candidates[:POST_MAX_PHOTOS]), candidates[0])
    elif len(files) < len(candidates[:POST_MAX_PHOTOS]):
        logger.warning(
            "Image download partially failed: downloaded=%s candidates=%s first=%r",
            len(files),
            len(candidates[:POST_MAX_PHOTOS]),
            candidates[0],
        )

    return files


async def enrich_wb_description(product: ProductData) -> None:
    if product.platform.upper() != "WB":
        return

    if product.description and not is_generic_marketplace_description(product.description):
        return

    card_urls: list[str] = []
    seen: set[str] = set()

    image_candidates = list(product.image_urls or [])
    if product.image_url:
        image_candidates.append(product.image_url)

    for card_url in wb_card_urls_from_image_urls(image_candidates):
        if card_url not in seen:
            seen.add(card_url)
            card_urls.append(card_url)

    for card_url in wb_card_urls_from_nm_id(extract_nm_id(product.source_url)):
        if card_url not in seen:
            seen.add(card_url)
            card_urls.append(card_url)

    if not card_urls:
        logger.warning("WB description enrich skipped: no card URLs title=%r url=%s", product.title[:100], product.source_url)
        return

    for card_url in card_urls:
        data = await get_wb_card_json_direct(card_url)
        if not data:
            continue

        description = normalize_spaces(str(data.get("description") or ""))
        if description:
            product.description = description
            logger.info("WB description enriched from %s (%s chars)", card_url, len(description))
            return

    logger.warning(
        "WB description enrich failed: tried=%s title=%r url=%s",
        len(card_urls),
        product.title[:100],
        product.source_url,
    )


async def send_post_message(
    chat_id: int,
    text: str,
    image_url: Optional[str] = None,
    image_urls: Optional[list[str]] = None,
    image_files: Optional[list[DownloadedImage]] = None,
    reply_markup=None,
) -> Optional[Message]:
    # Try to upload local files (works when Telegram cannot fetch product URLs).
    files = image_files if image_files is not None else await download_images(image_url=image_url, image_urls=image_urls)

    # Telegram does not support inline keyboard on media groups.
    if files and reply_markup is None and len(files) > 1:
        try:
            media = [InputMediaPhoto(media=files[0].as_input_file(), caption=trim_caption(text))]
            for f in files[1:POST_MAX_PHOTOS]:
                media.append(InputMediaPhoto(media=f.as_input_file()))
            messages = await bot.send_media_group(chat_id, media=media)
            return messages[0] if messages else None
        except Exception as e:
            logger.warning("send_media_group failed, fallback to single photo: %r", e)

    if files:
        try:
            return await bot.send_photo(
                chat_id,
                files[0].as_input_file(),
                caption=trim_caption(text),
                reply_markup=reply_markup,
            )
        except Exception as e:
            logger.warning("send_photo failed, fallback to text: %r", e)

    return await bot.send_message(chat_id, text, reply_markup=reply_markup, disable_web_page_preview=False)


async def send_preview(
    chat_id: int,
    post_text: str,
    platform: str,
    image_url: Optional[str] = None,
    image_urls: Optional[list[str]] = None,
    status_message: Optional[Message] = None,
    product: Optional[ProductData] = None,
    final_price: Optional[float] = None,
    short_desc: str = "",
) -> None:
    post_id = f"{chat_id}:{random.randint(100000, 999999)}"
    image_files = await download_images(image_url=image_url, image_urls=image_urls)

    if product:
        if not image_urls and not image_url:
            logger.warning("Preview has no image URL candidates: platform=%s title=%r url=%s", product.platform, product.title[:100], product.source_url)
        elif not image_files:
            logger.warning("Preview has image URLs but no downloaded files: platform=%s title=%r url=%s", product.platform, product.title[:100], product.source_url)

    draft = {
        "text": post_text,
        "platform": platform,
        "image_url": image_url,
        "image_urls": image_urls or [],
        "image_files": image_files,
        "product": product,
        "final_price": final_price,
        "short_desc": short_desc,
    }
    PENDING_POSTS[post_id] = draft
    markup = build_preview_markup(post_id, editable=product is not None)
    preview_text = build_preview_text(platform, post_text)
    if status_message:
        await status_message.edit_text(f"Preview prepared ({platform}).")
    sent_message = await send_post_message(
        chat_id,
        preview_text,
        image_url=image_url,
        image_urls=image_urls,
        image_files=image_files,
        reply_markup=markup,
    )
    if sent_message:
        draft["preview_chat_id"] = sent_message.chat.id
        draft["preview_message_id"] = sent_message.message_id
        draft["preview_has_caption"] = sent_message.caption is not None


def rebuild_draft_text(draft: dict[str, Any]) -> str:
    product = draft.get("product")
    final_price = draft.get("final_price")
    if not isinstance(product, ProductData) or final_price is None:
        return str(draft.get("text") or "")
    post_text = build_post_text(product, float(final_price), str(draft.get("short_desc") or ""))
    draft["text"] = post_text
    return post_text


async def update_preview_message(post_id: str, draft: dict[str, Any], fallback_chat_id: Optional[int] = None) -> None:
    chat_id = draft.get("preview_chat_id") or fallback_chat_id
    message_id = draft.get("preview_message_id")
    if not chat_id:
        return

    post_text = rebuild_draft_text(draft)
    platform = str(draft.get("platform") or "")
    preview_text = build_preview_text(platform, post_text)
    markup = build_preview_markup(post_id, editable=isinstance(draft.get("product"), ProductData))

    if message_id:
        try:
            if draft.get("preview_has_caption"):
                await bot.edit_message_caption(
                    chat_id=chat_id,
                    message_id=message_id,
                    caption=trim_caption(preview_text),
                    reply_markup=markup,
                )
            else:
                await bot.edit_message_text(
                    preview_text,
                    chat_id=chat_id,
                    message_id=message_id,
                    reply_markup=markup,
                    disable_web_page_preview=False,
                )
            return
        except TelegramBadRequest as e:
            logger.warning("Could not update preview message, sending a new preview: %s", e)

    sent_message = await send_post_message(
        int(chat_id),
        preview_text,
        image_url=draft.get("image_url"),
        image_urls=draft.get("image_urls"),
        image_files=draft.get("image_files"),
        reply_markup=markup,
    )
    if sent_message:
        draft["preview_chat_id"] = sent_message.chat.id
        draft["preview_message_id"] = sent_message.message_id
        draft["preview_has_caption"] = sent_message.caption is not None


async def mark_callback_message(callback: CallbackQuery, text: str) -> None:
    if not callback.message:
        return

    try:
        if callback.message.caption is not None:
            await callback.message.edit_caption(caption=text, reply_markup=None)
        else:
            await callback.message.edit_text(text, reply_markup=None)
    except TelegramBadRequest as e:
        logger.warning("Could not edit callback message: %s", e)
        await bot.send_message(callback.message.chat.id, text)


def cors_headers() -> dict[str, str]:
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
        "Access-Control-Allow-Private-Network": "true",
    }


async def ingest_options(_: web.Request) -> web.Response:
    return web.Response(status=204, headers=cors_headers())


async def ingest_handler(request: web.Request) -> web.Response:
    global LAST_ACTIVE_CHAT_ID

    headers = cors_headers()
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400, headers=headers)

    title = normalize_spaces(str(payload.get("title", "")))
    description = normalize_spaces(str(payload.get("description", "")))
    source_url = str(payload.get("url", "")).strip()
    platform = normalize_spaces(str(payload.get("platform", "browser"))) or "browser"
    image_url = str(payload.get("image_url", "")).strip() or None
    image_urls_payload = payload.get("image_urls") or []
    raw_image_urls = [str(x).strip() for x in image_urls_payload if str(x).strip()]
    if image_url:
        raw_image_urls.append(image_url)
    platform_name = platform.upper()
    image_urls = filter_product_image_urls(platform_name, raw_image_urls, source_url)
    log_image_filter_diagnostic("DOM ingest", platform_name, raw_image_urls, image_urls, source_url)
    image_url = image_urls[0] if image_urls else None
    price_digits = re.sub(r"\D", "", str(payload.get("price", "")))
    manual_price_digits = re.sub(r"\D", "", str(payload.get("final_price", "")))
    size = normalize_spaces(str(payload.get("size") or payload.get("final_size") or ""))
    if len(size) > 40:
        size = size[:40].strip()

    if not title:
        return web.json_response({"ok": False, "error": "title is required"}, status=400, headers=headers)
    if not price_digits:
        return web.json_response({"ok": False, "error": "price is required"}, status=400, headers=headers)
    if LAST_ACTIVE_CHAT_ID is None:
        return web.json_response({"ok": False, "error": "Open bot chat and send /start first"}, status=409, headers=headers)

    product = ProductData(
        title=title,
        description=description,
        source_price=float(int(price_digits)),
        source_url=source_url,
        platform=platform_name,
        image_url=image_url,
        image_urls=image_urls,
        size=size or None,
    )
    await enrich_wb_description(product)
    logger.info(
        "DOM ingest payload: platform=%s title=%r desc_len=%s images=%s first_image=%r",
        platform,
        title[:120],
        len(product.description),
        len(image_urls),
        (image_urls[0] if image_urls else image_url),
    )
    final_price = pick_final_price(product.source_price, manual_price_digits or None)
    short_desc = await prepare_short_description(product)
    post_text = build_post_text(product, final_price, short_desc)

    if AUTO_PUBLISH:
        await send_post_message(CHANNEL_ID, post_text, image_url=product.image_url, image_urls=product.image_urls)
        await bot.send_message(LAST_ACTIVE_CHAT_ID, "Posted to channel from browser DOM")
    else:
        await send_preview(
            LAST_ACTIVE_CHAT_ID,
            post_text,
            f"DOM {platform.upper()}",
            image_url=product.image_url,
            image_urls=product.image_urls,
            product=product,
            final_price=final_price,
            short_desc=short_desc,
        )

    return web.json_response({"ok": True}, headers=headers)


async def start_dom_ingest_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_post("/ingest", ingest_handler)
    app.router.add_options("/ingest", ingest_options)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, DOM_INGEST_HOST, DOM_INGEST_PORT)
    await site.start()
    logger.info("DOM ingest server started at http://%s:%s/ingest", DOM_INGEST_HOST, DOM_INGEST_PORT)
    return runner


fetcher = RobustFetcher()
extractor = ProductExtractor(fetcher)
tg_session = AiohttpSession(proxy=TELEGRAM_PROXY_URL or None)
bot = Bot(BOT_TOKEN, session=tg_session, default=DefaultBotProperties(parse_mode="HTML"))
dp = Dispatcher()


def main_menu_markup() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=START_BUTTON_TEXT)]],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Ссылка WB/Ozon или цена",
    )


async def send_start_message(message: Message) -> None:
    global LAST_ACTIVE_CHAT_ID
    LAST_ACTIVE_CHAT_ID = message.chat.id
    await message.answer(
        "Отправьте ссылку WB/Ozon и при желании цену.\n"
        "Пример:\n"
        "https://www.wildberries.ru/catalog/123456789/detail.aspx 2990\n\n"
        "Если цену не указать, бот возьмёт цену карточки / 2.",
        reply_markup=main_menu_markup(),
    )


@dp.message(CommandStart())
async def start_cmd(message: Message) -> None:
    await send_start_message(message)


@dp.message(Command("help"))
async def help_cmd(message: Message) -> None:
    global LAST_ACTIVE_CHAT_ID
    LAST_ACTIVE_CHAT_ID = message.chat.id
    await message.answer(
        "Поддерживаются WB и Ozon.\n"
        "Формат: <ссылка> <цена необязательно>.\n"
        "AUTO_PUBLISH=false => сначала предпросмотр, потом кнопка публикации.",
        reply_markup=main_menu_markup(),
    )


@dp.message(F.text == START_BUTTON_TEXT)
async def start_button_cmd(message: Message) -> None:
    await send_start_message(message)


async def handle_edit_input(message: Message, pending: dict[str, str], text: str) -> bool:
    post_id = pending.get("post_id", "")
    field = pending.get("field", "")
    draft = PENDING_POSTS.get(post_id)
    if not draft:
        EDIT_PENDING.pop(message.chat.id, None)
        await message.answer("Черновик уже не найден. Создайте предпросмотр заново.", reply_markup=main_menu_markup())
        return True

    product = draft.get("product")
    if not isinstance(product, ProductData):
        EDIT_PENDING.pop(message.chat.id, None)
        await message.answer("Этот черновик нельзя редактировать. Создайте предпросмотр заново.", reply_markup=main_menu_markup())
        return True

    lowered = normalize_spaces(text).lower()
    if lowered in {"отмена", "cancel"}:
        EDIT_PENDING.pop(message.chat.id, None)
        await message.answer("Редактирование отменено.", reply_markup=main_menu_markup())
        return True

    if field == "price":
        digits = re.sub(r"\D", "", text)
        if not digits:
            await message.answer("Введите цену цифрами, например: 599")
            return True
        draft["final_price"] = float(int(digits))

    elif field == "size":
        if lowered in {"-", "нет", "убрать", "очистить"}:
            product.size = None
        else:
            size = normalize_spaces(text)
            product.size = size[:40].strip() if len(size) > 40 else size

    elif field == "desc":
        if lowered in {"-", "нет", "убрать", "очистить"}:
            product.description = ""
            draft["short_desc"] = ""
        else:
            product.description = normalize_spaces(text)
            draft["short_desc"] = await prepare_short_description(product)

    else:
        EDIT_PENDING.pop(message.chat.id, None)
        await message.answer("Не понял, что редактировать. Нажмите кнопку в предпросмотре ещё раз.", reply_markup=main_menu_markup())
        return True

    rebuild_draft_text(draft)
    PENDING_POSTS[post_id] = draft
    EDIT_PENDING.pop(message.chat.id, None)
    await update_preview_message(post_id, draft, fallback_chat_id=message.chat.id)
    await message.answer("Готово, предпросмотр обновлён.", reply_markup=main_menu_markup())
    return True


@dp.message(F.text)
async def process_link_message(message: Message) -> None:
    global LAST_ACTIVE_CHAT_ID
    LAST_ACTIVE_CHAT_ID = message.chat.id
    text = (message.text or "").strip()
    if text.casefold() == START_BUTTON_TEXT.casefold():
        await send_start_message(message)
        return

    edit_pending = EDIT_PENDING.get(message.chat.id)
    if edit_pending and await handle_edit_input(message, edit_pending, text):
        return

    pending = MANUAL_PENDING.get(message.chat.id)
    if pending:
        title, description, digits = parse_manual_post_input(text)
        if not title:
            await message.answer(
                "Ручной режим: отправьте так: `Название | Описание | Цена`",
                parse_mode="Markdown",
                reply_markup=main_menu_markup(),
            )
            return

        product = ProductData(
            title=title,
            description=description or "",
            source_price=None,
            source_url=pending.get("url", ""),
            platform="MANUAL",
        )
        final_price = float(int(digits))
        short_desc = await prepare_short_description(product)
        post_text = build_post_text(product, final_price, short_desc)
        MANUAL_PENDING.pop(message.chat.id, None)

        if AUTO_PUBLISH:
            await send_post_message(CHANNEL_ID, post_text, image_url=product.image_url, image_urls=product.image_urls)
            await message.answer("Posted to channel (manual mode)")
            return

        await send_preview(
            message.chat.id,
            post_text,
            "MANUAL",
            image_url=product.image_url,
            image_urls=product.image_urls,
            product=product,
            final_price=final_price,
            short_desc=short_desc,
        )
        return

    url, manual_price_digits = parse_user_input(text)
    if not url:
        await message.answer("Ссылка не найдена. Отправьте WB/Ozon ссылку и цену, если нужно.", reply_markup=main_menu_markup())
        return

    status = await message.answer("Processing URL and collecting product data...")

    try:
        product = await extractor.extract(url)
        final_price = pick_final_price(product.source_price, manual_price_digits)
        short_desc = await prepare_short_description(product)
        post_text = build_post_text(product, final_price, short_desc)

        if AUTO_PUBLISH:
            await send_post_message(CHANNEL_ID, post_text, image_url=product.image_url, image_urls=product.image_urls)
            await status.edit_text("Posted to channel")
            return

        await send_preview(
            message.chat.id,
            post_text,
            product.platform,
            image_url=product.image_url,
            image_urls=product.image_urls,
            status_message=status,
            product=product,
            final_price=final_price,
            short_desc=short_desc,
        )
    except Exception as e:
        logger.exception("Failed to process link")
        MANUAL_PENDING[message.chat.id] = {"url": url}
        await status.edit_text(
            "Auto parsing failed for this link. Send manual data in one line:\n"
            "Title | Description | Price"
        )


@dp.callback_query(F.data.startswith("edit:"))
async def edit_draft_callback(callback: CallbackQuery) -> None:
    try:
        _, field, post_id = callback.data.split(":", 2)
    except ValueError:
        await callback.answer("Некорректная кнопка", show_alert=True)
        return

    draft = PENDING_POSTS.get(post_id)
    if not draft:
        await callback.answer("Черновик не найден", show_alert=True)
        return

    if not isinstance(draft.get("product"), ProductData):
        await callback.answer("Этот черновик нельзя редактировать", show_alert=True)
        return

    chat_id = callback.message.chat.id if callback.message else None
    if chat_id is None:
        await callback.answer("Не удалось определить чат", show_alert=True)
        return

    field_titles = {
        "price": "новую цену цифрами, например: 599",
        "size": "размер, например: 42 или 90 RU. Чтобы убрать размер, отправьте -",
        "desc": "новое описание. Чтобы убрать описание, отправьте -",
    }
    prompt = field_titles.get(field)
    if not prompt:
        await callback.answer("Неизвестное поле", show_alert=True)
        return

    EDIT_PENDING[chat_id] = {"post_id": post_id, "field": field}
    try:
        await callback.answer("Жду сообщение")
    except TelegramBadRequest:
        pass

    await bot.send_message(
        chat_id,
        f"Отправьте {prompt}\n\nДля отмены напишите: отмена",
        reply_markup=main_menu_markup(),
    )


@dp.callback_query(F.data.startswith("pub:"))
async def publish_callback(callback: CallbackQuery) -> None:
    post_id = callback.data.split(":", 1)[1]
    data = PENDING_POSTS.pop(post_id, None)
    if not data:
        try:
            await callback.answer("Draft not found", show_alert=True)
        except TelegramBadRequest:
            pass
        return

    try:
        await callback.answer("Publishing...")
    except TelegramBadRequest as e:
        logger.warning("Could not answer publish callback: %s", e)

    try:
        await send_post_message(
            CHANNEL_ID,
            data["text"],
            image_url=data.get("image_url"),
            image_urls=data.get("image_urls"),
            image_files=data.get("image_files"),
        )
    except TelegramForbiddenError:
        PENDING_POSTS[post_id] = data
        await mark_callback_message(
            callback,
            f"Не удалось опубликовать в {CHANNEL_ID}: добавьте бота администратором канала с правом публиковать сообщения.",
        )
        return

    await mark_callback_message(callback, "Posted to channel")


@dp.callback_query(F.data.startswith("cancel:"))
async def cancel_callback(callback: CallbackQuery) -> None:
    try:
        await callback.answer("Cancelled")
    except TelegramBadRequest as e:
        logger.warning("Could not answer cancel callback: %s", e)

    post_id = callback.data.split(":", 1)[1]
    PENDING_POSTS.pop(post_id, None)
    await mark_callback_message(callback, "Publishing cancelled")


async def main() -> None:
    logger.info(
        "Bot starting (data_proxy=%s, tg_proxy=%s, post_max_photos=%s)",
        safe_proxy_log(PROXY_URL),
        safe_proxy_log(TELEGRAM_PROXY_URL),
        POST_MAX_PHOTOS,
    )
    ingest_runner = await start_dom_ingest_server()
    try:
        await dp.start_polling(bot)
    finally:
        await ingest_runner.cleanup()
        await fetcher.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())



