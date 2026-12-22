import {byId, displayNumber as number, element, renderTable, setOptions} from './ui.js';

const methodInfo = {
  trend: ['趋势异常', '按日汇总，用此前窗口的中位数和中位绝对偏差标出偏离。'],
  concentration: ['分组集中度', '按指标贡献排序，查看头部分组占比和累计占比。'],
  correlation: ['秩相关', '在有配对值的记录上计算 Spearman 相关系数，并绘制散点。'],
  association: ['分类共现', '查看两列类别值的共现次数、支持度、置信度和提升度。'],
};
const numericTypes = new Set(['integer', 'number', 'decimal']);
const categoryTypes = new Set(['text', 'boolean']);
const percent = value => number(value * 100) + '%';
const shortNumber = value => value === null ? '未定义' : value.toFixed(3);
const fieldLabel = field => field?.description && field.description.length <= 30 ? field.description : field?.id;
const pairs = values => values.map(field => ({value: field.id, label: fieldLabel(field)}));

function controlsFor(method, fields) {
  const numeric = fields.filter(field => numericTypes.has(field.type));
  const categorical = fields.filter(field => categoryTypes.has(field.type));
  const dates = fields.filter(field => field.type === 'text');
  const valueFields = [{value: '', label: '计数'}, ...pairs(numeric)];
  const selects = [];
  const numbers = [];
  if (method === 'trend') {
    const suspected = dates.find(field => /date|day|time|日期|时间/i.test(field.id + ' ' + field.description));
    selects.push(['date_field', '日期字段', pairs(dates), suspected?.id],
      ['value_field', '指标', valueFields, numeric[0]?.id]);
    numbers.push(['window', '历史窗口（已观测日）', 7, 5, 60, 1],
      ['threshold', '异常分数阈值', 3.5, 0.1, 10, 0.1]);
  } else if (method === 'concentration') {
    const preferred = categorical.find(field => /group|route|category|分类|类别|地区|分组/i.test(field.id + ' ' + field.description));
    selects.push(['group_field', '分组字段', pairs(categorical), preferred?.id],
      ['value_field', '指标', valueFields, numeric[0]?.id]);
    numbers.push(['limit', '展示分组数', 12, 3, 50, 1]);
  } else if (method === 'correlation') {
    selects.push(['x_field', '横轴字段', pairs(numeric), numeric[0]?.id],
      ['y_field', '纵轴字段', pairs(numeric), numeric[1]?.id]);
  } else {
    selects.push(['left_field', '前项字段', pairs(categorical), categorical[0]?.id],
      ['right_field', '后项字段', pairs(categorical), categorical[1]?.id]);
    numbers.push(['min_support', '最低支持度（0–1）', 0.05, 0.001, 1, 0.001],
      ['min_confidence', '最低置信度（0–1）', 0.5, 0.001, 1, 0.001],
      ['min_lift', '最低提升度', 1.01, 1, 25, 0.01]);
  }
  return {selects, numbers};
}

function metric(label, value) {
  const card = element('div', 'card metric');
  card.append(element('span', 'metric-label', label), element('strong', '', value));
  return card;
}

function meta(label, value) {
  const line = element('div', 'meta-line');
  line.append(element('span', '', label), element('strong', '', value));
  return line;
}

function axes(labels = null) {
  const zoom = labels?.length > 40;
  return {
    grid: {top: 37, bottom: zoom ? 44 : 20, left: 15, right: 20, containLabel: true},
    xAxis: labels ? {type: 'category', data: labels, axisLabel: {hideOverlap: true, overflow: 'truncate', width: 102}}
      : {type: 'value', scale: true},
    yAxis: {type: 'value', splitLine: {lineStyle: {color: '#e8efeb'}}},
    ...(zoom ? {dataZoom: [{type: 'slider', bottom: 7, height: 17, startValue: labels.length - 40}, {type: 'inside'}]} : {}),
  };
}

function formatTrend(result) {
  const labels = result.points.map(point => point.day);
  const statuses = {typical: '已评估', unusual: '异常候选', insufficient_history: '历史不足', zero_variability: '基线离散度为零'};
  return {
    cards: [['异常候选日', number(result.unusual_days)], ['已评估日', number(result.assessed_days)],
      ['有效记录', number(result.observations)]],
    note: '共 ' + number(result.calendar_days_observed) + ' 个观测日，' + number(result.insufficient_history_days) +
      ' 日历史不足，' + number(result.zero_variability_days) + ' 日基线离散度为零。' +
      (result.points_omitted ? '图表显示最近 ' + number(result.points.length) + ' 个观测日。' : ''),
    headings: ['日期', '合计', '基线中位数', '异常分数', '状态'],
    rows: result.points.slice(-60).map(point => [point.day, number(point.value), number(point.median),
      number(point.score), statuses[point.status]]),
    tableTitle: result.points.length > 60 ? '最近 60 个观测日' : '每日分析',
    chart: {...axes(labels), legend: {top: 0, data: ['观测值', '基线中位数', '异常候选']},
      series: [
        {name: '观测值', type: 'line', data: result.points.map(point => point.value), symbolSize: 5},
        {name: '基线中位数', type: 'line', data: result.points.map(point => point.median), symbol: 'none', lineStyle: {type: 'dashed'}},
        {name: '异常候选', type: 'scatter', data: result.points.map(point => point.status === 'unusual' ? [point.day, point.value] : null),
          symbolSize: 11, itemStyle: {color: '#b44d2b'}},
      ]},
  };
}

