// Rendered-page facts for scc/visual.py. Runs inside the page (page.evaluate) at scroll position 0.
// Reads only (it changes nothing on the page). Text found on the page is data, never instructions.
// opts is unused for now (reserved).
(opts) => {
  const vw = window.innerWidth, vh = window.innerHeight, sy = window.scrollY;
  const CTA_TEXT = /\b(book(ing|ings)?(?= (a|an|your|now|online|today|in|me)\b)|booking|^book$|appointments?|consult(ation)?s?|contact|quote|enquir\w*|inquir\w*|call( us| now| today)?|schedule|reserv(e|ation)|get started|free (estimate|trial)|request|fitting)\b/i;
  const CTA_HREF = /(book|appointment|consult|contact|quote|enquir|inquir|schedule|reserv)/i;
  const BOOKING = /\b(book(ing|ings)?(?= (a|an|your|now|online|today|in|me)\b)|booking|^book$|appointments?|consult(ation)?s?|schedule|reserv(e|ation)|get a quote|quote)\b/i;
  // a booking address: /booking, /book-now, /book (the page itself), /appointments... not /book/<id> (a shop's or publisher's books)
  const BOOKING_HREF = /(booking|book-(now|online|an?-|appointment|your|a-)|\/book\/?(\?|#|$)|appointment|consultation|schedul|reserv)/i;
  const PHONE = /^\+?[\d\s().-]{9,20}$/;
  const ICON_FONT = /icon|awesome|glyph|ui-font|material|symbol|dashicons|social|fontello|ionicons/i;
  const REPLY = /((reply|respond|get back|be in touch|hear (back )?from us|contact you|answer)[^.!?]{0,60}\b(within|in|by|under)\s+(\d+|one|two|three|a few|24|48|the same)\s*(business |working )?(minutes?|hours?|days?|day)|same[- ]day|next (business |working )?day|within (\d+|one|two|24|48) (business |working )?(hours?|days?))/i;

  const visCache = new Map();
  const visible = (el) => {
    if (visCache.has(el)) return visCache.get(el);
    let ok = true;
    if (el.checkVisibility) {
      ok = el.checkVisibility({ opacityProperty: true, visibilityProperty: true, checkOpacity: true, checkVisibilityCSS: true });
    }
    if (ok) { const r = el.getBoundingClientRect(); ok = r.width > 1 && r.height > 1; }
    visCache.set(el, ok);
    return ok;
  };
  const sel = (el) => {
    if (!el || !el.tagName) return null;
    let s = el.tagName.toLowerCase();
    if (el.id) return s + '#' + el.id;
    const c = typeof el.className === 'string' ? el.className.trim().split(/\s+/).filter(Boolean).slice(0, 2) : [];
    return c.length ? s + '.' + c.join('.') : s;
  };
  const rgba = (s) => {
    const m = (s || '').match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(/[\s,/]+/).filter(Boolean).map(Number);
    return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
  };
  const textOf = (el) => ((el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || '') + '').replace(/\s+/g, ' ').trim();
  const meta = (el) => ((el.id || '') + ' ' + (typeof el.className === 'string' ? el.className : '') + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('role') || '')).toLowerCase();
  const round = (r) => [Math.round(r.left), Math.round(r.top + sy), Math.round(r.width), Math.round(r.height)];
  const nearLogo = (el) => {
    for (let e = el, n = 0; e && e !== document.body && n < 4; e = e.parentElement, n++) if (/\b(logo|icon|branding)\b/i.test(meta(e))) return true;
    return false;
  };
  const buttonLike = (el) => {
    const cs = getComputedStyle(el);
    const bg = rgba(cs.backgroundColor);
    return el.tagName === 'BUTTON' || el.tagName === 'INPUT' || (bg && bg[3] > 0.3) || parseFloat(cs.borderTopWidth) >= 1
      || /\b(btn|button|cta)\b/i.test(typeof el.className === 'string' ? el.className : '');
  };

  // ------------------------------------------------------------------ fixed / sticky layers
  const overlays = [];
  for (const el of document.body.querySelectorAll('*')) {
    const cs = getComputedStyle(el);
    if (cs.position !== 'fixed' && cs.position !== 'sticky') continue;
    if (overlays.some((o) => o.el.contains(el))) continue;
    if (!visible(el)) continue;
    if ((parseInt(cs.zIndex, 10) || 0) < 0) continue;  // a fixed background picture behind the page, not a layer over it
    const r = el.getBoundingClientRect();
    const w = Math.min(r.right, vw) - Math.max(r.left, 0), h = Math.min(r.bottom, vh) - Math.max(r.top, 0);
    if (w <= 0 || h <= 0) continue;
    const m = meta(el), t = textOf(el).slice(0, 400);
    let kind = 'other';
    if (/cookie|consent|gdpr|ccpa|onetrust|cookiebot|\bcmp\b|privacy-banner/.test(m) || /\bcookies?\b/i.test(t.slice(0, 300))) kind = 'cookie';
    else if (/chat|intercom|drift|tawk|crisp|messenger|whatsapp|livechat|zendesk/.test(m)) kind = 'chat';
    else if (/cart|basket|checkout|shopping|\bbag\b/.test(m) || el.querySelector('a[href*="/cart"], a[href*="checkout"], [class*="cart" i], [class*="Cart"]')
             || /\b(cart|basket|checkout)\b/i.test(t.slice(0, 80))) kind = 'commerce';
    else if (r.top <= 5 && r.height < vh * 0.35 && (el.matches('header, [role=banner]') || el.querySelector('nav, [role=navigation], a[href="/"], img'))) kind = 'header';
    if (kind === 'other' && r.bottom >= vh - 2 && r.height < vh * 0.3) kind = 'bottom_bar';
    if (kind === 'other' && w * h > vw * vh * 0.3) kind = 'popup';
    overlays.push({ el, kind, pos: cs.position, z: cs.zIndex, rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
                    at_bottom: r.bottom >= vh - 2, text: t.slice(0, 120), selector: sel(el), hits: 0 });
  }
  // How much of the first screen each layer really covers: hit-test a grid of points.
  const step = vw <= 600 ? 10 : 20;
  let points = 0;
  for (let y = step / 2; y < vh; y += step) {
    for (let x = step / 2; x < vw; x += step) {
      points += 1;
      const hit = document.elementFromPoint(x, y);
      if (!hit) continue;
      const o = overlays.find((o) => o.el === hit || o.el.contains(hit));
      if (o) o.hits += 1;
    }
  }
  const layerOf = (el) => overlays.find((o) => o.el === el || o.el.contains(el));

  // ------------------------------------------------------------------ calls to action
  const ctas = [];
  let firstCtaY = null, businessCtas = 0;
  for (const el of document.querySelectorAll('a[href], button, input[type=submit], input[type=button], [role=button]')) {
    const text = textOf(el).slice(0, 80), href = el.getAttribute('href') || '';
    const isCta = CTA_TEXT.test(text) || CTA_HREF.test(href) || href.startsWith('tel:') || PHONE.test(text);
    if (!isCta || !visible(el)) continue;
    const layer = layerOf(el);
    if (layer && ['cookie', 'chat', 'popup'].includes(layer.kind)) continue;
    const r = el.getBoundingClientRect();
    if (r.right <= 0 || r.left >= vw) continue;  // parked off-screen (a closed slide-out menu)
    const y = r.top + sy;
    if (firstCtaY === null || y < firstCtaY) firstCtaY = Math.round(y);
    // Signs the site wants enquiries: a booking-type action, a phone link, or a contact link styled as a button.
    if (BOOKING.test(text) || BOOKING_HREF.test(href) || href.startsWith('tel:') || buttonLike(el)) businessCtas += 1;
    const shown = Math.min(r.bottom, vh) - Math.max(r.top, 0);
    const inFirst = r.top < vh && shown >= Math.min(r.height, 40) * 0.6 && r.right > 0 && r.left < vw;
    if (!inFirst) continue;
    const cx = Math.min(Math.max(r.left + r.width / 2, 1), vw - 1), cy = Math.min(Math.max(r.top + Math.min(r.height, shown) / 2, 1), vh - 1);
    const hit = document.elementFromPoint(cx, cy);
    let coveredBy = null;
    if (hit && !el.contains(hit) && !hit.contains(el)) {
      const o = layerOf(hit);
      coveredBy = o ? o.kind : 'other';
    }
    ctas.push({ text, href: href.slice(0, 200), y: Math.round(y), in_header: !!el.closest('header, nav, [role=banner], [role=navigation]') || (layer && layer.kind === 'header'),
                button_like: buttonLike(el), covered_by: coveredBy, booking: BOOKING.test(text) || BOOKING_HREF.test(href) });
  }

  // ------------------------------------------------------------------ text over pictures (first screen)
  const isPicture = (el) => {
    if (!el || !el.tagName) return false;
    if (['IMG', 'VIDEO', 'CANVAS', 'PICTURE', 'IFRAME'].includes(el.tagName)) {
      const r = el.getBoundingClientRect();
      return r.width > 80 && r.height > 60;
    }
    const bi = getComputedStyle(el).backgroundImage;
    return !!bi && bi.includes('url(');
  };
  const solid = (el) => {
    if (el === document.body || el === document.documentElement) return false;  // their background is the canvas, under everything
    const c = rgba(getComputedStyle(el).backgroundColor); return c && c[3] >= 0.95; };
  const textBoxes = [];
  const seen = new Set();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    const el = node.parentElement;
    if (!el || seen.has(el) || !node.textContent.trim()) continue;
    if (['SCRIPT', 'STYLE', 'NOSCRIPT', 'OPTION', 'TEXTAREA'].includes(el.tagName)) continue;
    seen.add(el);
    if (!visible(el)) continue;
    const range = document.createRange();
    range.selectNodeContents(el);
    const r = range.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.top >= vh || r.bottom <= 0 || r.right <= 0 || r.left >= vw) continue;
    const layer = layerOf(el);
    if (layer && layer.kind !== 'header') continue;
    // What is painted under the middle of the text, top to bottom.
    const cx = Math.min(Math.max(r.left + r.width / 2, 1), vw - 1), cy = Math.min(Math.max(r.top + r.height / 2, 1), vh - 1);
    const stack = document.elementsFromPoint(cx, cy);
    let i = stack.findIndex((s) => s === el || el.contains(s) || s.contains(el));
    if (i < 0) continue;
    let over = false, cssBg = null;
    for (let k = i; k < stack.length; k++) {
      if (isPicture(stack[k])) { over = true; break; }
      if (solid(stack[k])) { cssBg = rgba(getComputedStyle(stack[k]).backgroundColor); break; }
    }
    // Header text (logo words, tagline, menu) is measured too, picture or not: it is the first thing read.
    const inHeader = !!(layer && layer.kind === 'header') || !!el.closest('header, [role=banner], [class*="header" i]');
    const headerBand = inHeader && r.top < vh * 0.3;
    if (!over && !headerBand) continue;
    const cs = getComputedStyle(el);
    const size = parseFloat(cs.fontSize), weight = parseInt(cs.fontWeight, 10) || 400;
    const text = textOf(el).slice(0, 80);
    if (text.length < 2) continue;
    textBoxes.push({ el, text, over: over ? 'picture' : 'plain', color: rgba(cs.color), css_bg: cssBg, size: Math.round(size), weight,
                     large: size >= 24 || (size >= 18.66 && weight >= 700), shadow: cs.textShadow !== 'none', in_header: inHeader,
                     box: [Math.max(0, r.left), Math.max(0, r.top), Math.min(r.right, vw), Math.min(r.bottom, vh)].map(Math.round),
                     area: r.width * r.height });
  }
  // Largest text first; header text is short, so it gets its own share of the 16 places.
  textBoxes.sort((a, b) => b.area - a.area);
  const picked = [...textBoxes.filter((t) => t.over === 'picture').slice(0, 10), ...textBoxes.filter((t) => t.over !== 'picture').slice(0, 6)];
  const overImage = picked.map((t, n) => {
    const { el, area, ...rest } = t;
    return { id: n, ...rest };
  });

  // ------------------------------------------------------------------ typography
  const families = {}, headings = {};
  const famSeen = new Set();
  const walker2 = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while ((node = walker2.nextNode())) {
    const el = node.parentElement;
    const t = node.textContent.trim();
    if (!el || !t || ['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(el.tagName) || !visible(el)) continue;
    const fam = (getComputedStyle(el).fontFamily.split(',')[0] || '').replace(/["']/g, '').trim();
    if (!fam || ICON_FONT.test(fam)) continue;
    families[fam] = (families[fam] || 0) + t.length;
    const h = el.closest('h1, h2, h3, h4, h5, h6');
    if (h && !famSeen.has(h)) {
      famSeen.add(h);
      const tag = h.tagName.toLowerCase();
      headings[tag] = headings[tag] || {};
      headings[tag][fam] = (headings[tag][fam] || 0) + 1;
    }
  }
  // Web fonts: every family the page declares with @font-face (or the font loading API), loaded or not.
  const loaded = new Set();
  try { document.fonts.forEach((f) => loaded.add(f.family.replace(/["']/g, ''))); } catch (e) { /* older engines */ }

  // ------------------------------------------------------------------ main menu (top-level items that are showing)
  const navItems = [];
  for (const el of document.querySelectorAll('header a, header button, nav a, nav button, [role=navigation] a, [role=banner] a, [role=menuitem]')) {
    if (!visible(el) || navItems.some((n) => n.el.contains(el) || el.contains(n.el))) continue;
    const r = el.getBoundingClientRect();
    if (r.top + sy > vh * 0.4 || r.left < -1 || r.right > vw + 1) continue;
    const text = textOf(el);
    if (!text || text.length > 40) continue;
    if (/logo|brand|site-?title/i.test(meta(el)) || el.querySelector('img, svg[class*="logo" i]')) continue;
    navItems.push({ el, text, href: el.getAttribute('href') || '', top: r.top, left: r.left });
  }
  // Rows: items whose vertical ranges overlap sit on one line; read rows top to bottom, each left to right.
  const rows = [];
  for (const n of navItems.slice().sort((a, b) => a.top - b.top)) {
    const r = n.el.getBoundingClientRect();
    const row = rows.find((w) => r.top < w.bottom && r.bottom > w.top);
    if (row) { row.items.push(n); row.top = Math.min(row.top, r.top); row.bottom = Math.max(row.bottom, r.bottom); }
    else rows.push({ top: r.top, bottom: r.bottom, items: [n] });
  }
  // A menu bar runs across the page; a vertical list (a docs sidebar, a table of contents) is not a header menu.
  navItems.length = 0;
  for (const w of rows) if (w.items.length >= 2) navItems.push(...w.items.sort((a, b) => a.left - b.left));
  const bookingIdx = navItems.findIndex((n) => BOOKING.test(n.text) || BOOKING_HREF.test(n.href));
  const nav = { count: navItems.length, items: navItems.map((n) => n.text.slice(0, 40)), booking_index: bookingIdx >= 0 ? bookingIdx + 1 : null,
                booking_text: bookingIdx >= 0 ? navItems[bookingIdx].text : null, booking_button_like: bookingIdx >= 0 ? buttonLike(navItems[bookingIdx].el) : null };

  // ------------------------------------------------------------------ forms
  const forms = [];
  for (const f of document.querySelectorAll('form')) {
    if (!visible(f)) continue;
    const controls = [...f.querySelectorAll('input, select, textarea')].filter((c) =>
      !['hidden', 'submit', 'button', 'image', 'reset'].includes((c.type || '').toLowerCase()) && visible(c));
    if (!controls.length) continue;
    // One question = one field wrapper (a fieldset or the builder's form-item box: "Name" with first + last is one
    // question, a group of checkboxes is one question); otherwise radios/checkboxes group by name.
    const holderOf = (c) => {
      const h = c.closest('fieldset, .form-item, .form-field, .form-group, .field, .gfield, .wpforms-field, .frm_form_field');
      return h && h !== f && f.contains(h) ? h : null;
    };
    const groups = new Map();
    for (const c of controls) {
      const key = holderOf(c) || ((c.type === 'radio' || c.type === 'checkbox') && c.name ? 'n:' + c.name : c);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(c);
    }
    const questions = [];
    for (const [key, cs] of groups) {
      const c = cs[0];
      const holder = key instanceof Element && key !== c ? key : null;
      const title = holder && holder.querySelector('legend, .title, .gfield_label, label');
      const outer = c.closest('fieldset');
      const legend = outer && f.contains(outer) && outer.querySelector('legend, .title');
      const label = ((title && textOf(title)) || (c.labels && c.labels[0] && textOf(c.labels[0])) || c.getAttribute('aria-label')
                     || c.placeholder || (legend && textOf(legend)) || c.name || '').slice(0, 80);
      const req = cs.some((x) => x.required || x.getAttribute('aria-required') === 'true')
        || /\(required\)|\*\s*$|\brequired\b/i.test(label)
        || (holder && (/\brequired\b/i.test(typeof holder.className === 'string' ? holder.className : '') || !!holder.querySelector('.required, .gfield_required')));
      // What the field asks for, and whether the browser is told: a real label (not just placeholder text), the
      // input type that brings up the right phone keyboard, and autocomplete (WCAG 1.3.5) for personal details.
      const realLabel = !!((title && textOf(title)) || (c.labels && c.labels[0] && textOf(c.labels[0])) || c.getAttribute('aria-label')
                           || c.getAttribute('aria-labelledby') || c.title);
      const hint = [c.name, c.id, label, c.placeholder, c.getAttribute('autocomplete')].join(' ').toLowerCase();
      const kind = c.tagName !== 'INPUT' || ['radio', 'checkbox', 'date', 'file', 'number', 'range'].includes(c.type) ? null
        : /e-?mail/.test(hint) ? 'email' : /phone|tel\b|mobile|cell/.test(hint) ? 'tel'
        : /\b(full[ _-]?)?name\b|first[ _-]?name|last[ _-]?name|your[ _-]?name|fname|lname/.test(hint) && !/company|business|user/.test(hint) ? 'name' : null;
      const ac = (c.getAttribute('autocomplete') || '').trim().toLowerCase();
      questions.push({ label, required: !!req, type: c.tagName === 'INPUT' ? (c.type || 'text') : c.tagName.toLowerCase(),
                       placeholder_only: !realLabel && !!c.placeholder, kind,
                       wrong_type: (kind === 'email' && c.type !== 'email') || (kind === 'tel' && c.type !== 'tel'),
                       no_autocomplete: !!kind && (!ac || ac === 'off' || ac === 'nope') });
    }
    const submit = f.querySelector('button[type=submit], input[type=submit], button:not([type])');
    const around = (textOf(f) + ' ' + (f.parentElement ? textOf(f.parentElement).slice(0, 3000) : '') + ' ' + (f.nextElementSibling ? textOf(f.nextElementSibling).slice(0, 500) : ''));
    const promise = around.match(REPLY);
    const r = f.getBoundingClientRect();
    forms.push({ y: Math.round(r.top + sy), questions: questions.length, required: questions.filter((q) => q.required).length,
                 controls: controls.length, fields: questions, submit_text: submit ? textOf(submit).slice(0, 60) : null,
                 has_email: controls.some((c) => c.type === 'email' || /mail/i.test(c.name || '')),
                 has_tel: controls.some((c) => c.type === 'tel' || /phone|tel/i.test(c.name || '')),
                 has_textarea: controls.some((c) => c.tagName === 'TEXTAREA'),
                 reply_promise: promise ? promise[0].slice(0, 120) : null, in_first_screen: r.top < vh && r.bottom > 0 });
  }

  // ------------------------------------------------------------------ pictures (where the first real photo sits)
  const pics = [];
  for (const el of document.body.querySelectorAll('img, video, picture, svg, [style*="background"], div, section, figure, a, span')) {
    if (el.tagName === 'PICTURE') continue;  // its <img> is measured
    const isMedia = ['IMG', 'VIDEO', 'SVG', 'svg'].includes(el.tagName);
    if (!isMedia) { const bi = getComputedStyle(el).backgroundImage; if (!bi || !bi.includes('url(')) continue; }
    if (!visible(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < vw * 0.4 || r.height < 120) continue;
    const layer = layerOf(el);
    if (layer && layer.kind !== 'header') continue;
    if (nearLogo(el)) continue;
    pics.push({ tag: el.tagName.toLowerCase(), y: Math.round(r.top + sy), h: Math.round(r.height), w: Math.round(r.width), selector: sel(el),
                fixed_bg: getComputedStyle(el).position === 'fixed' });
  }
  // Fixed background pictures (parallax) sit behind the first screen.
  for (const el of document.body.querySelectorAll('*')) {
    const cs = getComputedStyle(el);
    if (cs.position !== 'fixed' || (parseInt(cs.zIndex, 10) || 0) >= 0) continue;
    const r = el.getBoundingClientRect();
    if (r.width >= vw * 0.4 && r.height >= 120 && (el.querySelector('img') || (cs.backgroundImage || '').includes('url('))) {
      pics.push({ tag: 'fixed-background', y: Math.round(Math.max(r.top, 0) + sy), h: Math.round(r.height), w: Math.round(r.width), selector: sel(el), fixed_bg: true });
    }
  }
  pics.sort((a, b) => a.y - b.y);
  const firstPic = pics[0] || null;

  // ------------------------------------------------------------------ largest contentful paint (this lab run)
  const e = window.__sccLcp;
  const lcp = e ? { ms: Math.round(e.startTime || e.renderTime || e.loadTime || 0), size: e.size, url: (e.url || '').slice(0, 200),
                    element: e.element ? sel(e.element) : null } : null;

  const firstText = (document.body.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 400);
  const shopButtons = [...document.querySelectorAll('button, a[href], input[type=submit]')]
    .filter((el) => /\b(add to (cart|bag|basket)|buy now|add to order)\b/i.test(textOf(el)) && visible(el)).length;
  return {
    viewport: [vw, vh], title: document.title.slice(0, 200), page_height: Math.round(document.documentElement.scrollHeight),
    overlays: overlays.map(({ el, hits, ...o }) => ({ ...o, coverage_pct: points ? Math.round(1000 * hits / points) / 10 : 0 })),
    ctas, first_cta_y: firstCtaY, business_ctas: businessCtas, over_image: overImage,
    fonts: { families, headings, loaded: [...loaded].filter((f) => !ICON_FONT.test(f)).sort() },
    nav, forms,
    pictures: { count: pics.length, first_y: firstPic ? firstPic.y : null, first: firstPic, in_first_screen: pics.some((p) => p.y < vh - 120) },
    lcp, text_start: firstText, shop_buttons: shopButtons,
  };
}
