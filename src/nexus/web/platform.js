import {byId, element, renderTable, setOptions} from './ui.js';
import {organizationMap, semanticView, relationshipView, catalogSearch} from './foundation-views.js';
import {actions, asset, badge, box, button, card, code, details, empty, fieldLabel as ref, heading, labelText, list, muted, row, short} from './platform-ui.js';

const views = {
  map: ['组织数据地图', '浏览原始数据、认证语义与授权交付资产。'],
  semantic: ['统一语义模型', '从业务变量回查原始字段、关联和认证依据。'],
  graph: ['关系图', '探索跨源关系及其证据，聚焦验证、待核或竞争路径。'],
  builder: ['数据集工作台', '用自然语言从已治理的语义范围规划数据集。'],
  lineage: ['治理与血缘', '从交付版本追溯原始字段、转换、决策和权限。'],
};
const modes = {autonomous: '自主模式', expert: '专家协作', strict: '严格治理'};
const recheckLabels = {unchanged: '来源批次一致', technically_verified: '新批次技术核验通过',
  review_needed: '新批次需复核', schema_changed: '来源结构已变化', inspection_limit: '达到批次核验上限'};
const roles = {requester: '需求方', reviewer: '业务专家', approver: '审批员'};
const examples = {single: '单库提取', two: '双库关联', three: '严格治理 · 三库关联', group: '变量与分组',
  revise: '修改上一版', reuse: '复用认证定义', ambiguity: '专家协作 · 分组歧义'};
const states = {needs_dataset_review: '待专家复核', awaiting_release: '待独立授权', released: '已授权',
  release_rejected: '已驳回', failed: '计划未完成', governed: '已治理', observed: '已画像',
  unavailable: '不可用', registered: '已登记', needs_definition_review: '待定义复核', needs_mapping_review: '待映射复核',
  quality_blocked: '质检阻止生成'};
const context = {token: null, actor: null, data: null, view: 'map', source: null, model: null, run: null,
  revises: null, mode: 'autonomous', lineage: null, example: null, busy: false, graphLens: 'table', graphScope: '',
  method: '', edgeStatus: '', graphDirection: 'all', scope: null, draft: '', cleanup: null};
