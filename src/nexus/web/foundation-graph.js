import {element} from './ui.js';

const NODE_WIDTH = 166;
const NODE_HEIGHT = 58;

function action(label, handler, className = 'button') {
  const node = element('button', className, label);
  node.type = 'button';
  node.addEventListener('click', handler);
  return node;
}

export function foundationGraph(nodes, edges, {nodeId, edgeId, onNode, onEdge, lanes = []}) {
  const panel = element('div', 'network');
  const stage = element('div', 'network-stage');
  stage.tabIndex = 0;
  stage.setAttribute('aria-label', '可交互图谱。使用加减键缩放，方向键平移，0 键适应画布。');
  const canvas = element('canvas', 'network-canvas');
  canvas.setAttribute('aria-hidden', 'true');
  const overlay = element('div', 'network-labels');
  stage.append(canvas, overlay);
  panel.append(stage);
  const position = new Map();
  const columns = [...new Set(nodes.map(node => node.column ?? 0))].sort((a, b) => a - b);
  const maxRows = Math.max(1, ...columns.map(column => nodes.filter(node => (node.column ?? 0) === column).length));
  const worldWidth = Math.max(430, columns.length * 238 + 24);
  const worldHeight = Math.max(330, maxRows * 104 + 42);
  for (const [index, column] of columns.entries()) {
    const members = nodes.filter(node => (node.column ?? 0) === column);
    for (const [row, node] of members.entries()) position.set(node.id, {
      x: columns.length === 1 ? worldWidth / 2 : 132 + index * (worldWidth - 264) / (columns.length - 1),
      y: (row + 1) * worldHeight / (members.length + 1),
    });
  }
  const nodesById = new Map(nodes.map(node => [node.id, node]));
  const links = edges.filter(edge => position.has(edge.from) && position.has(edge.to) && edge.from !== edge.to);
  const groups = new Map();
  for (const edge of links) {
    const key = [edge.from, edge.to].sort().join('|');
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(edge);
  }
  const lanesView = element('div', 'network-lanes');
  for (const lane of lanes) lanesView.append(element('span', '', lane));
  if (lanes.length) panel.append(lanesView);

  let scale = 1;
  let dx = 0;
  let dy = 0;
  let w = 1;
  let h = 1;
  let touched = false;
  let pending = false;
  let drag = null;
  let moved = false;
  let selectedNode = nodeId;
  let selectedEdge = edgeId;
  const paint = canvas.getContext('2d');
  const zoomIndicator = element('output', 'zoom-level', '100%');
  zoomIndicator.setAttribute('aria-label', '图谱缩放比例');
  const controls = element('div', 'network-controls');
  controls.append(action('−', () => zoomAt(1 / 1.18), 'button icon-control'), zoomIndicator,
    action('+', () => zoomAt(1.18), 'button icon-control'), action('适应画布', fit));
  controls.children[0].setAttribute('aria-label', '缩小图谱');
  controls.children[2].setAttribute('aria-label', '放大图谱');
  panel.append(controls);
  const nodeElements = new Map();
  const edgeElements = new Map();

  for (const node of nodes) {
    const button = action('', () => {
      if (moved) return;
      selectedNode = node.id;
      selectedEdge = null;
      onNode(node);
      paintLater();
    }, 'network-node');
    button.dataset.layer = node.layer;
    button.dataset.node = node.id;
    button.setAttribute('aria-label', node.title);
    button.title = [node.title, node.detail].filter(Boolean).join(' · ');
    button.append(element('small', 'network-kind', node.kind), element('strong', '', node.title));
    if (node.detail) button.append(element('span', '', node.detail));
    nodeElements.set(node.id, button);
    overlay.append(button);
  }
  for (const edge of links) {
    const mark = action(edge.short || '↗', () => {
      selectedEdge = edge.id;
      selectedNode = null;
      onEdge(edge);
      paintLater();
    }, 'network-edge');
    mark.dataset.status = edge.status ?? 'verified';
    mark.dataset.edge = edge.id;
    mark.title = edge.title;
    mark.setAttribute('aria-label', edge.title);
    edgeElements.set(edge.id, mark);
    overlay.append(mark);
  }

  function fit() {
    touched = false;
    scale = Math.max(.35, Math.min(1.22, (w - 24) / worldWidth, (h - 26) / worldHeight));
    dx = (w - worldWidth * scale) / 2;
    dy = (h - worldHeight * scale) / 2;
    paintLater();
  }

  function zoomAt(factor, x = w / 2, y = h / 2) {
    touched = true;
    const next = Math.max(.3, Math.min(2.6, scale * factor));
    dx = x - (x - dx) * next / scale;
    dy = y - (y - dy) * next / scale;
    scale = next;
    paintLater();
  }

  function paintLater() {
    if (pending) return;
    pending = true;
    requestAnimationFrame(render);
  }

  function render() {
    pending = false;
    const styles = getComputedStyle(panel);
    const variable = name => styles.getPropertyValue(name).trim();
    const dpr = window.devicePixelRatio || 1;
    paint.setTransform(dpr, 0, 0, dpr, 0, 0);
    paint.clearRect(0, 0, w, h);
    zoomIndicator.value = Math.round(scale * 100) + '%';
    zoomIndicator.textContent = zoomIndicator.value;
    for (const [id, node] of nodeElements) {
      const p = position.get(id);
      node.style.transform = 'translate(' + (p.x * scale + dx) + 'px,' + (p.y * scale + dy) +
        'px) translate(-50%,-50%) scale(' + scale + ')';
      node.setAttribute('aria-pressed', String(selectedNode === id));
    }
    for (const edge of links) {
      const left = position.get(edge.from);
      const right = position.get(edge.to);
      const x1 = left.x * scale + dx;
      const x2 = right.x * scale + dx;
      const y1 = left.y * scale + dy;
      const y2 = right.y * scale + dy;
      const vx = x2 - x1;
      const vy = y2 - y1;
      const distance = Math.hypot(vx, vy) || 1;
      const targetOffset = Math.min(distance * .45,
        Math.min(NODE_WIDTH / 2 / Math.max(.01, Math.abs(vx / distance)),
          NODE_HEIGHT / 2 / Math.max(.01, Math.abs(vy / distance))) * scale + 3);
      const ax = x2 - vx / distance * targetOffset;
      const ay = y2 - vy / distance * targetOffset;
      const siblings = groups.get([edge.from, edge.to].sort().join('|'));
      const flip = edge.from < edge.to ? 1 : -1;
      const arc = (siblings.indexOf(edge) - (siblings.length - 1) / 2) * 43 * scale * flip;
      const cx = (x1 + x2) / 2 - vy / distance * arc;
      const cy = (y1 + y2) / 2 + vx / distance * arc;
      const active = edge.id === selectedEdge || edge.from === selectedNode || edge.to === selectedNode;
      const tone = edge.status === 'conflict' ? '--conflict' : edge.status === 'uncertain' ? '--warn' :
        nodesById.get(edge.to)?.layer === 'curated' ? '--curated' : edge.kind === 'binding' ? '--semantic' : '--raw';
      const color = variable(tone);
      paint.globalAlpha = active ? .98 : selectedEdge || selectedNode ? .48 : .72;
      paint.strokeStyle = paint.fillStyle = color;
      paint.lineWidth = active ? 2 : 1.25;
      paint.setLineDash(edge.status === 'conflict' || edge.status === 'uncertain' ? [5, 5] : []);
      paint.beginPath();
      paint.moveTo(x1, y1);
      paint.quadraticCurveTo(cx, cy, ax, ay);
      paint.stroke();
      paint.setLineDash([]);
      const angle = Math.atan2(ay - cy, ax - cx);
      paint.beginPath();
      paint.moveTo(ax, ay);
      paint.lineTo(ax - 8 * Math.cos(angle - .5), ay - 8 * Math.sin(angle - .5));
      paint.lineTo(ax - 8 * Math.cos(angle + .5), ay - 8 * Math.sin(angle + .5));
      paint.closePath();
      paint.fill();
      const marker = edgeElements.get(edge.id);
      marker.style.transform = 'translate(' + ((x1 + ax) / 4 + cx / 2) + 'px,' +
        ((y1 + ay) / 4 + cy / 2) + 'px) translate(-50%,-50%)';
      marker.setAttribute('aria-pressed', String(edge.id === selectedEdge));
    }
    paint.globalAlpha = 1;
  }

  stage.addEventListener('wheel', event => {
    event.preventDefault();
    const rect = stage.getBoundingClientRect();
    zoomAt(Math.exp(Math.max(-120, Math.min(120, -event.deltaY)) * .0022),
      event.clientX - rect.left, event.clientY - rect.top);
  }, {passive: false});
  stage.addEventListener('keydown', event => {
    if (['+', '=', '-', '0', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) {
      event.preventDefault();
      if (event.key === '0') fit();
      else if (event.key === '-' || event.key === '+' || event.key === '=') zoomAt(event.key === '-' ? 1 / 1.18 : 1.18);
      else {
        touched = true;
        dx += ({ArrowLeft: 32, ArrowRight: -32})[event.key] || 0;
        dy += ({ArrowUp: 32, ArrowDown: -32})[event.key] || 0;
        paintLater();
      }
    }
  });
  stage.addEventListener('pointerdown', event => {
    if (event.button !== 0 || event.target.closest('.network-edge')) return;
    moved = false;
    const node = event.target.closest('.network-node');
    drag = {x: event.clientX, y: event.clientY, pointer: event.pointerId,
      node: node?.dataset.node, startX: event.clientX, startY: event.clientY};
    if (!node) stage.setPointerCapture(event.pointerId);
  });
  stage.addEventListener('pointermove', event => {
    if (!drag || drag.pointer !== event.pointerId) return;
    if (!moved && Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) < 3) return;
    if (!moved) stage.setPointerCapture(event.pointerId);
    moved = touched = true;
    stage.dataset.grabbing = 'true';
    const x = event.clientX - drag.x;
    const y = event.clientY - drag.y;
    if (drag.node) {
      const node = position.get(drag.node);
      node.x += x / scale;
      node.y += y / scale;
    } else {
      dx += x;
      dy += y;
    }
    drag.x = event.clientX;
    drag.y = event.clientY;
    paintLater();
  });
  const finishDrag = () => {
    drag = null;
    delete stage.dataset.grabbing;
    setTimeout(() => { moved = false; }, 0);
  };
  stage.addEventListener('pointerup', finishDrag);
  stage.addEventListener('pointercancel', finishDrag);
  stage.addEventListener('lostpointercapture', finishDrag);

  const observer = new ResizeObserver(entries => {
    const rect = entries[0].contentRect;
    w = rect.width;
    h = rect.height;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.round(w * dpr));
    canvas.height = Math.max(1, Math.round(h * dpr));
    if (touched) paintLater();
    else fit();
  });
  observer.observe(stage);
  return {panel, select(node, edge) { selectedNode = node; selectedEdge = edge; paintLater(); },
    destroy() { observer.disconnect(); }};
}
