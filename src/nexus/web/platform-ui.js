import {element} from './ui.js';

export function box(className, ...children) {
  const node = element('div', className);
  node.append(...children);
  return node;
}
export const row = (...children) => box('row', ...children);
export const card = (...children) => box('card', ...children);
export const list = (...children) => box('stack', ...children);
export const muted = text => element('p', 'muted small', text);
export const code = text => element('span', 'mono', text);
export const badge = (text, warning = false) => element('span', 'badge' + (warning ? ' warning' : ''), text);
export const empty = text => element('p', 'empty', text);
export const heading = text => element('h2', '', text);
export const actions = (...children) => box('actions', ...children);
export const short = value => value?.slice(0, 12) || '—';
export const fieldLabel = value => value ? [value.source, value.field].filter(Boolean).join('.') : '—';

export function button(label, onClick, className = 'button') {
  const node = element('button', className, label);
  node.type = 'button';
  node.addEventListener('click', onClick);
  return node;
}
export function details(values) {
  const node = element('dl', 'detail-list');
  for (const [label, value] of values) {
    const item = element('dd');
    item.append(value instanceof Node ? value : String(value ?? '—'));
    node.append(element('dt', '', label), item);
  }
  return node;
}
export function asset(title, note, onClick, selected = false) {
  const node = button('', onClick, 'asset');
  node.append(element('strong', '', title), muted(note));
  node.setAttribute('aria-pressed', String(selected));
  return node;
}
export function labelText(text) {
  return element('span', 'section-label', text);
}