const main = byId('content');
const purposeQuery = () => '?purpose_ref=' + encodeURIComponent(byId('purpose').value);
function showNotice(message = '', error = false) {
  const node = byId('notice');
  node.textContent = message;
  node.dataset.error = String(error);
  node.hidden = !message;
}
async function api(path, {method = 'GET', body, binary = false} = {}) {
  const headers = context.token ? {Authorization: 'Bearer ' + context.token} : {};
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, {method, headers, body: body ? JSON.stringify(body) : undefined, cache: 'no-store'});
  if (binary && response.ok) return response.blob();
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '操作未通过校验（HTTP ' + response.status + '）。');
  return data;
}
async function act(work, message = '正在读取…') {
  if (context.busy) return;
  context.busy = true;
  byId('main').setAttribute('aria-busy', 'true');
  showNotice(message);
  try {
    const feedback = await work();
    showNotice(typeof feedback === 'string' ? feedback : '');
  } catch (error) {
    showNotice(error.message, true);
  } finally {
    context.busy = false;
    byId('main').setAttribute('aria-busy', 'false');
  }
}
async function refresh() {
  context.data = await api('/v1/platform' + purposeQuery());
  byId('org').textContent = context.data.organization;
  byId('example').hidden = !context.data.example;
  byId('example').textContent = '合成示例数据' + (context.example ? (context.example.live ? ' · 真实模型' : ' · 离线交互') : '');
  byId('open-search').disabled = false;
  const mode = byId('global-mode');
  setOptions(mode, Object.entries(modes).map(([value, label]) => ({value, label})),
    context.data.strict ? 'strict' : context.mode);
  mode.disabled = context.data.strict || context.actor.role !== 'requester';
}
async function connect(token) {
  const previous = context.token;
  context.token = token;
  let actor;
  try { actor = await api('/v1/session'); }
  catch (error) { context.token = previous; throw error; }
  context.actor = actor;
  resetScope();
  const purposes = actor.purposes.length ? actor.purposes : [actor.default_purpose];
  setOptions(byId('purpose'), purposes.map(value => ({value, label: value})), actor.default_purpose);
  byId('purpose').disabled = purposes.length === 1;
  byId('open-auth').textContent = roles[actor.role] || actor.name;
  await refresh();
  render();
  byId('identity').close();
}
function resetScope() {
  Object.assign(context, {run: null, source: null, assetField: null, model: null, semanticField: null, revises: null,
    lineage: null, graphScope: '', graphFocus: null, edgeId: null, scope: null, draft: '', preview: null});
}
const currentMode = () => context.data?.strict ? 'strict' : context.mode;
function setMode(mode) {
  if (context.data.strict && mode !== 'strict') return;
  context.mode = mode;
  byId('global-mode').value = currentMode();
}
const navigate = {
  source(source, field = null) { Object.assign(context, {source, assetField: field}); render('map'); },
  semantic(model = null, field = null) { Object.assign(context, {model, semanticField: field}); render('semantic'); },
  graph(graphScope = '', graphFocus = null) {
    Object.assign(context, {graphScope, graphFocus, graphDirection: 'all', edgeId: null});
    render('graph');
  },
  graphFilter(values) { Object.assign(context, values); render('graph'); },
  lineage(run = null) { context.lineage = run; render('lineage'); },
  workbench() { render('builder'); },
  semanticHistory(model, field) {
    return api('/v1/platform/semantic-history/' + model + '/' + encodeURIComponent(field) + purposeQuery());
  },
  recheck(model) {
    act(async () => {
      const result = await api('/v1/platform/semantic-recheck/' + model.version + purposeQuery() + '&prepare_refresh=true',
        {method: 'POST'});
      await refresh();
      render('semantic');
      if (result.foundation_refresh?.status === 'awaiting_release') return '新批次已生成待审批基座，原版本仍可按原快照追溯。';
      if (result.status === 'schema_changed') await showRebinding(model);
      return (recheckLabels[result.status] || result.status) + '。原发布版本仍可按原快照追溯。';
    }, '正在读取最新来源并重新核验已认证关系…');
  },
  rebind(model) { act(() => showRebinding(model), '正在对照本次来源与冻结版本…'); },
  build(model) {
    Object.assign(context, {run: null, revises: null, scope: model, draft: ''});
    render('builder');
    byId('requirement')?.focus();
  },
  govern(source) {
    context.governSource = source;
    byId('govern-scope').textContent = (source.table || source.id) + ' · ' + modes[currentMode()] + ' · ' + byId('purpose').value;
    byId('govern-requirement').value = '';
    byId('govern-dialog').showModal();
  },
  workflow(id) { act(async () => showWorkflow(await api('/v1/optimization/workflows/' + id))); },
};
async function showRebinding(model) {
  const route = '/v1/platform/semantic-rebind/' + model.version;
  const read = (askAI = false) => api(route + '/preview' + purposeQuery() + (askAI ? '&assess_with_model=true' : ''), {method: 'POST'});
  const preview = await read();
  const dialog = element('dialog');
  const summary = list();
  const explanation = element('textarea');
  explanation.setAttribute('aria-label', '为什么新旧字段含义和范围一致');
  const close = button('关闭', () => dialog.close());
  const eligible = preview.status === 'needs_rename_confirmation';
  const changes = preview.changes.map(item => details([['来源', item.source], ['移除', item.removed.join('、')],
    ['新增', item.added.join('、')], ['元数据变化', item.metadata_changed.join('、')]]));
  const confirm = button('确认改名并生成待审批版本', () => act(async () => {
    if (!explanation.value.trim()) throw new Error('请说明仍适用的业务含义和范围。');
    const result = await api(route + purposeQuery(), {method: 'POST',
      body: {reason: explanation.value.trim(), evidence_digest: preview.evidence_digest}});
    if (result.state !== 'awaiting_release') {
      summary.replaceChildren(muted('重新验证仍需复核。'), ...(result.pending || []).map(item => muted(item.reason)));
      return;
    }
    dialog.close();
    await refresh();
    showWorkflow(await api('/v1/optimization/workflows/' + result.id));
  }), 'primary');
  dialog.setAttribute('aria-label', '核对字段重绑定');
  dialog.append(box('dialog-body', row(heading('核对字段重绑定'), close),
    muted(eligible ? '存在可复核的同值候选。请确认业务含义和范围。' : '需要重新确定业务定义或复核执行计划。'),
    ...changes, ...preview.candidates.map(item => details([['原字段', item.before], ['候选字段', item.after],
      ['相同原始记录', item.compared], ['新批次记录', item.new_identity_rows]])),
    muted('受影响的数据集版本 ' + preview.impacted_datasets.length),
    summary, button('让 AI 解读当前证据', () => act(async () => {
      const assessed = await read(true);
      summary.replaceChildren(muted(assessed.model_opinion?.reason || assessed.model_unavailable || '当前没有可解读的变化。'));
    })), ...(eligible ? [explanation, confirm] : [])));
  dialog.addEventListener('close', () => dialog.remove(), {once: true});
  document.body.append(dialog);
  dialog.showModal();
}
function showWorkflow(run) {
  const prior = byId('workflow-dialog');
  if (prior?.open) prior.close();
  const dialog = prior || element('dialog');
  dialog.id = 'workflow-dialog';
  dialog.setAttribute('aria-label', '治理任务');
  const workspace = element('a', 'button', '在专家工作台打开 ↗');
  workspace.href = '/workspace?run=' + encodeURIComponent(run.id);
  const checkpoint = run.pending?.find(item => item.id === 'definition:checkpoint' && !item.hard);
  const clarification = element('a', 'button primary', '业务确认与来源');
  clarification.href = '/business?run=' + encodeURIComponent(run.id);
  dialog.replaceChildren(box('dialog-body', row(heading('治理任务'), button('关闭', () => dialog.close())),
    muted(run.request.requirement), details([['状态', states[run.state] || run.state],
      ['运行模式', modes[run.request.governance_mode] || run.optimization.mode],
      ['数据来源', run.request.source_refs?.length], ['修订', run.revision]]),
    ...(run.pending || []).slice(0, 10).map(item => muted(item.text || item.reason)),
    ...(run.optimization.business_review ? [clarification] : []),
    ...(checkpoint && context.actor.role === 'reviewer' ? [button('确认定义检查点', () => act(async () => {
      const revised = await api('/v1/optimization/workflows/' + run.id + '/interventions', {method: 'POST', body: {
        action: 'confirm', stage: checkpoint.stage, revision: run.revision,
        definition_digest: run.optimization.definition_digest, reason: '已核阅当前定义与来源声明。',
        confirmed: [checkpoint.id]}});
      await refresh();
      render();
      showWorkflow(revised);
    }), 'button primary')] : []), workspace));
  if (!prior) document.body.append(dialog);
  dialog.showModal();
}
function render(view = context.view) {
  const changedView = context.view !== view;
  context.cleanup?.();
  context.cleanup = null;
  context.view = view;
  document.querySelectorAll('[data-view]').forEach(node => {
    if (node.dataset.view === view) node.setAttribute('aria-current', 'page');
    else node.removeAttribute('aria-current');
  });
  byId('title').textContent = views[view][0];
  byId('subtitle').textContent = views[view][1];
  byId('new-dataset').hidden = context.actor?.role !== 'requester';
  if (!context.data) {
    main.replaceChildren(card(list(heading('连接组织空间'), muted('使用 Nexus 账号查看当前用途下的数据与关系。'),
      actions(button('连接账号', () => byId('identity').showModal(), 'button primary'), ...(context.demoReady ?
        [button('打开合成示例', () => { location.href = '/platform?example=1'; })] : [])))));
    return;
  }
  const foundation = {map: organizationMap, semantic: semanticView, graph: relationshipView}[view];
  if (foundation) {
    const result = foundation(context, navigate);
    main.replaceChildren(result.view);
    context.cleanup = result.dispose;
  } else (view === 'builder' ? showBuilder : showGovernance)();
  if (changedView) window.scrollTo(0, 0);
}

