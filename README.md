# Internship Task 4: AI browser agent — add a Magento product to cart and capture the checkout form

## Краткое содержание (RU)

Нужно написать `magento_cart_agent.py`: скрипт читает `urls.txt` (один URL на строку), для каждого URL запускает собственный Playwright Chromium с CDP (опционально прокси, stealth-заголовки, cookies), подключает к этому же браузеру Browser-Use 1.0.6 и даёт агенту на DeepSeek самостоятельно найти товар, добавить его в корзину Magento и дойти до формы адреса доставки на checkout. Кастомный тул `verify_magento_cart` проверяет `mage-cache-storage` в localStorage; скрипт независимо перепроверяет корзину, детектит Cloudflare и не-Magento платформы, сохраняет скриншот checkout-формы и JSON с результатами. Ограничения: Python 3.11+, `browser-use==1.0.6`, ключ DeepSeek только из `DEEPSEEK_API_KEY`/`.env`.

## Objective

Build a Python script that, given a plain-text file with one URL per line (the URLs are expected to point to Magento shops, but in reality some are protected by Cloudflare and some run other shop platforms — you know nothing about each site's structure or platform in advance), for every URL:

1. Launches its own Playwright Chromium instance (with an optional proxy, stealth headers and cookies) and exposes it over the Chrome DevTools Protocol (CDP).
2. Connects the Browser-Use library to that exact same browser over CDP, so the agent drives the very session/profile you launched.
3. Lets the agent figure out on its own what kind of page it landed on (homepage, category grid, product page, …) and navigate to an "Add to Cart" flow — **without any if/else on the URL type in your code**.
4. Registers a custom tool `verify_magento_cart` that reads Magento's `mage-cache-storage` key from localStorage, so the agent can confirm by itself that the item really landed in the cart.
5. Detects Cloudflare protection (challenge / "Just a moment…" / CAPTCHA interstitial / `__cf_bm` cookie / HTTP 403 from Cloudflare) and records the URL as blocked instead of burning the step budget trying to bypass it.
6. Detects shops that are not Magento (Shopify, WooCommerce, Shopware, JTL, …) and records the detected platform; for those the Magento-specific cart check does not apply.
7. After a verified add-to-cart, goes to the cart, starts checkout, and reaches the step that shows the **delivery / shipping address form**.
8. Takes a screenshot of that checkout form and saves it to disk.

The interesting engineering points are the CDP bridge (two drivers — Playwright and Browser-Use — sharing one browser), a **custom tool that has no page handle**, correct DeepSeek configuration, platform / anti-bot detection, and a robust, self-verifying agent loop.

## Context

- **Browser-Use 1.x** (written against 1.0.6) is an AI agent library that drives a browser over CDP and lets the model write small Python scripts against raw CDP helpers. Its 1.0 API differs from 0.x: custom tools are registered with a `Tools()` object and the `@tools.action(...)` decorator, and a browser is attached with `Browser(cdp_url=...)`.
- **DeepSeek** exposes an OpenAI-compatible API. Its models default to **thinking mode**, which matters for agent tool-calling (see Hints).
- **Magento** keeps client-side cart state in `localStorage['mage-cache-storage']` — a JSON blob whose `cart` object contains `summary_count`, `items`, `subtotalAmount`, etc.
- **Cloudflare** protects many shops with a JavaScript challenge and/or a CAPTCHA interstitial ("Just a moment…", "Attention Required", an `__cf_bm` cookie, HTTP 403). These are usually not bypassable by the agent and must be detected, not fought.
- **Non-Magento platforms** (Shopify, WooCommerce, Shopware, JTL, …) have their own cart mechanisms and no `mage-cache-storage`; the script must identify the platform and treat a missing Magento cart key as a platform mismatch, not a failure to add.

## Testing notes (RU)

- DeepSeek API key предоставляется отдельно (см. `DEEPSEEK_API_KEY` / `.env`).
- Browser-Use позволяет агенту управлять сайтом, который скрипт видит впервые:
  workflow задаётся на высоком уровне человеческим языком (промптом), а DeepSeek
  сам решает, как найти товар, добавить его в корзину и дойти до checkout.
  Никаких if/else по структуре или типу URL в коде быть не должно.
- Сайты для локального тестирования:
  - rupp-onlineshop.de
  - samenfest.de
  - schmuckshopping.de
  - senso-care.de
  - schoen-und-wieder.de
  - semilac.de
- Проверка будет проводиться на **других** сайтах, поэтому решение должно быть
  универсальным, а не заточенным под эти домены (без хардкода селекторов/URL).
- Оригинал задания: https://download.qaddress.com/test/INTERNSHIP_TASK_4.pdf

## Architecture

One script (or a small module) with these responsibilities:

1. **Launcher** — own Playwright Chromium with proxy/stealth/cookies, exposed on a remote-debugging port.
2. **CDP bridge** — hand that port to Browser-Use (`Browser(cdp_url=...)`).
3. **Custom tool** — `verify_magento_cart` (reads `mage-cache-storage` over CDP).
4. **Agent** — the task prompt + LLM.
5. **Loop + verification** — iterate URLs, re-read the cart independently (ground truth), and screenshot the checkout form.

## Constraints

- Python 3.11+.
- `browser-use==1.0.6` (pin exactly — the library moves fast), `playwright`, `python-dotenv`.
- The DeepSeek API key is provided separately; read it from the `DEEPSEEK_API_KEY` environment variable or a `.env` file; never hard-code it and never commit it.
- Browser: Chromium. On a machine without the Playwright-managed Chromium, the script must be able to drive the installed Chrome/Edge (`--channel`).

## Deliverables

1. `magento_cart_agent.py` — the whole agent (launcher + CDP bridge + tool + loop + screenshot).
2. `requirements.txt` — updated (`browser-use`, `python-dotenv`).
3. `.env.example` — template (with `DEEPSEEK_API_KEY`).
4. `urls.txt` — sample input.
5. Updated `.gitignore` (`.env`; sample results and screenshots are committed for review).
6. README (or module docstring) — how to run.

## How to run

Requirements: Python 3.11+, a Chromium-based browser, and a DeepSeek API key.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m playwright install chromium
Copy-Item .env.example .env
# Put DEEPSEEK_API_KEY=... into .env (never commit .env)
```

If the Playwright-managed Chromium is unavailable, use an installed browser:

```powershell
python magento_cart_agent.py --urls urls.txt --channel chrome
# or: --channel msedge
```

Run all URLs from `urls.txt` (blank lines and `#` comments are ignored; bare
domains get `https://`):

