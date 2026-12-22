import {byId, element, renderTable, setOptions} from './ui.js';

const stages = [
  ['schema', '源结构'], ['variables', '变量'], ['semantics', '业务语义'], ['groups', '分组'],
  ['mappings', '映射'], ['associations', '实体关联'], ['quality', '质量规则'], ['cleaning', '清洗'],
  ['dataset', '数据集'], ['sensitivity', '敏感等级'],
];
const labels = Object.fromEntries(stages);
const modes = {fully_ai: 'AI 自主', confirmation: 'AI + 确认', expert_led: '专家主导', hybrid: '混合'};
const reasons = {
  ambiguous_variable: '字段存在多种解释，请明确业务语义',
  business_definition_unverified: '数据和登记资料不足以证实定义',
  contradicts_verified_definition: '与已确认的组织定义不同',
  grouping_changes_verified_definition: '分组改变了已确认的业务口径',
  grouping_requires_business_definition: '需要确认采用的分组口径',
  group_inputs_unverified: '请先核验参与分组的变量',
  key_variable_needs_review: '此模式需要核验关键变量',
  sensitive_variable_needs_review: '需要确认敏感等级和用途',
  automation_mode_requests_confirmation: '此模式需要专家确认定义',
  expert_definition_required: '请先确定至少一项关键业务定义',
  group_removal_requires_confirmation: '请确认取消选定的交付分组',
  mapping_uses_restricted_field: '此映射使用受保护字段',
  group_uses_restricted_field: '此分组使用受保护字段',
  mapping_inputs_need_definitions: '请先定义映射所用变量',
  no_variable_definitions: '尚未形成可核验的变量定义',
  no_delivery_plan: '尚未形成执行计划',
  model_replan_needed: '需要模型重新规划或由专家补充当前阶段',
};
const profileStages = new Set(['schema', 'variables', 'semantics', 'sensitivity']);
const actionTitles = {edit: '直接修改', instruct: 'AI 修订', confirm: '专家确认'};
const column = item => item.source + '.' + item.field;
const issueText = issue => (issue.text || reasons[issue.reason] || issue.reason) + ' · ' + issue.id;

function label(text, control) {
  const field = element('label', 'field-label', text);
  field.append(control);
  return field;
}

function button(text, primary = false, type = 'button') {
  const control = element('button', primary ? 'primary' : 'secondary', text);
  control.type = type;
  return control;
}

function memo(rows = 3) {
  const input = element('textarea');
  input.rows = rows;
  return input;
}

function table(columns, data, empty = '当前阶段暂无方案。') {
  if (!data.length) return element('p', 'muted', empty);
  const scroll = element('div', 'mapping-table');
  const contents = element('table');
  renderTable(contents, columns, data);
  scroll.append(contents);
  return scroll;
}

function expectedChanges(run, stage) {
  const work = run.optimization;
  if (stage === 'groups') return {groups: work.definition.groups};
  if (profileStages.has(stage)) return {variables: work.definition.variables, uncertainties: work.definition.uncertainties};
  if (stage === 'cleaning') return {enforce: work.cleaning_enforce};
  const plan = run.active_plan || {};
  if (stage !== 'dataset') return {[stage]: plan[stage] || []};
  return {root: plan.root || null, standard_ref: plan.standard_ref || null,
    primary_key: plan.primary_key || null, proposed_targets: plan.proposed_targets || []};
}

function fieldsView(run) {
  const work = run.optimization;
  return table(['源字段', '名称与含义', '类型、单位与用途', '验证证据'], work.definition.variables.map(item => {
    const proof = work.definition_checks['variable:' + column(item.field)] || {};
    const details = element('div', 'definition-value');
    details.append(element('strong', '', item.semantic || item.name), element('p', '', item.meaning));
    if (item.alternatives.length) details.append(element('p', 'muted', '候选解释 · ' + item.alternatives.join(' / ')));
    const codes = Object.entries(item.codes);
    if (codes.length) details.append(element('p', 'muted', codes.map(pair => pair.join(' = ')).join(' · ')));
    const usage = {governance: '治理', analysis: '分析', identifier: '标识', exclude: '排除'}[item.usage];
    const flags = {internal: '内部', restricted: '受限', unclassified: '待分类'};
    const tested = proof.tested_type_rows === undefined ? '' : proof.tested_type_rows + '/' + proof.non_missing + ' 条通过类型核验';
    return [column(item.field), details, [item.kind, item.unit, item.time_role, item.key ? '关键变量' : '',
      proof.restricted_by_policy ? '部署限制' : flags[item.sensitivity], usage].filter(Boolean).join(' · '),
    [tested, proof.declared_semantic, item.confidence === null ? '' : 'AI ' + Math.round(item.confidence * 100) + '%',
      proof.supported ? {expert: '专家确认', catalog: '组织知识', verifier: '证据支持'}[proof.basis] : '待核']
      .filter(Boolean).join(' · ')];
  }), '暂无变量定义。');
}

