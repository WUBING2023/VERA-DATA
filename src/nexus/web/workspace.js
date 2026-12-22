import {Explorer} from './explorer.js';
import {MiningWorkbench} from './mining.js';
import {OptimizationWorkbench} from './optimization.js';
import {byId, displayNumber, element, renderTable, setOptions} from './ui.js';

const roleNames = {requester: '需求方', reviewer: '业务专家', approver: '审批员'};
const stateLabels = {collecting: '正在生成计划', needs_definition_review: '待确认定义', needs_mapping_review: '待复核',
  awaiting_release: '待授权', quality_blocked: '质检未通过', released: '已授权', failed: '失败',
  release_rejected: '授权被驳回', mapping_rejected: '复核被驳回', superseded: '已有新修订', observed: '已核验定义'};
const viewLabels = {intake: '发起需求', definition: '语义治理', review: '映射复核', explore: '数据探索', mining: '数据挖掘'};
const explorer = new Explorer(message => alertUser(message, 'error'));
const state = {token: null, actor: null, demo: null, catalog: [], runs: [], current: null, view: 'intake', busy: false};
const params = new URLSearchParams(window.location.search);
const miner = new MiningWorkbench(parameters => perform('正在分析授权版本…', async () => {
  const sample = releasedReports().find(run => run.id === byId('mining-release').value);
  if (!sample) throw new Error('请选择已授权的交付版本。');
  const body = {...parameters, purpose_ref: sample.request.purpose_ref};
  miner.show(await api(versionPath(sample) + '/analysis', {method: 'POST', body}));
}));
const optimizationPath = '/v1/optimization/workflows';
const optimizer = new OptimizationWorkbench({
  intervene: (id, body) => perform('正在重新验证治理修订…', async () => {
    const run = await api(optimizationPath + '/' + id + '/interventions', {method: 'POST', body});
    await refreshRuns();
    await openDefinition(run);
  }),
  open: id => perform('正在读取治理修订…', () => openRun(id, 'definition')),
  release: (run, note) => perform('正在登记交付授权…', async () => {
    const revised = await api('/v1/runs/' + run.id + '/decisions', {method: 'POST', body: {
      kind: 'release', decision: 'approve', version: run.version.id, content_digest: run.version.content_digest,
      purpose_ref: run.request.purpose_ref, note,
    }});
    await refreshRuns();
    await openDefinition(revised);
  }),
  explore: id => perform('正在读取授权数据…', () => openExplore(id)),
  replay: (run, result) => perform('正在用冻结输入复跑…', async () => {
    const receipt = await api('/v1/runs/' + run.id + '/replay', {method: 'POST'});
    result.textContent = receipt.matches ? '复跑通过 · 版本内容指纹一致' : '复跑失败';
  }),
});

async function api(path, {token = state.token, body, method = 'GET', headers = {}, signal, binary = false} = {}) {
  const authentication = token ? {Authorization: 'Bearer ' + token} : {};
  const response = await fetch(path, {
    method, cache: 'no-store', credentials: 'same-origin', signal,
    headers: {...authentication, ...headers, ...(body ? {'Content-Type': 'application/json'} : {})},
    ...(body ? {body: JSON.stringify(body)} : {}),
  });
  if (binary && response.ok) return response.blob();
  const payload = await response.json();
  if (!response.ok) {
    const detail = payload.detail;
    const explanation = detail?.issues?.join('\n') || detail?.message || (typeof detail === 'string' ? detail : '');
    throw new Error(explanation || '请求失败（HTTP ' + response.status + '）。');
  }
  return payload;
}

function alertUser(message = '', kind = 'status') {
  const alert = byId('alert');
  alert.textContent = message;
  alert.dataset.kind = kind;
  alert.hidden = !message;
}

async function perform(message, work) {
  if (state.busy) return;
  state.busy = true;
  const versionSelectors = ['reports', 'mining-release'].map(byId);
  for (const selector of versionSelectors) selector.disabled = true;
  byId('main').setAttribute('aria-busy', 'true');
  alertUser(message);
  try {
    await work();
    alertUser();
  } catch (error) {
    alertUser(error.message || '操作失败。', 'error');
  } finally {
    state.busy = false;
    for (const selector of versionSelectors) selector.disabled = false;
    byId('main').setAttribute('aria-busy', 'false');
  }
}

function standardLabel(ref) {
  return state.catalog.find(item => item.ref === ref)?.title || ref;
}

function runLabel(run) {
  const ref = run.dataset_spec?.standard_ref;
  return ref ? standardLabel(ref) : run.request.requirement;
}