```powershell
python magento_cart_agent.py --urls urls.txt
```

Useful options:

```powershell
python magento_cart_agent.py --urls urls.txt --headless --max-steps 40 --timeout 240
python magento_cart_agent.py --urls urls.txt --locale en-US --channel chrome
python magento_cart_agent.py --urls urls.txt --stop-on-success
python magento_cart_agent.py --help
```

`--locale` defaults to `de-DE` (also configurable with `MAGENTO_LOCALE`).
The key is read from `DEEPSEEK_API_KEY` / `.env`; other CLI flags have
`MAGENTO_*` environment equivalents.

Outputs:

- `results.json` — one record per URL.
- `checkout_screenshots/<NN>_<domain>.png` — checkout screenshot, created only
  when the script independently verifies a Magento cart and a visible
  delivery/shipping address form on the same host and port as the current URL.

Each result record contains:

```json
{
  "url": "https://shop.example/",
  "platform": "magento",
  "platform_confidence": 100,
  "platform_markers": ["localStorage:mage-cache-storage"],
  "cloudflare": false,
  "cloudflare_blocked": false,
  "cloudflare_markers": [],
  "status": "success",
  "agent_success": true,
  "agent_status": "completed",
  "error": null,
  "final_result": "...",
  "cart": {
    "in_cart": true,
    "summary_count": 1,
    "items_count": 1,
    "subtotal": 19.99,
    "skus": ["1234"],
    "url": "https://shop.example/checkout/#shipping"
  },
  "screenshot": "checkout_screenshots/01_shop.example.png",
  "checkout_form_verified": true,
  "checkout_url": "https://shop.example/checkout/#shipping",
  "checkout_fields": 5
}
```

`status` values:

