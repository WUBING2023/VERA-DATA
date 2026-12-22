import {element, setOptions} from './ui.js';
import {foundationGraph} from './foundation-graph.js';
import {actions, asset, badge, box, button, card, code, details, empty, fieldLabel, heading, labelText, list, muted, row, short} from './platform-ui.js';

const pending = new Set(['needs_dataset_review', 'awaiting_release', 'needs_definition_review', 'needs_mapping_review']);
const sourceStates = {governed: '已治理', observed: '已观察', unavailable: '不可用', registered: '已登记'};
const stateLabel = {verified: '已验证', uncertain: '待核', conflict: '竞争关系'};
const methodLabel = {exact: '等值关联', fuzzy: '模糊匹配', effective: '时点关联'};
const basisLabel = {catalog: '目录认证', expert: '专家确认', verifier: '来源与实测', transfer: '受验证的定义迁移'};
const lensLabels = {table: '数据表', database: '数据库', semantic: '实体与角色'};

const nameOf = source => source?.table || source?.id;
const date = value => value ? new Date(value).toLocaleString('zh-CN', {hour12: false}) : '—';
const released = data => data.datasets.filter(item => item.state === 'released');
const assetTitle = entry => entry.request.requirement;
const nodeCount = value => new Intl.NumberFormat('zh-CN').format(value);

function picker(label, options, value, change) {
  const control = element('select', 'filter-select');
  control.setAttribute('aria-label', label);
  setOptions(control, options.map(([value, label]) => ({value, label})), value);
  control.addEventListener('change', () => change(control.value));
  return control;
}
function match(query, ...values) {
  return values.filter(Boolean).some(value => String(value).toLowerCase().includes(query));
}
function chip(text, tone) {
  return element('span', 'tone-tag tone-' + tone, text);
}

export function catalogSearch(data, query) {
  const text = query.trim().toLowerCase();
  if (!text) return [];
  const results = [];
  for (const source of data.sources) {
    if (match(text, source.id, source.table, source.database, source.connector)) {
      results.push({type: 'source', source: source.id, title: nameOf(source), note: source.database || source.connector});
    }
    for (const field of source.fields) if (match(text, field.id, field.semantic, field.description)) {
      results.push({type: 'source', source: source.id, field: field.id, title: field.id, note: nameOf(source) + ' · 原始字段'});
    }
  }
  for (const model of data.models) {
    if (match(text, model.dataset, ...model.entities.map(item => item.id))) {
      results.push({type: 'semantic', model: model.version, title: model.dataset, note: '认证语义范围'});
    }
    for (const field of model.fields) if (match(text, field.id, field.semantic, field.description)) {
      results.push({type: 'semantic', model: model.version, field: field.id, title: field.id, note: model.dataset + ' · 标准变量'});
    }
  }
  for (const dataset of released(data)) if (match(text, dataset.dataset, assetTitle(dataset), dataset.id)) {
    results.push({type: 'dataset', run: dataset.id, title: assetTitle(dataset), note: '授权版本 ' + short(dataset.id)});
  }
  return results.slice(0, 30);
}

function sourceTree(data, context, pick) {
  const search = element('input', 'tree-query');
  search.type = 'search';
  search.placeholder = '搜索表名或字段';
  search.setAttribute('aria-label', '搜索来源、表或字段');
  const body = box('tree-scroll');
  const pane = card(row(heading('资产目录'), chip(data.sources.length + ' 张表', 'raw')), search, body);
  pane.classList.add('tree-pane');
  const openTables = new Set(context.source ? [context.source] : []);
  const grouped = new Map(data.databases.map(db => [db.id, {connector: db.connector, sources: []}]));
  for (const source of data.sources) {
    const key = source.database || source.connector || '登记来源';
    if (!grouped.has(key)) grouped.set(key, {connector: source.connector, sources: []});
    grouped.get(key).sources.push(source);
  }
  function draw() {
    const query = search.value.trim().toLowerCase();
    const branches = [];
    for (const [name, group] of grouped) {
      const tables = group.sources.filter(source => match(query, name, source.id, source.table,
        ...source.fields.flatMap(field => [field.id, field.semantic])));
      if (query && !tables.length) continue;
      const db = element('details', 'tree-db');
      db.open = true;
      const summary = element('summary');
      summary.append(element('span', 'db-icon', '▤'), element('strong', '', name),
        element('small', 'muted', tables.length + ' 表'));
      db.append(summary);
      for (const source of tables) {
        const selected = source.id === context.source;
        const fields = source.fields.filter(field => !query || match(query, source.table, name, field.id, field.semantic));
        const same = button(nameOf(source), () => {
          openTables.add(source.id);
          pick(source, null);
          draw();
        }, 'source-row');
        same.setAttribute('aria-pressed', String(selected && !context.assetField));
        const entry = box('tree-table', row(same, element('span', 'muted field-count', String(fields.length))));
        if (openTables.has(source.id) || query) entry.append(box('tree-fields', ...fields.map(field => {
          const focus = button(field.id, () => { pick(source, field); draw(); }, 'field-row');
          focus.setAttribute('aria-pressed', String(selected && field.id === context.assetField));
          return focus;
        })));
        db.append(entry);
      }
      if (!tables.length) db.append(muted('已登记，等待结构观察。'));
      branches.push(db);
    }
    body.replaceChildren(...(branches.length ? branches : [empty('没有匹配的可见资产。')]));
  }
  search.addEventListener('input', draw);
  draw();
  return {pane, draw};
}