function show(view) {
  state.view = view;
  byId('view-label').textContent = viewLabels[view];
  for (const section of document.querySelectorAll('.page')) section.hidden = section.id !== view;
  for (const button of document.querySelectorAll('[data-view]')) {
    if (button.dataset.view === view) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
}

function renderRecent() {
  const runs = state.runs.slice(0, 12).map(run => {
    const button = element('button');
    const dot = element('span', 'run-dot');
    dot.dataset.state = run.state;
    dot.setAttribute('aria-hidden', 'true');
    button.append(dot, element('span', '', runLabel(run)));
    button.title = runLabel(run) + ' · ' + (stateLabels[run.state] || run.state);
    if (state.current?.id === run.id) button.setAttribute('aria-current', 'true');
    button.addEventListener('click', () => perform('正在读取运行记录…', () => openRun(run.id)));
    return button;
  });
  byId('recent-runs').replaceChildren(...runs);
  const pending = state.runs.filter(run => ['needs_definition_review', 'needs_mapping_review', 'awaiting_release'].includes(run.state)).length;
  byId('queue-count').textContent = pending;
  byId('queue-count').hidden = !pending;
}

function updateRequestForm() {
  const actor = state.actor;
  const sources = byId('sources');
  const selected = new Set([...sources.querySelectorAll('input:checked')].map(item => item.value));
  sources.replaceChildren(...(actor?.sources || []).map(source => {
    const label = element('label', 'source-option');
    const checkbox = element('input');
    checkbox.type = 'checkbox';
    checkbox.value = source.id;
    checkbox.checked = selected.size ? selected.has(source.id) : actor.default_sources.includes(source.id);
    label.append(checkbox, element('span', '', source.id), element('small', '', source.connector));
    return label;
  }));
  setOptions(byId('purpose'), (actor?.purposes || []).map(value => ({value, label: value})),
    byId('purpose').value || actor?.default_purpose);
  setOptions(byId('standard'), [{value: '', label: '由 AI 选择'},
    ...state.catalog.map(item => ({value: item.ref, label: item.title}))], byId('standard').value);
  byId('submit-request').disabled = actor?.role !== 'requester';
  const enabled = Boolean(actor?.optimization);
  byId('definition-nav').hidden = !enabled;
  byId('definition-mode').hidden = !enabled;
  const listed = byId('database-choices');
  listed.replaceChildren(...(actor?.optimization?.databases || []).map(id => {
    const control = element('label', 'source-option');
    const input = element('input');
    input.type = 'checkbox';
    input.value = id;
    input.addEventListener('change', () => {
      if (input.checked) for (const current of sources.querySelectorAll('input:checked')) current.checked = false;
    });
    control.append(input, element('span', '', id));
    return control;
  }));
  byId('definition-databases').hidden = !listed.children.length || byId('automation').value === 'legacy';
  const options = (actor?.local_workspaces || []).map(x => ({value:x.id, label:x.title}));
  byId('studio-link').hidden = !options.length;
  byId('workspace-choice').hidden = !options.length;
  if (actor?.optimization || actor?.sources?.length) options.unshift({value:'',label:'按用途选择来源并申请交付'});
  setOptions(byId('workspace-select'), options);
  refreshWorkspace();
}

const currentSpace = () => state.actor?.local_workspaces?.find(s => s.id === byId('workspace-select').value);
const defaultPrompt = byId('requirement').placeholder;
function refreshWorkspace() {
  const space = currentSpace();
  const details = byId('workspace-details');
  byId('workspace-response').replaceChildren();
  byId('workspace-response').hidden = true;
  byId('request-policy').hidden = Boolean(space);
  byId('source-fieldset').hidden = Boolean(space);
  byId('definition-mode').hidden = Boolean(space) || !state.actor?.optimization;
  byId('definition-databases').hidden = Boolean(space) || byId('automation').value === 'legacy' ||
    !byId('database-choices').children.length;
  byId('purpose').disabled = Boolean(space);
  byId('intake-title').textContent = space ? '核对数据与规则' : '发起数据需求';
  byId('intake-intro').textContent = space ? '对登记的表进行只读试算。需要调整清洗规则时，可提交给复核人。' : '选择来源和用途，再说明每行代表什么、需要哪些字段。';
  byId('request-note').textContent = space ? '本次只生成预览，原始数据保持不变。' : '提交后会先检查来源权限和数据质量。';
  byId('submit-request').textContent = space ? '开始试算 →' : '提交需求 →';
  byId('requirement').placeholder = space ?
    '例如，分析金额、日期和状态的清理规则。也可以按已确认规则生成本月汇总。' : defaultPrompt;
  details.replaceChildren();
  details.hidden = !space;
  byId('intake-guide').hidden = Boolean(space);
  byId('intake-guide-title').textContent = space ? '本次可使用的数据' : (state.demo ? '选一个场景' : '接入条件');
  if (!space) return;
  for (const s of space.sources) {
    const line = element('p');
    line.append(element('strong','',s.title),document.createTextNode(
      (s.title === s.name ? '' : s.name + ' · ') + s.fields + ' 列可读' +
      (s.editable ? ' · ' + s.editable + ' 列可分析清理规则' : ' · 只读')));
    details.append(line);
  }
  details.append(element('p','', '登记用途 ' + space.purpose + ' · ' + space.standards + ' 项标准映射'),
    element('p','', '每次重新检查已批准的规则。原库保持只读。' +
      (space.max_rows ? '候选预览最多 ' + space.max_rows + ' 行，未授权发布。' : '仅显示汇总检查，隐藏明细。')));
}
byId('workspace-select').addEventListener('change', refreshWorkspace);

function previewValue(value, column) {
  // A text code is not automatically a number. Preserve signs and every
  // significant decimal, dropping only padding zeroes on monetary outputs.
  if (!/金额|实收|应收|[（(]元[）)]|\b(total|amount|gross|net|price)\b|_(usd|cny)$/i.test(column)) return value;
  const parts=/^(-?)(0|[1-9]\d*)\.(\d{2,})$/.exec(value);
  if (!parts) return value;
  const decimals=parts[3].replace(/0+$/,'').padEnd(2,'0');
  return parts[1] + new Intl.NumberFormat('zh-CN').format(BigInt(parts[2])) + '.' + decimals;
}

async function workspaceQuestion(space, calendar = null, grouping = null) {
  const response = byId('workspace-response');
  const input = byId('requirement');
  const selector = byId('workspace-select');
  const actor = state.actor;
  const requirement = input.value.trim();
  response.replaceChildren();
  response.hidden = true;
  input.disabled = selector.disabled = true;
  try {
    const r = await api('/v1/local-workspaces/' + encodeURIComponent(space.id) + '/question', {
      method:'POST',body:{requirement,revision:space.revision,...(calendar ? {calendar} : {}),...(grouping ? {grouping} : {})}
    });
    if (actor !== state.actor || currentSpace() !== space) return;
    const heading = operations[r.operation] || '工作区';
    const stats = Object.entries(r.counts).filter(([k]) => quantities[k])
      .map(([k,n]) => displayNumber(n) + ' ' + quantities[k]);
    response.hidden = false;
    if (r.status !== 'candidate') {
      if (['calendar_definition_needed','category_definition_needed'].includes(r.reason) && r.clarification) {
        const q = r.clarification;
        const category = r.reason === 'category_definition_needed';
        const choices = element('div','review-actions');
        response.append(element('strong','',q.question));
        if (q.context) response.append(element('p','',q.context));
        response.append(element('p','',q.impact));
        if (q.examples && q.examples.kind === 'authorized_snapshot') {
          const sample = q.examples;
          const details = element('details','workspace-evidence');
          const summary = element('summary','','查看来源记录 · ' + sample.rows.length + ' 条');
          const scroll = element('div','workspace-scroll');
          const table = element('table');
          scroll.tabIndex = 0;
          renderTable(table,sample.columns,sample.rows);
          for (const row of table.tBodies[0].rows) {
            [...row.cells].forEach((cell,i) => { cell.dataset.title=sample.columns[i]; });
          }
          scroll.append(table);
          details.append(summary,element('small','',sample.source + ' · 本次导入快照 ' +
            sample.snapshot.slice(0,10) + ' · 仅显示获准的列'),scroll,
            element('small','','这里是筛选前的来源记录，供辨认字段。查看记录不会确认口径。'));
          response.append(details);
        }
        response.append(choices,element('small','',q.guidance));
        for (const field of q.options) {
          const pick = button(category ? (field === 'code' ? '按登记编码分组' : '按显示名称分组') : '用 ' + field + ' 计算');
          pick.addEventListener('click', () => {
            if (actor !== state.actor || currentSpace() !== space || input.value.trim() !== requirement) {
              alertUser('需求或数据范围有变化，请重新提交后再选择。','error');
              return;
            }
            perform(category ? '正在核对来源版本，并重新计算分组…' : '正在核对来源版本，并按你选的日期重新计算…',
              () => category ? workspaceQuestion(space, calendar, {representation:field,revision:q.revision})
                : workspaceQuestion(space, {field,revision:q.revision}, grouping));
          });
          choices.append(pick);
        }
        const unsure = button('暂不确定');
        unsure.addEventListener('click', () => {
          choices.replaceChildren(element('p','',category ? '已暂停，没有选择分组口径。核对后可重新提交。'
            : '已暂停，没有采用任何日期。核对后可重新提交这条需求。'));
        });
        choices.append(unsure);
        return;
      }
      const reasons = {approved_rule_needs_recheck:'标准、数据格式或授权已变化，需要重新核实清理规则。',
        calendar_context_changed:'数据、可用来源或需求已变化。请重新提交需求，核对新的日期选项。',
        category_context_changed:'来源、授权或需求有变化。请重新提交，核对本次分组。',
        category_choice_conflict:'分组说明有冲突，请指明按哪个来源的编码或名称分组。',
        category_code_incomplete:'当前记录缺少编码、名称或版本，或存在不同编码体系、版本。已停止合并。可以先核对缺失信息；多套字典并存时，可指定一套字典或要求按编码体系、版本和登记编码分别统计。',
        measurement_conflict:'查询未通过统计口径核验，已拦下结果。',
        group_identity_missing:'部分记录缺少所属组的编号，无法判断整组是否满足条件，已停止计算。',
        category_unverified:'无法确认这些记录是否按要求分组，暂未生成结果。',
        event_window_not_registered:'当前只登记了全时段条数，无法核算指定时段。请先登记时间起点、分钟偏移字段和允许统计的时长。',
        event_window_anchor:'本次需求的起算方式和来源登记不一致。请核对从哪个时刻开始计时。',
        event_window_not_granted:'当前来源未开放这个时长的统计。没有使用全期数据代替。',
        event_window_ambiguous:'请只指定一个起点和一段时长，例如“每次签收后首 6 小时，含起点、不含终点”。',
        event_window_empty:'当前时间段没有符合条件的条目。尚未核实全部对象的范围，暂不输出零值。',
        event_window_stale:'时间统计和当前来源不一致，请重新读取来源。',
        event_window_not_applied:'没有核实本次时间范围是否被使用，已拦下结果。',
        event_window_parent_conflict:'时段内有明细记录无法对应到唯一的登记记录。请先核对两份来源覆盖的范围和编号。',
        calendar_choice_conflict:'这条说明与登记的日期含义或可用列有冲突，请核对来源说明。',
        calendar_filter_unverified:'没有通过统计日期核验，本次未生成结果。已保留问题和核验记录。',
        approved_rules_missing:'这些数据还没有可用的确认规则。请先分析清洗规则并请复核人确认。',
        unsafe_numeric_cast:'有些值无法转成数值，直接汇总会漏算。请先预览并复核金额或计量字段的清洗规则。',
        unresolved_intent:'暂时没能确定如何完成这项需求。请核对要使用的来源、计算口径和希望得到的字段。',
        source_vote_required:'系统未能为每个来源保留投票依据，已停止合并。',
        discovery_probe_required:'系统未能确定从哪一列查找关联，没有执行合并或汇总。',
        model_unavailable:'模型服务未返回可用结果，计算尚未完成。请检查连接和服务状态。',invalid_binding:'模型未能把需求对应到获准的数据表和字段，尚未执行计算。',
        no_valid_query:'计算未通过校验，尚无可用结果。',row_table_denied:'当前范围不允许生成数据表。',
        entity_roles_unresolved:'目录里的编号和名称可能用反了，系统复查后仍无法确定，本次未生成对照表。',
        unmatched_parent_loss:'按本次口径，没有对应明细的记录也要保留。系统发现计算会漏掉这些记录，已拦下结果。',
        unsafe_calendar:'有日期格式不一致或无法识别，直接统计可能漏掉记录。请先预览并核对日期清洗规则，再按确认的规则计算。',
        identity_scope_unresolved:'系统没能同时核对编号和它的使用范围，可能会把不同地点的同号单据算在一起。本次未生成结果。',
        target_contract_required:'系统未能确认输出列和每行代表的对象，没有生成表。'};
      response.append(element('strong','','暂未生成候选'),
        element('p','',reasons[r.reason] || '未能核实本次需求，请检查口径或授权范围。'),
        element('p','',r.recheck.map(parts => parts.join(' · ')).join('，')));
      return;
    }
    response.append(element('strong','', [heading,...stats].join(' · ')));
    if (r.grouping) response.append(element('p','',
      '本次按' + r.grouping.role + '的' + (r.grouping.scoped ? '字典范围和登记编码分别' :
        r.grouping.verified[0] === 'code' ? '登记编码' : '显示名称') + '分组，已核对纳入统计的记录。'));
    if (r.event_window) {
      const limit = r.event_window.stop_minute;
      const length = limit % 60 === 0 ? (limit / 60) + ' 小时' : limit + ' 分钟';
      response.append(element('p','', '每次' + r.event_window.anchor + '起算，统计前 ' + length + '，含起点、不含终点。'));
    }
    if (r.calendar) response.append(element('p','',
      (r.calendar.basis === 'registered' ? '按来源说明，' : '仅本次计算，') +
      r.calendar.role + '采用 ' + r.calendar.source + '.' + r.calendar.field + '。已核对统计区间。'));
    if (r.rules.length) response.append(element('p','', '已复用 ' + r.rules.length + ' 条清理规则，涉及 ' +
      r.rules.map(s => s.title || s.field).join('、') + '。'));
    if (r.columns.length) {
      const scroller = element('div','workspace-scroll');
      scroller.tabIndex=0;
      const table = element('table');
      const titles = r.display_columns || r.columns;
      renderTable(table,titles,r.rows.map(row => row.map((cell,i) => previewValue(cell,r.columns[i]))));
      for (const row of table.tBodies[0].rows) {
        [...row.cells].forEach((cell,i) => { cell.dataset.title=titles[i]; });
      }
      scroller.append(table);
      if (r.display_columns) response.append(element('small','', '已按登记记录和时段内的明细逐项核对。'));
      response.append(scroller);
    }
    if (r.operation === 'clean') response.append(element('p','',
      '建议只做预览。请由登记审核人核对变更，批准后可在下次提问时自动复用。'));
    const names = keys => keys.map(k => space.sources.find(s=>s.name===k)?.title || k).join('、');
    if (r.references?.length) response.append(element('small','', '采用标准表 ' + names(r.references)));
    response.append(element('small','', '依据 ' + names(r.inputs) + ' · 试算 ' +
      r.message_id.slice(0,8) + ' · 未发布'));
  } finally {
    input.disabled = selector.disabled = false;
  }
}

function renderPresets() {
  if (!state.demo) return;
  byId('demo-label').textContent = state.demo.mode === 'live' ? '合成数据 · 真实模型' : '合成数据 · 离线演示';
  byId('demo-label').hidden = false;
  byId('demo-presets').hidden = false;
  byId('intake-guide-title').textContent = '选一个场景';
  byId('demo-presets').replaceChildren(...state.demo.examples.map(example => {
    const button = element('button', 'preset');
    button.append(element('span', '', example.title), element('span', '', '→'));
    button.addEventListener('click', () => {
      byId('requirement').value = example.requirement;
      for (const input of byId('sources').querySelectorAll('input')) input.checked = example.sources.includes(input.value);
      byId('purpose').value = example.purpose;
      byId('standard').value = '';
      byId('requirement').focus();
    });
    return button;
  }));
  byId('demo-roles').hidden = false;
  byId('demo-roles').replaceChildren(...Object.entries(state.demo.roles).map(([role, token]) => {
    const button = element('button', '', roleNames[role]);
    button.type = 'button';
    button.addEventListener('click', () => perform('正在切换演示身份…', async () => {
      await connect(token, {preserveRun: true});
      byId('identity-dialog').close();
    }));
    return button;
  }));
}

async function connect(token, {preserveRun = true} = {}) {
  const actor = await api('/v1/session', {token});
  const [catalog, runs] = await Promise.all([api('/v1/standards', {token}), api('/v1/runs', {token})]);
  explorer.clear();
  miner.clear();
  const target = preserveRun && state.current?.optimization ? 'definition' : undefined;
  const requestedId = preserveRun ? state.current?.id : params.get('run');
  if (state.token && state.token !== token) byId('requirement').value = '';
  Object.assign(state, {actor, catalog, runs, token, current: null});
  document.body.classList.remove('signed-out');
  resetPolicyPanel(actor.rule_workspaces || []);
  byId('platform-link').hidden = !actor.dataset_builder;
  byId('open-auth').textContent = (roleNames[actor.role] || actor.role) + ' · ' + actor.name;
  byId('connection-label').textContent = 'Nexus 已连接';
  byId('connection-dot').classList.add('on');
  updateRequestForm();
  renderRecent();
  if (requestedId && runs.some(run => run.id === requestedId)) await openRun(requestedId, target);
  else if (state.demo && !preserveRun && runs.some(run => run.state === 'released')) await openExplore();
  else show(actor.role === 'requester' ? 'intake' : 'review');
  if (state.view === 'review' && !state.current) renderReview(null);
}

async function refreshRuns() {
  state.runs = await api('/v1/runs');
  renderRecent();
}

async function openRun(id, target) {
  if ((!target || target === 'explore') && releasedReports().some(run => run.id === id)) {
    await openExplore(id);
    return;
  }
  state.current = await api('/v1/runs/' + encodeURIComponent(id));
  renderRecent();
  if (state.current.optimization && target !== 'explore') {
    await openDefinition(state.current);
  } else if ((!target && state.current.state === 'released' && state.actor.role === 'requester') || target === 'explore') {
    await openExplore(state.current.id);
  } else {
    show('review');
    renderReview(state.current);
  }
}

async function openDefinition(run) {
  const history = await api(optimizationPath + '/' + run.id + '/history');
  state.current = run;
  renderRecent();
  show('definition');
  optimizer.show(run, state.actor, history);
  const form = byId('snapshot-question');
  form.hidden = !(run.owner === state.actor.name && !run.pending?.length && !run.successor_id &&
    ['observed', 'awaiting_release', 'released'].includes(run.state) &&
    state.actor.optimization?.agent_purposes?.includes(run.request.purpose_ref));
  form.reset();
  byId('snapshot-outcome').textContent = '';
}

const operations = {seek: '找关联表', clean: '清洗规则', link: '实体对齐', fuse: '多源融合',
  investigate: '跨库核对', query: '数据查询', build: '目标表校验', curate: '选材评估'};
const quantities = {rows: '行', columns: '列', attempts: '轮检查', sources: '个来源', candidates: '个候选',
  entities: '组实体', conflicts: '处冲突', collisions: '组重号', suggested: '条建议', checked: '项检查',
  matches: '个匹配', links: '个链接', examined: '个字段', merged: '组合并'};
byId('snapshot-question').addEventListener('submit', event => {
  event.preventDefault();
  const run = state.current;
  const field = byId('snapshot-intent');
  const requirement = field.value.trim();
  if (!run || !requirement || event.currentTarget.hidden) return;
  const output = byId('snapshot-outcome');
  perform('正在读取授权快照并验证计算…', async () => {
    output.textContent = '';
    field.disabled = true;
    try {
      const result = await api(optimizationPath + '/' + encodeURIComponent(run.id) + '/agent',
        {method: 'POST', body: {requirement}});
      if (state.current !== run) return;
      const called = result.planning?.contributing || [];
      const names = called.map(k => operations[k]).filter(Boolean);
      const counts = result.steps?.at(-1)?.counts || {};
      const values = Object.entries(counts).filter(([k,v]) => quantities[k] && Number.isSafeInteger(v))
        .map(([k,v]) => displayNumber(v) + ' ' + quantities[k]);
      output.dataset.state = result.status === 'candidate' ? 'candidate' : 'check';
      output.textContent = result.status === 'candidate' ?
        ['完成试算', names.join(' → '), values.join('，'), '未发布'].filter(Boolean).join(' · ') :
        result.status === 'blocked' ? '当前权限或数据范围不支持这次试算。' :
        '暂时无法核实结果，请补充计算口径或检查来源。';
    } finally {
      field.disabled = false;
    }
  });
});

async function openExplore(id) {
  show('explore');
  explorer.clear();
  const sample = selectReport(byId('reports'), id);
  const title = sample ? runLabel(sample) : '数据探索';
  const objective = sample?.dataset_spec?.objective;
  byId('explore-title').textContent = title;
  byId('report-subtitle').textContent = objective && objective !== title ? objective : '';
  byId('report-empty').textContent = state.actor?.role === 'requester'
    ? '完成审批后，可在此查看获授权的数据。' : '请连接获授权的需求方账号以查看交付数据。';
  if (!sample) return;
  byId('report-empty').textContent = '正在汇总完整数据并读取第一页…';
  const prefix = versionPath(sample) + '/explore';
  const request = (kind = '', parameters = {}, signal, binary = false) => {
    const query = new URLSearchParams({purpose_ref: sample.request.purpose_ref, ...parameters});
    return api(prefix + (kind ? '/' + kind : '') + '?' + query, {signal, binary});
  };
  const overview = await request().catch(error => {
    byId('report-empty').textContent = '读取交付版本失败。';
    throw error;
  });
  state.current = sample;
  renderRecent();
  explorer.load(overview, {request, download: (parameters, signal) => request('csv', parameters, signal, true)});
}

function releasedReports() {
  return state.actor?.role === 'requester' ? state.runs.filter(run => run.state === 'released' &&
    state.actor.purposes.includes(run.request.purpose_ref)) : [];
}

function selectReport(select, id) {
  const reports = releasedReports();
  setOptions(select, reports.map(run => ({value: run.id, label: runLabel(run) + ' · ' + run.id.slice(0, 8)})),
    id || state.current?.id);
  return reports.find(run => run.id === select.value);
}

function versionPath(run) {
  return '/v1/datasets/' + encodeURIComponent(run.version.dataset) + '/versions/' + encodeURIComponent(run.version.id);
}

async function openMining(id) {
  show('mining');
  miner.clear();
  const sample = selectReport(byId('mining-release'), id);
  byId('mining-subtitle').textContent = sample ? runLabel(sample) + ' · ' + sample.request.purpose_ref : '选择已授权的交付版本和分析方法。';
  byId('mining-empty').textContent = state.actor?.role === 'requester' ? '完成审批后，可对已授权版本执行分析。'
    : '请连接获授权的需求方账号。';
  if (!sample) return;
  const dictionary = await api(versionPath(sample) + '/artifacts/dictionary?purpose_ref=' + encodeURIComponent(sample.request.purpose_ref));
  state.current = sample;
  renderRecent();
  miner.attach(dictionary);
}

function statusCard(title, text) {
  const card = element('section', 'card review-card');
  card.append(element('h2', '', title), element('p', '', text));
  return card;
}

function button(label, primary = false) {
  const result = element('button', primary ? 'primary' : 'secondary', label);
  result.type = 'button';
  return result;
}

function questionSection(run) {
  const card = element('section', 'card review-card');
  card.append(element('h2', '', '待专家澄清'));
  const form = element('form', 'question-list');
  const editable = state.actor?.role === 'reviewer';
  for (const question of run.questions) {
    const prompt = element('div', 'question');
    prompt.append(element('h3', '', question.text));
    if (question.options.length) {
      const disallowed = new Set(question.disallowed_options || []);
      const options = question.options.map(option => {
        const all = displayNumber(option.matches) + '/' + displayNumber(option.left_records);
        const reached = option.reachable_matches === undefined ? '' :
          '上游引用范围 ' + displayNumber(option.reachable_matches) + '/' + displayNumber(option.reachable_records) + ' · 全表 ';
        const disagreements = option.reachable_disagreements ? ' · 归属分歧 ' + displayNumber(option.reachable_disagreements) : '';
        const missing = disallowed.has(option.id) ? ' · 缺少必要约束' : '';
        return {value: option.id,
          label: (option.label || option.id.replace('->', ' → ')) + ' · ' + reached + all + disagreements + missing};
      });
      const list = element('ul', 'issues');
      for (const item of options) list.append(element('li', '', item.label));
      prompt.append(list);
      if (editable) {
        const label = element('label', 'field-label', '关联候选');
        const select = element('select');
        select.name = question.id + '_candidate';
        setOptions(select, [{value: '', label: '用文字说明，或选择一个候选'}, ...options]);
        for (const option of select.options) option.disabled = disallowed.has(option.value);
        label.append(select);
        prompt.append(label);
      }
    }
    if (editable) {
      const label = element('label', 'field-label', '业务依据');
      const answer = element('textarea');
      answer.name = question.id;
      answer.rows = 2;
      answer.maxLength = 600;
      answer.placeholder = '说明系统来源、字段含义或可核对的业务规则';
      label.append(answer);
      prompt.append(label);
    }
    form.append(prompt);
  }
  if (editable) {
    const submit = button('提交回答并重新生成计划', true);
    submit.type = 'submit';
    const actions = element('div', 'review-actions');
    actions.append(submit);
    form.append(actions);
    form.addEventListener('submit', event => {
      event.preventDefault();
      perform('正在根据专家回答更新映射计划…', async () => {
        const values = new FormData(form);
        const answers = [];
        for (const question of run.questions) {
          const answer = values.get(question.id).trim();
          const candidate = values.get(question.id + '_candidate') || null;
          if (candidate && !answer) throw new Error('请为选中的关联填写业务依据。');
          if (answer) answers.push({question_id: question.id, answer, candidate});
        }
        if (!answers.length) throw new Error('请回答至少一个问题。');
        state.current = await api('/v1/runs/' + run.id + '/clarifications', {
          method: 'POST', body: {answers, plan_digest: run.plan_digest, revision: run.revision},
        });
        await refreshRuns();
        renderReview(state.current);
      });
    });
  } else {
    form.append(element('p', 'role-hint', '业务专家可以在这里回答。'));
  }
  card.append(form);
  return card;
}

function mappingSection(run) {
  const card = statusCard('当前映射', run.dataset_spec?.objective || '等待映射计划。');
  const proposal = run.approved_plan || run.model_proposal;
  if (!proposal) return card;
  if (proposal.join) {
    const joins = [proposal.join, ...(proposal.extra_joins || [])];
    const relationshipTable = element('table');
    const relationScroll = element('div', 'mapping-table');
    renderTable(relationshipTable, ['关联方式', '字段', '依据'], joins.map(link => {
      const method = {effective: '按时点生效', fuzzy: '名称相似'}[link.method] || (link.pairs ? '复合键' : '等值键');
      const equality = (link.pairs || []).map(pair => link.left.source + '.' + pair.left + ' = ' +
        link.right.source + '.' + pair.right);
      const operator = {effective: ' → ', fuzzy: ' ≈ '}[link.method] || ' = ';
      const main = link.left.source + '.' + link.left.field + operator + link.right.source + '.' + link.right.field;
      const end = link.valid_to ? ' 至 ' + link.right.source + '.' + link.valid_to : '';
      return [method, [main + end, ...equality].join(' · '), link.reason];
    }));
    relationScroll.append(relationshipTable);
    card.append(relationScroll);
  }
  const scroll = element('div', 'mapping-table');
  const table = element('table');
  renderTable(table, ['目标字段', '源字段', '依据'], Object.entries(proposal.mappings).map(([target, mapping]) =>
    [target, mapping.source + '.' + mapping.field, mapping.reason]));
  scroll.append(table);
  card.append(scroll);
  if (run.issues?.length && run.state === 'needs_mapping_review') {
    const issues = element('ul', 'issues');
    for (const issue of run.issues) issues.append(element('li', '', issue));
    card.append(issues);
  }
  return card;
}

function historySection(run) {
  const history = element('details', 'card provenance');
  history.append(element('summary', '', '专家问答记录'));
  for (const turn of run.clarifications) {
    const block = element('div', 'audit-answers');
    block.append(element('strong', '', turn.actor));
    for (const answer of turn.answers) {
      block.append(element('p', 'muted', answer.question), element('p', '', answer.answer));
    }
    history.append(block);
  }
  return history;
}

function aiReviewSection(run) {
  const details = element('details', 'card provenance');
  details.append(element('summary', '', 'AI 复核记录'));
  for (const turn of run.ai_reviews) {
    const block = element('div', 'audit-answers');
    block.append(element('strong', '', turn.status === 'draft_prepared' ? '已生成待授权版本' : '待确认事项'));
    if (turn.error) block.append(element('p', 'muted', turn.error));
    const witness = turn.anchor_change?.witness;
    if (witness) block.append(element('p', '', '两种键在 ' + witness.same_pairs + ' 对上结果一致，采用覆盖更高的键。'));
    if (turn.measurement?.state === 'measured') {
      block.append(element('p', '', '精确匹配 ' + turn.measurement.exact_matches + ' 对，概率补匹配 ' +
        turn.measurement.added_matches + ' 对。'));
    }
    for (const answer of turn.answers || []) {
      const status = answer.status === 'evidence_backed' ? '有数据或质量规则支持' : '待确认';
      block.append(element('p', 'muted', status + ' · ' + answer.question));
      if (answer.answer) block.append(element('p', '', answer.answer));
    }
    details.append(block);
  }
  return details;
}

function decisionSection(run) {
  const card = statusCard('版本与授权', run.version ? '版本 ' + run.version.id.slice(0, 8) : '确认当前计划后执行质检。');
  if (run.quality) {
    const quality = run.quality;
    card.append(element('p', 'muted', '交付 ' + quality.accepted + ' 条 · 隔离 ' + quality.quarantined +
      ' 条 · 过滤 ' + quality.filtered + ' 条'));
  }
  const mapping = run.state === 'needs_mapping_review' && state.actor.role === 'reviewer';
  const approval = run.state === 'awaiting_release' && state.actor.role === 'approver';
  if (run.state === 'needs_mapping_review' && run.model?.mode === 'live' && ['requester', 'reviewer'].includes(state.actor.role)) {
    const askAi = button('用 AI 复核');
    askAi.classList.add('review-actions');
    askAi.addEventListener('click', () => perform('正在对照冻结数据复核…', async () => {
      state.current = await api('/v1/runs/' + run.id + '/ai-review', {method: 'POST', body: {
        plan_digest: run.plan_digest, revision: run.revision,
      }});
      await refreshRuns();
      renderReview(state.current);
    }));
    card.append(askAi);
  }
  if (mapping || approval) {
    const form = element('form', 'review-form-note');
    if (mapping) {
      const selected = new Set((run.clarifications || []).flatMap(turn => turn.answers)
        .map(answer => answer.candidate)
        .filter(candidate => candidate && (candidate.definition || run.strict_relationship_review)).map(candidate => candidate.id));
      for (const review of run.join_review || []) {
        if (selected.has(review.id) || review.reason === 'missing_relationship_constraint') continue;
        const label = element('label', 'confirm-option');
        const checkbox = element('input');
        checkbox.type = 'checkbox';
        checkbox.name = 'confirmed_joins';
        checkbox.value = review.id;
        label.append(checkbox, element('span', '', '已核实 ' + (review.label || review.id.replace('->', ' → '))));
        form.append(label);
      }
    }
    const label = element('label', 'field-label', mapping ? '复核说明' : '授权说明');
    const note = element('textarea');
    note.name = 'note';
    note.rows = 2;
    note.required = true;
    note.maxLength = 600;
    label.append(note);
    form.append(label);
    const actions = element('div', 'review-actions');
    const submit = button(mapping ? '通过映射并质检' : '批准授权交付', true);
    submit.type = 'submit';
    actions.append(submit);
    form.append(actions);
    form.addEventListener('submit', event => {
      event.preventDefault();
      perform(mapping ? '正在执行治理和质检…' : '正在登记交付授权…', async () => {
        const values = new FormData(form);
        const decision = {decision: 'approve', note: note.value.trim()};
        const body = mapping ? {...decision, kind: 'mapping', plan_digest: run.plan_digest,
          confirmed_joins: values.getAll('confirmed_joins')} : {...decision, kind: 'release', version: run.version.id,
          content_digest: run.version.content_digest, purpose_ref: run.request.purpose_ref};
        state.current = await api('/v1/runs/' + run.id + '/decisions', {method: 'POST', body});
        await refreshRuns();
        renderReview(state.current);
      });
    });
    card.append(form);
  }
  if (run.state === 'released' && state.actor.role === 'requester') {
    const explore = button('查看交付图表', true);
    explore.classList.add('review-actions');
    explore.addEventListener('click', () => perform('正在读取已获授权的版本…', () => openExplore(run.id)));
    card.append(explore);
  }
  if (run.version && run.approved_plan) {
    const replay = button('复跑校验');
    replay.classList.add('review-actions');
    const receipt = element('p', 'muted');
    replay.addEventListener('click', () => perform('正在用冻结快照复跑…', async () => {
      const proof = await api('/v1/runs/' + run.id + '/replay', {method: 'POST'});
      receipt.textContent = proof.matches ? '复跑通过 · 交付内容指纹一致' : '指纹不一致';
    }));
    card.append(replay, receipt);
  }
  return card;
}

const currentPolicySpace = () => state.actor?.rule_workspaces?.find(s => s.id === byId('policy-choice').value);
function clearPolicy() {
  byId('policy-options').replaceChildren();
  byId('policy-form').hidden = true;
  byId('policy-notice').textContent = '';
}
function resetPolicyPanel(options) {
  clearPolicy();
  byId('policy-review').hidden = !options.length;
  setOptions(byId('policy-choice'), options.map(s => ({value:s.id,label:s.title + ' · ' + s.purpose})));
}
function policySelect() {
  const checked = [...byId('policy-options').querySelectorAll('input:checked')];
  byId('policy-approve').disabled = !checked.length || checked.some(c => c.dataset.state !== 'pending');
  byId('policy-revoke').disabled = !checked.length || checked.some(c => c.dataset.state === 'pending');
  return checked.map(c => c.value);
}
function policyAction(decision) {
  const s = currentPolicySpace();
  if (!s || state.busy) return;
  const path = '/v1/local-workspaces/' + encodeURIComponent(s.id) + '/rules';
  const ids = policySelect();
  if (decision && (!ids.length || byId('policy-' + decision).disabled)) return;
  perform('核对当前数据和规则版本…', async () => {
    clearPolicy();
    byId('policy-choice').disabled = true;
    try {
      if (decision) {
        await api(path,{method:'POST', body:{decision,revision:s.revision,proposals:ids}});
        byId('policy-notice').textContent = (decision === 'approve' ? '已批准 ' : '已停用 ') + ids.length +
          ' 条规则。尚未发布数据。';
      }
      const data = await api(path+'?revision='+encodeURIComponent(s.revision));
      if (currentPolicySpace()!==s) return;
      const names = {pending:'待确认',active:'已生效',needs_review:'需要重核',revoked:'已停用'};
      for (const row of data.items) {
        const item = element('label','review-rule');
        const flag = element('input');
        flag.type = 'checkbox';
        flag.value = row.id;
        flag.dataset.state = row.state;
        flag.disabled = row.state === 'revoked';
        flag.addEventListener('change',policySelect);
        const text = element('span');
        text.append(element('strong','', [row.table,row.field,names[row.state]].join(' · ')),
          element('span','',row.rule+'。本批 '+displayNumber(row.rows)+' 项，涉及 '+displayNumber(row.changed)+' 项变化。'));
        for (const [a,b] of row.examples) text.append(element('small','',a+' → '+b));
        item.append(flag,text);
        byId('policy-options').append(item);
      }
      byId('policy-form').hidden = !data.items.length;
      if (!data.items.length && !decision) byId('policy-notice').textContent = '当前没有建议。请先分析清洗规则。';
      policySelect();
    } finally {
      byId('policy-choice').disabled = false;
    }
  });
}
byId('policy-choice').addEventListener('change',clearPolicy);
byId('policy-load').addEventListener('click', () => policyAction());
byId('policy-form').addEventListener('submit', e => { e.preventDefault(); policyAction('approve'); });
byId('policy-revoke').addEventListener('click', () => policyAction('revoke'));

function renderReview(run) {
  const contents = byId('review-content');
  contents.replaceChildren();
  byId('review-status').hidden = !run;
  byId('review-subtitle').textContent = run?.request.requirement || '从最近运行中选择一项需求。';
  if (!run) {
    if (state.actor?.rule_workspaces?.length) {
      byId('review-subtitle').textContent = '选择本次要核实的数据，检查变化范围。';
      return;
    }
    contents.append(element('div', 'card empty', '连接账号后选择一项运行。'));
    return;
  }
  byId('review-status').textContent = stateLabels[run.state] || run.state;
  if (run.error) contents.append(statusCard('运行失败', run.error));
  if (run.questions?.length) contents.append(questionSection(run));
  const body = element('div', 'review-body');
  body.append(mappingSection(run), decisionSection(run));
  contents.append(body);
  if (run.ai_reviews?.length) contents.append(aiReviewSection(run));
  if (run.clarifications?.length) contents.append(historySection(run));
}

for (const item of document.querySelectorAll('[data-view]')) {
  item.addEventListener('click', () => {
    perform('', async () => {
      const view = item.dataset.view;
      if (view === 'explore') {
        await openExplore();
      } else if (view === 'mining') {
        await openMining();
      } else if (view === 'definition') {
        const candidate = state.current?.optimization ? state.current : state.runs.find(run => run.request.automation);
        if (candidate) await openRun(candidate.id, 'definition');
        else {
          show(view);
          byId('definition-status').textContent = '';
          byId('definition-subtitle').textContent = '';
          byId('definition-content').replaceChildren(element('div', 'card empty', '发起语义治理需求，或从最近运行打开一项工作流。'));
        }
      } else if (view === 'review') {
        const candidate = state.runs.find(run => run.id === state.current?.id) || state.runs[0];
        if (candidate) await openRun(candidate.id, 'review');
        else {
          show(view);
          renderReview(null);
        }
      } else show(view);
    });
  });
}
byId('reports').addEventListener('change', event => {
  perform('正在读取授权版本…', () => openExplore(event.target.value));
});
byId('mining-release').addEventListener('change', event => {
  perform('正在读取授权版本…', () => openMining(event.target.value));
});
byId('open-auth').addEventListener('click', () => byId('identity-dialog').showModal());
byId('close-auth').addEventListener('click', () => byId('identity-dialog').close());
byId('identity-form').addEventListener('submit', event => {
  event.preventDefault();
  perform('正在连接…', async () => {
    await connect(byId('token').value.trim());
    byId('token').value = '';
    byId('identity-dialog').close();
  });
});
byId('automation').addEventListener('change', event => {
  byId('definition-databases').hidden = event.target.value === 'legacy' || !byId('database-choices').children.length;
});
byId('sources').addEventListener('change', event => {
  if (event.target.checked) {
    for (const item of byId('database-choices').querySelectorAll('input:checked')) item.checked = false;
  }
});
byId('request-form').addEventListener('submit', event => {
  event.preventDefault();
  const space = currentSpace();
  if (space) return perform('正在读取已登记的表、检查规则并核对结果…', () => workspaceQuestion(space));
  perform('正在读取快照并生成映射计划…', async () => {
    const selected = [...byId('sources').querySelectorAll('input:checked')].map(item => item.value);
    const automation = byId('automation').value;
    const enabled = Boolean(state.actor?.optimization && automation !== 'legacy');
    const databases = enabled ? [...byId('database-choices').querySelectorAll('input:checked')].map(item => item.value) : [];
    if (!databases.length && (selected.length < (enabled ? 1 : 2) || selected.length > 8)) {
      throw new Error(enabled ? '请选择已登记的来源或数据库。' : '请选择 2 到 8 个已登记来源。');
    }
    const run = await api(enabled ? optimizationPath : '/v1/runs', {
      method: 'POST', headers: {'Idempotency-Key': crypto.randomUUID()}, body: {
      requirement: byId('requirement').value.trim(), purpose_ref: byId('purpose').value, source_refs: selected,
      standard_ref: byId('standard').value || null,
      ...(enabled ? {automation, database_refs: databases} : {}),
    }});
    state.current = run;
    await refreshRuns();
    if (run.optimization) await openDefinition(run);
    else {
      show('review');
      renderReview(run);
    }
  });
});

byId('login-start').onclick = () => byId('open-auth').click();
show('intake');
updateRequestForm();
if (params.get('demo') === '1') {
  perform('正在加载合成数据工作台…', async () => {
    state.demo = await api('/demo/catalog');
    renderPresets();
    await connect(state.demo.roles.requester, {preserveRun: false});
  });
}