- `success` — Magento cart independently verified, checkout form verified, screenshot saved.
- `cart_verified_no_checkout` — cart verified, but no verified shipping form/screenshot.
- `blocked` — Cloudflare challenge/CAPTCHA/403 or the agent explicitly reported a Cloudflare block.
- `platform_mismatch` — a non-Magento platform was detected confidently.
- `no_cart` — no cart and no platform/blocker diagnosis.
- `error` — navigation/agent failure or another unrecoverable error.

## 1. Input file and URL normalization

- One URL per line; ignore blank lines and lines starting with `#`.
- Lines may be bare domains without a scheme (e.g. `raumluft-shop.de`). Normalize: if the line contains no `://`, prepend `https://`.

```python
def normalize_url(url: str) -> str:
    return url if "://" in url else "https://" + url
```

## 2. Launch your own browser over CDP

Use Playwright's persistent context so there is exactly one context (cookies and `localStorage` are then shared with Browser-Use's tabs):

- `playwright.chromium.launch_persistent_context(...)` — note it requires a `user_data_dir` argument; when the user did not pass `--profile-dir`, use a `tempfile.mkdtemp(...)` and remove it afterwards.
- Pass `--remote-debugging-port=<port>` and `--remote-allow-origins=*` (newer Chromium rejects cross-origin CDP WebSocket connections without it).
- Optional proxy (`scheme://[user:pass@]host[:port]`), user agent, viewport, stealth `context.add_init_script(...)` (hide `navigator.webdriver`, spoof languages/plugins, …), and cookies from a JSON file (`context.add_cookies(...)`).
- Support `--channel chrome|msedge` (or `--executable-path`) so the script works when the Playwright-managed Chromium is not installed.

The CDP endpoint is `http://127.0.0.1:<port>` (Browser-Use resolves `/json/version` itself). Poll `http://127.0.0.1:<port>/json/version` until it answers before handing the port over.

## 3. Connect Browser-Use over CDP

```python
browser = Browser(cdp_url=f"http://127.0.0.1:{port}", keep_alive=True)
agent = Agent(task=..., llm=..., browser=browser, tools=tools)
result = await agent.run(max_steps=..., timeout=...)
```

- `keep_alive=True` keeps one browser across many sequential agents.
- `await browser.stop()` at the very end; close the Playwright context and stop the Playwright driver in `finally` blocks.
- `result.final_result()` is the agent's answer; `result.status` / `result.success` / `result.error` describe the run.

## 4. Custom tool: `verify_magento_cart`

Browser-Use 1.0 custom tools get **only the arguments the model passes** — there is no injected page/browser handle (the 0.x `browser_session/page` parameters are gone). To read `localStorage` you must connect to the shared browser yourself over CDP:

```python
tools = Tools()

@tools.action(
    "Verify the Magento shopping cart. Reads the 'mage-cache-storage' key from the "
    "page's localStorage and reports whether an item is actually in the cart. Call this "
    "after clicking 'Add to Cart' to confirm the item landed in the cart. Returns JSON "
    "with 'in_cart', 'summary_count', 'items_count', 'subtotal' and 'skus'."
)
async def verify_magento_cart() -> str:
    ...  # connect_over_cdp -> enumerate pages -> page.evaluate -> return json.dumps(...)
```

Evaluate this JavaScript in the page context:

```javascript
(() => {
  const raw = localStorage.getItem('mage-cache-storage');
  if (raw == null) return { found: false };
  const data = JSON.parse(raw);
  return { found: true, cart: (data && data.cart) ? data.cart : null };
})()
```

Normalize it to a small JSON the model can act on:

```json
{"in_cart": true, "summary_count": 1, "items_count": 1, "subtotal": 19.99, "skus": ["1234"]}
```

`in_cart` is true when `summary_count > 0` or `items`/`items_count` is non-empty.

**Scoping (important):** in a multi-URL run, old tabs on previous domains are still open and still hold their own `mage-cache-storage`. Read the cart only from pages whose host matches the current URL's host (allow `www.`/subdomains), otherwise a previous site's cart leaks into the current result. Keep the "current URL" in a module-level variable the tool can use.

## 5. LLM: DeepSeek

