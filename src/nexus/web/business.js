import {byId, element, renderTable, setOptions} from './ui.js';

const root = byId('business-content');
let identity;
let token;
let requested = new URLSearchParams(location.search).get('run');
const workflow = id => '/v1/optimization/workflows/' + encodeURIComponent(id) + '/business';
const dispositions = [['answer', '提供说明'], ['none', '这些解释都不对'], ['unknown', '我不知道'],
  ['varies', '不同情况不同'], ['refer', '建议询问其他人']];
const labels = {awaiting_release: '等待独立授权', released: '已授权交付',
  needs_mapping_review: '计划待核验', needs_definition_review: '需要补充业务信息'};
const issues = {model_input_envelope_exceeded: '可发送的字段信息超过当前模型请求上限。',
  model_transport_error: '模型连接中断，任务与答复已保存。',
  model_response_failed: '模型暂未返回有效的治理计划。', model_contract_invalid: '模型输出字段不符合治理计划格式。',
  workflow_model_budget_exhausted: '本次任务已用完模型调用额度，任务与答复已保存。',
  relationship_scope_contradicts_request: '这项关联对应另一个业务时点，已暂停交付。',
  requested_record_source_not_used: '当前方案使用的档案记录不满足本次任务要求的事件来源，已暂停交付。',
  requested_copy_has_competing_definitions: '多份来源说明都指向同一个输出，仍需核对应采用哪个字段。',
  requested_copy_evidence_scope_conflict: '找到的字段说明对应其他时间或使用范围，已暂停交付。',
  requested_copy_needs_safe_projection: '找到与需求相符的字段，还需核对该字段的访问范围和数据类型。',
  missing_source: '当前来源可能缺少所需数据，请查看任务详情。',
  business_conflict: '已有说明出现冲突，需要核实适用范围。', reply_conflicts_with_catalog: '新说明与已有定义冲突。',
  model_export_not_authorized: '当前配置没有授权模型处理这些来源或业务说明。'};