function planView(run, stage) {
  const current = run.active_plan || {};
  const measured = run.assessment || {};
  if (stage === 'groups') return table(['分组', '字段', '口径', '建议'], run.optimization.definition.groups.map(group => [
    group.label, group.fields.map(column).join(' · '), group.basis,
    [group.selected ? '输出 ' + group.output.name : '备选', group.operation, ...group.alternatives].join(' · '),
  ]));
  if (stage === 'mappings') return table(['目标', '来源', '处理方式'], (current.mappings || []).map(item => [
    item.target, item.inputs.map(column).join(' · '), item.op,
  ]));
  if (stage === 'associations') return table(['左侧', '右侧', '方法', '补充键'], (current.associations || []).map(item => [
    column(item.left), column(item.right), item.method + ' · ' + item.cardinality,
    item.pairs.map(pair => pair.left + ' = ' + pair.right).join(' · '),
  ]));
  if (stage === 'quality' || stage === 'cleaning') return table(['规则标识', '已检查', '异常', '状态'],
    Object.entries(measured.quality || {}).map(([id, rule]) => [id, rule.checked, rule.violations,
      (rule.supported || run.optimization.cleaning_enforce.includes(id)) ? '隔离异常' : '观察']));
  return table(['字段', '类型', '含义'], (measured.targets || current.proposed_targets || []).map(item => [
    item.name, item.kind, item.description,
  ]), '确认语义后生成数据集方案。');
}

export class OptimizationWorkbench {
  constructor({intervene, open, release, explore, replay}) {
    Object.assign(this, {intervene, open, release, explore, replay});
  }

  show(run, actor, history) {
    this.run = run;
    this.actor = actor;
    this.stage = run.optimization.stage || 'variables';
    byId('definition-subtitle').textContent = run.request.requirement;
    byId('definition-status').textContent = modes[run.optimization.mode] + ' · 修订 ' + run.optimization.number;
    const container = byId('definition-content');
    container.replaceChildren();
    const navigation = element('nav', 'definition-stages');
    navigation.setAttribute('aria-label', '治理阶段');
    for (const [key, title] of stages) {
      const tab = button(title);
      tab.dataset.stage = key;
      tab.addEventListener('click', () => {
        this.stage = key;
        this.renderStage();
      });
      navigation.append(tab);
    }
    this.navigation = navigation;
    this.panel = element('div', 'definition-panel');
    container.append(navigation, this.panel, this.delivery(), this.history(history));
    this.renderStage();
  }

  renderStage() {
    const {run, stage} = this;
    const work = run.optimization;
    const editable = this.actor?.role === 'reviewer' && !run.successor_id && Boolean(work.definition_digest);
    for (const tab of this.navigation.children) {
      if (tab.dataset.stage === stage) tab.setAttribute('aria-current', 'step');
      else tab.removeAttribute('aria-current');
    }
    this.panel.replaceChildren();
    const card = element('section', 'card review-card');
    card.append(element('h2', '', labels[stage]));
    this.panel.append(card);
    if (run.error || !work.definition) {
      card.append(element('p', '', run.error || '来源仍在读取。'));
      return;
    }
    card.append(profileStages.has(stage) ? fieldsView(run) : planView(run, stage));
    const issues = (run.pending || []).filter(issue => issue.stage === stage);
    if (issues.length) {
      const list = element('ul', 'issues');
      for (const issue of issues) list.append(element('li', '', issueText(issue)));
      card.append(list);
    }
    if (work.model_status && work.model_status !== 'plan_generated' && stage === work.stage) {
      card.append(element('p', 'muted', work.model_status));
    }
    if (!editable) return;
    const tools = element('div', 'definition-actions');
    if (profileStages.has(stage) && work.definition.variables.length) tools.append(this.editVariable());
    if (stage === 'groups' && work.definition.groups.length) tools.append(this.editGroup());
    tools.append(this.directEdit(), this.instruct());
    const canConfirm = issues.filter(issue => !issue.hard && issue.id !== 'model:replan');
    if (canConfirm.length) tools.append(this.confirm(canConfirm));
    this.panel.append(tools);
  }