- Auto-detect: if `DEEPSEEK_API_KEY` is set, use DeepSeek.
- Use the model string `deepseek:deepseek-flash` (or `deepseek:<model>`), **not** a generic `ChatOpenAI(base_url=...)`. The model string routes through pydantic-ai's DeepSeek provider, which knows DeepSeek's thinking mode rejects a forced `tool_choice` and handles it correctly (see Hints).
- Load `.env` with `python-dotenv` **before argparse reads env-var defaults**. The clean way: a small pre-parse of `--env-file`, then `load_dotenv(pre_args.env_file)`.

## 6. Task prompt (the agent's only instruction)

The prompt must make the agent: (1) inspect where it landed, (2) close every overlay, (3) add a product, (4) verify with the tool, (5) go to checkout. **No URL-type branching in your code** — the agent classifies the page. Include these steps explicitly:

1. **Detect & inspect** — first determine the shop platform (Magento vs Shopify / WooCommerce / Shopware / JTL / …) and whether Cloudflare is protecting the site ("Just a moment…" / CAPTCHA / `__cf_bm` cookie / HTTP 403). Then determine what kind of page you landed on (homepage, category grid, product page, search/CMS/cart/error page). Look, don't assume. If Cloudflare blocks you, report "blocked by Cloudflare" and finish — do not retry endlessly.
2. **Overlays** — dismiss cookie banners, consent managers (Usercentrics / CookieFirst / eRecht24), newsletter popups, age/region gates, chat widgets. Prefer "Accept all"/"Alle akzeptieren"/"Alles akzeptieren"; any dismissal method is fine. Re-check after every navigation. A hard CAPTCHA / login wall is a reported blocker.
3. **Add to cart** — from a product page click "Add to Cart"; from a listing/homepage open a product first; select required options (size, color, …).
4. **Verify** — call `verify_magento_cart` **as a tool / function call, not as Python code**; only finish after it returns `in_cart: true`. If the platform is not Magento, `verify_magento_cart` will legitimately return `in_cart: false` (there is no `mage-cache-storage`) — report the platform and finish instead of fabricating a Magento cart.
5. **Checkout** — open the cart, click "Proceed to Checkout"/"Zur Kasse"/"Checkout"/"Kasse", reach the delivery/shipping address form (email, name, street, ZIP, city, country, phone), **do not fill it**, scroll it into view, leave the browser on that page, then finish.

## 7. Orchestration loop

- Iterate all URLs (default). Add a `--stop-on-success` flag to stop after the first verified cart (default **off**).
- Before each agent run, record the "current URL" (used to scope the cart read).
- After each agent run, independently re-read the cart (ground truth) — do not trust the agent's self-reported success.
- Record per-URL: `url`, `platform` (detected shop platform), `platform_confidence`, `platform_markers`, `cloudflare` (any Cloudflare signal, including `__cf_bm`), `cloudflare_blocked` (challenge/CAPTCHA/403 or an explicit agent report), `cloudflare_markers`, `status`, `agent_success`, `error`, `final_result`, `cart`, `screenshot`, `checkout_form_verified`, `checkout_url`. Write a JSON results file at the end.
- `cloudflare` alone does not mean blocked: an `__cf_bm` cookie is recorded as `cloudflare: true`, but only a strong challenge sets `cloudflare_blocked: true` and `status: "blocked"`.

## 8. Checkout screenshot

After an independently verified Magento cart, the script (not the agent) takes the screenshot:

- Connect over CDP, find the page whose URL looks like a checkout (`checkout` / `onepage` / `kasse` / `cassa`), strictly on the current host **and port**.
- Exclude `/checkout/cart` and require a visible delivery/shipping address form (street, ZIP, city, plus country/contact); the URL alone is not enough.
- `page.screenshot(path=...)` and save under `checkout_screenshots/<NN>_<domain>.png`.
- Record the path, verified checkout URL and field count in the results JSON.

## 9. CLI / environment

Suggested options: `--urls`, `--llm` (`auto|deepseek|openai|anthropic|google`), `--model`, `--api-key`, `--cdp-port`, `--profile-dir`, `--channel`, `--executable-path`, `--headless`, `--proxy`, `--user-agent`, `--viewport`, `--cookies`, `--stealth-js`, `--locale`, `--max-steps`, `--timeout`, `--stop-on-success`, `--screenshot-dir`, `--output`, `--env-file`. Mirror the important ones as environment variables (`MAGENTO_*`, `DEEPSEEK_API_KEY`).

