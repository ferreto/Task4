"""AI browser agent that adds a Magento product to the cart and reaches checkout.

Usage:
    python magento_cart_agent.py --urls urls.txt

The script launches its own Playwright Chromium with CDP enabled, attaches
Browser-Use 1.0.6 to that same browser, and lets a DeepSeek-powered agent add a
product to the cart and reach the delivery address form. The custom tool
``verify_magento_cart`` reads ``mage-cache-storage`` from localStorage. The
script then independently re-reads the cart, takes a screenshot of the checkout
form, and writes a JSON report.

Environment:
    DEEPSEEK_API_KEY   required for the default DeepSeek model
    DEEPSEEK_MODEL     optional, default deepseek-flash
    MAGENTO_*          optional defaults for CLI flags

Run ``python magento_cart_agent.py --help`` for all options.
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import unquote, urlparse, urlsplit

from dotenv import load_dotenv
from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

from browser_use import Agent, Browser, Tools

CDP_HOST = "127.0.0.1"
DEFAULT_CDP_PORT = 9222
DEFAULT_MAX_STEPS = 60
DEFAULT_TIMEOUT = 300.0
DEFAULT_SCREENSHOT_DIR = "checkout_screenshots"
DEFAULT_OUTPUT = "results.json"
DEFAULT_LOCALE = "de-DE"
CHECKOUT_RE = re.compile(r"(checkout|onepage|kasse|cassa)", re.IGNORECASE)
CHECKOUT_CART_RE = re.compile(r"/checkout/cart(?:/|$)", re.IGNORECASE)
CLOUDFLARE_TITLE_RE = re.compile(r"just a moment|attention required", re.IGNORECASE)

CURRENT_URL: str | None = None
CDP_URL: str | None = None
MAIN_PW: Playwright | None = None

CHECKOUT_FORM_JS = """
(() => {
  const visible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const fields = Array.from(document.querySelectorAll('input, select, textarea')).filter(visible);
  const signatures = fields.map((el) => [
    el.name || '',
    el.id || '',
    el.getAttribute('autocomplete') || '',
    el.getAttribute('placeholder') || '',
    el.getAttribute('aria-label') || '',
    el.type || ''
  ].join(' ').toLowerCase());
  const has = (pattern) => signatures.some((value) => pattern.test(value));
  const street = has(/street|address|strasse|straße|adresse/);
  const postal = has(/postcode|postal|zip|plz|postleitzahl/);
  const city = has(/city|town|ort|stadt/);
  const country = has(/country|land/);
  const contact = has(/email|e-mail|phone|telefon|telephone/);
  const form = street && postal && (city || country || contact);
  const score = [street, postal, city, country, contact].filter(Boolean).length;
  return { form, score, fields: fields.length };
})()
"""

STEALTH_BASE_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
window.chrome = window.chrome || {runtime: {}};
"""

CART_JS = """
(() => {
  const raw = localStorage.getItem('mage-cache-storage');
  if (raw == null) return { found: false };
  const data = JSON.parse(raw);
  return { found: true, cart: (data && data.cart) ? data.cart : null };
})()
"""