  submit(action, reason, extras = {}) {
    const {run, stage} = this;
    this.intervene(run.id, {action, stage, reason, revision: run.revision,
      definition_digest: run.optimization.definition_digest, ...extras});
  }

  form(title, buttonText, handler) {
    const form = element('form', 'card review-card definition-form');
    if (title) form.append(element('h2', '', title));
    const note = memo(2);
    note.required = true;
    note.maxLength = 600;
    const submit = button(buttonText, true, 'submit');
    const result = element('p', 'muted');
    result.setAttribute('role', 'status');
    form.addEventListener('submit', event => {
      event.preventDefault();
      result.textContent = '';
      try {
        handler(note.value.trim());
      } catch (error) {
        result.textContent = error.message;
      }
    });
    return {form, note, submit, result};
  }

  editVariable() {
    const original = this.run.optimization.definition.variables;
    const selector = element('select');
    setOptions(selector, original.map((item, index) => ({value: String(index), label: column(item.field)})));
    const attributes = {
      schema: [['kind', '类型'], ['key', '关键变量']],
      variables: [['name', '变量名'], ['meaning', '业务含义'], ['semantic', '语义标识'], ['unit', '单位'],
        ['alternatives', '候选解释（每行一项）']],
      semantics: [['meaning', '业务含义'], ['semantic', '语义标识'], ['unit', '单位'], ['time_role', '时间含义'],
        ['alternatives', '候选解释（每行一项）']],
      sensitivity: [['sensitivity', '敏感等级'], ['usage', '用途']],
    }[this.stage];
    const controls = {};
    const options = {kind: ['text', 'integer', 'number', 'decimal', 'boolean', 'date', 'datetime', 'enum', 'string'],
      sensitivity: ['unclassified', 'internal', 'restricted'], usage: ['governance', 'analysis', 'identifier', 'exclude']};
    const language = {unclassified: '待分类', internal: '内部', restricted: '受限', governance: '治理',
      analysis: '分析', identifier: '标识', exclude: '排除'};
    for (const [key] of attributes) {
      controls[key] = options[key] ? element('select') : key === 'meaning' || key === 'alternatives' ? memo(2) : element('input');
      if (options[key]) setOptions(controls[key], options[key].map(value => ({value, label: language[value] || value})));
      if (key === 'key') controls[key].type = 'checkbox';
    }
    const load = () => {
      const item = original[Number(selector.value)];
      for (const [key, input] of Object.entries(controls)) {
        if (input.type === 'checkbox') input.checked = item[key];
        else input.value = key === 'alternatives' ? item[key].join('\n') : item[key] || '';
      }
    };
    selector.addEventListener('change', load);
    load();
    const data = this.form('修改单个变量', '保存并重新验证', reason => {
      const variables = structuredClone(original);
      const item = variables[Number(selector.value)];
      for (const [key, input] of Object.entries(controls)) {
        item[key] = input.type === 'checkbox' ? input.checked : key === 'alternatives'
          ? input.value.split('\n').map(text => text.trim()).filter(Boolean) : input.value.trim() || null;
      }
      this.submit('edit', reason, {changes: {variables}});
    });
    data.form.append(label('源字段', selector), ...attributes.map(([key, title]) => label(title, controls[key])),
      label('修改依据', data.note), data.submit, data.result);
    return data.form;
  }

  editGroup() {
    const definition = this.run.optimization.definition;
    const selector = element('select');
    setOptions(selector, definition.groups.map((group, index) => ({value: String(index), label: group.label})));
    const variable = element('select');
    setOptions(variable, definition.variables.map((item, index) => ({value: String(index), label: column(item.field)})));
    const basis = memo(2);
    const selected = element('input');
    selected.type = 'checkbox';
    const load = () => {
      const group = definition.groups[Number(selector.value)];
      basis.value = group.basis;
      selected.checked = group.selected;
      selected.disabled = !group.output;
      variable.disabled = group.fields.length !== 1 || group.operation !== 'copy';
      const index = definition.variables.findIndex(item => column(item.field) === column(group.fields[0]));
      variable.value = index < 0 ? '' : String(index);
    };
    selector.addEventListener('change', load);
    load();
    const data = this.form('修改分组口径', '保存分组', reason => {
      const groups = structuredClone(definition.groups);
      const group = groups[Number(selector.value)];
      if (!basis.value.trim()) throw new Error('请填写分组口径。');
      group.basis = basis.value.trim();
      group.selected = selected.checked;
      if (!variable.disabled && variable.value !== '') {
        const source = definition.variables[Number(variable.value)];
        group.fields = [source.field];
        if (group.output) group.output.semantic = source.semantic;
      }
      group.alternatives = [];
      this.submit('edit', reason, {changes: {groups}});
    });
    data.form.append(label('分组', selector), label('依据变量', variable), label('业务口径', basis),
      label('作为交付分组', selected), label('修改依据', data.note), data.submit, data.result);
    return data.form;
  }