function explorerPath(run) {
  return '/v1/datasets/' + run.version.dataset + '/versions/' + run.version.id + '/explore';
}
function taskList(runs, select, title = '任务与版本') {
  return card(heading(title), box('asset-list tree-scroll', ...(runs.length ? runs.map(run => {
    const control = asset(run.request.requirement, (states[run.state] || run.state) + ' · ' + modes[run.request.mode],
      () => select(run), context.run?.id === run.id || context.lineage === run.id);
    control.dataset.run = run.id;
    return control;
  }) : [empty('暂无任务。')])));
}
async function openRun(item) {
  context.run = await api('/v1/dataset-builder/' + item.id);
  render('builder');
}
function buildForm() {
  const form = element('form', 'card stack');
  const text = element('textarea');
  text.placeholder = '例如，给我已完成影像事件的编号、设备类别和检查时长，按设备类别分组。';
  text.required = true;
  text.minLength = 3;
  text.maxLength = 2000;
  text.id = 'requirement';
  text.value = context.draft;
  const label = element('label', 'input-caption', '数据集需求');
  label.htmlFor = text.id;
  const submit = element('button', 'button primary', '生成方案');
  submit.type = 'submit';
  const presets = [];
  if (context.example) {
    const picker = element('select');
    picker.setAttribute('aria-label', '示例需求');
    const offered = context.example.examples.filter(item => context.revises ? item.id === 'revise' : item.id !== 'revise');
    setOptions(picker, [{value: '', label: '选择示例需求'}, ...offered.map(item => ({value: item.id, label: examples[item.id]}))]);
    picker.addEventListener('change', () => {
      const selected = offered.find(item => item.id === picker.value);
      if (selected) {
        text.value = selected.requirement;
        setMode(selected.mode);
      }
    });
    presets.push(picker);
  }
  form.append(row(heading(context.revises ? '修订已授权版本' : '描述你需要的数据集'), ...presets), label, text,
    ...(context.scope ? [actions(badge(context.scope.dataset),
      button('清除语义范围', () => { context.draft = text.value; context.scope = null; render('builder'); }))] : []),
    actions(submit, ...(context.revises ? [button('取消改版', () => { context.revises = null; render('builder'); }),
      muted('依据版本 ' + short(context.revises))] : [])));
  form.addEventListener('submit', event => {
    event.preventDefault();
    act(async () => {
      context.run = await api('/v1/dataset-builder', {method: 'POST', body: {
        requirement: text.value, purpose_ref: byId('purpose').value, mode: currentMode(),
        ...(context.scope ? {semantic_scope: context.scope.version} : {}),
        ...(context.revises ? {revises: context.revises} : {})}});
      Object.assign(context, {revises: null, scope: null, draft: ''});
      await refresh();
      render('builder');
    }, '正在检索语义资产并复跑候选方案…');
  });
  return form;
}
function reviewControls(run, option, index) {
  const result = actions();
  const label = element('label', 'input-caption', '专家说明');
  const reason = element('textarea');
  reason.id = 'expert-input-' + index;
  reason.placeholder = '记录业务口径，或描述 AI 需要修改的条件。';
  reason.maxLength = 600;
  label.htmlFor = reason.id;
  const edited = element('textarea', 'mono');
  edited.setAttribute('aria-label', '结构化修订');
  edited.value = JSON.stringify(option?.selection || {}, null, 2);
  const editor = element('details');
  editor.append(element('summary', '', '直接修改方案'), edited);
  const send = (action, body) => act(async () => {
    if (!reason.value.trim()) throw new Error('请填写专家说明。');
    context.run = await api('/v1/dataset-builder/' + run.id + '/review', {method: 'POST', body: {
      action, revision: run.revision, decision_digest: run.builder.decision_digest, reason: reason.value, ...body()}});
    await refresh();
    render('builder');
  }, '正在重新验证专家修订…');
  if (option?.valid) result.append(button('采用该方案', () => send('choose', () => ({choice: index})), 'button primary'));
  result.append(button('按说明让 AI 修订', () => send('instruct', () => ({}))),
    button('应用结构化修改', () => {
      editor.open = true;
      send('edit', () => ({selection: JSON.parse(edited.value)}));
    }));
  return list(label, reason, editor, result);
}
async function regenerate(run) {
  const options = await api('/v1/dataset-builder/' + run.id + '/refresh-options');
  const panel = element('dialog');
  panel.setAttribute('aria-label', '按新版基础数据重新生成');
  const selector = element('select');
  selector.setAttribute('aria-label', '新版认证范围');
  setOptions(selector, options.map(item => ({value: item.id, label: item.dataset + ' · ' + short(item.id)})));
  const controls = actions();
  if (options.length) controls.append(selector, button('生成更新方案', () => {
    panel.close();
    act(async () => {
      context.run = await api('/v1/dataset-builder', {method: 'POST', body: {
        requirement: run.request.requirement, purpose_ref: run.request.purpose_ref, mode: currentMode(),
        revises: run.id, refresh_base: selector.value}});
      await refresh();
      render('builder');
    }, '正在沿用原筛选和分组重新生成…');
  }, 'button primary'));
  panel.append(box('dialog-body', row(heading('按新版基础数据重新生成'), button('关闭', () => panel.close())),
    options.length ? muted('沿用原需求、字段、筛选与分组。新结果会单独核验及授权。') :
      empty('当前没有同用途、兼容且已获授权的新批次。'), controls));
  panel.addEventListener('close', () => setTimeout(() => panel.remove()), {once: true});
  document.body.append(panel);
  panel.showModal();
}
function versionDelta(impact) {
  const item = impact?.revision;
  if (!item) return null;
  return details([['原数据集版本', short(item.previous_version)], ['新增记录', item.added_rows],
    ['移除记录', item.removed_rows], ['内容改变', item.changed_rows], ['变化来源', item.changed_snapshots.join('、') || '—']]);
}

