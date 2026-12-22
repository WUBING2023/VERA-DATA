import {byId, displayNumber, element, renderTable, setOptions} from './ui.js';

const palette = ['#158267', '#79af94', '#d3a43b', '#6b93ab', '#897f9e', '#cf845c', '#a4ae5a'];
const shapeLabels = {line: '折线', bar: '柱状', pie: '构成'};
const numericTypes = new Set(['integer', 'number', 'decimal']);
const fieldLabel = field => field.description?.length <= 20 ? field.description || field.id : field.id;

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

export class Explorer {
  constructor(reportError) {
    this.reportError = reportError;
    this.plot = byId('plot');
    this.dimension = byId('dimension');
    this.aggregation = byId('aggregation');
    this.measure = byId('measure');
    this.chart = null;
    this.scope = null;
    this.pending = new Map();
    for (const [type, label] of Object.entries(shapeLabels)) {
      const button = element('button', '', label);
      button.type = 'button';
      button.dataset.shape = type;
      button.addEventListener('click', () => {
        this.shape = type;
        this.renderChart();
      });
      byId('shape-control').append(button);
    }
    this.dimension.addEventListener('change', () => {
      if (!this.scope) return;
      const resetRows = this.filter !== null || this.page.offset !== 0;
      this.filter = null;
      this.loadSummary();
      if (resetRows) this.loadPage(0);
    });
    for (const control of [this.aggregation, this.measure]) {
      control.addEventListener('change', () => this.loadSummary());
    }
    byId('clear-filter').addEventListener('click', () => this.selectGroup(null));
    byId('previous-page').addEventListener('click', () => this.loadPage(this.page.offset - this.page.limit));
    byId('next-page').addEventListener('click', () => this.loadPage(this.page.offset + this.page.limit));
    byId('row-lineage-close').addEventListener('click', () => this.hideLineage());
    byId('export').addEventListener('click', () => this.download());
    new ResizeObserver(() => this.chart?.resize()).observe(this.plot);
  }

  clear() {
    for (const controller of this.pending.values()) controller.abort();
    this.pending.clear();
    this.scope = null;
    this.chart?.dispose();
    this.chart = null;
    this.hideLineage();
    byId('report').hidden = true;
    byId('export').hidden = true;
    byId('export').disabled = false;
    byId('report-state').hidden = true;
    byId('report-empty').hidden = false;
    byId('data-table').replaceChildren();
    byId('data-table').setAttribute('aria-busy', 'false');
    byId('provenance').replaceChildren();
    byId('metrics').replaceChildren();
  }

  load(bundle, scope) {
    this.scope = scope;
    this.bundle = bundle;
    this.page = bundle.page;
    this.summary = bundle.summary;
    this.filter = null;
    this.pageFilter = null;
    this.shape = this.summary.bucket === 'day' ? 'line' : 'bar';
    const fields = bundle.dictionary.fields;
    const numeric = fields.filter(field => numericTypes.has(field.type));
    setOptions(this.dimension, fields.map(field => ({value: field.id, label: fieldLabel(field)})), this.summary.dimension);
    setOptions(this.measure, numeric.length ? numeric.map(field => ({value: field.id, label: fieldLabel(field)}))
      : [{value: '', label: '无数值字段'}], (numeric.find(field => field.id !== bundle.dictionary.primary_key) || numeric[0])?.id);
    this.aggregation.value = this.summary.aggregation;
    for (const option of this.aggregation.options) option.disabled = !numeric.length && option.value !== 'count';
    this.showMeasure(this.aggregation.value !== 'count');
    byId('report').hidden = false;
    byId('report-empty').hidden = true;
    byId('export').hidden = false;
    byId('report-state').hidden = false;
    const quality = bundle.quality;
    byId('report-meta').replaceChildren(meta('质量检查', quality.passed ? '通过' : '待处理'),
      meta('过滤 / 隔离', displayNumber(quality.filtered) + ' / ' + displayNumber(quality.quarantined)),
      meta('交付用途', bundle.manifest.purpose_ref));
    const table = element('table');
    renderTable(table, ['目标字段', '源表与字段', '算子'],
      bundle.field_lineage.map(column => [column.target, column.source + '.' + column.path.join('.'), column.operator]));
    byId('provenance').replaceChildren(
      meta('版本指纹', bundle.manifest.content_digest),
      meta('输入快照', String(Object.keys(bundle.manifest.input_snapshots).length)),
      meta('行粒度', bundle.dictionary.row_grain),
      table);
    this.renderChart();
    this.drawTable();
  }

  async fetch(kind, work, onDone, onFinish) {
    if (!this.scope) return;
    this.pending.get(kind)?.abort();
    const controller = new AbortController();
    this.pending.set(kind, controller);
    try {
      const response = await work(this.scope, controller.signal);
      if (this.pending.get(kind) === controller) onDone(response);
    } catch (error) {
      if (this.pending.get(kind) === controller && error.name !== 'AbortError') {
        this.reportError(error.message || '读取交付数据失败。');
      }
    } finally {
      if (this.pending.get(kind) === controller) {
        this.pending.delete(kind);
        onFinish?.();
      }
    }
  }

