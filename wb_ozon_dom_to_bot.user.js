// ==UserScript==
// @name         WB/Ozon DOM to TG Bot
// @namespace    local.tg.autopost
// @version      1.7.2
// @description  Send product data from open tab DOM to local bot
// @match        *://www.wildberries.ru/*
// @match        *://www.ozon.ru/*
// @grant        GM_xmlhttpRequest
// @connect      127.0.0.1
// @connect      localhost
// ==/UserScript==

(function () {
  'use strict';

  function text(sel) {
    const el = document.querySelector(sel);
    return el ? (el.textContent || '').trim() : '';
  }

  function allText(sel) {
    return Array.from(document.querySelectorAll(sel))
      .map((el) => (el.textContent || '').trim())
      .filter(Boolean);
  }

  function meta(name, attr = 'name') {
    const el = document.querySelector(`meta[${attr}="${name}"]`);
    return el ? (el.getAttribute('content') || '').trim() : '';
  }

  function getLdProduct() {
    function findProduct(value) {
      if (!value) return null;
      if (Array.isArray(value)) {
        for (const item of value) {
          const found = findProduct(item);
          if (found) return found;
        }
        return null;
      }
      if (typeof value !== 'object') return null;

      const type = value['@type'];
      const types = Array.isArray(type) ? type : [type];
      if (types.some((x) => String(x || '').toLowerCase() === 'product')) return value;

      return (
        findProduct(value['@graph']) ||
        findProduct(value.mainEntity) ||
        findProduct(value.itemListElement) ||
        null
      );
    }

    const nodes = document.querySelectorAll('script[type="application/ld+json"]');
    for (const node of nodes) {
      const raw = (node.textContent || '').trim();
      if (!raw) continue;
      try {
        const parsed = JSON.parse(raw);
        const found = findProduct(parsed);
        if (found) return found;
      } catch (_) {}
    }
    return null;
  }

  function normalizeImageUrl(url) {
    if (!url) return '';
    const u = String(url).trim();
    if (!u || u.startsWith('data:')) return '';
    if (u.startsWith('//')) return `https:${u}`;
    return u;
  }

  function urlsFromSrcset(srcset) {
    if (!srcset) return [];
    return String(srcset)
      .split(',')
      .map((part) => (part || '').trim().split(/\s+/)[0] || '')
      .filter(Boolean);
  }

  function srcFromSrcset(srcset) {
    const urls = urlsFromSrcset(srcset);
    return urls[urls.length - 1] || '';
  }

  function canonicalImageKey(url) {
    const normalized = normalizeImageUrl(url);
    if (!normalized) return '';
    try {
      const parsed = new URL(normalized, location.href);
      parsed.search = '';
      parsed.hash = '';
      let path = parsed.pathname;
      path = path.replace(/\/images\/(?:tm|big|c\d+x\d+)\//, '/images/');
      path = path.replace(/\/(?:wc|c)\d+\//, '/');
      return `${parsed.hostname.toLowerCase()}${path.toLowerCase()}`;
    } catch (_) {
      return normalized.toLowerCase().replace(/[?#].*$/, '');
    }
  }

  function currentWbNmId() {
    const fromUrl = location.pathname.match(/\/catalog\/(\d+)\//);
    if (fromUrl) return fromUrl[1];
    const productNode = document.querySelector('[data-nm-id]');
    return productNode ? productNode.getAttribute('data-nm-id') || '' : '';
  }

  function wbImageNmIdFromUrl(url) {
    const normalized = normalizeImageUrl(url);
    try {
      const parsed = new URL(normalized, location.href);
      const parts = parsed.pathname.split('/').filter(Boolean);
      const imagesIndex = parts.indexOf('images');
      if (imagesIndex > 0) return parts[imagesIndex - 1] || '';
    } catch (_) {}
    return '';
  }

  function belongsToCurrentWbProduct(img, url) {
    if (!location.hostname.includes('wildberries')) return true;

    const currentNmId = currentWbNmId();
    if (!currentNmId) return true;

    const linkedProduct = img && img.closest ? img.closest('a[href*="/catalog/"]') : null;
    if (linkedProduct) {
      const match = (linkedProduct.getAttribute('href') || '').match(/\/catalog\/(\d+)\//);
      if (match && match[1] !== currentNmId) return false;
    }

    const nmNode = img && img.closest ? img.closest('[data-nm-id]') : null;
    const nodeNmId = nmNode ? nmNode.getAttribute('data-nm-id') || '' : '';
    if (nodeNmId && nodeNmId !== currentNmId) return false;

    const imageNmId = wbImageNmIdFromUrl(url);
    return !imageNmId || imageNmId === currentNmId;
  }

  function upgradeProductImageUrl(url) {
    let u = normalizeImageUrl(url);
    if (!u) return '';
    u = u.replace('/images/c246x328/', '/images/big/');
    u = u.replace('/images/tm/', '/images/big/');
    if (u.includes('ozone.ru')) {
      u = u.replace(/\/wc\d+\//, '/wc1000/');
    }
    return u;
  }

  function looksLikeProductImage(url) {
    const u = String(url || '').toLowerCase();
    if (!u) return false;
    if (
      u.includes('wb-og-win') ||
      u.includes('/logo') ||
      u.includes('icon') ||
      u.includes('sprite') ||
      u.includes('seller') ||
      u.includes('avatar') ||
      u.includes('badge') ||
      u.includes('payment') ||
      u.includes('banner') ||
      u.endsWith('.svg')
    ) return false;
    if (u.includes('wildberries') || u.includes('wbbasket') || u.includes('geobasket')) {
      return u.includes('/images/');
    }
    if (u.includes('ozone.ru') || u.includes('ozonusercontent.com')) {
      return u.includes('/s3/multimedia');
    }
    return false;
  }

  function uniquePreserveOrder(arr) {
    const out = [];
    const seen = new Set();
    for (const item of arr) {
      const key = canonicalImageKey(item);
      if (!key || seen.has(key)) continue;
      seen.add(key);
      out.push(String(item || '').trim());
    }
    return out;
  }

  function readJsonState(selector) {
    const nodes = document.querySelectorAll(selector);
    for (const node of nodes) {
      const raw = node.getAttribute('data-state') || node.textContent || '';
      if (!raw.trim()) continue;
      try {
        return JSON.parse(raw);
      } catch (_) {}
    }
    return null;
  }

  function collectOzonGalleryImages(maxCount) {
    const urls = [];
    const galleryState = readJsonState('[id^="state-webGallery"][data-state]');

    if (galleryState) {
      if (galleryState.coverImage) urls.push(upgradeProductImageUrl(galleryState.coverImage));
      for (const item of galleryState.images || []) {
        const src = typeof item === 'string' ? item : item && item.src;
        if (src) urls.push(upgradeProductImageUrl(src));
      }
    }

    const galleryRoots = document.querySelectorAll('[data-widget*="webGallery"], [id^="state-webGallery"]');
    galleryRoots.forEach((root) => {
      root.querySelectorAll('img').forEach((img) => {
        [
          img.currentSrc,
          img.getAttribute('src'),
          img.getAttribute('data-src'),
          srcFromSrcset(img.getAttribute('srcset') || ''),
        ].map(upgradeProductImageUrl).forEach((candidate) => {
          if (looksLikeProductImage(candidate)) urls.push(candidate);
        });
      });
    });

    const fallback = normalizeImageUrl(meta('og:image', 'property'));
    if (looksLikeProductImage(fallback)) urls.push(upgradeProductImageUrl(fallback));

    return uniquePreserveOrder(urls).slice(0, maxCount);
  }

  function collectProductImages(maxCount = 10) {
    if (location.hostname.includes('ozon')) {
      return collectOzonGalleryImages(maxCount);
    }

    const urls = [];

    const prioritySelectors = [
      'img[alt^="Product image"]',
      'img[alt*="Product image"]',
      '[class*="swiper"] img',
      '[class*="gallery"] img',
      '[class*="slider"] img',
      '[data-widget*="webGallery"] img',
      '[data-widget*="gallery"] img',
      '[data-widget*="webProductImage"] img',
      'img[src*="/images/big/"]',
      'img[src*="wbbasket"]',
      'img[src*="geobasket"]',
    ];

    for (const sel of prioritySelectors) {
      const imgs = document.querySelectorAll(sel);
      imgs.forEach((img) => {
        const src = upgradeProductImageUrl(img.currentSrc || img.getAttribute('src') || img.getAttribute('data-src') || '');
        const srcset = upgradeProductImageUrl(srcFromSrcset(img.getAttribute('srcset') || ''));
        [src, srcset].forEach((candidate) => {
          if (looksLikeProductImage(candidate) && belongsToCurrentWbProduct(img, candidate)) urls.push(candidate);
        });
      });
    }

    if (urls.length < maxCount) {
      Array.from(document.images).forEach((img) => {
        const candidates = [
          img.currentSrc,
          img.getAttribute('src'),
          img.getAttribute('data-src'),
          srcFromSrcset(img.getAttribute('srcset') || ''),
        ].map(upgradeProductImageUrl);
        candidates.forEach((candidate) => {
          if (looksLikeProductImage(candidate) && belongsToCurrentWbProduct(img, candidate)) urls.push(candidate);
        });
      });
    }

    const deduped = uniquePreserveOrder(urls);
    return deduped.slice(0, maxCount);
  }

  function parsePriceDigits(raw) {
    const txt = String(raw || ' ');
    const withRub = txt.match(/\d[\d\s]{1,12}(?:[.,]\d{1,2})?\s*(?:₽|руб\.?|р\b)/gi);
    if (withRub && withRub.length) {
      const d = withRub[0].replace(/\D/g, '');
      if (d) return d;
    }
    const generic = txt.match(/\d[\d\s]{1,12}/g);
    if (generic && generic.length) {
      for (const g of generic) {
        const d = g.replace(/\D/g, '');
        if (!d) continue;
        const num = Number(d);
        if (num >= 100 && num <= 100000000) return d;
      }
    }
    return '';
  }

  function firstNonEmpty(arr) {
    for (const v of arr) {
      if (v && String(v).trim()) return String(v).trim();
    }
    return '';
  }

  function escapeRegExp(s) {
    return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function cleanProductText(raw) {
    return String(raw || '')
      .replace(/\u00a0/g, ' ')
      .replace(/\b(Развернуть|Свернуть|Читать далее|Показать полностью)\b/gi, ' ')
      .replace(/^(Описание|О товаре)\s*/i, '')
      .replace(/\s+/g, ' ')
      .trim();
  }

  function isGenericDescription(s) {
    const v = String(s || '').toLowerCase();
    if (!v) return true;

    const badPhrases = [
      'интернет-магазин wildberries',
      'коллекции женской, мужской и детской одежды',
      'информация о доставке и оплате',
      'таблицы размеров',
      'советы по уходу за вещами',
      'покупайте на wildberries',
    ];
    return badPhrases.some((p) => v.includes(p));
  }

  function isOzonMarketplaceDescription(s) {
    const v = cleanProductText(s).toLowerCase();
    if (!v) return true;

    const badPhrases = [
      'покупайте на ozon',
      'быстрая и бесплатная доставка',
      'реальные отзывы покупателей',
      'успейте купить по выгодной цене',
      'добро пожаловать в мой магазин',
      'надеюсь вы сможете найти понравившийся товар',
    ];
    return badPhrases.some((p) => v.includes(p));
  }

  function looksLikeOzonCharacteristicsBlob(raw) {
    const textValue = cleanProductText(raw);
    const compact = textValue.replace(/\s+/g, '').toLowerCase();
    if (!compact) return false;

    const labels = [
      'характеристики',
      'артикул',
      'сезон',
      'материал',
      'составматериала',
      'коллекция',
      'тип',
      'цвет',
      'размер',
      'пол',
      'страна-изготовитель',
      'декоративныеэлементы',
      'типупаковки',
      'количествовупаковке',
      'уходзавещами',
    ];
    const hits = labels.filter((label) => compact.includes(label)).length;
    const sentenceMarks = (textValue.match(/[.!?]/g) || []).length;

    return (compact.startsWith('характеристики') && hits >= 4) || (hits >= 7 && sentenceMarks <= 1);
  }

  function collectWbDescription() {
    const selectors = [
      '#section-description p',
      '#section-description [class*="descriptionText"]',
      '#section-description .mo-typography_variant_description',
      'section[id*="description"] p',
      'section[id*="description"] [class*="description"]',
      '[data-testid="product_additional_information"] #section-description p',
    ];

    const wbSpecific = [];
    for (const sel of selectors) {
      wbSpecific.push(...allText(sel));
    }

    const section = document.querySelector('#section-description, section[id*="description"]');
    if (section) {
      wbSpecific.push(section.innerText || section.textContent || '');
    }

    const cleaned = wbSpecific
      .map((x) => String(x || '').replace(/^Описание\s*/i, '').trim())
      .filter(Boolean)
      .filter((x) => x.length >= 40)
      .filter((x) => !isGenericDescription(x));

    if (!cleaned.length) return '';
    return cleaned.sort((a, b) => b.length - a.length)[0] || '';
  }

  function collectDescriptionNearHeading(labels = ['Описание']) {
    const labelRe = new RegExp(`^(${labels.map(escapeRegExp).join('|')})$`, 'i');
    const headings = Array.from(document.querySelectorAll('h2,h3,h4,div,p,span'))
      .filter((el) => labelRe.test((el.textContent || '').trim()));
    const candidates = [];

    for (const heading of headings) {
      const section = heading.closest('section') || heading.closest('[data-widget]') || heading.parentElement;
      if (section) {
        candidates.push(...Array.from(section.querySelectorAll('p,div,[class*="descriptionText"],[class*="mo-typography_variant_description"]'))
          .map((el) => (el.innerText || el.textContent || '').trim()));
      }

      let next = heading.nextElementSibling;
      for (let i = 0; next && i < 6; i += 1, next = next.nextElementSibling) {
        candidates.push((next.innerText || next.textContent || '').trim());
      }
    }

    const cleaned = candidates
      .map(cleanProductText)
      .filter((x) => x.length >= 40)
      .filter((x) => !isGenericDescription(x));

    if (!cleaned.length) return '';
    return cleaned.sort((a, b) => b.length - a.length)[0] || '';
  }

  function offerPriceFromLd(ld) {
    const offers = ld && ld.offers;
    const entries = Array.isArray(offers) ? offers : [offers];
    for (const offer of entries) {
      if (!offer) continue;
      const price = offer.price || offer.lowPrice || offer.highPrice || offer.priceSpecification?.price;
      if (price) return String(price);
    }
    return '';
  }

  function collectOzonDescription(ld) {
    const selectors = [
      '[data-widget*="webDescription"]',
      '[data-widget*="description"]',
      '[data-widget*="webRichContent"]',
    ];

    const candidates = [
      collectDescriptionNearHeading(['Описание']),
      ld && ld.description,
    ];

    for (const sel of selectors) {
      candidates.push(...allText(sel));
    }

    const metaDesc = meta('description');
    if (metaDesc && !/^\s*Ozon\s*$/i.test(metaDesc)) candidates.push(metaDesc);

    const cleaned = candidates
      .map(cleanProductText)
      .filter((x) => x.length >= 40)
      .filter((x) => !/^(Отзывы|Вопросы|Похожие товары|Рекомендуем)/i.test(x))
      .filter((x) => !isOzonMarketplaceDescription(x))
      .filter((x) => !looksLikeOzonCharacteristicsBlob(x))
      .filter((x) => !isGenericDescription(x));

    if (!cleaned.length) return '';
    return cleaned.sort((a, b) => b.length - a.length)[0] || '';
  }

  function collectOzonPrice(ld) {
    const sources = [
      offerPriceFromLd(ld),
      meta('product:price:amount', 'property'),
      meta('og:price:amount', 'property'),
      text('[data-widget*="webPrice"]'),
      text('[data-widget*="price"]'),
      text('[data-widget*="webSale"]'),
      text('[data-widget*="webStickyProducts"]'),
      text('[data-widget*="webAddToCart"]'),
    ];

    for (const src of sources) {
      const digits = parsePriceDigits(src);
      if (digits) return digits;
    }
    return '';
  }

  function pageTextSample() {
    return [
      text('[data-widget*="breadCrumbs"]'),
      text('[data-widget*="webAspects"]'),
      text('[data-widget*="webProductHeading"]'),
      text('[class*="breadcrumbs"]'),
      text('[class*="bread-crumb"]'),
      text('h1'),
      document.title,
      document.body ? (document.body.innerText || '').slice(0, 6000) : '',
    ].join(' ');
  }

  function isApparelOrShoesProduct() {
    const value = pageTextSample().toLowerCase();
    const categoryHints = [
      'одежда',
      'обувь',
      'детская одежда',
      'одежда для',
      'комплекты и костюмы',
      'костюм',
      'платье',
      'футболка',
      'рубашка',
      'брюки',
      'джинсы',
      'шорты',
      'юбка',
      'кофта',
      'толстовка',
      'куртка',
      'носки',
      'кроссовки',
      'ботинки',
      'сапоги',
      'туфли',
      'сандалии',
      'кеды',
      'сланцы',
    ];
    return categoryHints.some((hint) => value.includes(hint));
  }

  function normalizeSizeText(raw) {
    const value = cleanProductText(raw)
      .replace(/^(размер|выберите размер|российский размер)\s*:?\s*/i, '')
      .replace(/\s+/g, ' ')
      .trim();
    if (!value || value.length > 40) return '';
    if (!/[0-9xsmlruхa-zа-я]/i.test(value)) return '';
    return value;
  }

  function collectOzonSelectedSize() {
    const aspects = readJsonState('[id^="state-webAspects"][data-state]');
    for (const aspect of aspects && aspects.aspects ? aspects.aspects : []) {
      const name = String(aspect.aspectName || aspect.aspectKey || '').toLowerCase();
      if (!name.includes('размер') && name !== 'size') continue;
      for (const variant of aspect.variants || []) {
        if (!variant.active) continue;
        const data = variant.data || {};
        const textRs = Array.isArray(data.textRs)
          ? data.textRs.map((x) => x && x.content).filter(Boolean).join(' ')
          : '';
        return normalizeSizeText(data.searchableText || textRs || data.title || '');
      }
    }
    return '';
  }

  function collectSelectedSize() {
    const ozonSize = collectOzonSelectedSize();
    if (ozonSize) return ozonSize;

    const selectedSelectors = [
      '[aria-pressed="true"]',
      '[aria-selected="true"]',
      '[class*="selected"]',
      '[class*="active"]',
      '[class*="isActive"]',
      '[class*="is-active"]',
    ];

    const candidates = [];
    selectedSelectors.forEach((sel) => {
      document.querySelectorAll(sel).forEach((el) => {
        const label = normalizeSizeText(el.textContent || el.getAttribute('aria-label') || el.getAttribute('title') || '');
        if (label && /^(\d{1,3}(?:\s?(?:ru|eur|eu|us|uk))?|[xsml]{1,5}|one size|onesize)$/i.test(label)) {
          candidates.push(label);
        }
      });
    });

    return candidates[0] || '';
  }


  function collectDescription(ld) {
    const isWb = location.hostname.includes('wildberries');
    const wbDescription = collectWbDescription() || collectDescriptionNearHeading();
    if (isWb) {
      // Hard rule for WB: never fallback to global meta description.
      return wbDescription || '';
    }

    if (location.hostname.includes('ozon')) {
      const ozonDescription = collectOzonDescription(ld);
      if (ozonDescription) return ozonDescription;
    }

    if (wbDescription) return wbDescription;

    const fromDomCandidates = [
      text('p.descriptionText--JBcnf'),
      text('p.mo-typography_variant_description'),
      text('[class*="descriptionText"]'),
      text('[class*="productDescription"] p'),
      text('[class*="productDescription"]'),
      ...allText('p[class*="description"]').slice(0, 10),
      text('[data-testid*="description"]'),
      text('section [class*="description"]'),
    ].filter(Boolean);

    const ranked = fromDomCandidates
      .map((t) => String(t || '').trim())
      .filter(Boolean)
      .sort((a, b) => b.length - a.length);

    const nonGenericDom = ranked.find((t) => t.length >= 40 && !isGenericDescription(t));
    if (nonGenericDom) return nonGenericDom;

    const ldDesc = ld && ld.description ? String(ld.description).trim() : '';
    if (ldDesc.length >= 40 && !isGenericDescription(ldDesc)) return ldDesc;

    const metaDesc = meta('description');
    if (metaDesc && !isGenericDescription(metaDesc)) return metaDesc;

    return ranked[0] || ldDesc || metaDesc || '';
  }

  function delay(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function isVisibleElement(el) {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
  }

  async function expandWbDescriptionIfNeeded() {
    if (!location.hostname.includes('wildberries')) return;
    if (collectWbDescription()) return;

    const targets = Array.from(document.querySelectorAll('button,a,[role="button"],div,span'))
      .filter(isVisibleElement)
      .filter((el) => {
        const label = (el.textContent || '').trim();
        return label.length <= 80 && /характеристики\s+и\s+описание|описание|характеристики/i.test(label);
      });

    const target = targets.find((el) => /характеристики\s+и\s+описание/i.test((el.textContent || '').trim())) || targets[0];
    if (!target) return;

    if (typeof target.click === 'function') {
      target.click();
    } else {
      target.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    }
    await delay(900);
  }

  function collect() {
    const ld = getLdProduct();
    const isOzon = location.hostname.includes('ozon');

    const title = cleanProductText(firstNonEmpty(
      isOzon
        ? [
            text('[data-widget*="webProductHeading"] h1'),
            text('[data-widget*="webProductHeading"]'),
            text('h1'),
            ld && ld.name,
            meta('og:title', 'property'),
            document.title.replace(/\s*\|.*$/, '').trim(),
          ]
        : [
            text('h2.productTitle--lfc4o'),
            text('[class*="productTitle"]'),
            text('h1'),
            ld && ld.name,
            meta('og:title', 'property'),
            document.title.replace(/\s*\|.*$/, '').trim(),
          ]
    ));

    const description = collectDescription(ld);

    let price = isOzon ? collectOzonPrice(ld) : '';
    if (!price) {
      const priceSources = [
        text('h2.mo-typography_variant_title2.mo-typography_color_danger'),
        text('[class*="price"] h2'),
        text('[class*="price"]'),
        text('[data-testid*="price"]'),
        offerPriceFromLd(ld),
        document.body ? document.body.innerText : '',
      ];

      for (const src of priceSources) {
        const d = parsePriceDigits(src);
        if (d) {
          price = d;
          break;
        }
      }
    }

    const imageUrls = collectProductImages(10);
    const size = isApparelOrShoesProduct() ? collectSelectedSize() : '';

    if (!imageUrls.length) {
      const ldImage = ld && ld.image ? (Array.isArray(ld.image) ? ld.image[0] : ld.image) : '';
      const fallback = normalizeImageUrl(ldImage || meta('og:image', 'property'));
      if (looksLikeProductImage(fallback)) imageUrls.push(fallback);
    }

    return {
      platform: location.hostname.includes('wildberries') ? 'wb' : 'ozon',
      url: location.href,
      title,
      description,
      price,
      size,
      image_url: imageUrls[0] || '',
      image_urls: imageUrls,
    };
  }

  let isSending = false;

  async function postJson(url, payload) {
    if (typeof GM_xmlhttpRequest === 'function') {
      return new Promise((resolve, reject) => {
        GM_xmlhttpRequest({
          method: 'POST',
          url,
          headers: { 'Content-Type': 'application/json' },
          data: JSON.stringify(payload),
          timeout: 15000,
          onload: (response) => {
            let data = {};
            try {
              data = JSON.parse(response.responseText || '{}');
            } catch (_) {
              data = {};
            }

            resolve({
              ok: response.status >= 200 && response.status < 300,
              status: response.status,
              data,
            });
          },
          onerror: () => reject(new Error('Локальный сервер бота недоступен. Запустите python bot.py и повторите.')),
          ontimeout: () => reject(new Error('Локальный сервер бота не ответил за 15 секунд.')),
        });
      });
    }

    const response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => ({}));

    return {
      ok: response.ok,
      status: response.status,
      data,
    };
  }

  function setButtonsSending(activeButton) {
    btn.disabled = true;
    manualBtn.disabled = true;
    activeButton.textContent = 'Отправляю...';
  }

  function resetButtons() {
    btn.disabled = false;
    manualBtn.disabled = false;
    btn.textContent = 'Отправить в бота';
    manualBtn.textContent = 'Цена/размер';
  }

  function readManualPrice() {
    const raw = prompt('Своя цена для поста. Оставьте пустым, чтобы бот поставил половину цены товара.', '');
    if (raw === null) return null;
    const digits = raw.replace(/\D/g, '');
    if (raw.trim() && !digits) {
      alert('Цена должна быть числом.');
      return null;
    }
    return digits;
  }

  function readManualSize(suggestedSize = '') {
    const raw = prompt('Размер для поста. Можно оставить пустым, если размер писать не нужно.', suggestedSize || '');
    if (raw === null) return null;
    return normalizeSizeText(raw);
  }

  async function sendToBot(options = {}) {
    if (isSending) return;
    isSending = true;
    const activeButton = options.activeButton || btn;
    setButtonsSending(activeButton);

    try {
      await expandWbDescriptionIfNeeded();
      const payload = collect();
      if (!payload.title) {
        alert('Title not found on page.');
        return;
      }

      if (options.askPrice) {
        const manualPrice = readManualPrice();
        if (manualPrice === null) return;
        if (manualPrice) payload.final_price = manualPrice;

        if (isApparelOrShoesProduct()) {
          const manualSize = readManualSize(payload.size || collectSelectedSize());
          if (manualSize === null) return;
          payload.size = manualSize;
        }
      }

      const response = await postJson('http://127.0.0.1:8787/ingest', payload);
      if (!response.ok) {
        alert(`Error: ${response.data.error || response.status}`);
        return;
      }

      alert('Sent to bot. Check Telegram.');
    } finally {
      isSending = false;
      resetButtons();
    }
  }

  const panel = document.createElement('div');
  panel.style.cssText = [
    'position:fixed',
    'right:20px',
    'bottom:20px',
    'z-index:2147483647',
    'display:flex',
    'gap:8px',
    'align-items:center',
  ].join(';');

  const btn = document.createElement('button');
  btn.textContent = 'Отправить в бота';
  btn.style.cssText = [
    'padding:10px 14px',
    'background:#1f8bff',
    'color:#fff',
    'border:none',
    'border-radius:10px',
    'font:600 14px/1.2 sans-serif',
    'cursor:pointer'
  ].join(';');

  const manualBtn = document.createElement('button');
  manualBtn.textContent = 'Цена/размер';
  manualBtn.style.cssText = [
    'padding:10px 12px',
    'background:#182536',
    'color:#fff',
    'border:none',
    'border-radius:10px',
    'font:600 14px/1.2 sans-serif',
    'cursor:pointer'
  ].join(';');

  btn.addEventListener('click', () => {
    sendToBot({ activeButton: btn }).catch((e) => alert(`Send failed: ${e.message || e}`));
  });
  manualBtn.addEventListener('click', () => {
    sendToBot({ askPrice: true, activeButton: manualBtn }).catch((e) => alert(`Send failed: ${e.message || e}`));
  });

  panel.appendChild(btn);
  panel.appendChild(manualBtn);
  document.body.appendChild(panel);
})();