function correctionPanel(run, overview, key = '', field = '') {
  const panel = document.createElement('dialog');
  panel.setAttribute('aria-label', '查找来源并修正结果');
  const prefix = '/v1/dataset-builder/' + run.id;
  const identifier = element('input');
  identifier.placeholder = '交付记录号，或要查找的记录号';
  identifier.setAttribute('aria-label', '记录号');
  identifier.value = key;
  const column = element('select');
  column.setAttribute('aria-label', '溯源字段');
  setOptions(column, overview.dictionary.fields.map(item => ({value: item.id, label: item.id})), field);
  const result = list();
  const impact = list();
  const reason = element('textarea');
  reason.setAttribute('aria-label', '修正原因或业务说明');
  reason.placeholder = '例如：这份报表的运行时长需要用秒表示';
  const kind = element('select');
  kind.setAttribute('aria-label', '修正方式');
  setOptions(kind, [
    {value: 'unit', label: '换算单位'}, {value: 'filters', label: '修订筛选'},
    {value: 'record', label: '改一条记录'}, {value: 'describe', label: '让 AI 理解我的说明'}]);
  const value = element('input');
  value.setAttribute('aria-label', '新值或筛选阈值');
  const unit = element('select');
  unit.setAttribute('aria-label', '目标单位');
  const unitNames = {second: '秒', minute: '分钟', hour: '小时', millimeter: '毫米', centimeter: '厘米',
    meter: '米', gram: '克', kilogram: '千克'};
  const families = [['second', 'minute', 'hour'], ['millimeter', 'centimeter', 'meter'], ['gram', 'kilogram']];
  const predicate = element('select');
  predicate.setAttribute('aria-label', '筛选条件');
  setOptions(predicate, [
    {value: 'eq', label: '等于'}, {value: 'ne', label: '不等于'},
    {value: 'lt', label: '小于'}, {value: 'lte', label: '不大于'},
    {value: 'gt', label: '大于'}, {value: 'gte', label: '不少于'},
    {value: 'remove', label: '移除此字段的筛选'}]);
  const updateInputs = () => {
    const currentUnit = overview.dictionary.fields.find(item => item.id === column.value)?.unit;
    const allowed = families.find(items => items.includes(currentUnit)) || [];
    setOptions(unit, allowed.filter(item => item !== currentUnit).map(item => ({value: item, label: unitNames[item]})), unit.value);
    unit.hidden = kind.value !== 'unit';
    predicate.hidden = kind.value !== 'filters';
    value.hidden = !['record', 'filters'].includes(kind.value) || kind.value === 'filters' && predicate.value === 'remove';
    value.placeholder = kind.value === 'filters' ? '按上游认证单位输入阈值' : '输入新值';
    impact.replaceChildren();
  };
  kind.addEventListener('change', updateInputs);
  predicate.addEventListener('change', updateInputs);
  column.addEventListener('change', updateInputs);
  if (!families.some(items => items.includes(overview.dictionary.fields.find(item => item.id === column.value)?.unit))) {
    kind.value = key ? 'record' : 'filters';
  }
  updateInputs();
  let traced = null;
  const lookup = async () => {
    traced = await api(prefix + '/trace?key=' + encodeURIComponent(identifier.value) +
      (column.value ? '&field=' + encodeURIComponent(column.value) : ''));
    const state = {delivered: '记录已交付', excluded_by_dataset_filter: '基座存在，已被数据集筛选排除',
      excluded_by_relationship: '原始记录存在，关联未找到对应项',
      excluded_by_base_quality: '原始记录存在，基座质量检查已排除',
      present_in_frozen_source: '原始记录存在，需要进一步核查处理步骤',
      absent_from_authorized_base: '在已授权基座中未找到记录'};
    result.replaceChildren(muted(state[traced.status] || traced.status),
      ...(traced.row ? [details(Object.entries(traced.row))] : []),
      ...traced.sources.map(source => card(row(heading(source.resource), badge(short(source.snapshot))),
        details([['冻结记录', source.record], ...source.fields.map(item => [
          item.path.join(' › '), [item.definition?.meaning, item.value].filter(available => available != null).join(' · ') || '—'])]))),
      ...(traced.operations.filters.length ? [details(traced.operations.filters.map(item => [
        '数据集筛选', item.field + ' ' + item.op + ' ' + item.value]))] : []),
      ...(traced.operations.composition?.joins || []).map(item => details([
        ['收货或主记录字段', item.anchor], ['关联字段', item.lookup], ['来源版本', short(item.base_version)]])));
  };
  const convert = (raw, type) => {
    if (type === 'integer') {
      if (!/^-?\d+$/.test(raw) || !Number.isSafeInteger(Number(raw))) throw new Error('请输入安全范围内的整数。');
      return Number(raw);
    }
    if (type === 'number') {
      if (!raw || !Number.isFinite(Number(raw))) throw new Error('请输入有效数字。');
      return Number(raw);
    }
    if (type === 'boolean') {
      if (!['true', 'false'].includes(raw)) throw new Error('请输入 true 或 false。');
      return raw === 'true';
    }
    return raw;
  };
  const check = async () => {
    const data = {revision: run.revision, content_digest: run.version.content_digest};
    const why = reason.value.trim();
    if (!why) throw new Error('请说明需要修正的业务原因。');
    let preview, change;
    if (kind.value === 'describe') {
      preview = await api(prefix + '/corrections/interpret', {method: 'POST', body: {...data, instruction: why}});
      if (!preview.preview_digest) {
        impact.replaceChildren(muted(preview.question || '还需要更明确的变更说明。'));
        return;
      }
      change = preview.change;
    } else {
      const spec = overview.dictionary.fields.find(item => item.id === column.value);
      if (!spec) throw new Error('请选择要修正的字段。');
      const field = spec.id;
      if (kind.value === 'unit') {
        if (!unit.value) throw new Error('当前字段缺少可换算的认证单位。');
        change = {kind: 'unit', field, to_unit: unit.value};
      }
      if (kind.value === 'record') {
        if (!traced?.delivered || identifier.value !== String(traced.key)) throw new Error('先查找一条已交付的记录。');
        change = {kind: 'record', field, key: traced.key, expected: traced.row[field], value: convert(value.value, spec.type)};
      }
      if (kind.value === 'filters') {
        const existing = run.builder.options[run.builder.chosen].selection.filters.filter(item => item.field !== field);
        if (predicate.value !== 'remove') existing.push({field, op: predicate.value, value: convert(value.value, spec.type)});
        change = {kind: 'filters', filters: existing};
      }
      preview = await api(prefix + '/corrections/preview', {method: 'POST', body: {...data, reason: why, change}});
    }
    const description = change.kind === 'unit' ? change.field + ' 换算为 ' + (unitNames[change.to_unit] || change.to_unit) :
      change.kind === 'record' ? '记录 ' + change.key + ' 的 ' + change.field + ' 从 ' + change.expected + ' 改为 ' + change.value :
      change.kind === 'statistics' ? '按 ' + change.aggregate.group_by.join('、') + ' 统计，指标 ' + change.aggregate.measures.map(item => item.name).join('、') :
      change.kind === 'relationship' ? '改用 ' + change.anchor + ' 对照 ' + change.lookup :
      (change.filters.map(item => item.field + ' ' + item.op + ' ' + item.value).join('，') || '移除当前筛选');
    impact.replaceChildren(versionDelta({revision: preview.impact}),
      muted(description), button('生成待授权修正版', () => act(async () => {
        context.run = await api(prefix + '/corrections', {method: 'POST',
          body: {...data, reason: why, change, preview_digest: preview.preview_digest}});
        panel.close();
        await refresh();
        render('builder');
      }), 'button primary'));
  };
  panel.append(box('dialog-body', row(heading('查找来源并修正结果'), button('关闭', () => panel.close())),
    actions(identifier, column, button('查找记录', () => act(lookup))), result,
    actions(kind, unit, predicate, value), reason, button('预览修正影响', () => act(check)), impact));
  panel.addEventListener('close', () => panel.remove(), {once: true});
  document.body.append(panel);
  panel.showModal();
  if (key) return lookup();
}