  loadSummary() {
    if (!this.scope) return;
    const params = {
      dimension: this.dimension.value,
      aggregation: this.aggregation.value,
      ...(this.measure.value && this.aggregation.value !== 'count' ? {measure: this.measure.value} : {}),
    };
    this.showMeasure(params.aggregation !== 'count');
    byId('chart-hint').textContent = '正在汇总完整交付数据…';
    this.fetch('summary', (scope, signal) => scope.request('summary', params, signal), summary => {
      if (summary.dimension !== this.summary.dimension) this.shape = summary.bucket === 'day' ? 'line' : 'bar';
      this.summary = summary;
      this.renderChart();
    }, () => this.chartHint());
  }

  showMeasure(visible) {
    this.measure.disabled = !visible;
    this.measure.closest('label').hidden = !visible;
  }

  rowFilter() {
    if (!this.filter) return {};
    return {
      filter_field: this.filter.dimension,
      filter_bucket: this.filter.bucket,
      ...(this.filter.key === null ? {filter_null: true} : {filter_value: this.filter.key}),
    };
  }

  selectGroup(group) {
    if (!this.scope || this.pending.has('summary')) return;
    this.filter = group && (!this.filter || this.filter.key !== group.key)
      ? {...group, dimension: this.summary.dimension, bucket: this.summary.bucket}
      : null;
    this.loadPage(0);
  }

  loadPage(offset) {
    if (!this.scope) return;
    this.hideLineage();
    const appliedFilter = this.filter;
    const params = {offset: Math.max(0, offset), limit: this.page.limit, ...this.rowFilter()};
    byId('previous-page').disabled = true;
    byId('next-page').disabled = true;
    byId('export').disabled = true;
    byId('data-table').setAttribute('aria-busy', 'true');
    this.fetch('rows', (scope, signal) => scope.request('rows', params, signal), page => {
      this.page = page;
      this.pageFilter = appliedFilter;
    }, () => {
      this.filter = this.pageFilter;
      byId('data-table').setAttribute('aria-busy', 'false');
      byId('export').disabled = this.pending.has('csv');
      this.drawTable();
    });
  }

  drawTable() {
    const {offset, limit, total, rows} = this.page;
    const {fields, primary_key: primary} = this.bundle.dictionary;
    const pages = Math.max(1, Math.ceil(total / limit));
    const current = Math.floor(offset / limit) + 1;
    const contents = rows.map(row => {
      const lookup = element('button', 'lineage-button', '查看血缘');
      lookup.type = 'button';
      lookup.addEventListener('click', () => this.showLineage(row[primary]));
      return [...fields.map(field => row[field.id]), lookup];
    });
    renderTable(byId('data-table'), [...fields.map(fieldLabel), '血缘'], contents);
    byId('table-count').textContent = (this.filter ? this.filter.name + ' · ' : '') + displayNumber(total) + ' 条记录';
    byId('clear-filter').hidden = !this.filter;
    byId('export').textContent = this.filter ? '导出筛选 CSV' : '导出 CSV';
    byId('page-number').textContent = displayNumber(current) + ' / ' + displayNumber(pages);
    byId('previous-page').disabled = offset === 0;
    byId('next-page').disabled = offset + limit >= total;
  }

  chartHint() {
    const {groups, group_count: groupCount, bucket} = this.summary;
    const limited = groupCount > groups.length;
    const approximate = groups.some(group => group.value !== null && typeof group.value === 'string' &&
      Math.abs(Number(group.value)) > Number.MAX_SAFE_INTEGER);
    const coverage = limited ? (bucket === 'day' ? '显示最近 ' : '显示前 ') + displayNumber(groups.length) +
      ' 组，共 ' + displayNumber(groupCount) + ' 组' : '全量聚合';
    const extra = limited && this.shape === 'pie' ? ' · 构成比例仅针对图中分组' : '';
    byId('chart-hint').textContent = coverage + extra + (approximate ? ' · 坐标为近似值，提示保留原值' : '') +
      ' · 点击图形筛选明细';
  }