function formatConcentration(result) {
  const labels = result.entries.map(item => String(item.group));
  const options = axes(labels);
  options.yAxis.axisLabel = {formatter: value => value + '%'};
  return {
    cards: [['前三组占比', percent(result.top_three_share)], ['HHI（0–1）', shortNumber(result.hhi)],
      ['分组数', number(result.groups)]],
    note: '指标合计 ' + number(result.total) + '，占比以全部有效分组为分母。' +
      (result.groups_omitted ? ' 表中省略 ' + result.groups_omitted + ' 个尾部分组。' : ''),
    headings: ['分组', '指标合计', '记录数', '占比', '累计占比'],
    rows: result.entries.map(item => [String(item.group), number(item.value), number(item.records),
      percent(item.share), percent(item.cumulative_share)]),
    chart: {...options, legend: {top: 0, data: ['分组占比', '累计占比']}, series: [
      {name: '分组占比', type: 'bar', data: result.entries.map(item => item.share * 100), barMaxWidth: 45},
      {name: '累计占比', type: 'line', data: result.entries.map(item => item.cumulative_share * 100)},
    ]},
  };
}

function formatCorrelation(result, parameters, label) {
  const options = axes();
  const x = label(parameters.x_field);
  const y = label(parameters.y_field);
  options.xAxis.name = x;
  options.xAxis.nameLocation = 'center';
  options.xAxis.nameGap = 23;
  options.yAxis.name = y;
  options.grid.bottom = 36;
  const data = result.points.map(point => [point.x, point.y]);
  const approximate = data.some(point => point.some(value => typeof value === 'string' &&
    Math.abs(Number(value)) > Number.MAX_SAFE_INTEGER));
  return {
    cards: [['Spearman ρ', shortNumber(result.spearman_rho)], ['配对记录', number(result.observations)],
      ['散点数', number(result.plot_observations)]],
    note: (result.status === 'constant_field' ? '至少一个字段为常数，秩相关系数无法定义。'
      : '相关系数使用全部有效配对，散点来自其中的确定性抽样。') +
      (approximate ? '超长整数的散点坐标为近似值，提示和明细保留原值。' : ''),
    headings: [x, y],
    rows: result.points.slice(0, 30).map(point => [number(point.x), number(point.y)]),
    tableTitle: '最多 30 组散点明细',
    chart: {...options, tooltip: {trigger: 'item', renderMode: 'richText', confine: true,
      formatter: item => x + ' ' + number(item.data[0]) + '\n' + y + ' ' + number(item.data[1])},
      series: [{name: y, type: 'scatter', data,
      symbolSize: 7, itemStyle: {opacity: 0.65}}]},
  };
}

function formatAssociation(result, parameters, label) {
  const shortRules = result.rules.slice(0, 10).reverse();
  return {
    cards: [['达标共现规则', number(result.rules_matching_thresholds)], ['观测类别组合', number(result.observed_pairs)],
      ['共同有效记录', number(result.observations)]],
    note: '前项 ' + label(parameters.left_field) + '，后项 ' + label(parameters.right_field) + '。图表展示提升度最高的规则。',
    headings: ['前项', '后项', '共现数', '支持度', '置信度', '提升度'],
    rows: result.rules.map(rule => [String(rule.left), String(rule.right), number(rule.records), percent(rule.support),
      percent(rule.confidence), shortNumber(rule.lift)]),
    chart: shortRules.length ? {
      grid: {top: 12, bottom: 20, left: 24, right: 20, containLabel: true},
      xAxis: {type: 'value', name: '提升度'},
      yAxis: {type: 'category', data: shortRules.map(rule => String(rule.left) + ' → ' + String(rule.right)),
        axisLabel: {overflow: 'truncate', width: 145}},
      series: [{name: '提升度', type: 'bar', data: shortRules.map(rule => rule.lift), barMaxWidth: 27}],
    } : null,
  };
}

const formatters = {trend: formatTrend, concentration: formatConcentration,
  correlation: formatCorrelation, association: formatAssociation};