PLATFORM_JS = """
(() => {
  const markers = [];
  const html = (document.documentElement ? document.documentElement.innerHTML : '') || '';
  const lower = html.toLowerCase();
  const generatorNode = document.querySelector('meta[name="generator"]');
  const generator = (generatorNode && generatorNode.content ? generatorNode.content : '').toLowerCase();
  const assets = Array.from(document.querySelectorAll('script[src], link[href]'))
    .map((el) => (el.getAttribute('src') || el.getAttribute('href') || ''))
    .join(' ')
    .toLowerCase();
  const has = (value) => lower.includes(value) || generator.includes(value) || assets.includes(value);
  const add = (marker) => { if (!markers.includes(marker)) markers.push(marker); };

  let magento = 0;
  try {
    if (localStorage.getItem('mage-cache-storage') != null) {
      magento += 100;
      add('localStorage:mage-cache-storage');
    }
  } catch (e) {}
  if (document.querySelector('[data-mage-init]')) { magento += 90; add('data-mage-init'); }
  if (window.checkoutConfig) { magento += 90; add('window.checkoutConfig'); }
  if (document.querySelector('script[src*="/mage/"], link[href*="/mage/"]')) { magento += 50; add('mage assets'); }
  if (has('/static/version')) { magento += 20; add('/static/version'); }
  if (has('magento_')) { magento += 10; add('magento_'); }
  if (generator.includes('magento')) { magento += 30; add('generator:magento'); }

  let shopify = 0;
  try { if (window.Shopify) { shopify += 80; add('window.Shopify'); } } catch (e) {}
  try {
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      if (key && key.indexOf('shopify') === 0) { shopify += 40; add('localStorage:shopify'); break; }
    }
  } catch (e) {}
  if (has('cdn.shopify.com')) { shopify += 30; add('cdn.shopify.com'); }
  if (document.querySelector('.shopify-section, [data-shopify]')) { shopify += 20; add('shopify DOM'); }
  if (generator.includes('shopify')) { shopify += 30; add('generator:shopify'); }
  if (has('powered by shopify')) { shopify += 10; add('powered by shopify'); }
  if (has('/cart.js')) { shopify += 5; add('/cart.js'); }

  let woocommerce = 0;
  if (generator.includes('woocommerce')) { woocommerce += 40; add('generator:woocommerce'); }
  if (document.querySelector('script[src*="/wp-content/plugins/woocommerce/"], link[href*="/wp-content/plugins/woocommerce/"]')) {
    woocommerce += 40;
    add('woocommerce assets');
  }
  if (document.body && document.body.classList.contains('woocommerce')) { woocommerce += 20; add('body.woocommerce'); }
  if (has('/wp-json/wc/')) { woocommerce += 10; add('/wp-json/wc/'); }

  let shopware = 0;
  try { if (window.shopware) { shopware += 50; add('window.shopware'); } } catch (e) {}
  if (generator.includes('shopware')) { shopware += 40; add('generator:shopware'); }
  if (has('/bundles/storefront/')) { shopware += 20; add('/bundles/storefront/'); }

  let jtl = 0;
  if (has('jtl_token')) { jtl += 40; add('jtl_token'); }
  if (has('jtlshop')) { jtl += 40; add('jtlshop'); }
  if (document.querySelector('input[name*="jtl"], form[action*="jtl"], script[src*="jtl"]')) { jtl += 20; add('jtl DOM'); }

  if (has('/wp-content/') || has('/wp-json/')) { add('wordpress assets'); }
  if (has('shopware')) { add('shopware text'); }
  if (has('jtl-')) { add('jtl- text'); }

  const scores = { magento, shopify, woocommerce, shopware, jtl };
  let platform = 'unknown';
  let best = 0;
  for (const [name, score] of Object.entries(scores)) {
    if (score > best) { platform = name; best = score; }
  }
  if (best < 20) platform = 'unknown';
  return { platform, markers, scores };
})()
"""

CLOUDFLARE_JS = """
(() => {
  const title = document.title || '';
  const html = (document.documentElement ? document.documentElement.innerHTML : '') || '';
  const markers = [];
  let challenge = false;
  if (/just a moment|attention required/i.test(title)) {
    markers.push('title:' + title);
    challenge = true;
  }
  if (document.querySelector('#challenge-form, #challenge-running, #cf-challenge-running, .cf-browser-verification, #cf-please-wait')) {
    markers.push('challenge element');
    challenge = true;
  }
  if (/verify you are human|checking your browser|ddos protection by cloudflare|enable javascript and cookies to continue/i.test(html)) {
    markers.push('challenge text');
    challenge = true;
  }
  let status = null;
  try {
    const nav = performance.getEntriesByType('navigation')[0];
    if (nav && nav.responseStatus) status = nav.responseStatus;
  } catch (e) {}
  if (status === 403) {
    markers.push('http 403');
  }
  return { challenge, markers, title, status };
})()
"""

tools = Tools()


def normalize_url(url: str) -> str:
    return url if "://" in url else "https://" + url


def load_urls(path: str) -> list[str]:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    urls: list[str] = []
    for line in lines:
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        urls.append(normalize_url(value))
    return urls


def host_and_port(url: str | None) -> tuple[str, int | None] | None:
    if not url:
        return None
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().strip(".")
        port = parts.port
    except ValueError:
        return None
    if not host:
        return None
    if port in (80, 443):
        port = None
    return host, port


def host_matches(page_url: str | None, current_url: str | None) -> bool:
    page = host_and_port(page_url)
    current = host_and_port(current_url)
    if page is None or current is None:
        return False
    page_host, page_port = page
    current_host, current_port = current
    if page_port != current_port:
        return False
    if page_host == current_host:
        return True
    if page_host == "www." + current_host or current_host == "www." + page_host:
        return True
    if "." in page_host and "." in current_host:
        if page_host.endswith("." + current_host) or current_host.endswith("." + page_host):
            return True
    return False


def parse_proxy(proxy: str | None) -> dict[str, str] | None:
    if not proxy:
        return None
    parts = urlsplit(proxy)
    if not parts.scheme or not parts.hostname:
        raise SystemExit("--proxy must look like scheme://[user:pass@]host[:port]")
    server = f"{parts.scheme}://{parts.hostname}"
    if parts.port:
        server += f":{parts.port}"
    config = {"server": server}
    if parts.username:
        config["username"] = unquote(parts.username)
    if parts.password:
        config["password"] = unquote(parts.password)
    return config


def parse_viewport(value: str | None) -> dict[str, int]:
    if not value:
        return {"width": 1440, "height": 900}
    match = re.fullmatch(r"\s*(\d+)\s*[xX]\s*(\d+)\s*", value)
    if not match:
        raise SystemExit("--viewport must look like 1440x900")
    width, height = int(match.group(1)), int(match.group(2))
    if width <= 0 or height <= 0:
        raise SystemExit("--viewport dimensions must be positive")
    return {"width": width, "height": height}