function runDetails(run) {
  const state = run.state;
  const work = run.builder;
  const lower = list();
  const checked = work.options.some(option => option.valid);
  const technical = work.decision === 'technical_plan_incomplete';
  const progress = box('plan-steps',
    ...[['需求', 'done'], ['语义检索', work.proposal ? 'done' : ''], ['确定性校验', checked ? 'done' : ''],
      ['专家', state === 'needs_dataset_review' && !technical ? 'waiting' : work.reviews?.length ? 'done' : ''],
      ['授权', state === 'released' ? 'done' : state === 'awaiting_release' ? 'waiting' : '']].map(([label, status]) => {
      const step = element('span', 'step', label);
      step.dataset.state = status;
      return step;
    }));
  const pane = card(row(heading('当前方案'), badge(technical ? '技术校验未通过' : states[state] || state, state !== 'released')),
    muted(modes[run.request.mode] + ' · ' + run.request.requirement), progress, lower);
  if (work.model_receipt?.returned_model) lower.append(muted('模型 · ' + work.model_receipt.returned_model));
  if (work.correction) lower.append(details([['修正原因', work.correction.reason], ['原版本', short(work.correction.origin)]]));
  if (work.source_update) lower.append(muted('来源跟踪 · ' + (states[work.source_update.status] || work.source_update.status)));
  if (work.question) lower.append(element('p', 'decision', work.question));
  work.options.forEach((option, index) => {
    const scope = context.data.models.find(model => model.version === option.selection.base_version);
    const relationships = scope?.relationships || [];
    const summary = card(row(element('h3', '', (work.chosen === index ? '已选方案' : '候选方案 ' + (index + 1))),
      badge(option.valid ? '技术验证通过' : '待修订', !option.valid)), list(muted(option.reason),
      details([['语义范围', scope?.dataset], ...(scope?.entities.length ? [['业务实体', scope.entities.map(item => item.id).join('、')]] : []),
        ['选中变量', option.selection.fields.join('、')], ['筛选', option.selection.filters.map(
        item => item.field + ' ' + item.op + ' ' + item.value).join('，') || '—'],
      ['分组', (option.selection.aggregate?.group_by || option.selection.groups).join('、') || '—'],
      ...(option.selection.compose_with ? [['组合基础', short(option.selection.compose_with)]] : []),
      ...(option.selection.federation?.length ? [['跨基座依赖',
        option.selection.federation.map(item => short(item.base_version)).join(' · ')]] : []),
      ['核验', option.valid ?
        option.sources.length + ' 个来源 · ' + option.rows + ' 行 · ' + option.quarantined + ' 条隔离' +
        (option.partition_count ? ' · ' + option.partition_count + ' 组' : '') : option.issue]])));
    if (scope) summary.append(list(
      muted('来源 · ' + (option.sources || scope.sources).map(id => context.data.sources.find(source => source.id === id)?.table || id).join('、')),
      ...(relationships.length ? [muted('关联 · ' + relationships.map(edge => edge.left.field + ' → ' + edge.right.field).join('；'))] : []),
      actions(button('查看变量定义', () => navigate.semantic(scope.version)), ...(relationships.length ?
        [button('打开关系图', () => navigate.graph(scope.version))] : []))));
    if (state === 'needs_dataset_review' && !technical && context.actor.role === 'reviewer') {
      if (work.decision === 'correction_checkpoint') summary.append(button('核对修正并送独立审批', () => act(async () => {
        context.run = await api('/v1/dataset-builder/' + run.id + '/corrections/review', {method: 'POST', body: {
          revision: run.revision, decision_digest: work.decision_digest, reason: '复核修正对象及范围。'}});
        await refresh();
        render('builder');
      })));
      else summary.append(reviewControls(run, option, index));
    }
    lower.append(summary);
  });
  if (!work.options.length && state === 'needs_dataset_review' && !technical && context.actor.role === 'reviewer') {
    lower.append(reviewControls(run, null, 0));
  }
  if (work.impact) lower.append(details([['新增字段', work.impact.added_fields.join('、') || '—'],
    ['移除字段', work.impact.removed_fields.join('、') || '—']]));
  const delta = versionDelta(work.impact);
  if (delta) lower.append(delta);
  if (state !== 'released' && context.actor.role === 'requester') lower.append(
    button('修改需求并重新规划', () => {
      context.draft = run.request.requirement;
      context.revises = run.request.revises;
      context.scope = context.data.models.find(model => model.version === run.request.semantic_scope) || null;
      setMode(run.request.mode);
      render('builder');
      byId('requirement').focus();
    }));
  if (state === 'awaiting_release' && context.actor.role === 'approver') {
    lower.append(button('独立授权发布', () => act(async () => {
      context.run = await api('/v1/runs/' + run.id + '/decisions', {method: 'POST', body: {
        kind: 'release', decision: 'approve', purpose_ref: run.request.purpose_ref, version: run.version.id,
        content_digest: run.version.content_digest, note: '批准当前版本、用途与接收方。'}});
      await refresh();
      render('builder');
    }), 'button primary'));
  }
  if (state === 'released') {
    const controls = actions(button('查看治理与血缘', () => navigate.lineage(run.id)));
    if (context.actor.role === 'requester') controls.append(
      button('预览数据', () => act(() => preview(run, lower))),
      ...(!work.watch && !work.options[work.chosen]?.selection.compose_with
        && !work.options[work.chosen]?.selection.federation?.length
        ? [button('跟踪来源批次', () => act(async () => {
          context.run = await api('/v1/dataset-builder/' + run.id + '/continuity', {method: 'POST',
            body: {revision: run.revision, content_digest: run.version.content_digest}});
          render('builder');
        }))] : []),
      button('用新批次重新生成', () => act(() => regenerate(run))),
      button('下载 CSV', () => act(async () => {
        const blob = await api(explorerPath(run) + '/csv' + purposeQuery(), {binary: true});
        const url = URL.createObjectURL(blob);
        const link = element('a');
        link.href = url;
        link.download = run.version.dataset + '.csv';
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      })),
      button('查看交付 API', () => {
        const panel = document.createElement('dialog');
        panel.setAttribute('aria-label', '数据集交付 API');
        panel.append(box('dialog-body', row(heading('数据集交付 API'), button('关闭', () => panel.close())),
          code('GET ' + explorerPath(run).replace(/\/explore$/, '/artifacts/data') + purposeQuery()),
          muted('使用已获授权的需求方令牌。该地址绑定当前数据集版本和用途。')));
        panel.addEventListener('close', () => panel.remove(), {once: true});
        document.body.append(panel);
        panel.showModal();
      }),
      button('修改此版本', () => {
        Object.assign(context, {revises: run.id, draft: '', scope: null});
        setMode(run.request.mode);
        render('builder');
        byId('requirement').focus();
      }));
    lower.append(controls);
  }
  return pane;
}
async function preview(run, target, offset = 0) {
  const overview = await api(explorerPath(run) + purposeQuery() + '&limit=8');
  const view = context.preview?.run === run.id ? context.preview
    : {run: run.id, fields: overview.dictionary.fields.map(field => field.id), filter: null};
  context.preview = view;
  const suffix = view.filter ? '&filter_field=' + encodeURIComponent(view.filter.field) +
    '&filter_value=' + encodeURIComponent(view.filter.value) : '';
  const page = offset || suffix ? await api(explorerPath(run) + '/rows' + purposeQuery() + '&limit=8&offset=' + offset + suffix) : overview.page;
  const table = element('table');
  const primary = overview.dictionary.primary_key;
  const draw = () => renderTable(table, [...view.fields, '操作'], page.rows.map(item => [
    ...view.fields.map(field => item[field]),
    button('溯源并修正', () => act(() => correctionPanel(run, overview, String(item[primary]), view.fields.find(field => field !== primary))))]));
  draw();
  const fieldToggles = box('preview-fields', ...overview.dictionary.fields.map(field => {
    const label = element('label');
    const checkbox = element('input');
    checkbox.type = 'checkbox';
    checkbox.checked = view.fields.includes(field.id);
    checkbox.addEventListener('change', () => {
      if (!checkbox.checked && view.fields.length === 1) { checkbox.checked = true; return; }
      view.fields = [...fieldToggles.querySelectorAll('input:checked')].map(item => item.value);
      draw();
    });
    checkbox.value = field.id;
    label.append(checkbox, field.id);
    return label;
  }));
  const filterField = element('select');
  filterField.setAttribute('aria-label', '预览筛选字段');
  setOptions(filterField, overview.dictionary.fields.map(field => ({value: field.id, label: field.id})), view.filter?.field);
  const filterValue = element('input');
  filterValue.setAttribute('aria-label', '预览筛选值');
  filterValue.placeholder = '等值筛选';
  filterValue.value = view.filter?.value ?? '';
  const filter = actions(filterField, filterValue, button('筛选预览', () => act(async () => {
    const previous = view.filter;
    view.filter = {field: filterField.value, value: filterValue.value};
    try { await preview(run, target); } catch (error) { view.filter = previous; throw error; }
  })), ...(view.filter ? [button('清除筛选', () => act(async () => { view.filter = null; await preview(run, target); }))] : []));
  const previous = button('上一页', () => act(() => preview(run, target, Math.max(0, offset - 8))));
  const next = button('下一页', () => act(() => preview(run, target, offset + 8)));
  previous.disabled = offset === 0;
  next.disabled = offset + 8 >= page.total;
  const content = card(row(heading('版本预览'), badge(page.total + ' 行')), list(filter, fieldToggles,
    box('table-scroll', table), actions(previous, next, button('查找未出现的记录', () => correctionPanel(run, overview)))));
  content.id = 'preview';
  byId('preview')?.remove();
  target.append(content);
}
function showBuilder() {
  const root = list();
  if (context.actor.role === 'requester') root.append(buildForm());
  if (context.run) root.append(runDetails(context.run));
  else if (context.actor.role !== 'requester') root.append(empty('选择要复核或审批的任务。'));
  main.replaceChildren(box('split', root, taskList(context.data.datasets, item => act(() => openRun(item)))));
}