function foundationNetwork(data) {
  const outputs = new Map();
  for (const item of released(data)) {
    if (!data.models.some(model => model.version === item.base_version)) continue;
    const key = item.dataset + '|' + item.base_version;
    if (!outputs.has(key)) outputs.set(key, {dataset: item, count: 0});
    outputs.get(key).count += 1;
  }
  const materialized = [...outputs.values()].sort((a, b) =>
    data.models.findIndex(model => model.version === a.dataset.base_version) -
    data.models.findIndex(model => model.version === b.dataset.base_version));
  const nodes = [
    ...data.sources.map(source => ({id: source.id, title: nameOf(source), kind: '原始表', layer: 'raw', column: 0,
      detail: (source.database || source.connector || '') + ' · ' + source.fields.length + ' 个字段', source})),
    ...data.models.map(model => ({id: model.version, title: model.dataset, kind: '语义范围', layer: 'semantic', column: 1,
      detail: model.fields.length + ' 个变量 · ' + model.sources.length + ' 个来源', model})),
    ...materialized.map(({dataset, count}) => ({id: dataset.id, title: assetTitle(dataset).split(/[。！？]/)[0] || dataset.dataset, kind: '授权数据集',
      layer: 'curated', column: 2, detail: count + ' 个可见版本', dataset})),
  ];
  const edges = [
    ...data.models.flatMap(model => model.sources.map(source => ({id: source + '→' + model.version,
      from: source, to: model.version, title: '来源绑定 · ' + model.dataset, kind: 'binding', short: '映射', model}))),
    ...materialized.map(({dataset}) => ({id: dataset.base_version + '→' + dataset.id, from: dataset.base_version,
      to: dataset.id, title: '数据集派生 · ' + dataset.dataset, kind: 'derived', short: '产出', dataset})),
  ];
  return {nodes, edges};
}

