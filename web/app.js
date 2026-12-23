'use strict';
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const number = new Intl.NumberFormat('vi-VN');
const state = {q: '', domain: '', type: 'all', mode: 'all', page: 1};
let searchController, documentController;

function node(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}
function fold(s) { return s.normalize('NFD').replace(/\p{M}/gu, '').replace(/đ/g, 'd').replace(/Đ/g, 'D').toLowerCase(); }
function highlight(el, text) {
  const query = state.q.replace(/[“”]/g, '"');
  const phrases = [...query.matchAll(/"([^"]+)"/g)].map(m => fold(m[1]).replace(/\s+/g, ' ').trim()).filter(Boolean);
  const tokens = [...new Set(fold(state.q).match(/[\p{L}\p{N}]+/gu) || [])];
  const parts = text.split(/([\p{L}\p{N}\p{M}]+)/u);
  for (let i = 0; i < parts.length;) {
    let end = -1;
    for (const phrase of phrases) {
      let combined = '';
      for (let j = i; j < Math.min(parts.length, i + phrase.split(' ').length * 2 + 2); j++) {
        combined += parts[j];
        if (fold(combined).replace(/\s+/g, ' ').trim() === phrase && /[\p{L}\p{N}]/u.test(parts[j])) { end = Math.max(end, j); break; }
      }
    }
    if (end >= i) { el.append(node('mark', '', parts.slice(i, end + 1).join(''))); i = end + 1; }
    else { const part = parts[i++]; el.append(tokens.includes(fold(part)) ? node('mark', '', part) : document.createTextNode(part)); }
  }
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
  return new URLSearchParams({...state, ...extra});
}
function syncControls() {
  $('#query').value = state.q;
  $('#domain').value = state.domain;
  $('#mode').value = state.mode;
  $$('input[name=type]').forEach(el => { el.checked = el.value === state.type; });
}
function fromUrl() {
  const p = new URLSearchParams(location.search);
  state.q = (p.get('q') || '').trim().slice(0, 300);
  state.domain = p.get('domain') || '';
  state.mode = ['all', 'any', 'phrase'].includes(p.get('mode')) ? p.get('mode') : 'all';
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
  if (state.mode !== 'all') items.push(['mode', state.mode === 'any' ? 'Ít nhất một từ' : 'Đúng cụm từ', 'all']);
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
  if (item.link_only) meta.append(node('span', '', 'Giới thiệu qua liên kết'));
  if (item.duplicate_count > 1) meta.append(node('span', 'duplicate-note', `Đã gộp ${number.format(item.duplicate_count)} bản trùng`));
  const heading = node('h3');
  const title = node('button', 'result-title'); title.type = 'button';
  const text = node('span'); highlight(text, item.title || item.snippet?.slice(0, 120) || item.url); title.append(text);
  title.addEventListener('click', () => openDocument(item)); heading.append(title);
  const snippet = node('p', 'result-snippet'); highlight(snippet, item.snippet || '');
  const expand = node('button', 'snippet-toggle', 'Xem thêm'); expand.type = 'button';
  expand.setAttribute('aria-expanded', 'false');
  expand.addEventListener('click', () => {
    const expanded = snippet.classList.toggle('expanded');
    expand.textContent = expanded ? 'Thu gọn' : 'Xem thêm';
    expand.setAttribute('aria-expanded', String(expanded));
  });
  const bottom = node('div', 'result-bottom');
  const preview = node('button', '', item.link_only ? 'Xem giới thiệu' : 'Đọc nội dung'); preview.type = 'button';
  preview.addEventListener('click', () => openDocument(item)); bottom.append(preview);
  const url = safeUrl(item.url);
  if (url) { const a = node('a', '', 'Mở trang gốc ↗'); a.href = url; a.target = '_blank'; a.rel = 'noopener noreferrer'; bottom.append(a); }
  row.append(meta, heading, snippet); if ((item.snippet || '').length > 150) row.append(expand); row.append(bottom); return row;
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
  $('#export-menu').hidden = true; skeleton(); filterChips();
  if (scroll) $('#search-form').scrollIntoView({block: 'start', behavior: 'instant'});
  try {
    const data = await api('/api/search?' + params(), signal);
    if (signal.aborted) return;
    if (data.total_hits && state.page > Math.min(data.pages, 1000)) {
      state.page = 1; syncControls(); await runSearch(push); return;
    }
    $('#results-summary').textContent = `${number.format(data.total_hits)} kết quả cho “${data.query}”`;
    $('#results-context').textContent = `Sắp xếp theo độ liên quan · ${number.format(data.elapsed_ms)} ms`;
    $('#results').replaceChildren(...data.results.map(resultCard));
    if (data.suggestion) {
      const suggestion = node('p', 'result-snippet', data.suggestion_type === 'accent' ? 'Tìm với từ khóa có dấu: ' : 'Có phải bạn muốn tìm: ');
      const button = node('button', 'text-button', data.suggestion);
      button.type = 'button';
      button.addEventListener('click', () => startQuery(data.suggestion));
      suggestion.append(button);
      suggestion.setAttribute('role', 'status');
      const keep = node('span', '', ' · Kết quả bên dưới vẫn theo từ khóa bạn đã nhập.');
      suggestion.append(keep);
      $('#results').prepend(suggestion);
    }
    if (!data.results.length) {
      const filtered = state.domain || state.type !== 'all';
      $('#results').append(stateCard('Chưa tìm thấy kết quả', 'Thử từ khóa ngắn hơn, bỏ bớt bộ lọc hoặc tìm những bài chứa ít nhất một từ.', filtered ? 'Bỏ bộ lọc website và tài liệu' : 'Tìm với ít nhất một từ', () => {
        if (filtered) { state.domain = ''; state.type = 'all'; } else { state.mode = 'any'; }
        state.page = 1; syncControls(); runSearch();
      }));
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
    const content = node('div', 'document-content', data.content);
    body.replaceChildren(heading, details, content, node('p', 'document-note', data.truncated ? 'Nội dung dài được rút gọn. Mở trang gốc để đọc đầy đủ.' : 'Đây là văn bản đã thu thập. Định dạng và nội dung mới nhất có tại trang gốc.'));
    if (data.desc) {
      body.insertBefore(node('h3', '', 'Nội dung giới thiệu'), content);
      body.insertBefore(node('div', 'document-content', data.desc), content);
      if (data.desc_truncated) body.insertBefore(node('p', 'document-note', 'Phần giới thiệu dài được rút gọn khi hiển thị.'), content);
      if (data.content) body.insertBefore(node('h3', '', 'Nội dung chính'), content);
    }
    if (data.link_only) body.append(node('p', 'document-note', 'Trang này được biết đến qua liên kết; chưa thu thập nội dung chính.'));
  } catch (error) {
    if (!signal.aborted) {
      const card = stateCard('Chưa tải được tài liệu', error.message, 'Thử lại', () => { dialog.close(); openDocument(item); });
      $('h3', card).id = 'document-title'; body.replaceChildren(card);
    }
  }
}
function startQuery(q) {
  $$('dialog[open]').forEach(d => d.close());
  state.q = q.trim(); state.page = 1; syncControls(); runSearch();
}
// Keyword suggestions (autocomplete) from /api/suggest, as an ARIA combobox.
const typeahead = {timer: 0, controller: null, items: [], active: -1};
function closeSuggestions() {
  clearTimeout(typeahead.timer); typeahead.controller?.abort();
  typeahead.items = []; typeahead.active = -1;
  const list = $('#query-suggestions'); list.hidden = true; list.replaceChildren();
  $('#query').setAttribute('aria-expanded', 'false'); $('#query').removeAttribute('aria-activedescendant');
}
function markActive(index) {
  typeahead.active = index;
  $$('#query-suggestions li').forEach((li, i) => li.setAttribute('aria-selected', String(i === index)));
  if (index >= 0) { $('#query').setAttribute('aria-activedescendant', `suggestion-${index}`); $(`#suggestion-${index}`).scrollIntoView({block: 'nearest'}); }
  else $('#query').removeAttribute('aria-activedescendant');
}
function suggestionItem(text, index, typed) {
  const li = node('li'); li.id = `suggestion-${index}`; li.setAttribute('role', 'option'); li.setAttribute('aria-selected', 'false');
  // Bold the words the user has not typed yet, like most search boxes.
  const tokens = fold(typed).match(/[\p{L}\p{N}]+/gu) || [];
  const span = node('span');
  for (const part of text.split(/(\s+)/)) {
    const typedWord = /\S/.test(part) && tokens.some(t => fold(part).startsWith(t));
    span.append(typedWord || !/\S/.test(part) ? document.createTextNode(part) : node('strong', '', part));
  }
  li.append(span);
  li.addEventListener('mousedown', event => event.preventDefault());
  li.addEventListener('click', () => { closeSuggestions(); startQuery(text); });
  return li;
}
async function loadSuggestions(typed) {
  typeahead.controller?.abort(); typeahead.controller = new AbortController();
  const {signal} = typeahead.controller;
  try {
    const data = await api('/api/suggest?' + new URLSearchParams({q: typed}), signal);
    if (signal.aborted || $('#query').value.trim() !== typed || document.activeElement !== $('#query')) return;
    typeahead.items = data.suggestions; typeahead.active = -1;
    const list = $('#query-suggestions');
    list.replaceChildren(...data.suggestions.map((text, i) => suggestionItem(text, i, typed)));
    list.hidden = !data.suggestions.length;
    $('#query').setAttribute('aria-expanded', String(!list.hidden));
  } catch { if (!signal.aborted) closeSuggestions(); }
}
$('#query').addEventListener('input', () => {
  clearTimeout(typeahead.timer);
  const typed = $('#query').value.trim();
  if ([...typed].length < 2 || /["“”]/.test(typed)) { closeSuggestions(); return; }
  typeahead.timer = setTimeout(() => loadSuggestions(typed), 150);
});
$('#query').addEventListener('keydown', event => {
  const count = typeahead.items.length;
  if ($('#query-suggestions').hidden || !count) return;
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault();
    markActive(event.key === 'ArrowDown' ? (typeahead.active + 1) % count : (typeahead.active - 1 + count) % count);
  } else if (event.key === 'Enter' && typeahead.active >= 0) {
    event.preventDefault(); const text = typeahead.items[typeahead.active]; closeSuggestions(); startQuery(text);
  } else if (event.key === 'Escape') { event.preventDefault(); closeSuggestions(); }
});
$('#query').addEventListener('blur', closeSuggestions);
$('#search-form').addEventListener('submit', event => { event.preventDefault(); closeSuggestions(); startQuery($('#query').value); });
$$('[data-query]').forEach(button => button.addEventListener('click', () => startQuery(button.dataset.query)));
$('#domain').addEventListener('change', event => { state.domain = event.target.value; state.page = 1; runSearch(); });
$('#mode').addEventListener('change', event => { state.mode = event.target.value; state.page = 1; runSearch(); });
$$('input[name=type]').forEach(input => input.addEventListener('change', () => { state.type = input.value; state.page = 1; runSearch(); }));
$('#reset-filters').addEventListener('click', () => { state.domain = ''; state.type = state.mode = 'all'; state.page = 1; syncControls(); runSearch(); });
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