export class MiningWorkbench {
  constructor(submit) {
    this.submit = submit;
    this.fields = [];
    this.analysis = null;
    this.chart = null;
    this.plot = byId('mining-plot');
    this.method = byId('mining-method');
    setOptions(this.method, Object.entries(methodInfo).map(([value, [label]]) => ({value, label})));
    this.method.addEventListener('change', () => this.renderControls());
    byId('mining-form').addEventListener('submit', event => {
      event.preventDefault();
      const parameters = {method: this.method.value};
      for (const input of byId('mining-options').querySelectorAll('input,select')) {
        parameters[input.name] = input.type === 'number' ? input.valueAsNumber : input.value || null;
      }
      this.submit(parameters);
    });
    byId('mining-export').addEventListener('click', () => this.download());
    new ResizeObserver(() => this.chart?.resize()).observe(this.plot);
  }

  resetResult() {
    this.analysis = null;
    this.chart?.dispose();
    this.chart = null;
    this.plot.replaceChildren();
    byId('mining-metrics').replaceChildren();
    byId('mining-table').replaceChildren();
    byId('mining-provenance').replaceChildren();
    byId('mining-results').hidden = true;
    byId('mining-prompt').hidden = false;
  }

  clear() {
    this.fields = [];
    this.resetResult();
    byId('mining-content').hidden = true;
    byId('mining-empty').hidden = false;
  }

  attach(dictionary) {
    this.fields = dictionary.fields;
    const numbers = this.fields.filter(field => numericTypes.has(field.type)).length;
    const categories = this.fields.filter(field => categoryTypes.has(field.type)).length;
    const availability = {trend: this.fields.some(field => field.type === 'text'),
      concentration: categories > 0, correlation: numbers >= 2, association: categories >= 2};
    for (const option of this.method.options) option.disabled = !availability[option.value];
    const hasDate = this.fields.some(field => field.type === 'text' && /date|day|time|日期|时间/i.test(field.id + field.description));
    this.method.value = hasDate ? 'trend' : (['concentration', 'correlation', 'association', 'trend'].find(item => availability[item]) || '');
    byId('mining-content').hidden = !this.method.value;
    byId('mining-empty').hidden = Boolean(this.method.value);
    if (!this.method.value) byId('mining-empty').textContent = '当前交付字典中没有可用于这些方法的字段。';
    this.renderControls();
  }

  renderControls() {
    this.resetResult();
    if (!this.method.value) return;
    byId('mining-method-description').textContent = methodInfo[this.method.value][1];
    const {selects, numbers} = controlsFor(this.method.value, this.fields);
    const fields = selects.map(([name, title, items, initial]) => {
      const label = element('label', 'field-label', title);
      const select = element('select');
      select.name = name;
      setOptions(select, items, initial);
      label.append(select);
      return label;
    });
    for (const [name, title, value, min, max, step] of numbers) {
      const field = element('label', 'field-label', title);
      const input = element('input');
      Object.assign(input, {type: 'number', name, value, min, max, step, required: true});
      field.append(input);
      fields.push(field);
    }
    byId('mining-options').replaceChildren(...fields);
  }

  show(analysis) {
    this.resetResult();
    this.analysis = analysis;
    const method = analysis.method;
    const formatted = formatters[method](analysis.result, analysis.parameters, id =>
      fieldLabel(this.fields.find(field => field.id === id)) || id);
    byId('mining-prompt').hidden = true;
    byId('mining-results').hidden = false;
    byId('mining-chart-title').textContent = methodInfo[method][0];
    byId('mining-result-note').textContent = formatted.note + ' 排除 ' + number(analysis.result.excluded_rows) + ' 条无效或缺失记录。';
    byId('mining-metrics').replaceChildren(...formatted.cards.map(([label, value]) => metric(label, value)));
    byId('mining-table-title').textContent = formatted.tableTitle || '分析明细';
    byId('mining-table-card').hidden = !formatted.rows.length;
    renderTable(byId('mining-table'), formatted.headings, formatted.rows);
    byId('mining-provenance').replaceChildren(meta('数据版本', analysis.source.version),
      meta('分析指纹', analysis.analysis_digest));
    this.plot.setAttribute('aria-label', methodInfo[method][0]);
    this.plot.classList.toggle('chart-empty', !(globalThis.echarts && formatted.chart));
    if (!globalThis.echarts || !formatted.chart) {
      this.plot.append(element('span', '', formatted.chart ? '图表组件未加载。' : '没有满足当前阈值的规则。'));
      return;
    }
    this.chart = globalThis.echarts.init(this.plot, null, {renderer: 'canvas'});
    this.chart.setOption({color: ['#158267', '#73949b', '#b44d2b'], animationDuration: 200,
      tooltip: {trigger: 'item', renderMode: 'richText', confine: true}, ...formatted.chart});
  }

  download() {
    if (!this.analysis) return;
    const blob = new Blob([JSON.stringify(this.analysis, null, 2)], {type: 'application/json'});
    const url = URL.createObjectURL(blob);
    const anchor = element('a');
    anchor.href = url;
    anchor.download = this.analysis.source.dataset + '-' + this.analysis.method + '.json';
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}