function notice(text = '', error = false) {
  byId('business-notice').textContent = text;
  byId('business-notice').dataset.error = String(error);
}
async function api(path, body, binary = false) {
  const headers = {Authorization: 'Bearer ' + token};
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, {method: body ? 'POST' : 'GET', headers, body: body ? JSON.stringify(body) : undefined,
    cache: 'no-store'});
  if (binary && response.ok) return response.blob();
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '当前操作未完成。');
  return data;
}
function button(label, action, primary = false) {
  const control = element('button', primary ? 'button primary' : 'button', label);
  control.type = 'button';
  control.addEventListener('click', async () => {
    control.disabled = true;
    try { await action(); }
    catch (error) { notice(error.message, true); }
    finally { control.disabled = false; }
  });
  return control;
}
function wrap(tag, className, ...items) {
  const node = element(tag, className);
  node.append(...items);
  return node;
}
function labeled(label, control) {
  const item = element('label', '', label);
  item.append(control);
  return item;
}
function selector(options, value) {
  const control = element('select');
  setOptions(control, options.map(([value, label]) => ({value, label})), value);
  return control;
}
function valueText(value) {
  return value && typeof value === 'object' ? JSON.stringify(value) : value;
}
function sourceBrowser(run, card, draft, changed) {
  const preview = element('section', 'business-preview business-panel');
  preview.hidden = true;
  const route = workflow(run.id) + '/questions/' + card.id;
  const pane = element('div');
  const controls = element('div', 'business-controls');
  const close = button('返回回答', () => {
    preview.hidden = true;
    draft.focus();
  });
  const raw = Boolean(card.original && ['csv', 'tsv', 'ndjson'].includes(card.original.format));
  const draw = async (original, offset = 0, record = null) => {
    const params = new URLSearchParams({original: String(original), offset: String(offset)});
    if (record) params.set('record', record);
    const data = await api(route + '/source?' + params);
    const table = element('table');
    const page = data.rows || [];
    const firstColumn = original ? '原文件行号' : '记录定位';
    const fields = original ? data.headers : data.columns;
    renderTable(table, [firstColumn, ...fields], page.map(row => [
      row.record ? button(original ? String(row.line) : row.record, () => {
        changed(row.record);
        return draw(original, data.offset, row.record);
      }) : row.line,
      ...row.cells.map(valueText),
    ]));
    [...table.rows].forEach((row, index) => {
      if (index > 0 && data.selected && page[index - 1].record === data.selected) row.setAttribute('aria-selected', 'true');
      fields.forEach((field, column) => {
        if (data.focus.includes(field) && row.cells[column + 1]) row.cells[column + 1].dataset.focus = 'true';
      });
    });
    const paging = element('div', 'business-controls');
    if (data.offset > 0) paging.append(button('上一页', () => draw(original, Math.max(0, data.offset - data.page_size))));
    paging.append(element('span', 'muted', data.total ? (data.offset + 1) + '–' + (data.offset + page.length) + ' / ' + data.total : '该版本没有记录'));
    if (data.offset + page.length < data.total) paging.append(button('下一页', () => draw(original, data.offset + data.page_size)));
    pane.replaceChildren(element('h3', '', original ? '原文件内容' : '本次任务冻结记录'),
      element('p', 'muted', original ? data.original.name : data.resource),
      wrap('div', 'business-scroll', table), paging);
    preview.hidden = false;
  };
  controls.append(button('任务快照', () => draw(false)), close);
  if (raw) controls.prepend(button('原文件预览', () => draw(true)));
  if (card.original) controls.append(button('打开原文件副本', async () => {
    const blob = await api(route + '/original', undefined, true);
    const url = URL.createObjectURL(blob);
    const download = element('a');
    download.href = url;
    download.download = card.original.name;
    download.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }));
  preview.append(controls, pane);
  return {preview, open: () => draw(raw)};
}
function confirmation(run, card) {
  const result = element('section', 'business-panel');
  const id = ['nexus.business.draft', identity.name, run.id, card.id, card.snapshot].join('.');
  let saved = {};
  try { saved = JSON.parse(sessionStorage.getItem(id) || '{}'); }
  catch { /* Drafts still remain in the form if session storage is unavailable. */ }
  const sourceLabel = card.original?.name || card.resource;
  const version = element('details');
  version.append(element('summary', '', '来源版本与字段'),
    element('p', 'business-version', '任务快照 ' + card.snapshot),
    ...(card.original ? [element('p', 'business-version', '原文件 SHA-256 ' + card.original.sha256)] : []),
    element('p', 'muted', card.fields.join(' · ')));
  result.append(element('p', 'muted', card.audience === 'choice' ? '本次任务的统计口径' : '需要现场知道的事实'),
    element('h3', '', card.question), element('p', 'muted', card.impact), element('p', '', sourceLabel));
  if (card.findings?.length) {
    const evidence = element('details');
    evidence.append(element('summary', '', '已进行的调查'));
    for (const item of card.findings) {
      const method = item.method === 'effective' ? '按有效时间试连' : item.method === 'fuzzy' ? '按相似记录试连' : '按凭证试连';
      evidence.append(element('p', 'muted', method + '匹配 ' + item.matched + ' / ' + item.records + ' 条。' +
        (item.competing ? '有 ' + item.competing + ' 个候选会把记录归到不同对象。' : '字段的现场含义仍需依据确认。')));
    }
    result.append(evidence);
  }
  if (!card.open || !['needs_definition_review', 'needs_mapping_review'].includes(run.state)) {
    const recent = run.answers.filter(answer => answer.question === card.id).at(-1);
    if (recent) result.append(element('p', '', recent.original_text || recent.selected_option ||
      dispositions.find(item => item[0] === recent.disposition)?.[1] || '已记录'));
    const {preview, open} = sourceBrowser(run, card, result, () => {});
    result.append(button('查看答复所用来源', open), version, preview);
    return result;
  }
  const kind = selector(dispositions, saved.disposition || 'answer');
  const choices = selector([['', '请选择或在下面说明'], ...card.choices.map((label, index) => [String(index), label])], saved.choice || '');
  const text = element('textarea');
  text.rows = 4;
  text.maxLength = 600;
  text.value = saved.text || '';
  const scope = selector([['this_task', '仅本次任务'], ...(card.authority === 'steward' && card.audience === 'fact' ?
    [['this_source', '这个来源的常规做法']] : []), ['limited', '部分部门、地点或时期']], saved.applicability || 'this_task');
  const limits = element('input');
  limits.value = saved.scope || '';
  limits.maxLength = 600;
  const exceptions = element('input');
  exceptions.value = saved.exceptions || '';
  exceptions.maxLength = 600;
  const consent = element('input');
  consent.type = 'checkbox';
  consent.checked = saved.for_model || false;
  const position = element('p', 'muted');
  let anchor = saved.record || null;
  const values = () => ({disposition: kind.value, choice: choices.value, text: text.value,
    applicability: scope.value, scope: limits.value, exceptions: exceptions.value, for_model: consent.checked, record: anchor});
  const update = () => {
    position.textContent = anchor ? '已引用冻结记录 ' + anchor : '';
    try { sessionStorage.setItem(id, JSON.stringify(values())); }
    catch { /* Source navigation retains the current form regardless of session storage. */ }
  };
  const {preview, open} = sourceBrowser(run, card, text, record => { anchor = record; update(); });
  const form = element('form');
  const choiceLabel = labeled('可以直接选择', choices);
  choiceLabel.hidden = !card.choices.length || kind.value !== 'answer';
  kind.addEventListener('change', () => { choiceLabel.hidden = !card.choices.length || kind.value !== 'answer'; });
  const advanced = element('details');
  advanced.append(element('summary', '', '适用范围或例外'),
    labeled('适用于', scope), labeled('补充范围', limits), labeled('例外', exceptions));
  const consentLabel = wrap('label', '', consent, ' 允许 Nexus 用这条说明继续核验');
  form.append(labeled('回答方式', kind), choiceLabel, labeled('现场说明', text), advanced, consentLabel, position,
    button('提交回答', async () => {
      const data = values();
      notice('已开始保存并核验。');
      const next = await api(workflow(run.id) + '/answers', {revision: run.revision, answers: [{
        ...data, question: card.id, snapshot: card.snapshot, text: data.text.trim() || null,
        choice: data.disposition === 'answer' && data.choice !== '' ? Number(data.choice) : null,
        scope: data.scope.trim() || null, exceptions: data.exceptions.trim() || null,
      }]});
      try { sessionStorage.removeItem(id); } catch { /* The submitted draft is already saved on the server. */ }
      if (next) render(next);
      else await assignments();
      notice('回答已保存。');
    }, true));
  form.addEventListener('submit', event => event.preventDefault());
  form.addEventListener('input', update);
  update();
  result.append(button(card.original ? '查看原数据' : '查看来源数据', open), version, preview, form);
  return result;
}
function render(run) {
  const stateLabel = run.state === 'needs_mapping_review' && run.continuation === 'running'
    ? '正在核验计划' : labels[run.state] || run.state;
  const summary = wrap('header', 'business-panel', element('h2', '', run.requirement),
    element('p', 'muted', stateLabel));
  if (run.issues.length) {
    const detail = element('details');
    detail.append(element('summary', '', '当前处理情况'),
      ...run.issues.map(item => element('p', 'muted', issues[item.code] || item.code)));
    summary.append(detail);
  }
  if (run.can_resume && run.continuation === 'paused') summary.append(button(run.collecting_facts ? '根据说明生成方案' : '重新核验', async () => {
    await api(workflow(run.id) + '/resume', {revision: run.revision});
    render(await api(workflow(run.id)));
  }));
  if (run.can_resume && run.can_interpret_existing) summary.append(button('核验现有方案的字段含义', async () => {
    await api(workflow(run.id) + '/resume', {revision: run.revision, interpret_existing: true});
    render(await api(workflow(run.id)));
  }));
  root.replaceChildren(summary, ...run.cards.map(card => confirmation(run, card)));
  if (!run.cards.length) root.append(element('p', 'muted', '当前没有分配给你的业务问题。'));
}
async function assignments() {
  const items = await api('/v1/business/assignments?purpose_ref=' + encodeURIComponent(identity.default_purpose));
  root.replaceChildren(...items.map(task => wrap('div', 'business-panel',
    button(task.requirement, async () => render(await api(workflow(task.id)))))));
  if (!items.length) root.append(element('p', 'muted', '当前没有分配给你的业务问题。'));
}
byId('business-auth').addEventListener('submit', async event => {
  event.preventDefault();
  token = byId('business-token').value.trim();
  try {
    identity = await api('/v1/session');
    if (requested) render(await api(workflow(requested)));
    else await assignments();
    byId('business-token').value = '';
    byId('business-auth').hidden = true;
    notice();
  } catch (error) { notice(error.message, true); }
});
