// 시연 녹화용 화면 도구 — 쪽마다(add_init_script) 들어가 window.__dv 로 쓴다.
//   강조 테두리(라벨), 목록(select) 펼친 모습, 부드러운 스크롤.
// 마우스 커서·누름 물결·터치 표시·파일 이름표는 여기서 그리지 않는다 — 합성할 때 영상 위에 그린다(rec.py 가 좌표·시각을 기록).
// 화면 위에 덧그리는 요소는 모두 pointer-events:none 이라 앱 동작을 가리지 않는다(목록 펼친 모습만 누름을 삼킨다).
(() => {
  if (window.top !== window || window.__dv) return;
  const Z = 2147483000;
  const FONT = '"Pretendard Variable", Pretendard, "Segoe UI", "Malgun Gothic", sans-serif';
  const st = { hl: new Map(), seq: 0, sel: null };

  function layer() {
    let el = document.getElementById('__dv_layer');
    if (!el || !el.isConnected) {
      el = document.createElement('div');
      el.id = '__dv_layer';
      el.setAttribute('aria-hidden', 'true');
      el.style.cssText = `position:fixed;left:0;top:0;width:0;height:0;z-index:${Z};pointer-events:none;`;
      (document.body || document.documentElement).appendChild(el);
    }
    return el;
  }

  function rgba(hex, a) {
    const m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex || '');
    if (!m) return `rgba(194,37,92,${a})`;
    return `rgba(${parseInt(m[1], 16)},${parseInt(m[2], 16)},${parseInt(m[3], 16)},${a})`;
  }

  // ---------------------------------------------------------------- 강조 테두리
  function highlight(el, o) {
    o = Object.assign({ seconds: 2.5, pad: 6, color: '#c2255c', label: '', radius: 10, dim: false, width: 3 }, o || {});
    const id = ++st.seq;
    const box = document.createElement('div');
    box.className = '__dv_hl';
    box.style.cssText = `position:fixed;box-sizing:border-box;border:${o.width}px solid ${o.color};border-radius:${o.radius}px;` +
      `box-shadow:0 0 0 4px ${rgba(o.color, 0.16)}, 0 6px 18px rgba(0,0,0,.16)${o.dim ? ', 0 0 0 9999px rgba(20,24,28,.38)' : ''};` +
      'opacity:0;transform:scale(1.035);transition:opacity .2s ease, transform .28s cubic-bezier(.2,.9,.3,1.2);pointer-events:none;';
    let tag = null;
    if (o.label) {
      tag = document.createElement('div');
      tag.textContent = o.label;
      tag.style.cssText = `position:absolute;left:-${o.width}px;bottom:100%;margin-bottom:6px;background:${o.color};color:#fff;` +
        `font:700 13px/1.25 ${FONT};letter-spacing:-0.01em;padding:5px 10px;border-radius:8px;white-space:nowrap;` +
        'box-shadow:0 2px 8px rgba(0,0,0,.22);';
      box.appendChild(tag);
    }
    layer().appendChild(box);
    const place = () => {
      if (!el.isConnected) { box.style.opacity = '0'; return; }
      const r = el.getBoundingClientRect();
      const l = r.left - o.pad, t = r.top - o.pad, w = r.width + 2 * o.pad, h = r.height + 2 * o.pad;
      const key = `${l.toFixed(1)},${t.toFixed(1)},${w.toFixed(1)},${h.toFixed(1)}`;
      if (box.dataset.k === key) return;
      box.dataset.k = key;
      box.style.left = l + 'px'; box.style.top = t + 'px'; box.style.width = w + 'px'; box.style.height = h + 'px';
      if (tag) {
        const above = t > 36;                              // 위에 자리가 없으면 아래에
        tag.style.bottom = above ? '100%' : 'auto'; tag.style.top = above ? 'auto' : '100%';
        tag.style.marginBottom = above ? '6px' : '0'; tag.style.marginTop = above ? '0' : '6px';
        const over = l + tag.offsetWidth > window.innerWidth - 6;   // 오른쪽으로 넘치면 오른쪽 맞춤
        tag.style.left = over ? 'auto' : `-${o.width}px`; tag.style.right = over ? `-${o.width}px` : 'auto';
      }
    };
    let alive = true;
    const loop = () => { if (!alive) return; place(); requestAnimationFrame(loop); };
    place();
    requestAnimationFrame(() => { box.style.opacity = '1'; box.style.transform = 'scale(1)'; loop(); });
    const off = () => {
      if (!alive) return;
      box.style.opacity = '0';
      setTimeout(() => { alive = false; box.remove(); st.hl.delete(id); }, 240);
    };
    const timer = o.seconds > 0 ? setTimeout(off, o.seconds * 1000) : null;
    st.hl.set(id, { off, timer });
    return id;
  }

  function clearHighlights(id) {
    for (const [k, h] of [...st.hl]) {
      if (id && k !== id) continue;
      if (h.timer) clearTimeout(h.timer);
      h.off();
    }
  }

  // ---------------------------------------------------------------- 목록(select) 펼친 모습
  // 헤드리스 화면 전송에는 브라우저의 목록 창이 안 찍힌다 → 같은 자리에 비슷한 목록을 그린다(값은 Playwright 가 고른다).
  function selectClose() {
    if (st.sel) { st.sel.box.remove(); st.sel = null; }
  }

  function selectOpen(el, o) {
    selectClose();
    o = Object.assign({ max: 9 }, o || {});
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const fs = parseFloat(cs.fontSize) || 14;
    const rowH = Math.max(24, Math.round(fs * 1.95));
    const opts = [...el.options];
    const n = Math.max(1, Math.min(opts.length, o.max));
    const h = n * rowH + 2;
    const below = r.bottom + h + 6 <= window.innerHeight || r.top < h + 6;
    const box = document.createElement('div');
    box.id = '__dv_select';
    box.style.cssText = `position:fixed;left:${r.left}px;top:${below ? r.bottom + 2 : r.top - h - 2}px;min-width:${r.width}px;` +
      `height:${h}px;overflow:hidden;box-sizing:border-box;background:#fff;border:1px solid #9aa0a6;border-radius:6px;` +
      `box-shadow:0 8px 24px rgba(0,0,0,.22);font:${cs.fontWeight} ${fs}px ${cs.fontFamily};color:#1e2126;pointer-events:auto;` +
      'opacity:0;transition:opacity .12s ease;';
    const inner = document.createElement('div');
    inner.style.cssText = 'transition:transform .25s ease;';
    box.appendChild(inner);
    opts.forEach((op, i) => {
      const d = document.createElement('div');
      d.textContent = op.label || op.text || ' ';
      d.style.cssText = `height:${rowH}px;line-height:${rowH}px;padding:0 12px;white-space:nowrap;` +
        (i === el.selectedIndex ? 'background:#e8eaed;' : '') + (op.disabled ? 'color:#9aa0a6;' : '');
      inner.appendChild(d);
    });
    for (const t of ['mousedown', 'mouseup', 'click', 'pointerdown', 'pointerup', 'touchstart', 'touchend', 'wheel']) {
      box.addEventListener(t, (e) => { e.preventDefault(); e.stopPropagation(); }, true);
    }
    layer().appendChild(box);
    requestAnimationFrame(() => { box.style.opacity = '1'; });
    st.sel = { box, inner, rowH, n, el, top: 0, hover: -1 };
    return opts.length;
  }

  // i 번째 선택지가 보이게 목록을 밀고, 그 줄의 화면 좌표를 돌려준다.
  function selectReveal(i) {
    const s = st.sel;
    if (!s) return null;
    const total = s.inner.children.length;
    let top = s.top;
    if (i < top) top = i;
    if (i > top + s.n - 1) top = i - s.n + 1;
    top = Math.max(0, Math.min(total - s.n, top));
    s.top = top;
    s.inner.style.transform = `translateY(${-top * s.rowH}px)`;
    const b = s.box.getBoundingClientRect();
    return { x: b.left + 1, y: b.top + 1 + (i - top) * s.rowH, w: b.width - 2, h: s.rowH };
  }

  function selectHover(i) {
    const s = st.sel;
    if (!s) return;
    [...s.inner.children].forEach((d, k) => {
      d.style.background = k === i ? '#1a73e8' : (k === s.el.selectedIndex ? '#e8eaed' : '');
      d.style.color = k === i ? '#fff' : '';
    });
    s.hover = i;
  }

  // ---------------------------------------------------------------- 부드러운 스크롤
  function scrollParent(el) {
    for (let p = el.parentElement; p; p = p.parentElement) {
      if (p === document.body || p === document.documentElement) break;
      const s = getComputedStyle(p);
      if (/(auto|scroll)/.test(s.overflowY) && p.scrollHeight > p.clientHeight + 1) return p;
      if (/(auto|scroll)/.test(s.overflowX) && p.scrollWidth > p.clientWidth + 1) return p;
    }
    return document.scrollingElement || document.documentElement;
  }

  function animateScroll(sc, toX, toY, ms) {
    return new Promise((res) => {
      const fx = sc.scrollLeft, fy = sc.scrollTop;
      toX = Math.max(0, Math.min(sc.scrollWidth - sc.clientWidth, toX));
      toY = Math.max(0, Math.min(sc.scrollHeight - sc.clientHeight, toY));
      const dx = toX - fx, dy = toY - fy;
      const old = sc.style.scrollBehavior;
      sc.style.scrollBehavior = 'auto';
      const done = () => { sc.style.scrollBehavior = old; res({ x: sc.scrollLeft, y: sc.scrollTop, moved: Math.hypot(dx, dy) }); };
      if (Math.hypot(dx, dy) < 1) return done();
      if (ms == null) ms = Math.max(350, Math.min(1200, 260 + Math.hypot(dx, dy) * 0.55));
      if (ms <= 0) { sc.scrollLeft = toX; sc.scrollTop = toY; return done(); }
      const t0 = performance.now();
      const ease = (u) => (u < 0.5 ? 4 * u * u * u : 1 - Math.pow(-2 * u + 2, 3) / 2);
      const step = (now) => {
        const u = Math.min(1, (now - t0) / ms), e = ease(u);
        sc.scrollLeft = fx + dx * e; sc.scrollTop = fy + dy * e;
        if (u < 1) requestAnimationFrame(step); else done();
      };
      requestAnimationFrame(step);
    });
  }

  function isRoot(sc) {
    return sc === document.scrollingElement || sc === document.documentElement || sc === document.body;
  }

  // el 이 보이게: align = 'center' | 'start' | 'end' | 'nearest'.
  // container 를 안 주면 el 을 감싼 스크롤 영역을 안쪽부터 쪽 전체까지 차례로 움직인다(안쪽 영역만 움직이고 쪽은 그대로인 일이 없게).
  async function scrollToEl(el, o) {
    o = Object.assign({ align: 'center', ms: null, margin: 24, container: null }, o || {});
    if (o.container) return scrollWithin(o.container, el, o);
    const chain = [];
    for (let sc = scrollParent(el); ; sc = scrollParent(sc)) {
      chain.push(sc);
      if (isRoot(sc) || chain.length > 12) break;
    }
    let moved = 0, last = null;
    for (const sc of chain) {
      last = await scrollWithin(sc, el, o);
      moved += last.moved;
    }
    return { x: last.x, y: last.y, moved };
  }

  function scrollWithin(sc, el, o) {
    const root = isRoot(sc);
    const r = el.getBoundingClientRect();
    const c = root ? { top: 0, left: 0 } : sc.getBoundingClientRect();
    const vh = root ? window.innerHeight : sc.clientHeight, vw = root ? window.innerWidth : sc.clientWidth;
    const top = r.top - c.top, left = r.left - c.left;
    let dy = 0, dx = 0;
    if (o.align === 'start') dy = top - o.margin;
    else if (o.align === 'end') dy = top + r.height - vh + o.margin;
    else if (o.align === 'nearest') {
      if (top < o.margin) dy = top - o.margin;
      else if (top + r.height > vh - o.margin) dy = Math.min(top - o.margin, top + r.height - vh + o.margin);
    } else dy = top + r.height / 2 - vh / 2;
    if (left < 0) dx = left - o.margin;
    else if (left + r.width > vw) dx = Math.min(left - o.margin, left + r.width - vw + o.margin);
    return animateScroll(sc, sc.scrollLeft + dx, sc.scrollTop + dy, o.ms);
  }

  function scrollByAmount(dx, dy, o) {
    o = Object.assign({ ms: null, container: null }, o || {});
    const sc = o.container || document.scrollingElement || document.documentElement;
    return animateScroll(sc, sc.scrollLeft + dx, sc.scrollTop + dy, o.ms);
  }

  // 요소가 화면(스크롤 영역 포함) 안에 얼마나 보이는가 — 누르기 전에 스크롤이 필요한지 판단
  function visibleRect(el) {
    const r = el.getBoundingClientRect();
    let l = Math.max(0, r.left), t = Math.max(0, r.top), rt = Math.min(window.innerWidth, r.right), b = Math.min(window.innerHeight, r.bottom);
    for (let p = el.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      const s = getComputedStyle(p);
      if (s.overflow === 'visible' && s.overflowX === 'visible' && s.overflowY === 'visible') continue;
      const c = p.getBoundingClientRect();
      l = Math.max(l, c.left); t = Math.max(t, c.top); rt = Math.min(rt, c.right); b = Math.min(b, c.bottom);
    }
    return { x: r.left, y: r.top, w: r.width, h: r.height, vx: l, vy: t, vw: Math.max(0, rt - l), vh: Math.max(0, b - t),
             iw: window.innerWidth, ih: window.innerHeight };
  }

  window.__dv = { highlight, clearHighlights, selectOpen, selectReveal, selectHover, selectClose, scrollToEl, scrollByAmount,
                  visibleRect, version: 1 };
})();
