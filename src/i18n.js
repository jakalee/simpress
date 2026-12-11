/* i18n.js — 편집기 언어 (한국어 / English).
   · 한국어 문구가 원문입니다. 영어일 때 lang-en.js의 사전(I18N_EN)으로 바꿉니다.
   · tr('문구 {0}', 값): 코드에서 직접 쓰는 문구 (슬라이드에 들어가는 기본 글, 알림 속 숫자, 내보낸 발표 화면 등).
   · 그 밖의 화면 글자(메뉴·버튼·패널·알림)는 아래 번역기가 화면에 나타날 때 사전과 정확히 같은 것만 바꿉니다.
     캔버스의 객체·썸네일·입력칸(사용자 내용)은 건드리지 않습니다.
   · 언어는 브라우저 언어를 따르고(한국어가 아니면 영어), 메뉴에서 고르면 기억합니다. */
const LANG = (() => {
  try { const s = localStorage.getItem('simpress-lang'); if (s === 'ko' || s === 'en') return s; } catch (e) { /* 저장소 막힘 */ }
  return /^ko\b/i.test(navigator.language || '') ? 'ko' : 'en';
})();
document.documentElement.lang = LANG;

function tr(s, ...args) {
  const t = LANG === 'en' && typeof I18N_EN !== 'undefined' && I18N_EN[s] != null ? I18N_EN[s] : s;
  return args.length ? t.replace(/\{(\d+)\}/g, (m, i) => (args[i] ?? '')) : t;
}

/* ── 화면 번역기 (영어일 때만) ── */
const I18N_SKIP = '#world, .o, #showlayer, script, style';              // 사용자 내용: 전혀 건드리지 않음
const I18N_KEEP = 'textarea, input, [contenteditable], .mono, code';   // 안의 글은 그대로, 안내 문구(placeholder·title)만 번역
const I18N_ATTRS = ['title', 'placeholder', 'aria-label'];
let I18N_MAP = null;
function i18nLookup(raw) {
  if (!I18N_MAP) {   // 사전 키의 공백을 정리하고 HTML 엔티티를 풀어 화면 글자와 맞춤
    I18N_MAP = new Map();
    const tmp = document.createElement('textarea');
    for (const [k, v] of Object.entries(I18N_EN)) {
      if (k.includes('{0}')) continue;
      tmp.innerHTML = k;
      I18N_MAP.set(tmp.value.replace(/\s+/g, ' ').trim(), v);
    }
  }
  return I18N_MAP.get(raw.replace(/\s+/g, ' ').trim());
}
const HANGUL = /[가-힣]/;
function i18nText(node) {
  const v = node.nodeValue;
  if (!v || !HANGUL.test(v)) return;
  const en = i18nLookup(v);
  if (en == null) return;
  const m = v.match(/^(\s*)[\s\S]*?(\s*)$/);
  node.nodeValue = m[1] + en + m[2];
}
function i18nAttrs(el) {
  for (const a of I18N_ATTRS) {
    const v = el.getAttribute(a);
    if (v && HANGUL.test(v)) { const en = i18nLookup(v); if (en != null) el.setAttribute(a, en); }
  }
}
function i18nTree(root) {
  if (root.nodeType === 3) { if (!(root.parentElement && root.parentElement.closest(I18N_SKIP + ',' + I18N_KEEP))) i18nText(root); return; }
  if (root.nodeType !== 1 || root.closest(I18N_SKIP)) return;
  i18nAttrs(root);
  if (root.closest(I18N_KEEP)) return;
  const w = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
    acceptNode: n => n.nodeType !== 1 ? NodeFilter.FILTER_ACCEPT
      : n.matches(I18N_SKIP) ? NodeFilter.FILTER_REJECT
      : n.matches(I18N_KEEP) ? (i18nAttrs(n), NodeFilter.FILTER_REJECT) : NodeFilter.FILTER_ACCEPT,
  });
  for (let n = w.nextNode(); n; n = w.nextNode()) n.nodeType === 3 ? i18nText(n) : i18nAttrs(n);
}
function i18nStart() {
  if (LANG !== 'en' || typeof I18N_EN === 'undefined') return;
  i18nTree(document.body);
  new MutationObserver(list => {
    for (const m of list) {
      if (m.type === 'childList') m.addedNodes.forEach(i18nTree);
      else if (m.type === 'characterData') { if (!(m.target.parentElement && m.target.parentElement.closest(I18N_SKIP + ',' + I18N_KEEP))) i18nText(m.target); }
      else if (m.type === 'attributes' && !m.target.closest(I18N_SKIP)) i18nAttrs(m.target);
    }
  }).observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: I18N_ATTRS });
}

/* 스크립트가 body 끝에서 실행되므로 지금 바로 시작: 이후 편집기가 그리는 화면도 모두 번역됨 */
i18nStart();
