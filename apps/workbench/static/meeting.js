/* Civic Records Workbench — meeting workspace.
 * All data from processor runs and source documents is untrusted: it is inserted with
 * textContent / attribute setters only, never as HTML. No external requests are made. */
'use strict';

(() => {
  const body = document.body;
  const MEETING = body.dataset.meetingId;
  const CSRF = body.dataset.csrf;
  const $ = (id) => document.getElementById(id);
  const enc = encodeURIComponent;

  const state = {
    data: null, runId: null, selected: null, detail: null, exportItems: new Set(), exportAttachments: new Map(),
    preview: null, page: 1, mode: 'pages', jobTimer: null, lastJobId: null, jobErrors: 0, jobHideTimer: null,
    otherJobTimer: null,
  };
  const JOB_POLL_MS = 1000;
  const JOB_MAX_ERRORS = 5;
  const JOB_DONE_HIDE_MS = 15000;

  // ------------------------------------------------------------ helpers
  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else if (key === 'dataset') Object.assign(node.dataset, value);
      else node.setAttribute(key, value === true ? '' : String(value));
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }
  const chip = (text, status) => el('span', { class: `chip status-${status || 'none'}`, text });
  const pages = (a, b) => (a == null ? 'pages unresolved' : (a === b ? `p. ${a}` : `pp. ${a}–${b ?? '?'}`));
  const human = (s) => String(s || '').replaceAll('_', ' ');
  // Effective review statuses come from the operator review log (via /api); processor findings such
  // as "needs_review" are shown only in the labelled audit sections.
  const STATUS_LABEL = {
    unresolved: 'unresolved', confirmed: 'confirmed', manually_associated: 'manually associated', rejected: 'rejected',
    resolved_embedded: 'resolved: embedded attachment', resolved_supporting: 'resolved: supporting document',
    dismissed: 'dismissed', reviewed: 'reviewed', not_applicable: 'nothing to review', not_exported: 'not exported',
    exported_unverified: 'exported (unverified)',
  };
  const ASSOCIATION_STATUS = { unreviewed: 'unresolved', operator_confirmed: 'confirmed', operator_associated: 'manually_associated', operator_rejected: 'rejected' };
  const label = (s) => STATUS_LABEL[s] || human(s);
  const assocStatus = (decision) => (decision ? ASSOCIATION_STATUS[decision.state] || 'unresolved' : 'unresolved');
  const statusChip = (prefix, s) => chip(`${prefix}${label(s)}`, s);
  const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const bytes = (n) => (n == null ? '' : n > 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

  async function api(path, options = {}) {
    const init = { credentials: 'same-origin', headers: { 'X-CSRF-Token': CSRF, Accept: 'application/json' }, ...options };
    if (options.json !== undefined) {
      init.body = JSON.stringify(options.json);
      init.headers['Content-Type'] = 'application/json';
      init.method = init.method || 'POST';
    }
    const response = await fetch(path, init);
    let payload = null;
    try { payload = await response.json(); } catch (_) { /* non-JSON error */ }
    if (!response.ok || !payload || payload.ok === false) {
      const error = (payload && payload.error) || {};
      const err = new Error(error.message || `Request failed (${response.status})`);
      err.code = error.code; err.details = error.details;
      throw err;
    }
    return payload;
  }

  function flash(message, ok = false) {
    const box = $('flash');
    $('flash-text').textContent = message;
    box.className = ok ? 'flash ok' : 'flash';
    box.hidden = false;
    clearTimeout(flash.timer);
    flash.timer = setTimeout(() => { box.hidden = true; }, ok ? 5000 : 12000);
  }
  function clearFlash() { clearTimeout(flash.timer); $('flash').hidden = true; }
  const report = (err) => flash(err.code ? `${err.message} [${err.code}]` : err.message);

  // ------------------------------------------------------------ load
  async function load(runId) {
    const query = runId ? `?run=${enc(runId)}` : '';
    const data = await api(`/api/meetings/${enc(MEETING)}${query}`);
    state.data = data;
    state.runId = data.run_id;
    renderRuns();
    renderDocuments();
    renderTree();
    renderRunIssues();
    renderCounts();
    const active = data.active_job;
    if (active && active.meeting_id === MEETING) watchJob(active.job_id);
    else if (active) watchOtherMeeting(active);
    else if (!state.jobTimer) $('start-processing').disabled = false;
    if (state.selected && data.run) selectItem(state.selected, { keepPreview: true }).catch(() => {});
  }

  function renderCounts() {
    const d = state.data;
    $('doc-count').textContent = d.documents.length;
    const rc = d.review ? d.review.counts : null;
    $('review-count').textContent = rc ? rc.outstanding : 0;
    $('open-review').title = rc ? `${rc.unresolved_candidates} unresolved external candidate(s), ${rc.unresolved_declarations} unresolved appendix declaration(s), ${rc.unassociated_documents} supporting document(s) without an item` : '';
    $('export-count').textContent = state.exportItems.size + state.exportAttachments.size;
    $('open-export').disabled = !d.run || (state.exportItems.size + state.exportAttachments.size) === 0;
    const c = d.run ? d.run.counts : null;
    $('run-counts').textContent = c ? `${c.items_exported}/${c.items_detected} items · ${c.embedded_attachments} attachments` : '';
  }

  function renderRuns() {
    const select = $('run-select');
    select.replaceChildren();
    if (!state.data.runs.length) select.append(el('option', { value: '', text: 'No processed runs' }));
    for (const run of state.data.runs) {
      const stats = run.stats ? ` · ${run.stats.items_exported}/${run.stats.items_detected} items` : '';
      select.append(el('option', { value: run.run_id, selected: run.run_id === state.runId, text: `${run.run_id} · ${human(run.status)}${stats}` }));
    }
    select.disabled = !state.data.runs.length;
  }

  // ------------------------------------------------------------ tree
  function treeNode(node, depth) {
    const isSection = node.section !== undefined;
    const children = node.children || [];
    const li = el('li', { role: 'treeitem', class: isSection ? 'tree-section' : 'tree-item', 'aria-level': depth,
      'aria-expanded': children.length ? 'true' : null, dataset: isSection ? { section: node.section } : { item: node.item } });
    const toggle = el('button', { type: 'button', class: 'tree-toggle', 'aria-label': 'Collapse or expand', 'aria-hidden': children.length ? null : 'true', tabindex: children.length ? null : '-1', text: '▾' });
    toggle.addEventListener('click', () => setExpanded(li, li.getAttribute('aria-expanded') !== 'true'));
    const row = el('div', { class: 'tree-row' }, toggle);
    if (isSection) {
      row.append(el('span', { class: 'tree-label', text: node.title }));
    } else {
      const exportable = node.status === 'exported';
      const box = el('input', { type: 'checkbox', 'aria-label': `Select item ${node.item} for export`, disabled: !exportable, checked: state.exportItems.has(node.item) });
      box.addEventListener('change', () => { box.checked ? state.exportItems.add(node.item) : state.exportItems.delete(node.item); renderCounts(); });
      const meta = el('span', { class: 'tree-meta' }, el('span', { text: pages(node.start_page, node.end_page) }));
      if (node.embedded_attachments) meta.append(el('span', { text: `${node.embedded_attachments} att.` }));
      const sum = itemSummary(node.item);
      if (sum) {
        if (sum.unresolved_candidates) meta.append(chip(`${count(sum.unresolved_candidates, 'external candidate', 'external candidates')} unresolved`, 'unresolved'));
        if (sum.unresolved_declarations) meta.append(chip(`${count(sum.unresolved_declarations, 'appendix', 'appendices')} unresolved`, 'unresolved'));
        if (sum.confirmed) meta.append(chip(`${sum.confirmed} confirmed`, 'confirmed'));
        if (sum.manually_associated) meta.append(chip(`${sum.manually_associated} manually associated`, 'manually_associated'));
        if (sum.resolved_declarations) meta.append(chip(`${count(sum.resolved_declarations, 'appendix', 'appendices')} resolved`, 'resolved_embedded'));
        if (sum.rejected) meta.append(chip(`${sum.rejected} rejected`, 'rejected'));
      }
      if (node.attachment_issues) meta.append(chip(`${node.attachment_issues} attachment issue`, 'needs_review'));
      if (node.status !== 'exported') meta.append(chip(node.status, node.status));
      const label = el('button', { type: 'button', class: 'tree-label', 'aria-current': state.selected === node.item ? 'true' : null },
        el('span', {}, el('span', { class: 'tree-num', text: node.item }), el('span', { class: 'tree-title', text: node.title || '(title unavailable — boundary needs review)' })), meta);
      label.addEventListener('click', () => selectItem(node.item).catch(report));
      row.append(box, label);
    }
    li.append(row);
    if (children.length) li.append(el('ul', { role: 'group' }, children.map((child) => treeNode(child, depth + 1))));
    return li;
  }

  function setExpanded(li, open) {
    li.setAttribute('aria-expanded', open ? 'true' : 'false');
    const group = li.querySelector(':scope > ul');
    if (group) group.hidden = !open;
    const toggle = li.querySelector(':scope > .tree-row > .tree-toggle');
    if (toggle) toggle.textContent = open ? '▾' : '▸';
  }

  function renderTree() {
    const tree = $('agenda-tree');
    tree.replaceChildren(...(state.data.tree || []).map((node) => treeNode(node, 1)));
    $('tree-empty').hidden = Boolean(state.data.tree && state.data.tree.length);
    filterTree();
  }

  function filterTree() {
    const query = $('tree-search').value.trim().toLowerCase();
    const items = [...document.querySelectorAll('#agenda-tree li')];
    if (!query) { items.forEach((li) => { li.hidden = false; }); return; }
    items.forEach((li) => { li.hidden = true; });
    for (const li of document.querySelectorAll('#agenda-tree li.tree-item')) {
      const text = li.querySelector(':scope > .tree-row .tree-label').textContent.toLowerCase();
      if (text.includes(query)) {
        let node = li;
        while (node && node.id !== 'agenda-tree') {
          if (node.tagName === 'LI') { node.hidden = false; setExpanded(node, true); }
          node = node.parentElement;
        }
        li.querySelectorAll('li').forEach((child) => { child.hidden = false; });
      }
    }
  }

  // ------------------------------------------------------------ item details
  async function selectItem(number, { keepPreview = false } = {}) {
    state.selected = number;
    document.querySelectorAll('#agenda-tree .tree-label[aria-current]').forEach((n) => n.removeAttribute('aria-current'));
    const li = document.querySelector(`#agenda-tree li[data-item="${CSS.escape(number)}"] > .tree-row > .tree-label`);
    if (li) li.setAttribute('aria-current', 'true');
    const node = findNode(number);
    if (!node || node.status !== 'exported') {
      renderSkipped(node, keepPreview);
      return;
    }
    const detail = await api(`/api/meetings/${enc(MEETING)}/runs/${enc(state.runId)}/items/${enc(number)}`);
    state.detail = detail;
    renderDetail(detail);
    if (!keepPreview) {
      const m = detail.metadata.source;
      setPreview({ kind: 'item', label: `Item ${number}`, filename: detail.agenda.filename, first: m.start_page, last: m.end_page, item: number });
    }
  }

  function findNode(number, nodes = state.data.tree || []) {
    for (const node of nodes) {
      if (node.item === number) return node;
      const found = findNode(number, node.children || []);
      if (found) return found;
    }
    return null;
  }

  function itemSummary(item) {
    return (state.data.review && state.data.review.items && state.data.review.items[item]) || null;
  }

  function declarationsFor(item) {
    return ((state.data.review && state.data.review.appendix_declarations) || []).filter((d) => d.item === item);
  }

  function decisionsForItem(item) {
    return Object.values((state.data.review && state.data.review.decisions) || {}).filter((d) => d.item === item && d.state !== 'unreviewed');
  }

  function renderSkipped(node, keepPreview = false) {
    state.detail = null;
    const box = $('item-details');
    box.replaceChildren();
    if (!node) { box.append(el('p', { class: 'empty', text: 'Item not found in this run.' })); return; }
    box.append(el('p', { class: 'eyebrow', text: `Item ${node.item}${node.parent_item ? ` · child of ${node.parent_item}` : ''}` }),
      el('h3', { class: 'detail-title', text: node.title || '(title unavailable — boundary needs review)' }),
      el('div', { class: 'chips' }, chip(human(node.status), node.status), chip('no package exported', 'needs_review')),
      el('p', { class: 'muted', text: `Candidate ${pages(node.start_page, node.end_page)}. No package was exported because ${node.status === 'failed' ? 'extraction failed' : 'the outline boundary is ambiguous'}; review the original pages.` }));
    if (node.issues && node.issues.length) box.append(el('ul', { class: 'plain small' }, node.issues.map((i) => el('li', { text: human(i) }))));
    if (node.error) box.append(el('p', { class: 'notice error', text: `${node.error.code}: ${node.error.message}` }));
    const decided = decisionsForItem(node.item);
    if (decided.length) {
      box.append(el('h3', { text: 'Association decisions' }), el('ul', { class: 'list' }, decided.map((r) => el('li', {},
        el('div', { class: 'row' }, el('strong', { text: r.document.filename }), statusChip('', assocStatus(r))),
        r.evidence_note ? el('p', { class: 'small', text: `${r.evidence_note}${r.source_page ? ` — evidence p. ${r.source_page}` : ''}` }) : null,
        el('div', { class: 'row-actions' }, clearButton(node.item, r.document.filename, r))))));
    }
    box.append(el('div', { class: 'row-actions' },
      el('button', { type: 'button', class: 'btn small', text: 'Associate a supporting document…', onclick: () => openReview({ action: 'associate', item: node.item, page: node.start_page }) })));
    if (node.start_page && !keepPreview) {
      setPreview({ kind: 'item', label: `Item ${node.item} (unverified range)`, filename: state.data.run.source.filename, first: node.start_page, last: node.end_page || node.start_page, item: null });
    }
  }

  function reviewStateFor(item, sha) {
    return (state.detail.reviews || []).find((r) => r.association_key === `${item}|${sha}`);
  }

  function renderDetail(detail) {
    const meta = detail.metadata;
    const s = meta.source;
    const box = $('item-details');
    box.replaceChildren();
    box.append(el('p', { class: 'eyebrow', text: `Item ${meta.item}${meta.parent_item ? ` · child of ${meta.parent_item}` : ''}` }),
      el('h3', { class: 'detail-title', text: meta.title || '(no title)' }),
      reviewChips(detail),
      el('dl', { class: 'kv' },
        el('dt', { text: 'Original pages' }), el('dd', { text: `${pages(s.start_page, s.end_page)} of ${s.source.filename} (physical, 1-based)` }),
        el('dt', { text: 'Start evidence' }), el('dd', { text: human(meta.boundary_evidence) }),
        el('dt', { text: 'End evidence' }), el('dd', { text: human(meta.end_boundary_evidence) }),
        el('dt', { text: 'Source SHA-256' }), el('dd', { class: 'mono small', text: s.source.sha256 }),
        el('dt', { text: 'Official URL' }), el('dd', { text: s.source.source_url || 'not recorded' }),
        el('dt', { text: 'Pages without text' }), el('dd', { text: s.pages_without_text.length ? s.pages_without_text.join(', ') : 'none' })));
    const family = el('div', { class: 'chips' });
    if (meta.parent_item) family.append(el('button', { type: 'button', class: 'btn small', text: `Parent ${meta.parent_item}`, onclick: () => selectItem(meta.parent_item).catch(report) }));
    for (const child of meta.child_items || []) family.append(el('button', { type: 'button', class: 'btn small', text: `Child ${child}`, onclick: () => selectItem(child).catch(report) }));
    if (family.childElementCount) box.append(el('h3', { text: 'Hierarchy' }), family);

    box.append(el('h3', { text: `Embedded attachments (${meta.embedded_attachments.length})` }));
    if (!meta.embedded_attachments.length) box.append(el('p', { class: 'empty', text: 'None detected in the outline.' }));
    const list = el('ul', { class: 'list' });
    for (const att of meta.embedded_attachments) {
      const key = `${meta.item}|${att.folder}`;
      const add = el('input', { type: 'checkbox', checked: state.exportAttachments.has(key), 'aria-label': `Add ${att.folder} to export separately` });
      add.addEventListener('change', () => { add.checked ? state.exportAttachments.set(key, { item: meta.item, folder: att.folder }) : state.exportAttachments.delete(key); renderCounts(); });
      list.append(el('li', {},
        el('div', { class: 'row' }, el('strong', { text: att.title }), el('span', { class: 'muted small', text: pages(att.start_page, att.end_page) })),
        el('div', { class: 'row-actions' },
          el('button', { type: 'button', class: 'btn small', text: 'Preview', onclick: () => setPreview({ kind: 'attachment', label: `Item ${meta.item} · ${att.title}`, filename: s.source.filename, first: att.start_page, last: att.end_page, item: meta.item, attachment: att.folder }) }),
          el('label', { class: 'check small' }, add, 'Export separately'))));
    }
    box.append(list);
    if (meta.attachment_issues.length) {
      box.append(el('h3', { text: 'Attachment issues' }), el('ul', { class: 'plain small' }, meta.attachment_issues.map((a) => el('li', { text: `${a.title} — ${human(a.issue)}${a.start_page ? ` (p. ${a.start_page})` : ''}` }))));
    }

    const openCandidates = meta.external_candidates.filter((c) => assocStatus(reviewStateFor(meta.item, c.sha256)) === 'unresolved').length;
    box.append(el('h3', { text: `External supporting documents (${meta.external_candidates.length}${meta.external_candidates.length ? ` · ${openCandidates} unresolved` : ''})` }));
    if (!meta.external_candidates.length) box.append(el('p', { class: 'empty', text: 'No external candidates for this item.' }));
    const ext = el('ul', { class: 'list' });
    for (const cand of meta.external_candidates) {
      const decision = reviewStateFor(meta.item, cand.sha256);
      const status = assocStatus(decision);
      ext.append(el('li', {},
        el('div', { class: 'row' }, el('strong', { text: `Appendix ${cand.appendix} → ${cand.filename}` }), statusChip('', status)),
        el('p', { class: 'quote', text: cand.declaration }),
        el('p', { class: 'muted small', text: `Declared on agenda p. ${cand.source_page}; match basis: ${human(cand.match_basis)}` }),
        decision ? el('p', { class: 'small', text: `Decision ${decision.recorded_at}: ${decision.evidence_note || '(no note)'}${decision.source_page ? ` — evidence p. ${decision.source_page}` : ''}` }) : null,
        el('div', { class: 'row-actions' },
          el('button', { type: 'button', class: 'btn small', text: 'Preview document', onclick: () => previewDocument(cand.filename) }),
          el('button', { type: 'button', class: 'btn small', text: 'Show declaration page', onclick: () => setPreview({ kind: 'page', label: `Declaration of Appendix ${cand.appendix}`, filename: s.source.filename, first: cand.source_page, last: cand.source_page }) }),
          status === 'confirmed' ? null : el('button', { type: 'button', class: 'btn small', text: 'Confirm', onclick: () => openReview({ action: 'confirm', item: meta.item, document: cand.filename, page: cand.source_page }) }),
          status === 'rejected' ? null : el('button', { type: 'button', class: 'btn small danger', text: 'Reject', onclick: () => openReview({ action: 'reject', item: meta.item, document: cand.filename, page: cand.source_page }) }),
          clearButton(meta.item, cand.filename, decision))));
    }
    box.append(ext);
    const candidateShas = new Set(meta.external_candidates.map((c) => c.sha256));
    const manual = (detail.reviews || []).filter((r) => !candidateShas.has(r.document.sha256) && r.state !== 'unreviewed');
    if (manual.length) {
      box.append(el('h3', { text: `Manual associations (${manual.length})` }), el('ul', { class: 'list' }, manual.map((r) => el('li', {},
        el('div', { class: 'row' }, el('strong', { text: r.document.filename }), statusChip('', assocStatus(r))),
        r.evidence_note ? el('p', { class: 'small', text: `${r.evidence_note}${r.source_page ? ` — evidence p. ${r.source_page}` : ''}` }) : null,
        el('div', { class: 'row-actions' },
          el('button', { type: 'button', class: 'btn small', text: 'Preview document', onclick: () => previewDocument(r.document.filename) }),
          r.source_page ? el('button', { type: 'button', class: 'btn small', text: 'Show evidence page', onclick: () => setPreview({ kind: 'page', label: `Evidence for ${r.document.filename}`, filename: s.source.filename, first: r.source_page, last: r.source_page }) }) : null,
          clearButton(meta.item, r.document.filename, r))))));
    }
    const declarations = detail.declarations || [];
    if (declarations.length) {
      const open = declarations.filter((d) => d.declaration_status === 'unresolved').length;
      box.append(el('h3', { text: `Appendix declarations (${declarations.length} · ${open} unresolved)` }),
        el('ul', { class: 'list' }, declarations.map((d) => declarationRow(d, s.source.filename))));
    }
    box.append(el('div', { class: 'row-actions' },
      el('button', { type: 'button', class: 'btn small', text: 'Associate a supporting document…', onclick: () => openReview({ action: 'associate', item: meta.item, page: s.start_page }) })));
    box.append(auditSection(detail));
  }

  function reviewChips(detail) {
    // Three separate review dimensions; none of them means "verified".
    const sum = detail.review_summary || {};
    return el('div', { class: 'chips' },
      chip(`boundaries: ${human(detail.metadata.status)}`, 'needs_review'),
      statusChip('attachments: ', sum.attachment_review || 'not_applicable'),
      chip(`extraction: ${human(sum.extraction_review || detail.metadata.review_status)}`, 'unreviewed'),
      statusChip('research: ', sum.research_review || 'not_exported'));
  }

  function declarationRow(d, agendaFile, { inQueue = false } = {}) {
    const decision = d.decision;
    const resolved = d.declaration_status !== 'unresolved';
    let what = '';
    if (decision && resolved) {
      const att = decision.embedded_attachment;
      if (att) what = `embedded ${att.folder} “${att.title || ''}” (${pages(att.start_page, att.end_page)})`;
      else if (decision.document) what = decision.document.filename;
    }
    const close = () => { if (inQueue) $('queue-dialog').close(); };
    return el('li', {},
      el('div', { class: 'row' }, el('strong', { text: `${inQueue ? `Item ${d.item} · ` : ''}Appendix ${d.appendix}` }), statusChip('', d.declaration_status)),
      el('p', { class: 'quote', text: d.declaration }),
      el('p', { class: 'muted small', text: `Declared on agenda p. ${(d.source_pages || []).join(', ')}${resolved ? '' : ' — the processor found no embedded bookmark or supplied file naming this appendix'}` }),
      decision && resolved ? el('p', { class: 'small', text: `${label(d.declaration_status)}${what ? `: ${what}` : ''}${decision.evidence_note ? ` — ${decision.evidence_note}` : ''}${decision.source_page ? ` (evidence p. ${decision.source_page})` : ''}` }) : null,
      d.lapsed_reason ? el('p', { class: 'notice warn small', text: 'An earlier resolution by a supporting document no longer applies because that association was cleared or rejected.' }) : null,
      !resolved && d.suggestions && d.suggestions.length ? el('ul', { class: 'plain small' }, d.suggestions.map((h) => el('li', {},
        `Suggestion (${human(h.basis)}): ${h.folder} “${h.title}” ${pages(h.start_page, h.end_page)} `,
        el('button', { type: 'button', class: 'btn small', text: 'Preview', onclick: () => { close(); setPreview({ kind: 'attachment', label: `Item ${d.item} · ${h.title}`, filename: agendaFile, first: h.start_page, last: h.end_page, item: d.item, attachment: h.folder }); } }),
        ' ',
        el('button', { type: 'button', class: 'btn small', text: 'Resolve with this attachment…', onclick: () => openDeclaration(d, { action: 'resolve_embedded', attachment: h.folder }) })))) : null,
      el('div', { class: 'row-actions' },
        inQueue ? el('button', { type: 'button', class: 'btn small', text: 'Open item', onclick: () => { close(); selectItem(d.item).catch(report); } }) : null,
        el('button', { type: 'button', class: 'btn small', text: 'Show declaration page', onclick: () => { close(); setPreview({ kind: 'page', label: `Declaration of Appendix ${d.appendix}`, filename: agendaFile, first: d.source_pages[0], last: d.source_pages[0] }); } }),
        resolved ? null : el('button', { type: 'button', class: 'btn small', text: 'Resolve with embedded attachment…', onclick: () => openDeclaration(d, { action: 'resolve_embedded' }) }),
        resolved ? null : el('button', { type: 'button', class: 'btn small', text: 'Resolve with supporting document…', onclick: () => openReview({ action: 'associate', item: d.item, page: d.source_pages[0], appendix: d.appendix }) }),
        resolved ? null : el('button', { type: 'button', class: 'btn small', text: 'Dismiss…', onclick: () => openDeclaration(d, { action: 'dismiss' }) }),
        decision && decision.state !== 'unresolved' ? el('button', { type: 'button', class: 'btn small', text: 'Clear decision', onclick: () => openDeclaration(d, { action: 'clear' }) }) : null));
  }

  function auditSection(detail) {
    // Original processor findings for this run (immutable) and the append-only review history.
    const meta = detail.metadata;
    const box = el('details', { class: 'audit' }, el('summary', { text: 'Original processor findings and review history (audit)' }));
    box.append(el('p', { class: 'muted audit-note', text: 'Recorded by the processor when this run was created and never changed. Current statuses above come from operator decisions in the review log.' }),
      el('ul', { class: 'plain small' },
        el('li', { text: `Item status: ${human(meta.status)} · review status: ${human(meta.review_status)}` }),
        ...meta.external_candidates.map((c) => el('li', { text: `External candidate: Appendix ${c.appendix} → ${c.filename} — ${human(c.status)} (match: ${human(c.match_basis)}, agenda p. ${c.source_page})` })),
        ...meta.unresolved_appendix_declarations.map((d) => el('li', { text: `Appendix ${d.appendix} declaration — ${human(d.status)} (agenda p. ${d.source_pages.join(', ')})` }))));
    const history = detail.history || [];
    box.append(el('h4', { text: `Review history (${history.length}, oldest first)` }));
    if (!history.length) box.append(el('p', { class: 'empty small', text: 'No decisions recorded for this item.' }));
    else {
      box.append(el('ol', { class: 'plain small' }, history.map((h) => {
        let target = h.document ? h.document.filename : '';
        if (h.kind === 'appendix_declaration') target = `Appendix ${h.appendix}${h.embedded_attachment ? ` → ${h.embedded_attachment.folder}` : h.document ? ` → ${h.document.filename}` : ''}`;
        return el('li', { text: `${h.recorded_at} · ${human(h.action)} → ${human(h.state)} · ${target}${h.evidence_note ? ` · “${h.evidence_note}”` : ''}${h.source_page ? ` (p. ${h.source_page})` : ''}${h.operator ? ` · ${h.operator}` : ''}${h.supersedes_review_id ? ` · supersedes ${h.supersedes_review_id}` : ''}` });
      })));
    }
    return box;
  }

  function renderRunIssues() {
    const box = $('run-issues-body');
    const run = state.data.run;
    box.replaceChildren();
    if (!run) { box.append(el('p', { class: 'empty', text: 'No run loaded.' })); return; }
    const c = run.counts;
    const review = state.data.review;
    const rc = review ? review.counts : null;
    const open = rc ? rc.unresolved_candidates + rc.unresolved_declarations : 0;
    box.append(el('div', { class: 'chips' }, chip(human(run.status), run.status === 'candidate_export_complete' ? 'completed' : 'partial'),
      rc ? chip(open ? `attachments: ${open} unresolved` : 'attachments: reviewed', open ? 'unresolved' : 'reviewed') : null,
      chip(`extraction: ${human(run.review_status)}`, 'unreviewed')),
      el('dl', { class: 'kv' },
        el('dt', { text: 'Agenda' }), el('dd', { text: `${run.source.filename} · ${run.source.pages} pages` }),
        el('dt', { text: 'Items' }), el('dd', { text: `${c.items_exported} exported / ${c.items_detected} detected · ${c.items_skipped} skipped · ${c.items_failed} failed` }),
        el('dt', { text: 'Attachments' }), el('dd', { text: `${c.embedded_attachments} embedded · ${c.attachment_issues} issues` }),
        el('dt', { text: 'Coverage' }), el('dd', { text: `${c.pages_in_exported_items} of ${c.agenda_pages} pages in items · ${c.uncovered_pages} uncovered` }),
        el('dt', { text: 'Processing' }), el('dd', { text: `${run.processing.elapsed_seconds ?? '?'} s · PyMuPDF ${run.processing.pymupdf || '?'}` })));
    if (run.uncovered_page_ranges.length) {
      box.append(el('h3', { text: 'Uncovered pages' }), el('ul', { class: 'list' }, run.uncovered_page_ranges.map((r) => el('li', {},
        el('div', { class: 'row' }, el('span', { text: pages(r.start_page, r.end_page) }), el('button', { type: 'button', class: 'btn small', text: 'Preview', onclick: () => setPreview({ kind: 'range', label: 'Uncovered pages', filename: run.source.filename, first: r.start_page, last: r.end_page }) })),
        r.structural_bookmarks && r.structural_bookmarks.length ? el('p', { class: 'muted small', text: `Outline: ${r.structural_bookmarks.join(' · ')}` }) : null))));
    }
    const declarations = review ? review.appendix_declarations : [];
    if (declarations.length) {
      const pending = declarations.filter((d) => d.declaration_status === 'unresolved');
      box.append(el('h3', { text: `Appendix declarations (${pending.length} unresolved of ${declarations.length})` }), el('ul', { class: 'list' }, declarations.map((d) => el('li', {},
        el('div', { class: 'row' }, el('strong', { text: `Item ${d.item} · Appendix ${d.appendix}` }), statusChip('', d.declaration_status), el('button', { type: 'button', class: 'btn small', text: 'Open item', onclick: () => selectItem(d.item).catch(report) })),
        el('p', { class: 'quote', text: d.declaration }), el('p', { class: 'muted small', text: `agenda p. ${d.source_pages.join(', ')}` })))));
    }
    const docs = run.supporting || [];
    if (docs.length) {
      box.append(el('h3', { text: 'Supporting documents' }), el('ul', { class: 'list' }, docs.map((d) => {
        const decided = Object.values((review && review.decisions) || {}).filter((r) => r.document.sha256 === d.sha256);
        const chips = el('div', { class: 'chips' });
        decided.filter((r) => ['confirmed', 'manually_associated'].includes(assocStatus(r))).forEach((r) => chips.append(statusChip(`item ${r.item}: `, assocStatus(r))));
        ((review && review.candidates) || []).filter((c) => c.sha256 === d.sha256 && c.attachment_status === 'unresolved').forEach((c) => chips.append(statusChip(`item ${c.item}: `, 'unresolved')));
        decided.filter((r) => assocStatus(r) === 'rejected').forEach((r) => chips.append(statusChip(`item ${r.item}: `, 'rejected')));
        if (!chips.childElementCount) chips.append(statusChip('', 'unresolved'));
        return el('li', {},
          el('div', { class: 'row' }, el('strong', { text: d.filename }), chips),
          el('p', { class: 'muted small', text: `${d.pages} pages · outline issues: ${(d.outline_issues || []).length}` }),
          el('div', { class: 'row-actions' }, el('button', { type: 'button', class: 'btn small', text: 'Preview', onclick: () => previewDocument(d.filename) })));
      })));
    }
    if (docs.length || run.unresolved_appendix_declarations.length) {
      // Original processor findings for the run, kept for audit and never edited.
      box.append(el('details', { class: 'audit' }, el('summary', { text: 'Original processor findings (audit)' }),
        el('p', { class: 'muted audit-note', text: 'As recorded by the processor for this run. These are not current statuses; operator decisions supersede them.' }),
        el('ul', { class: 'plain small' },
          ...docs.map((d) => el('li', { text: `${d.filename}: ${human(d.association_status)} · candidate items: ${(d.candidate_items || []).join(', ') || 'none'}` })),
          ...run.unresolved_appendix_declarations.map((d) => el('li', { text: `Item ${d.item} · Appendix ${d.appendix}: ${human(d.status)} (agenda p. ${d.source_pages.join(', ')})` })))));
    }
    if (run.skipped.length || run.failed.length) {
      const row = (entry, status, reason) => el('li', {},
        el('div', { class: 'row' }, el('strong', { text: `${entry.item} ${entry.title || '(title unavailable)'}` }), chip(status, status)),
        el('p', { class: 'muted small', text: `${pages(entry.start_page, entry.end_page)} — ${reason}` }),
        el('div', { class: 'row-actions' }, el('button', { type: 'button', class: 'btn small', text: 'Open item', onclick: () => selectItem(entry.item).catch(report) })));
      box.append(el('h3', { text: `Skipped or failed items (${run.skipped.length + run.failed.length})` }), el('ul', { class: 'list' },
        [...run.skipped.map((e) => row(e, 'skipped', (e.issues || []).map(human).join(', ') || 'ambiguous boundary')),
          ...run.failed.map((e) => row(e, 'failed', e.error ? `${e.error.code}: ${e.error.message || ''}` : 'extraction failed'))]));
    }
    if (run.warnings.length) box.append(el('h3', { text: 'Processor warnings' }), el('ul', { class: 'plain small' }, run.warnings.map((w) => el('li', { text: w }))));
  }

  // ------------------------------------------------------------ preview
  function previewDocument(filename) {
    const doc = state.data.documents.find((d) => d.filename === filename);
    setPreview({ kind: 'document', label: filename, filename, first: 1, last: (doc && doc.pages) || 1 });
  }

  function setPreview(preview) {
    state.preview = preview;
    state.page = preview.first;
    $('preview-title').textContent = preview.label;
    $('preview-empty').hidden = true;
    showPage();
    if (state.mode === 'text') loadText();
  }

  function docPages(filename) {
    const doc = state.data.documents.find((d) => d.filename === filename);
    return doc && doc.pages ? doc.pages : null;
  }

  function showPage() {
    const p = state.preview;
    if (!p) return;
    const total = docPages(p.filename);
    const width = $('page-width').value;
    const input = $('page-input');
    input.value = state.page; input.min = 1; if (total) input.max = total;
    $('preview-source').textContent = `${p.filename} · ${total ? `${total} pages` : ''}`;
    $('page-range').textContent = `selection ${pages(p.first, p.last)}${state.page < p.first || state.page > p.last ? ' (outside selection)' : ''}`;
    $('page-prev').disabled = state.page <= 1;
    $('page-next').disabled = total ? state.page >= total : false;
    const img = $('page-image');
    const figure = img.parentElement;
    figure.classList.add('loading');
    img.hidden = false;
    img.alt = `Original page ${state.page} of ${p.filename}`;
    $('page-caption').textContent = `Original PDF page ${state.page} (physical, 1-based) — rendered image; PDF scripts are not executed.`;
    img.onload = () => figure.classList.remove('loading');
    img.onerror = async () => {
      figure.classList.remove('loading');
      img.hidden = true;
      try { await api(img.src); } catch (err) { $('page-caption').textContent = `Preview unavailable: ${err.message}`; }
    };
    img.src = `/preview/${enc(MEETING)}/${enc(p.filename)}/${state.page}.png?w=${enc(width)}`;
  }

  function movePage(delta) {
    if (!state.preview) return;
    const total = docPages(state.preview.filename) || Infinity;
    state.page = Math.min(Math.max(1, state.page + delta), total);
    showPage();
    if (state.mode === 'text') loadText();
  }

  async function loadText() {
    const box = $('text-pages');
    const p = state.preview;
    box.replaceChildren();
    if (!p) { box.append(el('p', { class: 'empty', text: 'Nothing selected.' })); return; }
    box.append(el('p', { class: 'muted small', text: 'Loading extracted text…' }));
    try {
      let result;
      if ((p.kind === 'item' || p.kind === 'attachment') && p.item) {
        const q = p.attachment ? `?attachment=${enc(p.attachment)}` : '';
        result = await api(`/api/meetings/${enc(MEETING)}/runs/${enc(state.runId)}/items/${enc(p.item)}/text${q}`);
      } else {
        const first = state.page;
        const last = Math.min(p.last, first + 4);
        result = await api(`/api/meetings/${enc(MEETING)}/documents/${enc(p.filename)}/text?first=${first}&last=${Math.max(first, last)}`);
      }
      box.replaceChildren(...result.pages.map((pg) => el('section', { class: 'text-page', 'aria-label': `Original page ${pg.page}` },
        el('h4', { text: `Original PDF page ${pg.page}` }), el('pre', { text: pg.text || '(no extractable text — may be an image; OCR is not performed)' }))));
      if (!result.pages.length) box.append(el('p', { class: 'empty', text: 'No text available.' }));
    } catch (err) {
      box.replaceChildren(el('p', { class: 'notice error', text: err.message }));
    }
  }

  function setMode(mode) {
    state.mode = mode;
    $('tab-pages').setAttribute('aria-selected', String(mode === 'pages'));
    $('tab-text').setAttribute('aria-selected', String(mode === 'text'));
    $('panel-pages').hidden = mode !== 'pages';
    $('panel-text').hidden = mode !== 'text';
    if (mode === 'text') loadText();
  }

  // ------------------------------------------------------------ documents
  function activeKeys(doc) {
    const keys = (doc.active_content_detected && doc.active_content_detected.keys) || {};
    return Object.keys(keys).sort();
  }

  function renderDocuments() {
    const list = $('documents-body');
    list.replaceChildren();
    const roles = state.data.roles;
    for (const doc of state.data.documents) {
      const id = `doc-${doc.sha256.slice(0, 12)}`;
      const role = el('select', { id: `${id}-role` }, Object.entries(roles).map(([value, label]) => el('option', { value, selected: value === doc.role, text: label })));
      const url = el('input', { id: `${id}-url`, type: 'url', value: doc.source_url || '', placeholder: 'https://… (recorded only, never fetched)' });
      const save = el('button', { type: 'button', class: 'btn small', text: 'Save changes' });
      save.addEventListener('click', async () => {
        save.disabled = true;
        try {
          await api(`/api/meetings/${enc(MEETING)}/documents/${enc(doc.filename)}`, { json: { role: role.value, source_url: url.value } });
          flash(`Saved ${doc.filename}. Reprocess to apply role/URL changes to a new run.`, true);
          await load(state.runId);
        } catch (err) { report(err); } finally { save.disabled = false; }
      });
      const keys = activeKeys(doc);
      const flags = el('div', { class: 'chips' }, chip(human(doc.role), doc.role === 'primary_agenda' ? 'completed' : 'none'));
      if (keys.length) flags.append(chip(`active content: ${keys.map((k) => `/${k}`).join(' ')}`, 'needs_review'));
      list.append(el('li', { class: 'doc-card' },
        el('div', { class: 'doc-head' },
          el('div', { class: 'doc-name' }, el('strong', { text: doc.filename }), flags),
          el('div', { class: 'doc-actions' }, save,
            el('button', { type: 'button', class: 'btn small', text: 'Preview', onclick: () => { $('documents-dialog').close(); previewDocument(doc.filename); } }))),
        el('div', { class: 'doc-fields' },
          el('label', { for: `${id}-role` }, 'Role', role),
          el('label', { for: `${id}-url`, class: 'doc-url' }, 'Official source URL', url)),
        el('dl', { class: 'kv doc-facts' },
          el('dt', { text: 'Pages' }), el('dd', { text: doc.pages ?? '?' }),
          el('dt', { text: 'Size' }), el('dd', { text: bytes(doc.bytes) }),
          el('dt', { text: 'Added' }), el('dd', { text: doc.added_at }),
          el('dt', { text: 'SHA-256' }), el('dd', { class: 'mono small sha', text: doc.sha256 }))));
    }
    if (!state.data.documents.length) list.append(el('li', { class: 'empty', text: 'No documents yet.' }));
    const l = state.data.limits;
    const docs = state.data.documents;
    const totalBytes = docs.reduce((n, d) => n + (d.bytes || 0), 0);
    const totalPages = docs.reduce((n, d) => n + (d.pages || 0), 0);
    $('documents-totals').textContent = docs.length ? `${docs.length} of ${l.max_files} documents · ${bytes(totalBytes)} of ${l.max_total_mb} MB · ${totalPages} of ${l.max_total_pages} pages` : '';
    $('upload-limits').textContent = `Limits: ${l.max_file_mb} MB and ${l.max_pages_per_file} pages per file; ${l.max_total_mb} MB, ${l.max_total_pages} pages and ${l.max_files} files per meeting. Files are validated in a separate process and stored unmodified; all selected files are added or none are.`;
  }

  function guessRole(name, index) {
    const lower = name.toLowerCase();
    const hasAgenda = state.data.documents.some((d) => d.role === 'primary_agenda');
    if (lower.includes('consolidated')) return 'consolidated_agenda';
    if (!hasAgenda && index === 0 && lower.includes('agenda')) return 'primary_agenda';
    return 'supporting';
  }

  function renderUploadRows() {
    const files = [...$('upload-files').files];
    const tbody = $('upload-body');
    tbody.replaceChildren();
    files.forEach((file, index) => {
      const role = el('select', { name: 'roles', 'aria-label': `Role of ${file.name}` }, Object.entries(state.data.roles).map(([value, label]) => el('option', { value, selected: value === guessRole(file.name, index), text: label })));
      tbody.append(el('tr', {}, el('td', { text: file.name }), el('td', { text: bytes(file.size) }), el('td', {}, role),
        el('td', {}, el('input', { type: 'url', name: 'source_urls', placeholder: 'https://… (recorded only, never fetched)', 'aria-label': `Official URL of ${file.name}` }))));
    });
    $('upload-table').hidden = !files.length;
    $('upload-submit').disabled = !files.length;
  }

  async function upload(event) {
    event.preventDefault();
    const files = [...$('upload-files').files];
    if (!files.length) return;
    const form = new FormData();
    files.forEach((file) => form.append('files', file, file.name));
    $('upload-body').querySelectorAll('select[name=roles]').forEach((s) => form.append('roles', s.value));
    $('upload-body').querySelectorAll('input[name=source_urls]').forEach((i) => form.append('source_urls', i.value.trim()));
    const button = $('upload-submit');
    button.disabled = true; button.textContent = 'Validating and storing…';
    try {
      const result = await api(`/api/meetings/${enc(MEETING)}/documents`, { method: 'POST', body: form });
      flash(`Added ${result.added.length} document(s).`, true);
      $('upload-files').value = '';
      renderUploadRows();
      await load(state.runId);
    } catch (err) { report(err); } finally { button.textContent = 'Add documents'; button.disabled = !$('upload-files').files.length; }
  }

  // ------------------------------------------------------------ processing
  async function startProcessing() {
    try {
      $('start-processing').disabled = true;
      const { job } = await api(`/api/meetings/${enc(MEETING)}/process`, { method: 'POST' });
      clearFlash();
      watchJob(job.job_id);
    } catch (err) {
      $('start-processing').disabled = Boolean(state.jobTimer || state.otherJobTimer);
      report(err);
    }
  }

  function hideJobBar() {
    clearTimeout(state.jobHideTimer); state.jobHideTimer = null;
    if (state.jobTimer || state.otherJobTimer) return; // never hide a job that is still running
    $('job-bar').hidden = true;
    $('job-dismiss').hidden = true;
  }

  function stopJobPolling() {
    clearInterval(state.jobTimer); state.jobTimer = null;
  }

  function watchJob(jobId) {
    if (state.jobTimer && state.lastJobId === jobId) return;
    stopJobPolling();
    clearInterval(state.otherJobTimer); state.otherJobTimer = null;
    clearTimeout(state.jobHideTimer); state.jobHideTimer = null;
    state.lastJobId = jobId;
    state.jobErrors = 0;
    const bar = $('job-bar');
    bar.hidden = false; bar.className = 'job-bar';
    $('job-dismiss').hidden = true;
    $('job-progress').style.width = '0%';
    $('job-status').textContent = 'Processing';
    $('job-detail').textContent = 'starting…';
    $('start-processing').disabled = true;
    const tick = async () => {
      if (state.lastJobId !== jobId) return; // superseded by a newer job
      let job;
      try {
        ({ job } = await api(`/api/meetings/${enc(MEETING)}/jobs/${enc(jobId)}`));
        state.jobErrors = 0;
      } catch (err) {
        state.jobErrors += 1;
        if (state.jobErrors >= JOB_MAX_ERRORS) {
          stopJobPolling();
          $('start-processing').disabled = false;
          bar.className = 'job-bar done-failed';
          $('job-status').textContent = 'Status unavailable';
          $('job-detail').textContent = `Could not read job ${jobId}: ${err.message}. Reload the page to check its result.`;
          $('job-dismiss').hidden = false;
        }
        return;
      }
      if (state.lastJobId !== jobId) return;
      const p = job.progress || {};
      const fraction = p.total ? Math.min(1, (p.current || 0) / p.total) : 0;
      const stageWeight = { starting: 0, validate: 0.05, structure: 0.12, item: 0.15 + 0.75 * fraction, verify: 0.93, finalize: 0.97, done: 1 };
      if (job.status === 'running') {
        $('job-progress').style.width = `${Math.round(100 * (stageWeight[p.stage] ?? 0.1))}%`;
        $('job-status').textContent = 'Processing';
        $('job-detail').textContent = `${human(p.stage)}${p.total ? ` ${p.current}/${p.total}` : ''}${p.item ? ` · item ${p.item}` : ''}${p.filename ? ` · ${p.filename}` : ''} — ${job.run_id}`;
        return;
      }
      stopJobPolling();
      $('start-processing').disabled = false;
      $('job-progress').style.width = job.status === 'completed' || job.status === 'partial' ? '100%' : '0%';
      bar.className = `job-bar done-${job.status}`;
      $('job-status').textContent = human(job.status);
      const s = job.stats;
      const stats = s ? ` — ${s.items_exported}/${s.items_detected} items, ${s.embedded_attachments} attachments, ${s.uncovered_pages} uncovered pages, ${s.elapsed_seconds}s` : '';
      $('job-detail').textContent = `${job.error ? `${job.error.message} [${job.error.code}]` : 'Finished'}${stats} — ${job.run_id}${job.finished_at ? ` · ${job.finished_at}` : ''}`;
      $('job-dismiss').hidden = false;
      clearFlash(); // "Processing started" no longer applies
      if (job.status === 'completed') state.jobHideTimer = setTimeout(hideJobBar, JOB_DONE_HIDE_MS);
      if (job.run_available) await load(job.run_id);
    };
    state.jobTimer = setInterval(tick, JOB_POLL_MS);
    tick();
  }

  function watchOtherMeeting(active) {
    // Another meeting's job holds the single processing slot: say so and poll until it ends.
    if (state.otherJobTimer) return;
    const bar = $('job-bar');
    bar.hidden = false; bar.className = 'job-bar';
    $('job-dismiss').hidden = true;
    $('job-progress').style.width = '0%';
    $('job-status').textContent = 'Another meeting is processing';
    $('job-detail').textContent = `${active.meeting_id} (${active.job_id}). Processing here is available when it finishes.`;
    $('start-processing').disabled = true;
    state.otherJobTimer = setInterval(async () => {
      let job = null;
      try { ({ job } = await api('/api/jobs/active')); } catch (_) { return; }
      if (job && job.job_id === active.job_id) return;
      clearInterval(state.otherJobTimer); state.otherJobTimer = null;
      $('start-processing').disabled = false;
      hideJobBar();
      if (job && job.meeting_id !== MEETING) watchOtherMeeting(job);
      else if (job) watchJob(job.job_id);
    }, 2000);
  }

  // ------------------------------------------------------------ reviews
  function allItems() {
    const all = [];
    const walk = (nodes) => nodes.forEach((n) => { if (n.item) all.push(n); walk(n.children || []); });
    walk(state.data.tree || []);
    return all;
  }

  function decisionFor(item, filename) {
    const doc = state.data.documents.find((d) => d.filename === filename);
    if (!doc || !state.data.review) return null;
    return (state.data.review.decisions || {})[`${item}|${doc.sha256}`] || null;
  }

  function candidateFor(item, filename) {
    return ((state.data.review && state.data.review.candidates) || []).find((c) => c.item === item && c.filename === filename) || null;
  }

  const REVIEW_HELP = {
    confirm: 'Confirm a processor candidate: the processor matched this document to an appendix the item declares. Cite the agenda page with the declaration.',
    reject: 'Reject: record that this document does not belong to the item. A note and page are optional.',
    associate: 'Manually associate any supporting document with any detected item (including skipped items). Cite the agenda page that supports it.',
    clear: 'Clear: return the pair to unreviewed. Earlier decisions stay in the log.',
  };

  function syncReviewForm() {
    const action = $('review-action').value;
    const item = $('review-item').value;
    const filename = $('review-document').value;
    const needsEvidence = action === 'confirm' || action === 'associate';
    $('review-page-req').hidden = !needsEvidence;
    $('review-note-req').hidden = !needsEvidence;
    $('review-page').required = needsEvidence;
    $('review-note').required = needsEvidence;
    $('review-help').textContent = `${REVIEW_HELP[action]} Decisions are appended to this meeting's review log; they never change processor output and are not verification for publication.`;
    const current = item && filename ? decisionFor(item, filename) : null;
    const candidate = item && filename ? candidateFor(item, filename) : null;
    const parts = [];
    parts.push(candidate ? `Processor candidate: Appendix ${candidate.appendix} declared on agenda p. ${candidate.source_page}.` : 'Not a processor candidate (manual association).');
    parts.push(current ? `Current status: ${label(assocStatus(current))} (${current.recorded_at}).` : 'Current status: unresolved (no decision).');
    $('review-current').textContent = item && filename ? parts.join(' ') : '';
    const appendixSelect = $('review-appendix');
    const wanted = appendixSelect.dataset.wanted || appendixSelect.value;
    const openDecl = item ? declarationsFor(item).filter((d) => d.declaration_status === 'unresolved') : [];
    appendixSelect.replaceChildren(el('option', { value: '', text: openDecl.length ? 'None' : 'No unresolved appendix declarations for this item' }),
      ...openDecl.map((d) => el('option', { value: d.appendix, selected: d.appendix === wanted, text: `Appendix ${d.appendix} — ${d.declaration}`.slice(0, 140) })));
    delete appendixSelect.dataset.wanted;
    appendixSelect.disabled = !needsEvidence || !openDecl.length;
    if (appendixSelect.disabled) appendixSelect.value = '';
    let problem = '';
    if (action === 'confirm' && item && filename && !candidate) problem = 'Only a processor candidate can be confirmed; choose "Manually associate" for this pair.';
    if (action === 'clear' && item && filename && (!current || current.state === 'unreviewed')) problem = 'There is no decision to clear for this pair.';
    $('review-error').textContent = problem;
    $('review-error').hidden = !problem;
    $('review-submit').disabled = Boolean(problem) || !item || !filename;
    const node = item ? findNode(item) : null;
    $('review-page-help').textContent = node && node.start_page ? `Item ${item} spans agenda ${pages(node.start_page, node.end_page)}; the agenda has ${state.data.run.source.pages} pages.` : '';
  }

  function openReview({ action, item, document: docName, page, appendix }) {
    const run = state.data.run;
    if (!run) { flash('Process the documents first.'); return; }
    const supporting = state.data.documents.filter((x) => x.role === 'supporting');
    if (!supporting.length) { flash('Add a supporting document first (Documents).'); return; }
    $('review-action').value = action;
    const items = $('review-item');
    items.replaceChildren(el('option', { value: '', text: 'Choose an agenda item…', selected: !item }));
    for (const node of allItems()) {
      const status = node.status === 'exported' ? '' : ` [${node.status}]`;
      items.append(el('option', { value: node.item, selected: node.item === item, text: `${node.item} ${node.title || '(title unavailable)'}${status}`.slice(0, 140) }));
    }
    const docs = $('review-document');
    docs.replaceChildren(el('option', { value: '', text: 'Choose a supporting document…', selected: !docName }));
    for (const d of supporting) docs.append(el('option', { value: d.filename, selected: d.filename === docName, text: `${d.filename} (${d.pages ?? '?'} pages)` }));
    $('review-page').value = page || '';
    $('review-page').max = run.source.pages;
    $('review-note').value = '';
    $('review-appendix').value = '';
    $('review-appendix').dataset.wanted = appendix || '';
    syncReviewForm();
    $('review-dialog').showModal();
    (item ? (docName ? $('review-note') : docs) : items).focus();
  }

  async function saveReview(event) {
    event.preventDefault();
    const form = new FormData(event.target);
    const payload = Object.fromEntries(form.entries());
    payload.run_id = state.runId;
    const needsEvidence = payload.action === 'confirm' || payload.action === 'associate';
    let problem = '';
    if (!payload.item || !payload.document) problem = 'Choose an agenda item and a supporting document.';
    else if (needsEvidence && (!payload.source_page || payload.evidence_note.trim().length < 3)) problem = 'Confirming or associating requires the original agenda page and an evidence note.';
    if (problem) { $('review-error').textContent = problem; $('review-error').hidden = false; return; }
    const submit = $('review-submit');
    submit.disabled = true;
    try {
      await api(`/api/meetings/${enc(MEETING)}/reviews`, { json: payload });
      $('review-dialog').close();
      flash(`Decision recorded: item ${payload.item} · ${payload.document} → ${human(payload.action)}${payload.appendix ? ` (resolves Appendix ${payload.appendix})` : ''} (processor output unchanged).`, true);
      await load(state.runId);
      if ($('queue-dialog').open) renderQueue();
    } catch (err) {
      $('review-error').textContent = err.code ? `${err.message} [${err.code}]` : err.message;
      $('review-error').hidden = false;
    } finally { submit.disabled = false; }
  }

  const DECLARATION_HELP = {
    resolve_embedded: 'Record that an embedded attachment of this item is the declared appendix (for example a bookmark titled without its “Appendix” prefix). Cite the agenda page that shows it.',
    dismiss: 'Record that this line is not an appendix of the item, or that the appendix was not provided. A note is required.',
    clear: 'Return the declaration to unresolved. Earlier decisions stay in the log.',
  };

  function syncDeclarationForm() {
    const action = $('declaration-action').value;
    const embedded = action === 'resolve_embedded';
    $('declaration-attachment').disabled = !embedded;
    $('declaration-page-req').hidden = !embedded;
    $('declaration-note-req').hidden = action === 'clear';
    $('declaration-help').textContent = DECLARATION_HELP[action] || '';
    $('declaration-error').hidden = true;
  }

  async function openDeclaration(d, { action, attachment } = {}) {
    if (!state.data.run) { flash('Process the documents first.'); return; }
    if (!state.detail || state.detail.metadata.item !== d.item) {
      // List every embedded attachment of the item, not only the suggestions.
      try { await selectItem(d.item, { keepPreview: true }); } catch (err) { report(err); return; }
    }
    const attachments = state.detail ? state.detail.metadata.embedded_attachments : [];
    $('declaration-item').value = d.item;
    $('declaration-appendix').value = d.appendix;
    $('declaration-quote').textContent = d.declaration;
    const decision = d.decision;
    $('declaration-current').textContent = `Item ${d.item} · Appendix ${d.appendix} (declared on agenda p. ${d.source_pages.join(', ')}). Current status: ${label(d.declaration_status)}${decision && decision.recorded_at ? ` (${decision.recorded_at})` : ''}.`;
    $('declaration-action').value = action || 'resolve_embedded';
    $('declaration-attachment').replaceChildren(el('option', { value: '', text: attachments.length ? 'Choose an embedded attachment…' : 'This item has no embedded attachments' }),
      ...attachments.map((a) => el('option', { value: a.folder, selected: a.folder === attachment, text: `${a.folder} — ${a.title} (${pages(a.start_page, a.end_page)})`.slice(0, 140) })));
    const chosen = attachments.find((a) => a.folder === attachment);
    $('declaration-page').value = chosen ? chosen.start_page : (d.source_pages[0] || '');
    $('declaration-page').max = state.data.run.source.pages;
    const node = findNode(d.item);
    $('declaration-page-help').textContent = node && node.start_page ? `Item ${d.item} spans agenda ${pages(node.start_page, node.end_page)}; cite the attachment's first page or the declaration page.` : '';
    $('declaration-note').value = '';
    syncDeclarationForm();
    if (!$('declaration-dialog').open) $('declaration-dialog').showModal();
    $('declaration-note').focus();
  }

  async function saveDeclaration(event) {
    event.preventDefault();
    const payload = Object.fromEntries(new FormData(event.target).entries());
    payload.kind = 'appendix_declaration';
    payload.run_id = state.runId;
    let problem = '';
    if (payload.action === 'resolve_embedded' && (!payload.attachment || !payload.source_page || payload.evidence_note.trim().length < 3)) problem = 'Choose the attachment, cite the original agenda page and add an evidence note.';
    if (payload.action === 'dismiss' && payload.evidence_note.trim().length < 3) problem = 'Dismissing requires an evidence note.';
    if (problem) { $('declaration-error').textContent = problem; $('declaration-error').hidden = false; return; }
    const submit = $('declaration-submit');
    submit.disabled = true;
    try {
      await api(`/api/meetings/${enc(MEETING)}/reviews`, { json: payload });
      $('declaration-dialog').close();
      flash(`Decision recorded: item ${payload.item} · Appendix ${payload.appendix} → ${human(payload.action)} (processor output unchanged).`, true);
      await load(state.runId);
      if ($('queue-dialog').open) renderQueue();
    } catch (err) {
      $('declaration-error').textContent = err.code ? `${err.message} [${err.code}]` : err.message;
      $('declaration-error').hidden = false;
    } finally { submit.disabled = false; }
  }

  function clearButton(item, filename, decision) {
    // "Clear" returns the pair to unreviewed; the log keeps every earlier decision.
    if (!decision || decision.state === 'unreviewed') return null;
    return el('button', { type: 'button', class: 'btn small', text: 'Clear decision', onclick: () => openReview({ action: 'clear', item, document: filename }) });
  }

  function renderQueue() {
    const box = $('queue-body');
    const review = state.data.review;
    box.replaceChildren();
    if (!review) { box.append(el('p', { class: 'empty', text: 'Process the documents first.' })); return; }
    const c = review.counts;
    box.append(el('p', { class: 'muted', text: `Remaining: ${c.outstanding} — ${c.unresolved_candidates} unresolved candidate(s) · ${c.unresolved_declarations} unresolved appendix declaration(s) · ${c.unassociated_documents} supporting document(s) without an item. Decided: ${c.confirmed} confirmed · ${c.manual} manually associated · ${c.rejected} rejected.` }));
    box.append(el('h3', { text: `Candidate associations (${c.unresolved_candidates} unresolved of ${c.candidates})` }));
    if (!review.candidates.length) box.append(el('p', { class: 'empty', text: 'The processor proposed no external candidates.' }));
    box.append(el('ul', { class: 'list' }, review.candidates.map((cand) => el('li', {},
      el('div', { class: 'row' }, el('strong', { text: `Item ${cand.item} · Appendix ${cand.appendix} → ${cand.filename}` }), statusChip('', cand.attachment_status)),
      el('p', { class: 'quote', text: cand.declaration }),
      el('div', { class: 'row-actions' },
        el('button', { type: 'button', class: 'btn small', text: 'Open item', onclick: () => { $('queue-dialog').close(); selectItem(cand.item).catch(report); } }),
        cand.attachment_status === 'confirmed' ? null : el('button', { type: 'button', class: 'btn small', text: 'Confirm', onclick: () => openReview({ action: 'confirm', item: cand.item, document: cand.filename, page: cand.source_page }) }),
        cand.attachment_status === 'rejected' ? null : el('button', { type: 'button', class: 'btn small danger', text: 'Reject', onclick: () => openReview({ action: 'reject', item: cand.item, document: cand.filename, page: cand.source_page }) }),
        clearButton(cand.item, cand.filename, cand.decision))))));
    box.append(el('h3', { text: 'Supporting documents without a confirmed item' }));
    if (!review.unassociated_documents.length) box.append(el('p', { class: 'empty', text: 'None.' }));
    box.append(el('ul', { class: 'list' }, review.unassociated_documents.map((d) => el('li', {},
      el('div', { class: 'row' }, el('strong', { text: d.filename }), el('span', { class: 'muted small', text: `${d.pages ?? '?'} pages` })),
      el('div', { class: 'row-actions' },
        el('button', { type: 'button', class: 'btn small', text: 'Preview', onclick: () => { $('queue-dialog').close(); previewDocument(d.filename); } }),
        el('button', { type: 'button', class: 'btn small', text: 'Associate with item…', onclick: () => openReview({ action: 'associate', document: d.filename }) }))))));
    const agendaFile = state.data.run.source.filename;
    const settled = review.appendix_declarations.filter((d) => d.declaration_status !== 'unresolved');
    box.append(el('h3', { text: `Unresolved appendix declarations (${review.unresolved_appendix_declarations.length})` }));
    if (!review.unresolved_appendix_declarations.length) box.append(el('p', { class: 'empty', text: 'None.' }));
    box.append(el('ul', { class: 'list' }, review.unresolved_appendix_declarations.map((d) => declarationRow(d, agendaFile, { inQueue: true }))));
    if (settled.length) {
      box.append(el('h3', { text: `Resolved or dismissed appendix declarations (${settled.length})` }),
        el('ul', { class: 'list' }, settled.map((d) => declarationRow(d, agendaFile, { inQueue: true }))));
    }
    box.append(el('h3', { text: `Manual associations (${review.manual_associations.length})` }));
    if (!review.manual_associations.length) box.append(el('p', { class: 'empty', text: 'None.' }));
    box.append(el('ul', { class: 'list' }, review.manual_associations.map((r) => el('li', {},
      el('div', { class: 'row' }, el('strong', { text: `Item ${r.item} → ${r.document.filename}` }), statusChip('', r.attachment_status || assocStatus(r))),
      r.evidence_note ? el('p', { class: 'small', text: `${r.evidence_note}${r.source_page ? ` — evidence p. ${r.source_page}` : ''}` }) : null,
      el('div', { class: 'row-actions' },
        el('button', { type: 'button', class: 'btn small', text: 'Open item', onclick: () => { $('queue-dialog').close(); selectItem(r.item).catch(report); } }),
        clearButton(r.item, r.document.filename, r))))));
  }

  // ------------------------------------------------------------ export
  function renderExportSummary() {
    const items = [...state.exportItems].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
    const atts = [...state.exportAttachments.values()];
    $('export-summary').replaceChildren(
      el('p', {}, el('strong', { text: `${items.length} item(s): ` }), items.join(', ') || 'none'),
      el('p', {}, el('strong', { text: `${atts.length} separately selected attachment(s): ` }), atts.map((a) => `${a.item}/${a.folder}`).join(', ') || 'none'));
    const list = $('export-list');
    list.replaceChildren(...(state.data.exports || []).map((e) => el('li', {}, el('span', { class: 'mono', text: e.export_id }), ` — items ${e.items.join(', ')} — `, el('span', { class: 'mono small', text: e.path }))));
    if (!list.childElementCount) list.append(el('li', { class: 'empty', text: 'None yet.' }));
  }

  async function createExport(event) {
    event.preventDefault();
    const payload = { run_id: state.runId, items: [...state.exportItems], attachments: [...state.exportAttachments.values()],
      include_descendants: $('export-descendants').checked, include_confirmed_supporting: $('export-supporting').checked };
    try {
      const { export: result } = await api(`/api/meetings/${enc(MEETING)}/exports`, { json: payload });
      $('export-result').hidden = false;
      const dedup = Object.keys(result.deduplicated_items).length;
      $('export-result-text').textContent = `Created ${result.export_id}: ${result.items.length} item(s) (${result.items_with_files.length} with files${dedup ? `, ${dedup} deduplicated` : ''}), ${result.attachments} attachment record(s), ${result.supporting_documents} confirmed supporting document(s), ${result.files} file(s). Folder: ${result.path}`;
      $('export-prompt').value = result.prompt;
      const warn = $('export-result-warning');
      const active = result.supporting_active_content || [];
      warn.textContent = result.supporting_documents ? `Supporting PDFs are unmodified originals (not stripped of scripts or links). Open them only with PDF JavaScript disabled.${active.length ? ` Active content was detected in: ${active.join(', ')}.` : ''}` : '';
      warn.hidden = !result.supporting_documents;
      await load(state.runId);
      renderExportSummary();
    } catch (err) { report(err); }
  }

  async function copyPrompt() {
    const area = $('export-prompt');
    try { await navigator.clipboard.writeText(area.value); flash('Prompt copied.', true); } catch (_) { area.select(); flash('Select-all done; press Ctrl+C to copy.', true); }
  }

  // ------------------------------------------------------------ wiring
  $('tree-search').addEventListener('input', filterTree);
  $('expand-all').addEventListener('click', () => document.querySelectorAll('#agenda-tree li[aria-expanded]').forEach((li) => setExpanded(li, true)));
  $('collapse-all').addEventListener('click', () => document.querySelectorAll('#agenda-tree li.tree-item[aria-expanded]').forEach((li) => setExpanded(li, false)));
  $('clear-selection').addEventListener('click', () => { state.exportItems.clear(); state.exportAttachments.clear(); renderTree(); renderCounts(); if (state.detail) renderDetail(state.detail); });
  $('run-select').addEventListener('change', (e) => { state.selected = null; state.exportItems.clear(); state.exportAttachments.clear(); hideJobBar(); clearFlash(); load(e.target.value).catch(report); });
  $('job-dismiss').addEventListener('click', hideJobBar);
  $('flash-close').addEventListener('click', clearFlash);
  ['review-action', 'review-item', 'review-document'].forEach((id) => $(id).addEventListener('change', syncReviewForm));
  $('review-cancel').addEventListener('click', () => $('review-dialog').close());
  $('declaration-action').addEventListener('change', syncDeclarationForm);
  $('declaration-cancel').addEventListener('click', () => $('declaration-dialog').close());
  $('declaration-form').addEventListener('submit', saveDeclaration);
  $('open-documents').addEventListener('click', () => $('documents-dialog').showModal());
  $('open-review').addEventListener('click', () => { renderQueue(); $('queue-dialog').showModal(); });
  $('open-export').addEventListener('click', () => { $('export-result').hidden = true; renderExportSummary(); $('export-dialog').showModal(); });
  $('start-processing').addEventListener('click', startProcessing);
  $('upload-files').addEventListener('change', renderUploadRows);
  $('upload-form').addEventListener('submit', upload);
  $('review-form').addEventListener('submit', saveReview);
  $('export-form').addEventListener('submit', createExport);
  $('copy-prompt').addEventListener('click', copyPrompt);
  $('tab-pages').addEventListener('click', () => setMode('pages'));
  $('tab-text').addEventListener('click', () => setMode('text'));
  $('page-prev').addEventListener('click', () => movePage(-1));
  $('page-next').addEventListener('click', () => movePage(1));
  $('page-width').addEventListener('change', showPage);
  $('page-input').addEventListener('change', (e) => { const n = parseInt(e.target.value, 10); if (Number.isFinite(n)) movePage(n - state.page); });
  document.addEventListener('keydown', (e) => {
    if (e.target.closest('input, textarea, select, dialog')) return;
    if (e.key === 'ArrowRight' || e.key === 'PageDown') movePage(1);
    if (e.key === 'ArrowLeft' || e.key === 'PageUp') movePage(-1);
  });

  load().catch(report);
})();