def load_stealth_js(value: str) -> str:
    try:
        path = Path(value)
        if path.is_file():
            return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        pass
    if "\n" not in value and value.lower().endswith((".js", ".txt")):
        raise SystemExit(f"--stealth-js file not found: {value}")
    return value


def parse_locale(value: str | None) -> str:
    locale = (value or DEFAULT_LOCALE).strip().replace("_", "-")
    if not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*", locale):
        raise SystemExit("--locale must look like de-DE or en-US")
    parts = locale.split("-")
    normalized = [parts[0].lower()]
    for part in parts[1:]:
        normalized.append(part.upper() if len(part) == 2 else part)
    return "-".join(normalized)


def build_stealth_js(locale: str, extra: str | None = None) -> str:
    base = locale.split("-", 1)[0]
    languages = list(dict.fromkeys([locale, base, "en-US", "en"]))
    script = (
        "Object.defineProperty(navigator, 'languages', "
        f"{{get: () => {json.dumps(languages)}}});\n"
        + STEALTH_BASE_JS
    )
    if extra:
        script += "\n" + extra
    return script


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    return int(value) if value else default


def env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    return float(value) if value else default


def pre_parse_env_file(argv: list[str]) -> str:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--env-file", default=os.getenv("MAGENTO_ENV_FILE", ".env"))
    known, _ = parser.parse_known_args(argv)
    return known.env_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="AI browser agent: add a Magento product to the cart and capture the checkout form."
    )
    parser.add_argument("--urls", default=os.getenv("MAGENTO_URLS", "urls.txt"), help="file with one URL per line")
    parser.add_argument(
        "--llm",
        choices=("auto", "deepseek", "openai", "anthropic", "google"),
        default=os.getenv("MAGENTO_LLM", "auto"),
        help="LLM provider (auto prefers DeepSeek when DEEPSEEK_API_KEY is set)",
    )
    parser.add_argument("--model", default=os.getenv("MAGENTO_MODEL"), help="model name for the provider")
    parser.add_argument("--api-key", default=os.getenv("MAGENTO_API_KEY"), help="API key (prefer environment variables)")
    parser.add_argument("--cdp-port", type=int, default=env_int("MAGENTO_CDP_PORT", DEFAULT_CDP_PORT))
    parser.add_argument("--profile-dir", default=os.getenv("MAGENTO_PROFILE_DIR"), help="persistent Chromium profile dir")
    parser.add_argument("--channel", choices=("chrome", "msedge"), default=os.getenv("MAGENTO_CHANNEL") or None)
    parser.add_argument("--executable-path", default=os.getenv("MAGENTO_EXECUTABLE_PATH"))
    parser.add_argument("--headless", action="store_true", default=env_bool("MAGENTO_HEADLESS", False))
    parser.add_argument("--proxy", default=os.getenv("MAGENTO_PROXY"), help="scheme://[user:pass@]host[:port]")
    parser.add_argument("--user-agent", default=os.getenv("MAGENTO_USER_AGENT"))
    parser.add_argument(
        "--viewport",
        default=os.getenv("MAGENTO_VIEWPORT"),
        help="window size WIDTHxHEIGHT (default 1440x900)",
    )
    parser.add_argument("--cookies", default=os.getenv("MAGENTO_COOKIES"), help="JSON file with cookies")
    parser.add_argument(
        "--stealth-js",
        default=os.getenv("MAGENTO_STEALTH_JS"),
        help="path to a JS file or raw JS injected into every page",
    )
    parser.add_argument(
        "--locale",
        default=os.getenv("MAGENTO_LOCALE", DEFAULT_LOCALE),
        help="browser locale, e.g. de-DE or en-US (default: de-DE)",
    )
    parser.add_argument("--max-steps", type=int, default=env_int("MAGENTO_MAX_STEPS", DEFAULT_MAX_STEPS))
    parser.add_argument("--timeout", type=float, default=env_float("MAGENTO_TIMEOUT", DEFAULT_TIMEOUT))
    parser.add_argument("--stop-on-success", action="store_true", default=env_bool("MAGENTO_STOP_ON_SUCCESS", False))
    parser.add_argument(
        "--screenshot-dir", default=os.getenv("MAGENTO_SCREENSHOT_DIR", DEFAULT_SCREENSHOT_DIR)
    )
    parser.add_argument("--output", default=os.getenv("MAGENTO_OUTPUT", DEFAULT_OUTPUT))
    parser.add_argument("--env-file", default=os.getenv("MAGENTO_ENV_FILE", ".env"))
    return parser


PROVIDER_ENV = {
    "deepseek": "DEEPSEEK_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "google": "GOOGLE_API_KEY",
}
PROVIDER_PREFIX = {
    "deepseek": "deepseek",
    "openai": "openai",
    "anthropic": "anthropic",
    "google": "google-gla",
}


