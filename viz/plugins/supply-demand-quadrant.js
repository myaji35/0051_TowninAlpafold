// ISS-416
// 상권 업종의 배후수요 × 공급공백 사분면

(function() {
  'use strict';

  var NS = 'http://www.w3.org/2000/svg';
  var LABEL = {
    opportunity: '기회',
    trap: '함정',
    saturated: '포화',
  };
  var ALLOWED_COLORS = ['#00529B', '#5BC0EB', '#FED766', '#C9485B'];

  function svg(tag, attrs, text) {
    var node = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function(key) {
      node.setAttribute(key, attrs[key]);
    });
    if (text != null) node.textContent = text;
    return node;
  }

  function clamp01(value) {
    if (typeof value !== 'number' || isNaN(value)) return null;
    return Math.max(0, Math.min(1, value));
  }

  function supplyGapFromCount(count) {
    if (typeof count !== 'number' || isNaN(count)) return null;
    // tenant-matcher.js supplyGapValue와 동일: 0개=1, 10개 이상=0.
    return clamp01(1 - count / 10);
  }

  function axisDetail(item, axis) {
    return item && item.axis_detail && item.axis_detail[axis]
      ? item.axis_detail[axis] : {};
  }

  function isMissing(unitResult, ranked, axis) {
    if (unitResult && unitResult.axis_status && unitResult.axis_status[axis] === 'missing') {
      return true;
    }
    if (!ranked.length) return false;
    return ranked.every(function(item) {
      var detail = axisDetail(item, axis);
      return detail.source_type === 'missing' || detail.input == null;
    });
  }

  function isMock(axisSources) {
    return ['demand_fit', 'supply_gap'].some(function(axis) {
      return axisSources && axisSources[axis] && axisSources[axis].type === 'mockup';
    });
  }

  function judgment(demand, gap) {
    if (gap < 0.5) return 'saturated';
    return demand >= 0.5 ? 'opportunity' : 'trap';
  }

  function pointData(item) {
    var demand = clamp01(axisDetail(item, 'demand_fit').input);
    var count = axisDetail(item, 'supply_gap').input;
    var gap = supplyGapFromCount(count);
    if (demand == null || gap == null) return null;
    return {
      category: item.category,
      score: typeof item.score === 'number' ? item.score : 0,
      color: item.grade && ALLOWED_COLORS.indexOf(item.grade.color) >= 0
        ? item.grade.color : '#C9485B',
      demand: demand,
      count: count,
      gap: gap,
      judgment: judgment(demand, gap),
    };
  }

  function addText(parent, x, y, text, attrs) {
    var base = { x: x, y: y, fill: 'var(--mut)', 'font-size': 11 };
    var node = svg('text', Object.assign(base, attrs || {}), text);
    parent.appendChild(node);
    return node;
  }

  function drawBackground(root, left, top, size) {
    var half = size / 2;
    root.appendChild(svg('rect', {
      x: left, y: top, width: half, height: size,
      fill: '#f2f3f5', stroke: 'none',
    }));
    root.appendChild(svg('rect', {
      x: left + half, y: top, width: half, height: half,
      fill: '#e9f6ec', stroke: 'none',
    }));
    root.appendChild(svg('rect', {
      x: left + half, y: top + half, width: half, height: half,
      fill: '#fdeceb', stroke: 'none',
    }));
    root.appendChild(svg('rect', {
      x: left, y: top, width: size, height: size,
      fill: 'none', stroke: 'var(--line)', 'stroke-width': 1,
    }));
    root.appendChild(svg('path', {
      d: 'M ' + (left + half) + ' ' + top + ' V ' + (top + size) +
        ' M ' + left + ' ' + (top + half) + ' H ' + (left + size),
      fill: 'none', stroke: 'var(--mut)', 'stroke-width': 1,
      'stroke-dasharray': '4 4',
    }));
    addText(root, left + 12, top + 20, '포화', { 'font-weight': 700 });
    addText(root, left + half + 12, top + 20, '기회', {
      fill: 'var(--real)', 'font-weight': 700,
    });
    addText(root, left + half + 12, top + half + 20, '함정', {
      fill: 'var(--l)', 'font-weight': 700,
    });
  }

  function labelOffsets(points, px, py) {
    var placed = [];
    return points.map(function(point) {
      var x = px(point.gap);
      var y = py(point.demand);
      var dy = 4;
      while (placed.some(function(prior) {
        return Math.abs(prior.x - x) < 58 && Math.abs(prior.y - (y + dy)) < 14;
      }) && dy < 46) dy += 14;
      placed.push({ x: x, y: y + dy });
      return dy;
    });
  }

  function drawTooltip(root) {
    var group = svg('g', { visibility: 'hidden', 'pointer-events': 'none' });
    var box = svg('rect', {
      width: 278, height: 58, rx: 6,
      fill: 'var(--surf)', stroke: 'var(--line)', 'stroke-width': 1,
    });
    var line1 = addText(group, 10, 20, '', {
      fill: 'var(--tx)', 'font-size': 12, 'font-weight': 700,
    });
    var line2 = addText(group, 10, 40, '', { 'font-size': 11 });
    group.insertBefore(box, line1);
    root.appendChild(group);
    return {
      group: group,
      show: function(point, x, y) {
        var tx = Math.min(232, Math.max(8, x + 12));
        var ty = Math.min(440, Math.max(8, y - 68));
        group.setAttribute('transform', 'translate(' + tx + ' ' + ty + ')');
        line1.textContent = point.category + ' / 반경 500m 내 ' + point.count + '개';
        line2.textContent = '배후수요 ' + point.demand.toFixed(2) + ' / 점수 ' +
          point.score + ' / 판정 ' + LABEL[point.judgment];
        group.setAttribute('visibility', 'visible');
      },
      hide: function() { group.setAttribute('visibility', 'hidden'); },
    };
  }

  function render(container, unitResult, axisSources) {
    if (!container) return;
    container.replaceChildren();
    unitResult = unitResult || {};
    var ranked = Array.isArray(unitResult.ranked) ? unitResult.ranked : [];
    var heading = document.createElement('div');
    heading.className = 'quadrant-title';
    heading.appendChild(document.createTextNode('수급 사분면'));
    if (isMock(axisSources)) {
      var badge = document.createElement('span');
      badge.className = 'tag t-mock';
      badge.textContent = '목업';
      heading.appendChild(badge);
    }
    container.appendChild(heading);

    if (isMissing(unitResult, ranked, 'demand_fit') ||
        isMissing(unitResult, ranked, 'supply_gap')) {
      var unavailable = document.createElement('div');
      unavailable.className = 'quadrant-unavailable';
      unavailable.textContent = '수급 사분면 산출 불가 — A축(배후수요) 또는 B축(공급) 데이터 미확보';
      container.appendChild(unavailable);
      return;
    }

    var points = ranked.map(pointData).filter(Boolean);
    var chart = svg('svg', {
      viewBox: '0 0 520 520', role: 'img',
      'aria-label': '업종별 공급 공백과 배후 수요 사분면',
    });
    drawBackground(chart, 54, 28, 416);
    var px = function(value) { return 54 + value * 416; };
    var py = function(value) { return 444 - value * 416; };
    [0, 0.5, 1].forEach(function(value) {
      addText(chart, px(value), 466, value.toFixed(1), { 'text-anchor': 'middle' });
      addText(chart, 45, py(value) + 4, value.toFixed(1), { 'text-anchor': 'end' });
    });
    addText(chart, 262, 494, '공급 공백 정규화값 →', {
      fill: 'var(--tx)', 'font-size': 12, 'text-anchor': 'middle', 'font-weight': 700,
    });
    var yLabel = addText(chart, 15, 236, '배후 수요 →', {
      fill: 'var(--tx)', 'font-size': 12, 'text-anchor': 'middle', 'font-weight': 700,
      transform: 'rotate(-90 15 236)',
    });
    yLabel.setAttribute('aria-hidden', 'true');

    var offsets = labelOffsets(points, px, py);
    var tooltip = drawTooltip(chart);
    points.forEach(function(point, index) {
      var x = px(point.gap);
      var y = py(point.demand);
      var radius = 5 + clamp01((point.score - 40) / 50) * 6;
      var group = svg('g', { tabindex: 0, role: 'img' });
      group.setAttribute('aria-label', point.category + ', ' + LABEL[point.judgment]);
      var circle = svg('circle', {
        cx: x, cy: y, r: radius.toFixed(1), fill: point.color,
        stroke: 'var(--surf)', 'stroke-width': 2,
      });
      var labelX = x + radius + 4;
      var anchor = 'start';
      if (labelX + point.category.length * 12 > 472) {
        labelX = x - radius - 4;
        anchor = 'end';
      }
      var label = addText(group, labelX, y + offsets[index], point.category, {
        fill: 'var(--tx)', 'font-size': 11, 'text-anchor': anchor, 'font-weight': 700,
      });
      group.insertBefore(circle, label);
      group.addEventListener('mouseenter', function() { tooltip.show(point, x, y); });
      group.addEventListener('mouseleave', tooltip.hide);
      group.addEventListener('focus', function() { tooltip.show(point, x, y); });
      group.addEventListener('blur', tooltip.hide);
      chart.insertBefore(group, tooltip.group);
    });
    container.appendChild(chart);

    var excluded = Array.isArray(unitResult.excluded) ? unitResult.excluded : [];
    var footer = document.createElement('div');
    footer.className = 'quadrant-excluded';
    footer.textContent = '물리조건 배제 ' + excluded.length + '개' +
      (excluded.length ? ': ' + excluded.map(function(item) {
        return typeof item === 'string' ? item : item.category;
      }).join(', ') : '');
    container.appendChild(footer);
  }

  window.SupplyDemandQuadrant = { render: render };
})();
