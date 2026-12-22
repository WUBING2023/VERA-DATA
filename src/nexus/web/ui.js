export const byId = id => document.getElementById(id);
export const formatNumber = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 2});

export function displayNumber(value) {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'number') return formatNumber.format(value);
  const exact = /^(-?)(\d+)(?:\.(\d+))?$/.exec(value);
  if (!exact) return String(value);
  const whole = exact[1] + formatNumber.format(BigInt(exact[2]));
  const fraction = exact[3]?.replace(/0+$/, '');
  return fraction ? whole + '.' + fraction : whole;
}
export function element(tag, className = '', text) {
  const result = document.createElement(tag);
  if (className) result.className = className;
  if (text !== undefined) result.textContent = text;
  return result;
}
export function setOptions(select, items, selected = '') {
  select.replaceChildren(...items.map(({value, label}) => new Option(label, value)));
  if (items.some(item => item.value === selected)) select.value = selected;
}
export function renderTable(target, headings, rows) {
  const header = element('thead');
  const titles = element('tr');
  for (const heading of headings) {
    const cell = element('th', '', heading);
    cell.scope = 'col';
    titles.append(cell);
  }
  header.append(titles);
  const body = element('tbody');
  for (const row of rows) {
    const tr = element('tr');
    for (const cell of row) {
      const td = element('td');
      if (cell instanceof Node) td.append(cell);
      else td.textContent = cell ?? '—';
      tr.append(td);
    }
    body.append(tr);
  }
  target.replaceChildren(header, body);
}
