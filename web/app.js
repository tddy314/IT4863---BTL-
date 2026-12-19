'use strict';
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const number = new Intl.NumberFormat('vi-VN');
// syn='0': no synonym expansion; prf='1': pseudo-relevance feedback (phản hồi giả lập).
const state = {q: '', domain: '', type: 'all', mode: 'all', page: 1, exact: '', syn: '', prf: ''};
let searchController, documentController, suggestController;
// Query actually searched (may be the spelling correction), used for highlighting.
let shownQuery = '';
// Synonyms added by the server ("ktx" -> "ký túc xá") are highlighted too.
let shownSynonyms = [];

function node(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}
function fold(s) { return s.normalize('NFD').replace(/\p{M}/gu, '').replace(/đ/g, 'd').replace(/Đ/g, 'D').toLowerCase(); }
const WORD = /[\p{L}\p{N}]+/gu;
function queryParts(q) {
  const phrases = [];
  const free = q.replace(/["“”]([^"“”]*)(?:["“”]|$)/g, (m, p) => { phrases.push(p); return ' '; });
  for (const s of shownSynonyms) for (const to of s.to) phrases.push(to);
  return {phrases: phrases.map(p => fold(p).match(WORD) || []).filter(p => p.length), free: new Set(fold(free).match(WORD) || [])};
}
// Highlight whole "..." phrases where they occur, and single free-text words.
function highlight(el, text) {
  const {phrases, free} = queryParts(shownQuery || state.q);
  const parts = text.split(/([\p{L}\p{N}\p{M}]+)/u);
  const words = []; // indexes of word parts
  for (let i = 1; i < parts.length; i += 2) words.push(i);
  const folded = words.map(i => fold(parts[i]));
  const marked = new Set();
  words.forEach((i, k) => { if (free.has(folded[k])) marked.add(i); });
  for (const phrase of phrases) {
    for (let k = 0; k + phrase.length <= folded.length; k++) {
      if (phrase.every((w, j) => folded[k + j] === w)) for (let i = words[k]; i <= words[k + phrase.length - 1]; i++) marked.add(i);
    }
  }
  let current = null;
  parts.forEach((part, i) => {
    if (marked.has(i)) { if (!current) { current = node('mark'); el.append(current); } current.append(part); }
    else { current = null; el.append(document.createTextNode(part)); }
  });
}
function dateText(value) {
  if (!value) return '';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '';
  return date.toLocaleDateString('vi-VN', {day: '2-digit', month: '2-digit', year: 'numeric'});
}
function safeUrl(value) {
  try {
    const u = new URL(value);
    return ['http:', 'https:'].includes(u.protocol) && !u.username && !u.password &&
      (u.hostname === 'hust.edu.vn' || u.hostname.endsWith('.hust.edu.vn')) ? u.href : null;
  } catch { return null; }
}
async function api(path, signal) {
  const r = await fetch(path, {signal});
  const data = await r.json();
  if (!r.ok) { const error = new Error(data.error || 'Chưa thể kết nối. Vui lòng thử lại.'); error.status = r.status; throw error; }
  return data;
}
function params(extra = {}) {
  const p = new URLSearchParams({...state, ...extra});
  for (const key of ['exact', 'syn', 'prf']) if (!state[key]) p.delete(key);
  return p;
}
function syncControls() {
  $('#query').value = state.q;
  $('#domain').value = state.domain;
  $('#mode').value = state.mode;
  $$('input[name=type]').forEach(el => { el.checked = el.value === state.type; });
  $('#prf').checked = state.prf === '1';
}
function fromUrl() {
  const p = new URLSearchParams(location.search);
  state.q = (p.get('q') || '').trim().slice(0, 300);
  state.domain = p.get('domain') || '';
  state.mode = p.get('mode') === 'any' ? 'any' : 'all';
  // Old links with mode=phrase become the "..." syntax.
  if (p.get('mode') === 'phrase' && state.q && !state.q.includes('"')) state.q = `"${state.q}"`;
  state.exact = p.get('exact') === '1' ? '1' : '';
  state.syn = p.get('syn') === '0' ? '0' : '';
  state.prf = p.get('prf') === '1' ? '1' : '';
  state.type = ['all', 'html', 'pdf', 'other'].includes(p.get('type')) ? p.get('type') : 'all';
  state.page = Math.max(1, Math.min(1000, parseInt(p.get('page'), 10) || 1));
  syncControls();
}
function saveUrl() {
  const p = new URLSearchParams();
  for (const [key, value] of Object.entries(state)) {
    if (value && !(['type', 'mode'].includes(key) && value === 'all') && !(key === 'page' && value === 1)) p.set(key, value);
  }
  const url = '/' + (p.size ? '?' + p : '');
  if (url !== location.pathname + location.search) history.pushState(null, '', url);
}
function showHome() {
  searchController?.abort();
  document.body.classList.remove('has-query');
  $('#home').hidden = false;
  $('#workspace').hidden = true;
  document.title = 'HUST Search · Tìm kiếm tri thức Bách khoa';
}
function skeleton() {
  const fragment = document.createDocumentFragment();
  for (let i = 0; i < 4; i++) {
    const row = node('div', 'skeleton');
    row.setAttribute('aria-hidden', 'true');
    for (let j = 0; j < 4; j++) row.append(node('span'));
    fragment.append(row);
  }
  $('#results').replaceChildren(fragment);
}
function stateCard(title, message, action, callback, symbol = '⌕') {
  const card = node('div', 'state-card');
  card.append(node('div', 'state-symbol', symbol), node('h3', '', title), node('p', '', message));
  if (action) {
    const button = node('button', '', action);
    button.type = 'button'; button.addEventListener('click', callback); card.append(button);
  }
  return card;
}
function filterChips() {
  const root = $('#active-filters'); root.replaceChildren();
  const items = [];
  if (state.domain) items.push(['domain', state.domain, '']);
  if (state.type !== 'all') items.push(['type', {html: 'Trang web', pdf: 'PDF', other: 'Tài liệu khác'}[state.type], 'all']);
  if (state.mode !== 'all') items.push(['mode', 'Ít nhất một từ', 'all']);
  if (state.prf) items.push(['prf', 'Phản hồi giả lập', '']);
  for (const [key, label, fallback] of items) {
    const chip = node('button', 'filter-chip', label);
    chip.type = 'button'; chip.setAttribute('aria-label', `Bỏ bộ lọc ${label}`);
    chip.append(node('span', '', '×'));
    chip.addEventListener('click', () => { state[key] = fallback; state.page = 1; syncControls(); runSearch(); });
    root.append(chip);
  }
}
function resultCard(item) {
  const row = node('article', 'result');
  const meta = node('div', 'result-meta');
  const initial = item.domain === 'hust.edu.vn' ? 'H' : item.domain.split('.')[0].slice(0, 2).toUpperCase();
  meta.append(node('span', 'site-icon', initial), node('span', 'source-name', item.domain));
  const date = dateText(item.published_at);
  if (date) meta.append(node('span', '', '·'), node('span', '', date));
  if (item.file_type && item.file_type !== 'html') meta.append(node('span', 'tiny-badge', item.file_type.toUpperCase()));
  if (item.duplicate_count > 1) meta.append(node('span', 'duplicate-note', `Đã gộp ${number.format(item.duplicate_count)} bản trùng`));
  const heading = node('h3');
  const title = node('button', 'result-title'); title.type = 'button';
  // Pages known only from links have no title: name them by how other pages describe them.
  const label = item.title || (item.desc || '').split(' | ')[0] || 'Tài liệu không có tiêu đề';
  const text = node('span'); highlight(text, label); title.append(text);
  title.addEventListener('click', () => openDocument(item)); heading.append(title);
  const snippet = node('p', 'result-snippet'); highlight(snippet, item.snippet || '');
  const bottom = node('div', 'result-bottom');
  const preview = node('button', '', 'Đọc nội dung'); preview.type = 'button';
  preview.addEventListener('click', () => openDocument(item)); bottom.append(preview);
  const url = safeUrl(item.url);
  if (url) { const a = node('a', '', 'Mở trang gốc ↗'); a.href = url; a.target = '_blank'; a.rel = 'noopener noreferrer'; bottom.append(a); }
  row.append(meta, heading);
  const link = safeUrl(item.url);
  if (link) row.append(node('div', 'result-url', displayUrl(link)));
  row.append(snippet);
  if (item.desc && item.title) {
    const intro = node('div', 'result-desc');
    const introText = node('p', 'result-desc-text'); introText.append(node('strong', '', 'Giới thiệu: '));
    const descSpan = node('span'); highlight(descSpan, item.desc); introText.append(descSpan); intro.append(introText);
    if (item.desc.length > 160) {
      const more = node('button', 'desc-toggle', 'Xem thêm'); more.type = 'button'; more.setAttribute('aria-expanded', 'false');
      more.addEventListener('click', () => {
        const open = intro.classList.toggle('open');
        more.textContent = open ? 'Thu gọn' : 'Xem thêm'; more.setAttribute('aria-expanded', String(open));
      });
      intro.append(more);
    }
    row.append(intro);
  }
  row.append(bottom); return row;
}
function displayUrl(url) {
  const u = new URL(url);
  const path = decodeURIComponent(u.pathname).replace(/\/$/, '');
  const parts = path.split('/').filter(Boolean);
  const shown = parts.length > 3 ? [parts[0], '…', parts[parts.length - 1]] : parts;
  return [u.hostname, ...shown].join(' › ');
}
// Word-level comparison: the corrected words are emphasised, as in "Có phải bạn muốn tìm".
function emphasised(text, original) {
  const words = text.match(/[\p{L}\p{M}\p{N}]+|[^\p{L}\p{M}\p{N}]+/gu) || [];
  const before = (original.match(/[\p{L}\p{M}\p{N}]+/gu) || []).map(w => w.toLowerCase());
  const fragment = document.createDocumentFragment(); let i = 0;
  for (const w of words) {
    if (!/[\p{L}\p{N}]/u.test(w)) { fragment.append(document.createTextNode(w)); continue; }
    fragment.append(w.toLowerCase() !== before[i] ? node('strong', '', w) : document.createTextNode(w)); i++;
  }
  return fragment;
}
function spelling(data) {
  const root = $('#spelling'); root.replaceChildren(); root.hidden = true;
  if (data.corrected_from) {
    const line = node('p', 'spelling-main');
    line.append('Đang hiển thị kết quả cho ');
    const em = node('em'); em.append(emphasised(data.query, data.corrected_from)); line.append(em);
    const sub = node('p', 'spelling-sub', `Không có kết quả cho “${data.corrected_from}”. `);
    const exact = node('button', 'link-button', `Vẫn tìm chính xác “${data.corrected_from}”`); exact.type = 'button';
    exact.addEventListener('click', () => { state.q = data.corrected_from; state.exact = '1'; state.page = 1; syncControls(); runSearch(); });
    sub.append(exact); root.append(line, sub); root.hidden = false;
  } else if (data.suggestion) {
    const line = node('p', 'spelling-main', 'Có phải bạn muốn tìm: ');
    const go = node('button', 'link-button suggestion-link'); go.type = 'button';
    go.append(emphasised(data.suggestion, data.query));
    go.addEventListener('click', () => startQuery(data.suggestion));
    line.append(go, '?'); root.append(line); root.hidden = false;
  }
}
// "Đã mở rộng: ktx → ký túc xá" and the terms added by pseudo-relevance feedback.
function expanded(data) {
  const root = $('#expanded'); root.replaceChildren(); root.hidden = true;
  if (data.synonyms?.length) {
    const line = node('p', '', 'Đã mở rộng: ');
    data.synonyms.forEach((s, i) => {
      if (i) line.append(' · ');
      line.append(node('strong', '', s.from), ' → ', s.to.join(', '));
    });
    line.append(' · ');
    const off = node('button', 'link-button', 'Chỉ tìm đúng từ đã gõ'); off.type = 'button';
    off.addEventListener('click', () => { state.syn = '0'; state.page = 1; runSearch(); });
    line.append(off); root.append(line); root.hidden = false;
  } else if (state.syn === '0') {
    const line = node('p', '', 'Không mở rộng từ đồng nghĩa. ');
    const on = node('button', 'link-button', 'Bật lại'); on.type = 'button';
    on.addEventListener('click', () => { state.syn = ''; state.page = 1; runSearch(); });
    line.append(on); root.append(line); root.hidden = false;
  }
  if (data.feedback) {
    const line = node('p', '', data.expansion?.length ? 'Phản hồi giả lập đã thêm: ' : 'Phản hồi giả lập: không tìm thấy từ mở rộng phù hợp.');
    if (data.expansion?.length) line.append(node('strong', '', data.expansion.join(', ')));
    root.append(line); root.hidden = false;
  }
}
function pageButton(label, page, current = false, disabled = false, cls = '') {
  const button = node('button', cls, label); button.type = 'button'; button.disabled = disabled;
  button.setAttribute('aria-label', current ? `Trang ${page}, trang hiện tại` : `Đến trang ${page}`);
  if (current) button.setAttribute('aria-current', 'page');
  button.addEventListener('click', () => { state.page = page; runSearch(true, true); });
  return button;
}
function pagination(data) {
  const root = $('#pagination'); root.replaceChildren();
  if (!data.total_hits) return;
  const maxPage = Math.min(data.pages, 1000);
  root.append(node('span', '', `Hiển thị ${number.format((data.page - 1) * data.size + 1)}–${number.format(Math.min(data.page * data.size, data.total_hits))} / ${number.format(data.total_hits)}`));
  if (maxPage < 2) return;
  const buttons = node('div', 'page-buttons');
  buttons.append(pageButton('←', state.page - 1, false, state.page === 1, 'page-prev'));
  const visible = [...new Set([1, maxPage, state.page - 1, state.page, state.page + 1])].filter(p => p >= 1 && p <= maxPage).sort((a, b) => a - b);
  let previous = 0;
  for (const p of visible) {
    if (previous && p - previous > 1) buttons.append(node('span', 'page-gap', '…'));
    buttons.append(pageButton(String(p), p, p === state.page)); previous = p;
  }
  buttons.append(pageButton('→', state.page + 1, false, state.page === maxPage, 'page-next'));
  root.append(buttons);
}
async function runSearch(push = true, scroll = false) {
  if (!state.q) { if (push) saveUrl(); showHome(); return; }
  if (push) saveUrl();
  searchController?.abort(); searchController = new AbortController();
  const {signal} = searchController;
  document.body.classList.add('has-query'); $('#home').hidden = true; $('#workspace').hidden = false;
  document.title = `${state.q} · HUST Search`;
  $('#results-summary').textContent = 'Đang tìm kiếm…'; $('#results-context').textContent = '';
  $('#results').setAttribute('aria-busy', 'true'); $('#pagination').replaceChildren();
  $('#export-menu').hidden = true; $('#spelling').hidden = true; $('#expanded').hidden = true; skeleton(); filterChips();
  if (scroll) $('#search-form').scrollIntoView({block: 'start', behavior: 'instant'});
  try {
    const data = await api('/api/search?' + params(), signal);
    if (signal.aborted) return;
    if (data.total_hits && state.page > Math.min(data.pages, 1000)) {
      state.page = 1; syncControls(); await runSearch(push); return;
    }
    shownQuery = data.query; shownSynonyms = data.synonyms || [];
    $('#results-summary').textContent = `${number.format(data.total_hits)} kết quả cho ${/["“”]/.test(data.query) ? data.query : `“${data.query}”`}`;
    const phrases = data.phrases || [];
    $('#results-context').textContent = (phrases.length ? `Tìm nguyên câu: ${phrases.map(p => `“${p}”`).join(', ')} · ` : '')
      + `Sắp xếp theo độ liên quan · ${number.format(data.elapsed_ms)} ms`;
    spelling(data); expanded(data);
    $('#results').replaceChildren(...data.results.map(resultCard));
    if (!data.results.length) {
      const filtered = state.domain || state.type !== 'all';
      const quoted = (data.phrases || []).length > 0;
      const [action, apply] = filtered ? ['Bỏ bộ lọc website và tài liệu', () => { state.domain = ''; state.type = 'all'; }]
        : quoted ? ['Bỏ dấu ngoặc kép, tìm tự do', () => { state.q = state.q.replace(/["“”]/g, ' ').replace(/\s+/g, ' ').trim(); }]
        : ['Tìm với ít nhất một từ', () => { state.mode = 'any'; }];
      $('#results').append(stateCard('Chưa tìm thấy kết quả',
        quoted ? 'Không có trang nào chứa nguyên cụm từ này. Thử bỏ dấu ngoặc kép hoặc rút ngắn cụm từ.' : 'Thử từ khóa ngắn hơn, bỏ bớt bộ lọc hoặc tìm những bài chứa ít nhất một từ.',
        action, () => { apply(); state.exact = ''; state.page = 1; syncControls(); runSearch(); }));
    }
    pagination(data);
    $('#export-menu').hidden = !data.total_hits;
    $('#export-csv').href = '/api/export?' + params({format: 'csv'});
    $('#export-json').href = '/api/export?' + params({format: 'json'});
  } catch (error) {
    if (signal.aborted) return;
    $('#results-summary').textContent = 'Chưa thể tải kết quả';
    $('#results').replaceChildren(stateCard(error.status === 400 ? 'Kiểm tra lại điều kiện tìm kiếm' : 'Kết nối bị gián đoạn', error.message, 'Thử lại', () => runSearch(false), '↻'));
    $('#announcer').textContent = error.message;
  } finally { if (!signal.aborted) $('#results').setAttribute('aria-busy', 'false'); }
}
async function loadStats() {
  try {
    const data = await api('/api/stats');
    $('#document-count').textContent = number.format(data.unique_documents ?? data.documents);
    $('#domain-count').textContent = number.format(data.domains.length);
    const date = dateText(data.indexed_at);
    $('#home-status').textContent = `Dữ liệu đã lập chỉ mục${date ? ' ngày ' + date : ''}. Nội dung mới nhất luôn có tại website gốc.`;
    $('#home-status').classList.remove('error');
    const select = $('#domain'); select.replaceChildren(new Option('Tất cả website', ''));
    for (const d of data.domains) select.append(new Option(`${d.host} (${number.format(d.count)})`, d.host));
    if (state.domain && !data.domains.some(d => d.host === state.domain)) select.append(new Option(state.domain, state.domain));
    select.value = state.domain;
  } catch (error) {
    const root = $('#home-status'); root.classList.add('error');
    root.textContent = 'Chưa kết nối được kho dữ liệu. ';
    const retry = node('button', '', 'Thử lại'); retry.type = 'button'; retry.addEventListener('click', loadStats); root.append(retry);
  }
}
async function openDocument(item) {
  const dialog = $('#document-dialog'), body = $('#document-body');
  documentController?.abort(); documentController = new AbortController(); const {signal} = documentController;
  $('#document-source').textContent = item.domain;
  body.replaceChildren(node('h2', '', item.title || 'Tài liệu')); $('h2', body).id = 'document-title';
  body.append(node('p', 'document-note', 'Đang tải nội dung…')); dialog.showModal();
  try {
    const data = await api('/api/document?id=' + encodeURIComponent(item.id), signal);
    if (signal.aborted) return;
    const heading = node('h2', '', data.title || 'Tài liệu'); heading.id = 'document-title';
    const details = node('div', 'document-details');
    details.append(node('span', '', [data.file_type?.toUpperCase(), dateText(data.published_at)].filter(Boolean).join(' · ')));
    const url = safeUrl(data.url);
    if (url) { const a = node('a', '', 'Mở trang gốc ↗'); a.href = url; a.target = '_blank'; a.rel = 'noopener noreferrer'; details.append(a); }
    const parts = [heading, details];
    if (data.desc) {
      const intro = node('div', 'document-desc'); intro.append(node('strong', '', 'Nội dung giới thiệu (từ các trang liên kết tới): '), node('span', '', data.desc));
      parts.push(intro);
    }
    parts.push(node('div', 'document-content', data.content || 'Trang này chưa được thu thập nội dung; chỉ có phần giới thiệu từ các trang khác.'));
    body.replaceChildren(...parts, node('p', 'document-note', data.truncated ? 'Nội dung dài được rút gọn. Mở trang gốc để đọc đầy đủ.' : 'Đây là văn bản đã thu thập. Định dạng và nội dung mới nhất có tại trang gốc.'));
  } catch (error) {
    if (!signal.aborted) {
      const card = stateCard('Chưa tải được tài liệu', error.message, 'Thử lại', () => { dialog.close(); openDocument(item); });
      $('h3', card).id = 'document-title'; body.replaceChildren(card);
    }
  }
}
function startQuery(q) {
  $$('dialog[open]').forEach(d => d.close());
  closeKeywords();
  state.q = q.trim(); state.page = 1; state.exact = ''; state.syn = ''; syncControls(); runSearch();
}
// Keyword suggestions while typing: ARIA combobox, ↑/↓ to move, Enter to search, Esc to close.
const keywordInput = $('#query'), keywordList = $('#keyword-list');
let keywordTimer, keywordActive = -1, keywordItems = [], keywordTyped = '';
function closeKeywords() {
  clearTimeout(keywordTimer); suggestController?.abort();
  keywordList.hidden = true; keywordList.replaceChildren(); keywordItems = []; keywordActive = -1;
  keywordInput.setAttribute('aria-expanded', 'false'); keywordInput.removeAttribute('aria-activedescendant');
}
function markKeyword(index) {
  keywordActive = index;
  $$('li', keywordList).forEach((li, i) => li.setAttribute('aria-selected', String(i === index)));
  if (index >= 0) {
    const li = keywordList.children[index];
    keywordInput.setAttribute('aria-activedescendant', li.id); li.scrollIntoView({block: 'nearest'});
    keywordInput.value = keywordItems[index].text;
  } else { keywordInput.removeAttribute('aria-activedescendant'); keywordInput.value = keywordTyped; }
}
function showKeywords(items) {
  keywordItems = items; keywordActive = -1;
  if (!items.length || document.activeElement !== keywordInput) { closeKeywords(); return; }
  keywordList.replaceChildren(...items.map((item, i) => {
    const li = node('li'); li.id = `keyword-${i}`; li.setAttribute('role', 'option'); li.setAttribute('aria-selected', 'false');
    const label = node('span'); const [from, to] = item.highlight || [0, 0];
    label.append(item.text.slice(0, from), node('b', '', item.text.slice(from, to)), item.text.slice(to));
    li.append(label, node('small', '', `${number.format(item.documents)} tài liệu`));
    // mousedown keeps focus in the input (no blur before the click is handled).
    li.addEventListener('mousedown', event => { event.preventDefault(); startQuery(item.text); });
    return li;
  }));
  keywordList.hidden = false; keywordInput.setAttribute('aria-expanded', 'true');
}
async function loadKeywords() {
  const typed = keywordInput.value;
  keywordTyped = typed;
  // No suggestions inside "..." phrases or for very long input.
  if (!typed.trim() || typed.length > 100 || (typed.match(/["“”]/g) || []).length % 2) { closeKeywords(); return; }
  suggestController?.abort(); suggestController = new AbortController();
  const {signal} = suggestController;
  try {
    const data = await api('/api/suggest?' + new URLSearchParams({q: typed, size: 8}), signal);
    if (!signal.aborted && keywordInput.value === typed) showKeywords(data.suggestions || []);
  } catch { if (!signal.aborted) closeKeywords(); }
}
keywordInput.addEventListener('input', () => { clearTimeout(keywordTimer); keywordTimer = setTimeout(loadKeywords, 150); });
keywordInput.addEventListener('keydown', event => {
  const open = !keywordList.hidden && keywordItems.length;
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    if (!open) { if (event.key === 'ArrowDown' && keywordInput.value.trim()) { event.preventDefault(); loadKeywords(); } return; }
    event.preventDefault();
    const n = keywordItems.length, step = event.key === 'ArrowDown' ? 1 : -1;
    // -1 = back to what was typed.
    markKeyword(((keywordActive + 1 + step + n + 1) % (n + 1)) - 1);
  } else if (event.key === 'Escape' && open) {
    event.preventDefault(); event.stopPropagation(); markKeyword(-1); closeKeywords();
  } else if (event.key === 'Enter' && open && keywordActive >= 0) {
    event.preventDefault(); startQuery(keywordItems[keywordActive].text);
  }
});
keywordInput.addEventListener('blur', () => setTimeout(closeKeywords, 100));
$('#search-form').addEventListener('submit', event => { event.preventDefault(); startQuery($('#query').value); });
$$('[data-query]').forEach(button => button.addEventListener('click', () => startQuery(button.dataset.query)));
$('#domain').addEventListener('change', event => { state.domain = event.target.value; state.page = 1; runSearch(); });
$('#mode').addEventListener('change', event => { state.mode = event.target.value; state.page = 1; runSearch(); });
$$('input[name=type]').forEach(input => input.addEventListener('change', () => { state.type = input.value; state.page = 1; runSearch(); }));
$('#prf').addEventListener('change', event => { state.prf = event.target.checked ? '1' : ''; state.page = 1; runSearch(); });
$('#reset-filters').addEventListener('click', () => { state.domain = ''; state.type = state.mode = 'all'; state.prf = ''; state.page = 1; syncControls(); runSearch(); });
$('#help-open').addEventListener('click', () => $('#help-dialog').showModal());
$$('[data-close]').forEach(button => button.addEventListener('click', () => button.closest('dialog').close()));
$$('dialog').forEach(dialog => dialog.addEventListener('click', event => {
  const r = dialog.getBoundingClientRect();
  if (event.target === dialog && (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom)) dialog.close();
}));
$('#document-dialog').addEventListener('close', () => documentController?.abort());
document.addEventListener('click', event => { if (!event.target.closest('#export-menu')) $('#export-menu').open = false; });
document.addEventListener('keydown', event => {
  if (event.key === '/' && !event.ctrlKey && !event.metaKey && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName) && !document.querySelector('dialog[open]')) {
    event.preventDefault(); $('#query').focus();
  }
});
window.addEventListener('popstate', () => { fromUrl(); state.q ? runSearch(false) : showHome(); });
fromUrl(); loadStats();
if (state.q) runSearch(false); else showHome();