export function organizationMap(context, navigate) {
  const data = context.data;
  const versionCount = released(data).length;
  const pendingCount = data.datasets.filter(item => pending.has(item.state)).length + data.governance_tasks.length;
  const stats = box('layer-bar',
    ...[
      ['raw', '原始数据', data.sources.length, '张可见表', () => tree.pane.querySelector('input').focus()],
      ['semantic', '统一语义', data.models.length, '个已认证范围', () => navigate.semantic()],
      ['curated', '授权数据集', versionCount, '个可见版本', () => navigate.lineage()],
    ].map(([tone, text, count, unit, change]) => {
      const nav = button('', change, 'layer-metric tone-' + tone);
      nav.append(labelText(text), box('layer-number', element('strong', '', nodeCount(count)), muted(unit)));
      return nav;
    }));
  const side = card();
  side.classList.add('inspector');
  let graph;
  let tree;
  function homeDetails() {
    side.replaceChildren(labelText('组织快照'), heading('治理概况'), list(
      details([['登记数据库', data.databases.length], ['已治理来源', data.sources.filter(source => source.state === 'governed').length],
        ['待处理任务', pendingCount], ['来源不可用', data.sources.filter(source => source.state === 'unavailable').length]]),
      ...data.governance_tasks.slice(0, 4).map(task => asset(task.requirement,
        task.pending + ' 个待核事项', () => navigate.workflow(task.id))),
      ...(pendingCount ? [button('查看数据集任务', navigate.workbench)] : [])));
  }
  function sourceDetails(source, field) {
    context.source = source.id;
    context.assetField = field?.id ?? null;
    graph?.select(source.id);
    const scopes = data.models.filter(model => source.models.includes(model.version));
    const bound = scopes.flatMap(model => model.fields
      .filter(variable => variable.mapping.some(link => link.source === source.id && (!field || link.field === field.id)))
      .map(variable => ({model, variable})));
    side.replaceChildren(labelText(field ? '原始字段' : '原始数据来源'),
      row(heading(field?.id || nameOf(source)), chip(sourceStates[source.state], source.state === 'unavailable' ? 'warn' : 'raw')),
      list(details([['登记位置', [source.database, source.schema, source.table].filter(Boolean).join(' / ') || source.id],
        ['连接器', source.connector], ['最近结构观察', date(source.observed_at)], ['结构版本', source.schema_version],
        ['可见字段数', source.fields.length], ['理解状态', {certified: '已认证', pending: '待核', observed: '已有治理记录'}[source.understanding]],
        ['待核事项', source.pending], ...(field ? [['物理类型', field.kind], ['来源声明', field.semantic]] : [])]),
      ...(field?.description ? [muted(field.description)] : []),
      ...(bound.length ? [heading('认证变量'), ...bound.slice(0, 8).map(({model, variable}) =>
        asset(variable.id, model.dataset, () => navigate.semantic(model.version, variable.id)))] : []),
      ...(scopes.length ? [heading('产物质量'), ...scopes.map(model => muted(model.dataset + ' · ' +
        model.quality.accepted + ' 行可用 / ' + model.quality.quarantined + ' 行隔离'))] : []),
      actions(button('查看关联', () => navigate.graph(null, source.id)),
        ...(context.actor.role === 'requester' ? [button('发起语义治理', () => navigate.govern(source))] : []))));
  }
  tree = sourceTree(data, context, sourceDetails);
  const {nodes, edges} = foundationNetwork(data);
  graph = foundationGraph(nodes, edges, {nodeId: context.source, lanes: ['原始数据层', '统一语义层', '交付资产层'],
    onNode(node) {
      if (node.source) { sourceDetails(node.source); tree.draw(); }
      else if (node.model) {
        side.replaceChildren(labelText('统一语义'), heading(node.title), list(muted(node.model.grain),
          details([['输入来源', node.model.sources.length], ['目录变量', node.model.fields.length],
            ['质量隔离行', node.model.quality.quarantined]]),
          button('打开语义模型', () => navigate.semantic(node.model.version))));
      } else {
        side.replaceChildren(labelText('授权版本'), heading(node.title), list(muted(assetTitle(node.dataset)),
          button('打开版本血缘', () => navigate.lineage(node.dataset.id))));
      }
    },
    onEdge(edge) {
      side.replaceChildren(labelText(edge.kind === 'derived' ? '数据集依赖' : '认证来源绑定'), heading(edge.title),
        list(code(edge.from), code(edge.to), edge.model ? button('查看变量映射', () => navigate.semantic(edge.model.version)) :
          button('查看版本血缘', () => navigate.lineage(edge.dataset.id))));
    }});
  if (context.source) {
    const source = data.sources.find(item => item.id === context.source);
    if (source) sourceDetails(source, source.fields.find(field => field.id === context.assetField));
    else homeDetails();
  } else homeDetails();
  const canvas = card(row(box('stack tight', labelText('组织数据资产'), heading('数据基座全景')),
    button('探索关系图', () => navigate.graph())), nodes.length ? graph.panel : empty('此用途下暂无可见登记来源或治理版本。'));
  canvas.classList.add('canvas-pane');
  return {view: box('stack', stats, box('atlas-grid', tree.pane, canvas, side)), dispose: graph.destroy};
}