def resolve_llm(args: argparse.Namespace) -> str:
    provider = args.llm
    if provider == "auto":
        if args.api_key or os.getenv("DEEPSEEK_API_KEY"):
            provider = "deepseek"
        elif os.getenv("OPENAI_API_KEY"):
            provider = "openai"
        elif os.getenv("ANTHROPIC_API_KEY"):
            provider = "anthropic"
        elif os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY"):
            provider = "google"
        else:
            raise SystemExit(
                "No API key found. Set DEEPSEEK_API_KEY (or pass --llm/--api-key/--model)."
            )

    if args.api_key:
        os.environ[PROVIDER_ENV[provider]] = args.api_key
        if provider == "google":
            os.environ["GEMINI_API_KEY"] = args.api_key

    model = args.model
    if provider == "deepseek" and not model:
        model = os.getenv("DEEPSEEK_MODEL") or "deepseek-flash"
    if not model:
        raise SystemExit(f"--model is required for --llm {provider}")

    if ":" in model:
        return model
    return f"{PROVIDER_PREFIX[provider]}:{model}"


def normalize_cart(raw: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "in_cart": False,
        "summary_count": 0,
        "items_count": 0,
        "subtotal": None,
        "skus": [],
        "found": False,
    }
    if not isinstance(raw, dict) or not raw.get("found"):
        return result
    result["found"] = True
    cart = raw.get("cart")
    if not isinstance(cart, dict):
        return result

    def as_int(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    items = cart.get("items")
    if isinstance(items, dict):
        items = list(items.values())
    elif not isinstance(items, list):
        items = []
    summary_count = as_int(cart.get("summary_count"))
    items_count = as_int(cart.get("items_count")) if cart.get("items_count") is not None else len(items)
    subtotal = cart.get("subtotalAmount")
    if isinstance(subtotal, dict):
        subtotal = subtotal.get("value")
    skus: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        sku = item.get("sku") or item.get("product_sku") or item.get("id")
        if sku not in (None, ""):
            skus.append(str(sku))

    result.update(
        {
            "in_cart": summary_count > 0 or bool(items) or items_count > 0,
            "summary_count": summary_count,
            "items_count": items_count,
            "subtotal": subtotal,
            "skus": skus,
        }
    )
    return result


def analyze_cloudflare(
    page_values: list[Any],
    cookies: list[dict[str, Any]],
    nav_status: int | None = None,
    nav_server: str | None = None,
) -> dict[str, Any]:
    markers: list[str] = []
    strong = False
    for value in page_values:
        if not isinstance(value, dict):
            continue
        markers.extend(str(marker) for marker in (value.get("markers") or []))
        if value.get("challenge"):
            strong = True
        if value.get("status") == 403:
            markers.append("http 403")
        title = value.get("title")
        if title and CLOUDFLARE_TITLE_RE.search(str(title)):
            strong = True
            markers.append(f"title={title}")

    if nav_status == 403:
        markers.append("navigation status 403")
        if nav_server and "cloudflare" in str(nav_server).lower():
            strong = True
            markers.append(f"server={nav_server}")

    names = {str(cookie.get("name", "")).lower() for cookie in cookies if isinstance(cookie, dict)}
    if "__cf_bm" in names:
        markers.append("cookie=__cf_bm")
    if "cf_clearance" in names:
        markers.append("cookie=cf_clearance")
    if "__cfruid" in names:
        markers.append("cookie=__cfruid")
    if "cf_chl_opt" in names:
        markers.append("cookie=cf_chl_opt")

    unique = sorted(set(markers))
    generic = {"http 403", "navigation status 403"}
    evidence = [marker for marker in unique if marker not in generic]
    return {
        "cloudflare": bool(evidence) or strong,
        "blocked": strong,
        "strong": strong,
        "markers": unique,
    }


def combine_platform(page_values: list[Any]) -> tuple[str, list[str], int]:
    scores: dict[str, int] = {}
    markers: list[str] = []
    for value in page_values:
        if not isinstance(value, dict):
            continue
        platform = str(value.get("platform") or "unknown").lower()
        if platform != "unknown":
            raw_scores = value.get("scores")
            score = 0
            if isinstance(raw_scores, dict):
                try:
                    score = int(raw_scores.get(platform) or 0)
                except (TypeError, ValueError):
                    score = 0
            scores[platform] = scores.get(platform, 0) + max(score, 1)
        markers.extend(str(marker) for marker in (value.get("markers") or []))
    if not scores:
        return "unknown", sorted(set(markers)), 0
    platform = max(scores, key=scores.get)
    return platform, sorted(set(markers)), min(100, scores[platform])


async def wait_for_cdp(port: int, timeout: float = 30.0) -> None:
    def check() -> bool:
        try:
            with urllib.request.urlopen(f"http://{CDP_HOST}:{port}/json/version", timeout=2) as response:
                return response.status == 200
        except Exception:
            return False

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await asyncio.to_thread(check):
            return
        await asyncio.sleep(0.25)
    raise RuntimeError(f"CDP endpoint on port {port} did not become ready")


async def launch_context(pw: Playwright, args: argparse.Namespace) -> tuple[BrowserContext, str | None]:
    if args.channel and args.executable_path:
        raise SystemExit("Use either --channel or --executable-path, not both")

    proxy = parse_proxy(args.proxy)
    viewport = parse_viewport(args.viewport)
    locale = parse_locale(args.locale)
    extra_stealth = load_stealth_js(args.stealth_js) if args.stealth_js else None
    stealth = build_stealth_js(locale, extra_stealth)
    cookies: list[dict[str, Any]] | None = None
    if args.cookies:
        cookies = json.loads(Path(args.cookies).read_text(encoding="utf-8"))
        if isinstance(cookies, dict):
            cookies = cookies.get("cookies", [])
        if not isinstance(cookies, list):
            raise SystemExit("--cookies must point to a JSON array of cookies")

    temp_dir: str | None = None
    user_data_dir = args.profile_dir
    if not user_data_dir:
        temp_dir = tempfile.mkdtemp(prefix="magento-agent-")
        user_data_dir = temp_dir

    launch_args = [
        f"--remote-debugging-port={args.cdp_port}",
        "--remote-allow-origins=*",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    options: dict[str, Any] = {
        "headless": args.headless,
        "args": launch_args,
        "viewport": viewport,
        "locale": locale,
    }
    if proxy:
        options["proxy"] = proxy
    if args.user_agent:
        options["user_agent"] = args.user_agent
    if args.channel:
        options["channel"] = args.channel
    if args.executable_path:
        options["executable_path"] = args.executable_path

    context: BrowserContext | None = None
    try:
        context = await pw.chromium.launch_persistent_context(user_data_dir, **options)
        await context.add_init_script(stealth)
        if cookies:
            await context.add_cookies(cookies)
        return context, temp_dir
    except BaseException:
        if context is not None:
            try:
                await context.close()
            except Exception:
                pass
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise


async def open_url(context: BrowserContext, url: str) -> tuple[Page, Any, str | None]:
    page = await context.new_page()
    await page.bring_to_front()
    response = None
    nav_error = None
    try:
        response = await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(1500)
    except Exception as exc:
        nav_error = f"{type(exc).__name__}: {exc}"
    return page, response, nav_error


async def close_other_pages(context: BrowserContext, keep: Page | None = None) -> None:
    for page in list(context.pages):
        if page is keep:
            continue
        try:
            await page.close()
        except Exception:
            pass


async def with_cdp_pages(
    pw: Playwright, callback: Callable[[Any, list[Page]], Awaitable[Any]]
) -> Any:
    if not CDP_URL:
        raise RuntimeError("CDP URL is not set")
    browser = await pw.chromium.connect_over_cdp(CDP_URL)
    try:
        pages: list[Page] = []
        for context in browser.contexts:
            pages.extend(context.pages)
        return await callback(browser, pages)
    finally:
        await browser.close()


async def read_cart_via_cdp(pw: Playwright) -> dict[str, Any]:
    async def read(browser: Any, pages: list[Page]) -> dict[str, Any]:
        values: list[dict[str, Any]] = []
        for page in pages:
            if not host_matches(page.url, CURRENT_URL):
                continue
            try:
                raw = await page.evaluate(CART_JS)
            except Exception:
                continue
            normalized = normalize_cart(raw)
            normalized["url"] = page.url
            values.append(normalized)
        if not values:
            return {
                "in_cart": False,
                "summary_count": 0,
                "items_count": 0,
                "subtotal": None,
                "skus": [],
                "found": False,
                "url": None,
            }
        return max(values, key=lambda item: (1 if item["in_cart"] else 0, item.get("summary_count") or 0))

    return await with_cdp_pages(pw, read)


async def detect_cloudflare_via_cdp(pw: Playwright) -> dict[str, Any]:
    async def detect(browser: Any, pages: list[Page]) -> dict[str, Any]:
        values: list[Any] = []
        cookies: list[dict[str, Any]] = []
        for context in browser.contexts:
            try:
                cookies.extend(await context.cookies([CURRENT_URL] if CURRENT_URL else None))
            except Exception:
                pass
        for page in pages:
            if not host_matches(page.url, CURRENT_URL):
                continue
            try:
                values.append(await page.evaluate(CLOUDFLARE_JS))
            except Exception:
                continue
        return analyze_cloudflare(values, cookies)

    return await with_cdp_pages(pw, detect)


async def detect_platform_via_cdp(pw: Playwright) -> tuple[str, list[str], int]:
    async def detect(browser: Any, pages: list[Page]) -> tuple[str, list[str], int]:
        values: list[Any] = []
        for page in pages:
            if not host_matches(page.url, CURRENT_URL):
                continue
            try:
                values.append(await page.evaluate(PLATFORM_JS))
            except Exception:
                continue
        return combine_platform(values)

    return await with_cdp_pages(pw, detect)


async def capture_checkout_screenshot(
    pw: Playwright, url: str, index: int, screenshot_dir: str
) -> dict[str, Any] | None:
    async def capture(browser: Any, pages: list[Page]) -> dict[str, Any] | None:
        candidates: list[tuple[int, Page, dict[str, Any]]] = []
        for page in pages:
            if not page.url or page.url.startswith(("about:", "chrome://")):
                continue
            if not host_matches(page.url, url):
                continue
            path_only = urlparse(page.url).path or ""
            if CHECKOUT_CART_RE.search(path_only):
                continue
            if not CHECKOUT_RE.search(page.url):
                continue
            try:
                info = await page.evaluate(CHECKOUT_FORM_JS)
            except Exception:
                continue
            if not isinstance(info, dict) or not info.get("form"):
                continue
            score = int(info.get("score") or 0)
            if re.search(r"shipping|delivery|address", page.url, re.IGNORECASE):
                score += 2
            candidates.append((score, page, info))
        if not candidates:
            return None
        _, page, info = max(candidates, key=lambda item: item[0])
        try:
            info = await page.evaluate(CHECKOUT_FORM_JS)
        except Exception:
            return None
        if not isinstance(info, dict) or not info.get("form"):
            return None
        host = urlparse(url).hostname or "site"
        safe_host = re.sub(r"[^A-Za-z0-9._-]+", "_", host)
        path = Path(screenshot_dir) / f"{index:02d}_{safe_host}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            await page.screenshot(path=str(path), full_page=True)
        except Exception:
            try:
                await page.screenshot(path=str(path))
            except Exception:
                return None
        return {
            "path": str(path),
            "url": page.url,
            "form_verified": True,
            "fields": int(info.get("fields") or 0),
            "score": int(info.get("score") or 0),
        }

    return await with_cdp_pages(pw, capture)


def build_task(url: str) -> str:
    return f"""You are an autonomous shopping agent operating a real Chromium browser.

SHOP URL: {url}
The shop is already open in the current tab. Work only on this shop. If the current tab is blank, navigate to the URL. If the current tab shows a different shop or an old checkout page, call list_tabs() and switch to the tab whose URL matches SHOP URL, or open a new tab with SHOP URL, before doing anything else.
Use browser interactions, page JavaScript and the verify_magento_cart tool only. Do not install packages, write files, run shell commands, or use checkpoint().

Follow these steps exactly:

1. DETECT & INSPECT
- First determine the shop platform: Magento, Shopify, WooCommerce, Shopware, JTL, or another.
- Check whether Cloudflare is protecting the site ("Just a moment...", CAPTCHA interstitial, "Attention Required", __cf_bm cookie, HTTP 403).
- Then determine what kind of page you landed on: homepage, category grid, product page, search/CMS/cart/error page. Look at the page; do not assume.
- If Cloudflare blocks you, report "blocked by Cloudflare" and finish immediately. Do not retry endlessly.

2. DISMISS OVERLAYS
- Dismiss cookie banners, consent managers (Usercentrics, CookieFirst, eRecht24), newsletter popups, age/region gates, chat widgets.
- Prefer "Accept all", "Alle akzeptieren", "Alles akzeptieren"; any dismissal method is fine.
- Re-check after every navigation. A hard CAPTCHA or login wall is a blocker: report it and finish.

3. ADD A PRODUCT TO THE CART
- From a product page, click "Add to Cart" (or the local equivalent).
- From a listing or homepage, open a product first.
- Select any required options (size, color, etc.) before adding.
- Do not fill checkout forms and do not place an order.

4. VERIFY THE CART
- Call the tool verify_magento_cart as a tool/function call, NOT as Python code. Never write verify_magento_cart() in Python.
- Only finish successfully after it returns "in_cart": true.
- If the shop is not Magento, verify_magento_cart will legitimately return "in_cart": false because there is no mage-cache-storage. In that case, report the detected platform and finish; do not fabricate a Magento cart.

5. GO TO CHECKOUT
- Open the cart and click "Proceed to Checkout" / "Zur Kasse" / "Checkout" / "Kasse".
- Reach the step that shows the delivery/shipping address form (email, name, street, ZIP, city, country, phone).
- DO NOT fill the form. Scroll it into view. Leave the browser on that page, then finish.

When you finish, state in your final answer: the detected platform, whether Cloudflare blocked you, what product you added, whether verify_magento_cart returned in_cart true, and whether you reached the delivery address form.
"""


@tools.action(
    "Verify the Magento shopping cart. Reads the 'mage-cache-storage' key from the "
    "page's localStorage and reports whether an item is actually in the cart. Call this "
    "after clicking 'Add to Cart' to confirm the item landed in the cart. Returns JSON "
    "with 'in_cart', 'summary_count', 'items_count', 'subtotal' and 'skus'."
)
async def verify_magento_cart() -> str:
    if not CDP_URL or not CURRENT_URL:
        return json.dumps(
            {
                "in_cart": False,
                "summary_count": 0,
                "items_count": 0,
                "subtotal": None,
                "skus": [],
                "found": False,
                "error": "No active shop URL",
            }
        )
    try:
        if MAIN_PW is not None:
            data = await read_cart_via_cdp(MAIN_PW)
        else:
            async with async_playwright() as pw:
                data = await read_cart_via_cdp(pw)
    except Exception as exc:
        data = {
            "in_cart": False,
            "summary_count": 0,
            "items_count": 0,
            "subtotal": None,
            "skus": [],
            "found": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
    return json.dumps(data, ensure_ascii=False)


def platform_from_text(text: str | None) -> str:
    if not text:
        return "unknown"
    lowered = text.lower()
    for name in ("shopify", "woocommerce", "shopware", "jtl", "magento"):
        pattern = (
            r"(?:detected[_ ]?platform|platform[_ ]?detected|shop platform|platform)"
            r"(?:\s+(?:is|was|detected))?"
            r"\s*[\"']?\s*(?:[:=\-]\s*)?[\"'*`\s]*"
            + re.escape(name)
            + r"\b"
        )
        if re.search(pattern, lowered):
            return name
    return "unknown"


def cloudflare_from_text(text: str | None) -> bool:
    if not text:
        return False
    lowered = text.lower()
    if re.search(r'cloudflare[_\s-]*blocked["\']?\s*[:=]\s*false', lowered):
        return False
    negative_patterns = (
        r"\b(?:not|never)\s+(?:blocked|challenged)\s+by\s+cloudflare\b",
        r"\bcloudflare\s+(?:did|does|is)\s+not\s+(?:block|challenge|protect)\b",
        r"\b(?:no|without)\s+cloudflare\s+(?:block|challenge|protection)\b",
    )
    if any(re.search(pattern, lowered) for pattern in negative_patterns):
        return False
    return bool(
        re.search(
            r"blocked by cloudflare|cloudflare[_\s-]*blocked[\"']?\s*[:=]\s*true|cloudflare challenge|challenge.{0,40}cloudflare",
            lowered,
        )
    )


async def run(args: argparse.Namespace) -> int:
    global CURRENT_URL, CDP_URL, MAIN_PW

    urls = load_urls(args.urls)
    if not urls:
        raise SystemExit(f"No URLs found in {args.urls}")

    llm = resolve_llm(args)
    cdp_url = f"http://{CDP_HOST}:{args.cdp_port}"
    CDP_URL = cdp_url

    results: list[dict[str, Any]] = []
    pw = await async_playwright().start()
    MAIN_PW = pw
    context: BrowserContext | None = None
    temp_dir: str | None = None
    agent_browser: Browser | None = None

    try:
        context, temp_dir = await launch_context(pw, args)
        await wait_for_cdp(args.cdp_port)
        print(f"Browser ready at {cdp_url} (profile: {'temporary' if temp_dir else args.profile_dir})")
        print(f"LLM: {llm}")

        for index, url in enumerate(urls, start=1):
            CURRENT_URL = url
            print(f"\n[{index}/{len(urls)}] {url}")
            record: dict[str, Any] = {
                "url": url,
                "platform": "unknown",
                "platform_confidence": 0,
                "cloudflare": False,
                "cloudflare_blocked": False,
                "status": "error",
                "agent_success": None,
                "error": None,
                "final_result": None,
                "cart": None,
                "screenshot": None,
                "checkout_form_verified": False,
                "checkout_url": None,
            }

            page, nav_response, nav_error = await open_url(context, url)
            await close_other_pages(context, keep=page)
            if nav_error:
                record["navigation_error"] = nav_error
                record["error"] = nav_error

            try:
                cf_value = await page.evaluate(CLOUDFLARE_JS)
            except Exception:
                cf_value = {}
            try:
                platform_value = await page.evaluate(PLATFORM_JS)
            except Exception:
                platform_value = {}
            try:
                cookies = await context.cookies([url])
            except Exception:
                cookies = []
            nav_status = nav_response.status if nav_response is not None else None
            nav_server = nav_response.headers.get("server") if nav_response is not None else None
            pre_cf = analyze_cloudflare([cf_value], cookies, nav_status, nav_server)
            pre_platform, pre_markers, pre_confidence = combine_platform([platform_value])
            record["platform"] = pre_platform
            record["platform_confidence"] = pre_confidence
            record["cloudflare"] = pre_cf["cloudflare"]
            record["cloudflare_blocked"] = pre_cf["blocked"]
            record["cloudflare_markers"] = pre_cf["markers"]

            if pre_cf["blocked"]:
                await page.wait_for_timeout(5000)
                try:
                    cf_value = await page.evaluate(CLOUDFLARE_JS)
                except Exception:
                    cf_value = {}
                try:
                    cookies = await context.cookies([url])
                except Exception:
                    cookies = []
                pre_cf = analyze_cloudflare([cf_value], cookies, nav_status, nav_server)

            if pre_cf["blocked"]:
                try:
                    cart = await read_cart_via_cdp(pw)
                except Exception:
                    cart = None
                record.update(
                    {
                        "cloudflare": True,
                        "cloudflare_blocked": True,
                        "cloudflare_markers": pre_cf["markers"],
                        "status": "blocked",
                        "final_result": "Skipped: Cloudflare challenge detected",
                        "cart": cart,
                    }
                )
                results.append(record)
                print(f"  blocked by Cloudflare: {', '.join(pre_cf['markers']) or 'challenge'}")
                continue

            agent = None
            try:
                agent_browser = Browser(cdp_url=cdp_url, keep_alive=True)
                agent = Agent(task=build_task(url), llm=llm, browser=agent_browser, tools=tools)
                agent_result = await agent.run(max_steps=args.max_steps, timeout=args.timeout)
                record["agent_status"] = str(agent_result.status)
                record["agent_success"] = agent_result.success
                record["final_result"] = agent_result.final_result()
                error = agent_result.error
                record["error"] = str(error) if error else record.get("error")
            except Exception as exc:
                record["agent_status"] = "exception"
                record["error"] = f"{type(exc).__name__}: {exc}"
                print(f"  agent error: {record['error']}")
            finally:
                if agent is not None:
                    try:
                        await agent.close()
                    except Exception:
                        pass
                if agent_browser is not None:
                    try:
                        await agent_browser.stop()
                    except Exception:
                        pass
                    agent_browser = None

            try:
                cart = await read_cart_via_cdp(pw)
            except Exception as exc:
                cart = {
                    "in_cart": False,
                    "summary_count": 0,
                    "items_count": 0,
                    "subtotal": None,
                    "skus": [],
                    "found": False,
                    "url": None,
                }
                record["error"] = record.get("error") or f"cart read: {type(exc).__name__}: {exc}"
            try:
                post_cf = await detect_cloudflare_via_cdp(pw)
            except Exception:
                post_cf = {"cloudflare": False, "blocked": False, "strong": False, "markers": []}
            try:
                post_platform, post_markers, post_confidence = await detect_platform_via_cdp(pw)
            except Exception:
                post_platform, post_markers, post_confidence = "unknown", [], 0

            if post_platform != "unknown":
                platform = post_platform
                platform_confidence = post_confidence
            else:
                platform = pre_platform
                platform_confidence = pre_confidence
            if platform == "unknown":
                platform = platform_from_text(record.get("final_result"))
                if platform != "unknown":
                    platform_confidence = 20
            if cart.get("in_cart"):
                platform = "magento"
                platform_confidence = max(platform_confidence, 100)
            cf_blocked_from_agent = cloudflare_from_text(record.get("final_result"))
            cloudflare = bool(pre_cf["cloudflare"] or post_cf["cloudflare"] or cf_blocked_from_agent)
            cloudflare_blocked = bool(
                pre_cf.get("blocked") or post_cf.get("blocked") or cf_blocked_from_agent
            )
            markers = sorted(set(pre_cf["markers"]) | set(post_cf["markers"]))

            record["platform"] = platform
            record["platform_confidence"] = platform_confidence
            record["platform_markers"] = sorted(set(pre_markers) | set(post_markers))
            record["cloudflare"] = cloudflare
            record["cloudflare_blocked"] = cloudflare_blocked
            record["cloudflare_markers"] = markers
            record["cart"] = cart

            screenshot_info = None
            if cart.get("in_cart"):
                try:
                    screenshot_info = await capture_checkout_screenshot(pw, url, index, args.screenshot_dir)
                except Exception:
                    screenshot_info = None
            record["screenshot"] = screenshot_info.get("path") if screenshot_info else None
            record["checkout_form_verified"] = bool(screenshot_info and screenshot_info.get("form_verified"))
            record["checkout_url"] = screenshot_info.get("url") if screenshot_info else None
            record["checkout_fields"] = screenshot_info.get("fields") if screenshot_info else None

            agent_failed = bool(
                record.get("error")
                or record.get("navigation_error")
                or record.get("agent_status") in {"error", "timeout", "max_steps", "exception"}
                or record.get("agent_success") is False
            )
            if cart.get("in_cart") and record["checkout_form_verified"] and record["screenshot"]:
                status = "success"
            elif cart.get("in_cart"):
                status = "cart_verified_no_checkout"
            elif cloudflare_blocked:
                status = "blocked"
            elif platform not in {"unknown", "magento"} and platform_confidence >= 20:
                status = "platform_mismatch"
            elif agent_failed:
                status = "error"
            else:
                status = "no_cart"

            record["status"] = status
            results.append(record)

            cart_info = cart.get("summary_count", 0) if isinstance(cart, dict) else 0
            print(
                f"  platform={platform} confidence={platform_confidence} "
                f"cloudflare={cloudflare} blocked={cloudflare_blocked} status={status} "
                f"summary_count={cart_info} screenshot={record['screenshot']}"
            )

            if args.stop_on_success and cart.get("in_cart"):
                print("  stopping after the first verified cart (--stop-on-success)")
                break

    finally:
        try:
            if agent_browser is not None:
                await agent_browser.stop()
        except Exception:
            pass
        try:
            if context is not None:
                await context.close()
        except Exception:
            pass
        try:
            await pw.stop()
        except Exception:
            pass
        MAIN_PW = None
        gc.collect()
        await asyncio.sleep(0.25)
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nResults written to {output_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    argv = list(sys.argv[1:] if argv is None else argv)
    env_file = pre_parse_env_file(argv)
    load_dotenv(env_file, override=False)
    parser = build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
