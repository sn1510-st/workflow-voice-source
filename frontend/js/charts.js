/* Hand-crafted interactive SVG charts tailored to the WorkFlow Voice editorial palette */
window.WFV = window.WFV || {};

WFV.charts = {
  _bindTooltip(container) {
    const tip = container.querySelector('.chart-tooltip');
    if (!tip) return;
    container.querySelectorAll('[data-tip]').forEach((el) => {
      el.addEventListener('mouseenter', () => {
        tip.innerHTML = el.getAttribute('data-tip');
        tip.classList.add('show');
      });
      el.addEventListener('mousemove', (e) => {
        const rect = container.getBoundingClientRect();
        const x = Math.min(rect.width - 140, Math.max(8, e.clientX - rect.left + 12));
        const y = Math.max(4, e.clientY - rect.top - 34);
        tip.style.left = `${x}px`;
        tip.style.top = `${y}px`;
      });
      el.addEventListener('mouseleave', () => tip.classList.remove('show'));
    });
  },

  renderAreaSalesChart(container, series, sym = '₹', dark = false) {
    if (!container) return;
    if (!series || !series.length) {
      container.innerHTML = '<div class="empty-state">No sales recorded yet.</div>';
      return;
    }
    const w = 640, h = 220, padL = 44, padR = 16, padT = 18, padB = 34;
    const innerW = w - padL - padR;
    const innerH = h - padT - padB;
    const maxVal = Math.max(100, ...series.map((d) => Math.max(d.sales || 0, d.outflow || 0))) * 1.15;

    const x = (i) => padL + (series.length === 1 ? innerW / 2 : (i / (series.length - 1)) * innerW);
    const y = (v) => padT + innerH - (v / maxVal) * innerH;

    const smoothPath = (pts) => {
      if (!pts.length) return '';
      let d = `M ${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
      for (let i = 1; i < pts.length; i++) {
        const [x0, y0] = pts[i - 1];
        const [x1, y1] = pts[i];
        const cx = ((x0 + x1) / 2).toFixed(1);
        d += ` C ${cx} ${y0.toFixed(1)}, ${cx} ${y1.toFixed(1)}, ${x1.toFixed(1)} ${y1.toFixed(1)}`;
      }
      return d;
    };

    const salesPts = series.map((d, i) => [x(i), y(d.sales || 0)]);
    const lineD = smoothPath(salesPts);
    const areaD = `${lineD} L ${salesPts[salesPts.length - 1][0]} ${padT + innerH} L ${salesPts[0][0]} ${padT + innerH} Z`;
    const gridColor = dark ? 'rgba(255,253,248,0.1)' : '#E7E0D0';
    const textColor = dark ? 'rgba(247,243,234,0.62)' : '#66716B';
    const strokeColor = dark ? '#C9F158' : '#0E2F26';
    const fillTop = dark ? 'rgba(201,241,88,0.34)' : 'rgba(201,241,88,0.48)';
    const fillBot = dark ? 'rgba(201,241,88,0.0)' : 'rgba(201,241,88,0.02)';
    const gradId = `wfvArea_${Math.random().toString(36).slice(2, 8)}`;

    const gridLines = [0, 0.5, 1].map((t) => {
      const gy = padT + innerH * (1 - t);
      const val = Math.round(maxVal * t);
      return `<line x1="${padL}" y1="${gy}" x2="${w - padR}" y2="${gy}" stroke="${gridColor}" stroke-dasharray="4 4"/>
              <text x="${padL - 8}" y="${gy + 4}" text-anchor="end" fill="${textColor}" font-size="10.5" font-family="JetBrains Mono">${val >= 1000 ? (val / 1000).toFixed(1) + 'k' : val}</text>`;
    }).join('');

    const dots = series.map((d, i) => {
      const cx = x(i).toFixed(1), cy = y(d.sales || 0).toFixed(1);
      const tip = `${WFV.esc(d.label)} · Sales: ${WFV.money(d.sales, sym)}${d.outflow ? ` · Out: ${WFV.money(d.outflow, sym)}` : ''}`;
      const showLbl = i % 2 === 0 || i === series.length - 1;
      return `${showLbl ? `<text x="${cx}" y="${h - 10}" text-anchor="middle" fill="${textColor}" font-size="10.5">${WFV.esc(d.label)}</text>` : ''}
              <circle cx="${cx}" cy="${cy}" r="12" fill="transparent" data-tip="${tip}" style="cursor:pointer"/>
              <circle cx="${cx}" cy="${cy}" r="4.2" fill="${strokeColor}" stroke="${dark ? '#0E2F26' : '#FFFDF8'}" stroke-width="2" pointer-events="none"/>`;
    }).join('');

    container.className = 'chart-box';
    container.innerHTML = `
      <div class="chart-tooltip"></div>
      <svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Daily sales chart">
        <defs>
          <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="${fillTop}"/>
            <stop offset="100%" stop-color="${fillBot}"/>
          </linearGradient>
        </defs>
        ${gridLines}
        <path d="${areaD}" fill="url(#${gradId})"/>
        <path d="${lineD}" fill="none" stroke="${strokeColor}" stroke-width="3" stroke-linecap="round"/>
        ${dots}
      </svg>`;
    this._bindTooltip(container);
  },

  renderWeeklyBars(container, series, sym = '₹') {
    if (!container) return;
    if (!series || !series.length) {
      container.innerHTML = '<div class="empty-state">No weekly data yet.</div>';
      return;
    }
    const w = 420, h = 190, padL = 16, padR = 16, padT = 22, padB = 34;
    const innerW = w - padL - padR;
    const innerH = h - padT - padB;
    const maxVal = Math.max(100, ...series.map((d) => d.revenue || 0)) * 1.15;
    const slot = innerW / series.length;
    const barW = Math.min(54, slot * 0.56);
    const colors = ['#1F5747', '#164236', '#0E2F26', '#F05A3E'];

    const bars = series.map((d, i) => {
      const bh = Math.max(6, (d.revenue / maxVal) * innerH);
      const bx = padL + i * slot + (slot - barW) / 2;
      const by = padT + innerH - bh;
      const tip = `${WFV.esc(d.range)} · ${WFV.money(d.revenue, sym)}`;
      return `<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="10" fill="${colors[i % colors.length]}" data-tip="${tip}" style="cursor:pointer"/>
              <text x="${(bx + barW / 2).toFixed(1)}" y="${by - 6}" text-anchor="middle" font-size="10.5" font-weight="600" fill="#3D4742">${d.revenue >= 1000 ? (d.revenue / 1000).toFixed(1) + 'k' : d.revenue}</text>
              <text x="${(bx + barW / 2).toFixed(1)}" y="${h - 10}" text-anchor="middle" font-size="11" fill="#66716B">${WFV.esc(d.label)}</text>`;
    }).join('');

    container.className = 'chart-box';
    container.innerHTML = `<div class="chart-tooltip"></div><svg viewBox="0 0 ${w} ${h}">${bars}</svg>`;
    this._bindTooltip(container);
  },

  renderDonut(container, items, valueKey, labelKey, sym = '₹') {
    if (!container) return;
    const total = (items || []).reduce((acc, it) => acc + Number(it[valueKey] || 0), 0);
    if (!items || !items.length || total <= 0) {
      container.innerHTML = '<div class="empty-state">Not enough data to visualize yet.</div>';
      return;
    }
    const palette = ['#0E2F26', '#F05A3E', '#C9F158', '#1F5747', '#E6A23C', '#5C8272'];
    const r = 58, cx = 76, cy = 76, circ = 2 * Math.PI * r;
    let offset = 0;

    const slices = items.map((it, i) => {
      const val = Number(it[valueKey] || 0);
      const frac = val / total;
      const len = frac * circ;
      const color = palette[i % palette.length];
      const tip = `${WFV.esc(it[labelKey])}: ${WFV.money(val, sym)} (${Math.round(frac * 100)}%)`;
      const seg = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${color}" stroke-width="22"
        stroke-dasharray="${len.toFixed(1)} ${circ.toFixed(1)}" stroke-dashoffset="${(-offset).toFixed(1)}"
        transform="rotate(-90 ${cx} ${cy})" data-tip="${tip}" style="cursor:pointer"/>`;
      offset += len;
      return seg;
    }).join('');

    const legend = items.map((it, i) => `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:12.5px;">
        <span style="display:inline-flex;align-items:center;gap:7px;">
          <span style="width:10px;height:10px;border-radius:3px;background:${palette[i % palette.length]};display:inline-block;"></span>
          ${WFV.esc(it[labelKey])}
        </span>
        <span class="mono" style="font-weight:600;">${WFV.money(it[valueKey], sym)}</span>
      </div>`).join('');

    container.className = 'chart-box';
    container.innerHTML = `
      <div class="chart-tooltip"></div>
      <div style="display:flex;align-items:center;gap:20px;flex-wrap:wrap;">
        <svg viewBox="0 0 152 152" style="width:146px;height:146px;flex-shrink:0;">
          ${slices}
          <text x="${cx}" y="${cy - 2}" text-anchor="middle" font-size="11" fill="#66716B">Total</text>
          <text x="${cx}" y="${cy + 14}" text-anchor="middle" font-size="13" font-weight="700" fill="#0E2F26">${total >= 1000 ? (total / 1000).toFixed(1) + 'k' : Math.round(total)}</text>
        </svg>
        <div style="flex:1;min-width:160px;display:flex;flex-direction:column;gap:8px;">${legend}</div>
      </div>`;
    this._bindTooltip(container);
  },

  renderMiniSparkline(series) {
    if (!series || !series.length) return '';
    const w = 240, h = 68, maxVal = Math.max(10, ...series.map((d) => d.sales || 0));
    const pts = series.map((d, i) => {
      const x = (i / Math.max(1, series.length - 1)) * w;
      const y = h - 8 - ((d.sales || 0) / maxVal) * (h - 18);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    }).join(' ');
    return `<svg viewBox="0 0 ${w} ${h}" style="width:100%;height:68px;overflow:visible;">
      <polyline points="${pts}" fill="none" stroke="#C9F158" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`;
  },
};