function showGovernance() {
  const visible = context.data.datasets.filter(run => run.version && (
    context.actor.role !== 'requester' || run.state === 'released'));
  const centre = card();
  centre.classList.add('semantic-body');
  const inspector = card(labelText('版本清单'), empty('选择版本以查看固化来源与用途。'));
  inspector.classList.add('inspector');
  const inspect = run => act(async () => {
    context.lineage = run.id;
    const item = await api('/v1/platform/lineage/' + run.id + purposeQuery());
    for (const control of versions.querySelectorAll('[data-run]')) {
      control.setAttribute('aria-pressed', String(control.dataset.run === run.id));
    }
    const base = context.data.models.find(model => model.version === item.dependencies.selection.base_version);
    const updated = visible.filter(entry => entry.request.revises === run.id);
    const epochs = box('history-tabs');
    const content = box('stack');
    const columnFocus = box('mapping-strip lineage-path');
    const columnPicker = box('cluster');
    const pick = column => {
      const dictionary = base?.fields.find(field => field.id === column.target);
      columnFocus.replaceChildren(...column.inputs.map(input => {
        const source = context.data.sources.find(asset => asset.id === input.source);
        return box('mapping-node tone-raw', labelText('原始字段'), code(ref(input)),
          muted('快照 ' + short(item.snapshots[input.source])),
          ...(source ? [button('查看原始字段', () => navigate.source(input.source, input.field))] : []));
      }), element('span', 'trace-arrow', '→'), box('mapping-node tone-semantic', labelText('标准变量'),
        element('strong', '', dictionary?.semantic || column.target), muted('转换 · ' + column.operator),
        ...(base ? [button('查看认证定义', () => navigate.semantic(base.version, column.target))] : [])),
      element('span', 'trace-arrow', '→'), box('mapping-node tone-curated', labelText('交付列'), element('strong', '', column.target),
        muted('版本 ' + short(item.version.id))));
      for (const control of columnPicker.children) control.setAttribute('aria-pressed', String(control.textContent === column.target));
    };
    for (const column of item.columns) columnPicker.append(button(column.target, () => pick(column)));
    if (item.columns.length) pick(item.columns[0]);
    const conditions = item.dependencies.filters.map(filter => box('lineage-path',
      muted(filter.field + ' ' + filter.op + ' ' + filter.value), ...filter.inputs.map(input => code(ref(input)))));
    const relations = item.dependencies.relationships.map(edge => code(ref(edge.left) + ' → ' + ref(edge.right)));
    const impact = item.impact;
    const planning = item.planning;
    const tabs = [
      ['字段血缘', () => [heading('输出字段血缘'), columnPicker, columnFocus, heading('筛选、分组与关联依赖'),
        ...(conditions.length ? conditions : []),
        ...item.dependencies.groups.map(group => muted(group.label + ' · ' + group.output)),
        ...relations,
        ...(!conditions.length && !relations.length && !item.dependencies.groups.length ? [muted('此版本为直接字段投影。')] : []),
        ...(base && relations.length ? [button('查看关系证据', () => navigate.graph(base.version))] : [])]],
      ['质量检查', () => [row(heading('冻结质量结果'), badge(item.quality.passed ? '通过' : '待复查', !item.quality.passed)),
        details([['原始行', item.quality.source_records], ['可用行', item.quality.accepted],
          ['已筛除', item.quality.filtered], ['隔离行', item.quality.quarantined]]),
        ...(item.rules.length ? item.rules.map(rule => box('lineage-path', code(rule.id),
          muted((rule.rule?.kind || '检查') + ' · ' + (rule.enforced ? '已执行' : '观察')))) : [muted('当前版本无独立规则。')])]],
      ['AI 与专家', () => [heading('规划与判断'), muted(planning.requirement), details([
          ['模式', modes[planning.mode]], ['首轮模型', planning.first?.returned_model || planning.first?.mode],
          ['AI 首轮依据', planning.hypotheses.join('；') || planning.chosen], ['初始待确认问题', planning.question],
          ['专家修订模型', planning.expert_turn?.returned_model || planning.expert_turn?.mode]]),
        ...item.reviews.map(review => box('lineage-path', labelText(review.action), muted(review.actor + ' · ' + review.reason),
          code(short(review.previous_digest)))),
        ...(item.reviews.length ? [] : [muted('此版本无专家修订记录。')])]],
      ['权限与审计', () => [heading('授权与内容指纹'), details([
          ['用途', run.request.purpose_ref], ['接收方', item.grant?.recipient], ['审批员', item.grant?.actor],
          ['内容指纹', code(item.version.content_digest)], ['定义指纹', code(item.definition_digest)]]),
        ...(item.audit.length ? item.audit.map(event => muted(event.action + ' · ' + (event.result || '已记录'))) :
          [muted(context.actor.role === 'approver' ? '暂无独立审计事件。' : '审批员可访问完整审计记录。')])]],
    ];
    for (const [label, children] of tabs) {
      const control = button(label, () => {
        for (const item of epochs.children) item.setAttribute('aria-pressed', String(item === control));
        content.replaceChildren(...children());
      });
      control.setAttribute('aria-pressed', 'false');
      epochs.append(control);
    }
    epochs.firstElementChild.click();
    centre.replaceChildren(row(heading('版本与依赖'), badge(item.grant?.result === 'approve' ? '已审批' : '待审批')),
      muted(run.request.requirement), epochs, content);
    inspector.replaceChildren(labelText('版本清单'), heading(run.dataset), list(
      details([['版本', code(short(run.id))], ['用途', run.request.purpose_ref],
        ['审批员', item.grant?.actor], ['上版', item.dependencies.revises ? short(item.dependencies.revises) : '—'],
        ['新增字段', impact.added_fields.join('、') || '—'], ['移除字段', impact.removed_fields.join('、') || '—'],
        ...(impact.previous_groups?.length ? [['上一分组', impact.previous_groups.join('、')], ['当前分组', impact.groups.join('、') || '—']] : [])]),
      heading('冻结来源'), ...Object.entries(item.snapshots).map(([source, hash]) => muted(source + ' · ' + short(hash))),
      ...(updated.length ? [heading('下游版本'), ...updated.map(entry => asset(entry.dataset, short(entry.id), () => inspect(entry)))] : []),
      button('复跑并校验指纹', () => act(async () => {
        const receipt = await api('/v1/runs/' + run.id + '/replay', {method: 'POST'});
        return receipt.matches ? '复跑通过，内容指纹一致。' : '复跑结果不同。';
      }))));
  });
  const versions = taskList(visible, inspect, '可见数据集版本');
  versions.classList.add('tree-pane');
  if (context.data.impacts.length) versions.append(list(heading('专家修订影响'),
    ...context.data.impacts.map(item => asset(short(item.run), '影响 ' + item.impact.affected_runs.length + ' 个运行',
      () => navigate.workflow(item.run)))));
  centre.append(empty('选择版本，查看绑定的基础计划与字段。'));
  main.replaceChildren(box('atlas-grid', versions, centre, inspector));
  const selected = visible.find(run => run.id === context.lineage) || visible[0];
  if (selected) setTimeout(() => { if (context.view === 'lineage' && centre.isConnected) inspect(selected); }, 0);
}