export function semanticView(context, navigate) {
  const models = context.data.models;
  const model = models.find(item => item.version === context.model) || models[0];
  if (!model) return {view: empty('此用途下暂无可见的认证语义范围。')};
  const selector = picker('认证语义范围', models.map(item => [item.version, item.dataset]), model.version, navigate.semantic);
  const search = element('input', 'tree-query');
  search.type = 'search';
  search.placeholder = '搜索语义变量或业务术语';
  search.setAttribute('aria-label', search.placeholder);
  const fields = box('tree-scroll');
  const recheck = {unchanged: '来源批次一致', technically_verified: '新批次技术核验通过', review_needed: '新批次需复核',
    schema_changed: '来源结构已变化', inspection_limit: '达到批次核验上限'};
  const scope = card(row(heading('认证语义范围'), chip('可复用', 'semantic')), selector,
    muted(model.grain), ...(model.entities.length ? [box('cluster', ...model.entities.map(item => chip(item.id, 'semantic')))] : []),
    ...(context.actor.role === 'reviewer' ? [button('核验最新来源批次', () => navigate.recheck(model))] : []),
    ...(context.actor.role === 'reviewer' && model.recheck?.status === 'schema_changed' ?
      [button('查看字段重绑定证据', () => navigate.rebind(model))] : []),
    ...(model.recheck ? [muted(recheck[model.recheck.status] || model.recheck.status)] : []),
    ...(model.recheck?.checked_at ? [details([['核验时间', date(model.recheck.checked_at)],
      ['画像有变化的字段', model.recheck.profile_changes_count],
      ['需要复核的关系', model.recheck.relationships.filter(item => item.requires_review).length]])] : []),
    heading('标准变量'), search, fields);
  scope.classList.add('tree-pane');
  const inspector = card();
  inspector.classList.add('inspector');
  const bindings = card();
  bindings.classList.add('semantic-body');
  function inspect(field) {
    context.semanticField = field.id;
    const relationships = model.relationships.filter(edge => field.mapping.some(link =>
      edge.left.source === link.source || edge.right.source === link.source));
    const chart = box('mapping-strip', ...field.mapping.map(link => box('mapping-node tone-raw',
      labelText('原始字段'), code(fieldLabel(link)), muted(link.meaning || link.semantic || link.field))),
    element('span', 'trace-arrow', '→'), box('mapping-node tone-semantic', labelText('统一变量'), element('strong', '', field.id),
      muted(field.operator)));
    bindings.replaceChildren(row(box('stack tight', labelText('统一语义模型'), heading(field.id)), chip('已认证', 'semantic')),
      muted(field.description), chart, details([['业务术语', field.semantic], ['类型', field.kind],
        ['单位', field.unit], ['枚举', field.values.join('、') || '—'], ['行粒度', model.grain]]),
      ...(model.groups.length ? [box('stack tight', heading('可用分组'), box('cluster', ...model.groups.map(group => chip(group.label, 'semantic'))))] : []));
    const history = box('stack tight');
    const historyDrawer = element('details', 'disclosure');
    historyDrawer.append(element('summary', '', '目录版本历史'), history);
    historyDrawer.addEventListener('toggle', async () => {
      if (!historyDrawer.open || history.childNodes.length) return;
      history.append(muted('正在读取历史版本…'));
      try {
        const versions = await navigate.semanticHistory(model.version, field.id);
        history.replaceChildren(...(versions.length ? versions.flatMap(binding => binding.versions.map(version =>
          muted(binding.field + ' · v' + version.version + ' · ' + version.status + ' · ' + date(version.verified_at)))) :
          [muted('当前变量暂无独立目录版本记录。')]));
      } catch (error) { history.replaceChildren(muted(error.message)); }
    });
    inspector.replaceChildren(labelText('来源与依据'), heading('认证证据'), list(
      ...field.mapping.map(link => asset(fieldLabel(link), [basisLabel[link.basis], link.knowledge && '版本 ' + link.knowledge.version]
        .filter(Boolean).join(' · ') || '基础计划绑定', () => navigate.source(link.source, link.field))),
      historyDrawer,
      ...(relationships.length ? [button('探索相关关联 · ' + relationships.length, () => navigate.graph(model.version, field.mapping[0]?.source))] : []),
      ...(context.actor.role === 'requester' ? [button('基于此范围构建数据集', () => navigate.build(model), 'button primary')] : [])));
  }
  function renderList() {
    const subset = model.fields.filter(field => match(search.value.trim().toLowerCase(), field.id, field.semantic, field.description));
    fields.replaceChildren(...(subset.length ? subset.map(field => asset(field.id, field.semantic === field.id ? field.description : field.semantic,
      () => { inspect(field); renderList(); }, field.id === context.semanticField)) : [empty('没有匹配变量。')]));
  }
  search.addEventListener('input', renderList);
  inspect(model.fields.find(field => field.id === context.semanticField) || model.fields[0]);
  renderList();
  return {view: box('atlas-grid', scope, bindings, inspector)};
}