  renderChart() {
    if (!this.scope) return;
    const {aggregation, measure, dimension, groups, value, total_rows: total, group_count: groupCount} = this.summary;
    const fields = this.bundle.dictionary.fields;
    const measureName = measure ? fieldLabel(fields.find(field => field.id === measure)) : '';
    const metricName = aggregation === 'count' ? '记录数' : measureName + (aggregation === 'mean' ? ' · 平均值' : ' · 合计');
    const title = fieldLabel(fields.find(field => field.id === dimension)) + ' · ' + metricName;
    const cards = [metric('交付记录', displayNumber(total)), metric('分组数', displayNumber(groupCount))];
    if (aggregation !== 'count') cards.unshift(metric(metricName, displayNumber(value)));
    byId('metrics').replaceChildren(...cards);
    byId('chart-title').textContent = title;
    this.plot.setAttribute('aria-label', title);
    const charts = groups.map(item => item.value === null ? null : Number(item.value));
    const numeric = charts.filter(Number.isFinite);
    const pieAllowed = numeric.every(value => value >= 0) && numeric.some(value => value > 0);
    if (this.shape === 'pie' && !pieAllowed) this.shape = 'bar';
    for (const button of byId('shape-control').children) {
      button.setAttribute('aria-pressed', String(button.dataset.shape === this.shape));
      button.disabled = button.dataset.shape === 'pie' && !pieAllowed;
    }
    this.chartHint();
    if (!globalThis.echarts || !groups.length) {
      this.chart?.dispose();
      this.chart = null;
      this.plot.replaceChildren(element('span', '', groups.length ? '图表组件未加载，可查看交付明细。' : '交付数据为空。'));
      this.plot.classList.add('chart-empty');
      return;
    }
    this.plot.classList.remove('chart-empty');
    if (!this.chart) {
      this.plot.replaceChildren();
      this.chart = globalThis.echarts.init(this.plot, null, {renderer: 'canvas'});
      this.chart.on('click', item => {
        if (item.componentType === 'series') this.selectGroup(this.summary.groups[item.dataIndex]);
      });
    }
    const tooltip = {trigger: 'item', renderMode: 'richText', confine: true, formatter: item => {
      const group = groups[item.dataIndex];
      return group ? group.name + '\n' + metricName + '  ' + displayNumber(group.value) : '';
    }};
    if (this.shape === 'pie') {
      this.chart.setOption({color: palette, tooltip, series: [{
        type: 'pie', radius: ['40%', '73%'], padAngle: 2, data: groups.map((group, i) => ({name: group.name, value: charts[i]})),
        cursor: 'pointer', label: {show: groups.length <= 12, color: '#344b44'},
      }]}, {notMerge: true});
      return;
    }
    const zoom = groups.length > 24;
    const axisWidth = groups.some(item => /^-?[0-9]{15,}$/.test(item.name)) ? 155 : 94;
    const series = {type: this.shape, data: charts, cursor: 'pointer', symbolSize: 8};
    if (this.shape === 'line') {
      series.lineStyle = {width: 2.5};
      series.areaStyle = {color: '#c5e9d9', opacity: .59};
    } else {
      series.itemStyle = {borderRadius: [4, 4, 0, 0]};
      series.barMaxWidth = 42;
    }
    this.chart.setOption({
      color: palette, tooltip, animationDuration: 220,
      grid: {left: 12, right: 17, top: 22, bottom: zoom ? 46 : 18, containLabel: true},
      xAxis: {type: 'category', data: groups.map(item => item.name), boundaryGap: this.shape === 'bar',
        axisTick: {show: false}, axisLine: {lineStyle: {color: '#dae5de'}},
        axisLabel: {color: '#536960', hideOverlap: true, width: axisWidth, overflow: 'truncate'}},
      yAxis: {type: 'value', axisLabel: {color: '#536960'}, splitLine: {lineStyle: {color: '#e9f0eb'}}},
      dataZoom: zoom ? [{type: 'slider', bottom: 4, height: 17, startValue: 0, endValue: 23}, {type: 'inside'}] : [],
      series: [series],
    }, {notMerge: true});
  }

  hideLineage() {
    this.pending.get('lineage')?.abort();
    this.pending.delete('lineage');
    byId('row-lineage').hidden = true;
    byId('row-lineage-content').replaceChildren();
  }

  showLineage(key) {
    const panel = byId('row-lineage');
    panel.hidden = false;
    byId('row-lineage-state').textContent = '正在读取记录血缘…';
    const content = byId('row-lineage-content');
    content.replaceChildren();
    panel.scrollIntoView({block: 'nearest'});
    this.fetch('lineage', (scope, signal) => scope.request('lineage', {key}, signal), lineage => {
      byId('row-lineage-state').textContent = '记录 ' + String(lineage.output_key);
      const table = element('table');
      renderTable(table, ['来源', '源记录', '冻结快照'],
        lineage.inputs.map(input => [input.source, input.record, element('code', '', input.snapshot)]));
      content.append(table);
      if (lineage.relationship_scores?.length) {
        const scores = element('table');
        renderTable(scores, ['关系', '相似度', '领先分'], lineage.relationship_scores.map(
          item => [item.id, displayNumber(item.score), displayNumber(item.margin)]));
        content.append(scores);
      }
    }, () => {
      if (!content.children.length) byId('row-lineage-state').textContent = '未能读取该记录的血缘。';
    });
  }

  download() {
    if (!this.scope) return;
    const button = byId('export');
    button.disabled = true;
    const filename = this.bundle.manifest.dataset + '.csv';
    const params = this.rowFilter();
    this.fetch('csv', (scope, signal) => scope.download(params, signal), blob => {
      const url = URL.createObjectURL(blob);
      const anchor = element('a');
      anchor.href = url;
      anchor.download = filename;
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }, () => { button.disabled = this.pending.has('rows'); });
  }
}