for (const nav of document.querySelectorAll('[data-view]')) {
  nav.addEventListener('click', () => { if (!context.busy) render(nav.dataset.view); });
}
byId('open-auth').addEventListener('click', () => byId('identity').showModal());
byId('close-auth').addEventListener('click', () => byId('identity').close());
byId('sign-in').addEventListener('submit', event => {
  event.preventDefault();
  act(async () => {
    await connect(byId('token').value.trim());
    byId('token').value = '';
  });
});
byId('purpose').addEventListener('change', () => act(async () => {
  resetScope();
  await refresh();
  render();
}));
byId('global-mode').addEventListener('change', event => setMode(event.target.value));
byId('new-dataset').addEventListener('click', () => {
  navigate.build(null);
});
const theme = byId('theme');
function applyTheme(value) {
  document.documentElement.dataset.theme = value;
  theme.textContent = value === 'dark' ? '☼' : '☾';
  theme.setAttribute('aria-label', value === 'dark' ? '切换亮色主题' : '切换深色主题');
}
applyTheme(localStorage.getItem('nexus-theme') === 'light' ? 'light' : 'dark');
theme.addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  localStorage.setItem('nexus-theme', next);
  applyTheme(next);
  if (context.view === 'map' || context.view === 'graph') render();
});
function beginSearch() {
  if (!context.data || context.busy) return;
  const dialog = byId('search-dialog');
  if (!dialog.open) dialog.showModal();
  byId('asset-query').focus();
}
byId('open-search').addEventListener('click', beginSearch);
byId('close-search').addEventListener('click', () => byId('search-dialog').close());
document.addEventListener('keydown', event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k' &&
      context.data && !document.querySelector('dialog[open]:not(#search-dialog)')) {
    event.preventDefault();
    beginSearch();
  }
});
byId('asset-query').addEventListener('input', event => {
  const matches = catalogSearch(context.data, event.target.value);
  byId('search-results').replaceChildren(...matches.map(entry => asset(entry.title, entry.note, () => {
    byId('search-dialog').close();
    if (entry.type === 'source') navigate.source(entry.source, entry.field);
    else if (entry.type === 'semantic') navigate.semantic(entry.model, entry.field);
    else navigate.lineage(entry.run);
  })));
  if (!matches.length && event.target.value.trim()) byId('search-results').append(muted('没有匹配的可见资产。'));
});
byId('close-govern').addEventListener('click', () => byId('govern-dialog').close());
byId('govern-form').addEventListener('submit', event => {
  event.preventDefault();
  const source = context.governSource;
  const requirement = byId('govern-requirement').value.trim();
  byId('govern-dialog').close();
  act(async () => {
    const run = await api('/v1/optimization/workflows', {method: 'POST', body: {
      requirement, purpose_ref: byId('purpose').value, governance_mode: currentMode(),
      source_refs: [source.id], database_refs: source.database ? [source.database] : []}});
    await refresh();
    render('map');
    showWorkflow(run);
  }, '正在核验来源与治理定义…');
});
render();
if (new URLSearchParams(location.search).get('example') === '1') {
  act(async () => {
    context.example = await api('/demo/platform-example');
    byId('example-roles').append(...Object.entries(context.example.roles).map(([role, token]) =>
      button(roles[role], () => act(() => connect(token)))));
    await connect(context.example.roles.requester);
  });
} else {
  fetch('/demo/platform-example', {cache: 'no-store'}).then(response => {
    if (response.ok && !context.actor) {
      context.demoReady = true;
      render();
    }
  }).catch(() => {});
}