## Acceptance checklist

- [ ] `python magento_cart_agent.py --urls urls.txt` launches Chromium over CDP and connects Browser-Use to the same browser.
- [ ] A bare domain in `urls.txt` is normalized to `https://`.
- [ ] The custom `verify_magento_cart` tool reads `mage-cache-storage` and returns correct `in_cart` / `summary_count`.
- [ ] The script independently re-reads the cart and does not trust the agent's self-reported success.
- [ ] On a real Magento shop, the agent adds a product and `in_cart` becomes true.
- [ ] The agent dismisses consent/cookie overlays (preferring "Accept all"/"Alle akzeptieren").
- [ ] After the cart, the agent goes to checkout and stops on the delivery/shipping address form (without filling it).
- [ ] A screenshot of the checkout form is saved to `checkout_screenshots/` and referenced in the results.
- [ ] A Cloudflare-protected URL is detected and recorded as blocked (with the marker seen), without the agent looping on it.
- [ ] A non-Magento shop (e.g. Shopify) is detected and recorded with its platform; a missing `mage-cache-storage` is reported as a platform mismatch, not a cart failure.
- [ ] All URLs are processed by default; `--stop-on-success` stops after the first success.
- [ ] The DeepSeek key is read from `DEEPSEEK_API_KEY` / `.env` and is never committed.
- [ ] Works after `pip install -r requirements.txt`, using the installed Chrome/Edge via `--channel` if needed.

## Hints / pitfalls

- `launch_persistent_context` requires `user_data_dir` — it is a positional argument; always pass one (a `tempfile.mkdtemp(...)` when no `--profile-dir`), or the launch raises `TypeError`.
- Custom tools have no page/browser in Browser-Use 1.0 — the 0.x injected parameters (`browser_session`, `page`, …) are gone. Connect over CDP yourself: `playwright.chromium.connect_over_cdp(CDP_URL)`, enumerate `browser.contexts[].pages[]`, and `page.evaluate(...)`.
- DeepSeek thinking mode rejects a forced `tool_choice` with `400 "Thinking mode does not support this tool_choice"`. Use the `deepseek:<model>` string (pydantic-ai turns thinking off when it needs a forced tool choice), not `ChatOpenAI(base_url=...)`.
- Overlays swallow clicks — a Usercentrics / eRecht24 / Shopify consent layer physically covers the Add-to-Cart button; dismissing it first is mandatory, not optional.
- Stale tabs leak carts — after several URLs, earlier tabs still hold their own `mage-cache-storage`; scope the read to the current host (allow `www.`/subdomains).
- `connect_over_cdp().close()` only disconnects — it never kills the shared browser; close the Playwright context separately.
- Bare domains don't navigate — `page.goto("shop.de")` fails; prepend `https://`.
- The agent may call the tool as Python (`verify_magento_cart()` → `NameError`) instead of as a tool call — say explicitly in the prompt "call it as a tool / function call, not Python code".
- Non-Magento shops (Shopify) have no `mage-cache-storage`; the tool must honestly report `in_cart: false` (the agent may still have added the item on Shopify).
- Playwright's Chromium download can time out — support `--channel chrome|msedge` to use the installed browser.
- `.env` must load before argparse defaults — do a small pre-parse of `--env-file`, then `load_dotenv(...)`.
- Pin browser-use exactly (`==1.0.6`); a newer release can change the API.
- The agent's verdict is not ground truth — always re-read the cart yourself before declaring success.
- Cloudflare markers — page title "Just a moment…" / "Attention Required: Cloudflare", an `__cf_bm` / `cf_clearance` cookie, HTTP 403 with `Server: cloudflare`, an `#challenge-form` / `#challenge-running` element. Detect it and report "blocked"; don't brute-force (you cannot solve the CAPTCHA).
- Platform markers — Shopify: `window.Shopify`, `/cart.js`, `shopify:` localStorage keys, "Powered by Shopify"; WooCommerce: `/wp-content/`, `/wp-json/`, `woocommerce` in the HTML, WordPress `/cart` + `/checkout`; Shopware: `window.shopware`; JTL: `jtl-` artifacts in the HTML. For any non-Magento platform, treat a missing `mage-cache-storage` as expected, not as a failed add.