function graphData(context) {
  const data = context.data;
  const model = data.models.find(item => item.version === context.graphScope);
  const sources = new Map(data.sources.map(item => [item.id, item]));
  const allowed = new Set(model?.sources || [...sources.keys()]);
  const models = model ? [model] : data.models;
  const relationships = models.flatMap(plan => plan.relationships.map(edge => ({...edge, model: plan.version})));
  relationships.push(...data.pending_relationships.filter(edge => allowed.has(edge.left.source) && allowed.has(edge.right.source)));
  const unique = new Map();
  for (const link of relationships) {
    const edgeId = link.id + (link.status === 'verified' ? '' : ':' + link.run + ':' + link.status);
    if (!unique.has(edgeId)) unique.set(edgeId, {...link, edgeId, versions: []});
    if (link.model) unique.get(edgeId).versions.push(link.model);
  }
  let selected = [...unique.values()].filter(edge => (!context.method || context.method === edge.method)
    && (!context.edgeStatus || context.edgeStatus === edge.status));
  let visible = new Set(allowed);
  if (context.graphFocus && allowed.has(context.graphFocus)) {
    visible = new Set([context.graphFocus]);
    let count = 0;
    while (count !== visible.size) {
      count = visible.size;
      for (const edge of selected) {
        if (context.graphDirection !== 'incoming' && visible.has(edge.left.source)) visible.add(edge.right.source);
        if (context.graphDirection !== 'outgoing' && visible.has(edge.right.source)) visible.add(edge.left.source);
      }
    }
  }
  selected = selected.filter(edge => visible.has(edge.left.source) && visible.has(edge.right.source));
  const graphNodes = new Map();
  function toNode(ref, edge) {
    const source = sources.get(ref.source);
    const database = context.graphLens === 'database' && source?.database;
    const relevant = data.models.find(item => item.version === edge?.model);
    const entities = relevant?.entities.filter(item => item.sources.includes(ref.source)) || [];
    const meaning = context.graphLens === 'semantic' && (entities.length === 1 ? entities[0].id :
      source?.fields.find(field => field.id === ref.field)?.semantic);
    const id = database ? 'db:' + database : meaning ? 'meaning:' + ref.source + ':' + meaning : ref.source;
    if (!graphNodes.has(id)) graphNodes.set(id, {id, source: ref.source, title: database || meaning || nameOf(source) || ref.source,
      layer: meaning ? 'semantic' : 'raw', kind: database ? '数据库' : meaning ? entities.length === 1 ? '业务实体' : '认证字段角色' : '数据表',
      detail: meaning ? nameOf(source) : database ? source.connector : source?.database || source?.connector});
    return id;
  }
  const links = selected.map(edge => ({...edge, id: edge.edgeId, from: toNode(edge.left, edge), to: toNode(edge.right, edge),
    title: (methodLabel[edge.method] || edge.method) + ' · ' + edge.left.field + ' → ' + edge.right.field,
    short: edge.status === 'conflict' ? '分歧' : edge.status === 'uncertain' ? '待核' : (methodLabel[edge.method] || '关联').slice(0, 2)}));
  if (context.graphLens !== 'semantic' || !links.length) {
    for (const source of visible) if (!links.length || !context.method && !context.edgeStatus) toNode({source});
  }
  const targets = new Set(links.filter(edge => edge.from !== edge.to).map(edge => edge.to));
  const nodes = [...graphNodes.values()].map(node => ({...node, column: targets.has(node.id) ? 1 : 0}));
  return {nodes, links};
}