  directEdit() {
    const edit = memo(10);
    edit.classList.add('definition-json');
    edit.spellcheck = false;
    edit.value = JSON.stringify(expectedChanges(this.run, this.stage), null, 2);
    const data = this.form('', '提交修改', reason => this.submit('edit', reason, {changes: JSON.parse(edit.value)}));
    data.form.append(label('当前阶段定义', edit), label('修改依据', data.note), data.submit, data.result);
    const details = element('details', 'card definition-details');
    details.append(element('summary', '', '直接修改定义'), data.form);
    return details;
  }

  instruct() {
    const data = this.form('让 AI 修订', '提交给 AI', reason => this.submit('instruct', reason));
    data.note.placeholder = '例如，分组按实际供货工厂重新定义。';
    data.form.append(label('业务指令', data.note), data.submit, data.result);
    return data.form;
  }

  confirm(issues) {
    const toggles = issues.map(issue => {
      const checkbox = element('input');
      checkbox.type = 'checkbox';
      checkbox.value = issue.id;
      return {checkbox, title: issueText(issue)};
    });
    const data = this.form('确认待核事项', '确认并继续', reason => {
      const confirmed = toggles.filter(choice => choice.checkbox.checked).map(choice => choice.checkbox.value);
      if (!confirmed.length) throw new Error('请选择已核实的事项。');
      this.submit('confirm', reason, {confirmed});
    });
    for (const item of toggles) {
      const option = element('label', 'confirm-option');
      option.append(item.checkbox, element('span', '', item.title));
      data.form.append(option);
    }
    data.form.append(label('确认依据', data.note), data.submit, data.result);
    return data.form;
  }

  delivery() {
    const {run} = this;
    const section = element('section', 'card review-card definition-delivery');
    section.append(element('h2', '', '版本与授权'), element('p', 'muted',
      run.request.purpose_ref + ' · ' + (run.version ? run.version.id.slice(0, 8) : '等待通过验证')));
    if (run.quality) section.append(element('p', '', '可交付 ' + run.quality.accepted + ' · 已隔离 ' + run.quality.quarantined));
    if (run.state === 'awaiting_release' && this.actor?.role === 'approver') {
      const data = this.form('', '批准交付', note => this.release(run, note));
      data.form.className = 'definition-form';
      data.form.append(label('授权依据', data.note), data.submit, data.result);
      section.append(data.form);
    }
    if (run.state === 'released' && this.actor?.role === 'requester') {
      const show = button('查看授权数据', true);
      show.addEventListener('click', () => this.explore(run.id));
      section.append(show);
    }
    if (run.version) {
      const runReplay = button('复跑校验');
      const result = element('p', 'muted');
      result.setAttribute('role', 'status');
      runReplay.addEventListener('click', () => this.replay(run, result));
      section.append(runReplay, result);
    }
    return section;
  }

  history(history) {
    const card = element('section', 'card review-card definition-delivery');
    card.append(element('h2', '', '修订记录'));
    if (this.run.successor_id && history.versions.length) {
      const latest = button('打开当前修订', true);
      latest.addEventListener('click', () => this.open(history.versions.at(-1).id));
      card.append(latest);
    }
    card.append(table(['版本', '修改人', '操作及原因', '受影响资产'], history.versions.map(item => {
      const open = button('修订 ' + item.revision);
      open.addEventListener('click', () => this.open(item.id));
      const change = item.change;
      const affected = item.catalog_impact;
      return [open, change?.attestation.actor || 'Nexus',
        change ? [actionTitles[change.action], labels[change.attestation.stage], change.attestation.reason].join(' · ') : '首轮语义建议',
        affected?.invalidated_assets?.length ? affected.invalidated_assets.length + ' 资产 · ' + affected.impacted_datasets.length + ' 数据集' : '—'];
    })));
    const work = this.run.optimization;
    for (const [title, value] of [['AI 语义建议', work.definition_proposal], ['AI 计划建议', work.plan_proposal],
      ['变更与影响明细', work.change ? {...work.change, ...work.catalog_impact} : null]]) {
      if (!value) continue;
      const details = element('details', 'definition-provenance');
      details.append(element('summary', '', title), element('pre', '', JSON.stringify(value, null, 2)));
      card.append(details);
    }
    return card;
  }
}