export function relationshipView(context, navigate) {
  const data = context.data;
  const {nodes, links} = graphData(context);
  const inspector = card();
  inspector.classList.add('inspector');
  let graph;
  function drawEdge(edge) {
    context.edgeId = edge.id;
    graph?.select(null, edge.id);
    const proof = edge.evidence;
    const versions = modelsOf(edge.versions);
    const affected = released(context.data).filter(item => edge.versions.includes(item.base_version));
    inspector.replaceChildren(labelText('关联证据'), row(heading('关系详情'), chip(stateLabel[edge.status],
      edge.status === 'verified' ? 'raw' : edge.status)), list(
      ...(edge.role ? [code(edge.role)] : []),
      box('mapping-strip', box('mapping-node tone-raw', labelText('左键'), code(fieldLabel(edge.left))), element('span', 'trace-arrow', '→'),
        box('mapping-node tone-raw', labelText('右键'), code(fieldLabel(edge.right)))),
      details([['类型', methodLabel[edge.method]], ['基数', edge.cardinality], ['匹配计数', proof.matches === undefined ?
        '当前未记录实测' : proof.matches + ' / ' + proof.left_records], ['有效期终点', edge.valid_to],
        ['证据', (proof.admin_evidence || []).join('、') || proof.reason], ['专家确认', edge.expert_confirmed ? '已确认' : '—'],
        ...(edge.competing ? [['产生不同归属的竞争关系', edge.competing + ' 条']] : []),
        ...(edge.difference ? [['实体归属有分歧', edge.difference + ' 行']] : [])]),
      ...(edge.pairs.length ? [heading('复合键'), ...edge.pairs.map(pair => code(pair.left + ' → ' + pair.right))] : []),
      ...(versions.length ? [heading('可见验证版本'), ...versions.map(model => asset(model.dataset, date(model.checked_at),
        () => navigate.semantic(model.version)))] : []),
      ...(affected.length ? [heading('下游交付版本'), ...affected.slice(0, 5).map(item => asset(item.dataset,
        short(item.id), () => navigate.lineage(item.id)))] : []),
      ...(edge.run ? [button('打开调查任务', () => navigate.workflow(edge.run))] : [])));
  }
  // Resolve version entries from the same permission-scoped model catalogue.
  function modelsOf(ids) { return context.data.models.filter(model => ids.includes(model.version)); }
  function drawNode(node) {
    context.edgeId = null;
    const related = links.filter(edge => edge.from === node.id || edge.to === node.id);
    inspector.replaceChildren(labelText(node.kind), heading(node.title), list(muted(node.detail),
      actions(button('查看来源', () => navigate.source(node.source)),
        button('查看上下游', () => navigate.graphFilter({graphFocus: node.source, graphDirection: 'all'}))),
      ...(related.length ? [heading('可见关联'), ...related.map(edge => asset(edge.title, stateLabel[edge.status],
        () => drawEdge(edge)))] : [muted('当前筛选范围没有可见关系。')])));
  }
  const types = [['', '全部关联类型'], ...Object.entries(methodLabel)];
  const statuses = [['', '全部证据状态'], ...Object.entries(stateLabel)];
  const toolbar = box('graph-toolbar',
    picker('图谱层级', Object.entries(lensLabels), context.graphLens, value => navigate.graphFilter({graphLens: value})),
    picker('关联类型', types, context.method, value => navigate.graphFilter({method: value})),
    picker('证据状态', statuses, context.edgeStatus, value => navigate.graphFilter({edgeStatus: value})),
    ...(context.graphFocus ? [
      picker('关联方向', [['all', '上下游'], ['incoming', '仅入边'], ['outgoing', '仅出边']], context.graphDirection,
        value => navigate.graphFilter({graphDirection: value})),
      button('清除聚焦', () => navigate.graphFilter({graphFocus: null}))] : []));
  const scopes = [['', '全部可见来源'], ...data.models.map(model => [model.version, model.dataset])];
  const catalogue = card(heading('图谱范围'), picker('图谱范围', scopes, context.graphScope, value =>
    navigate.graphFilter({graphScope: value, graphFocus: null})), ...Object.entries(stateLabel).map(([key, text]) =>
    row(chip(text, key === 'verified' ? 'raw' : key), muted(links.filter(edge => edge.status === key).length + ' 条'))),
    heading('关联索引'), box('tree-scroll', ...links.map(edge => asset(edge.title, stateLabel[edge.status], () => drawEdge(edge)))));
  catalogue.classList.add('tree-pane');
  graph = foundationGraph(nodes, links, {edgeId: context.edgeId, onNode: drawNode, onEdge: drawEdge});
  const initial = links.find(edge => edge.id === context.edgeId) || links[0];
  if (initial) drawEdge(initial);
  else if (nodes.length) drawNode(nodes[0]);
  else inspector.append(empty('此范围暂无可见节点。'));
  const centre = card(row(labelText('关系画布'), muted(nodes.length + ' 个节点 · ' + links.length + ' 条关系')), toolbar,
    ...(nodes.length ? [graph.panel] : [empty('当前筛选没有可见的图谱。')]));
  centre.classList.add('canvas-pane');
  return {view: box('atlas-grid', catalogue, centre, inspector), dispose: graph.destroy};
}
