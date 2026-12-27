// 草稿/模板通用的缩略图 SVG：白纸底 + 网格 + 彩色框。画布空间颜色，两主题共用。
import { COLORS } from './layout.js';

export function thumbSVG({ id, width, height, items }) {
  const width0 = width || 1024;
  const height0 = height || 1024;
  const pad = 0.075;
  const stroke = Math.max(1, width0 / 800);
  const viewBox = `${-width0 * pad} ${-height0 * pad} ${width0 * (1 + pad * 2)} ${height0 * (1 + pad * 2)}`;

  const rects = (items || []).slice(0, 80).map((item) => {
    const box = (item.bbox || []).map(Number);
    if (box.length !== 4 || box.some((n) => !Number.isFinite(n))) return '';
    const x1 = Math.max(0, Math.min(width0, box[0]));
    const y1 = Math.max(0, Math.min(height0, box[1]));
    const x2 = Math.max(0, Math.min(width0, box[2]));
    const y2 = Math.max(0, Math.min(height0, box[3]));
    if (x2 <= x1 || y2 <= y1) return '';
    const color = COLORS[item.label] || '#8b95a5';
    const ground = (x2 - x1) >= width0 * 0.9 && (y2 - y1) >= height0 * 0.9;
    return `<rect x="${x1}" y="${y1}" width="${x2 - x1}" height="${y2 - y1}" rx="${width0 * 0.005}" fill="${color}" fill-opacity="${ground ? 0.05 : 0.15}" stroke="${color}" stroke-opacity="${ground ? 0.35 : 0.8}" stroke-width="${stroke}"/>`;
  }).join('');

  const empty = (items || []).length ? '' : `<text x="${width0 / 2}" y="${height0 / 2 + width0 * 0.008}" text-anchor="middle" font-family="ui-monospace,monospace" font-size="${Math.max(12, width0 * 0.024)}" letter-spacing="${width0 * 0.005}" fill="#b6bdc9">EMPTY</text>`;

  return `<svg class="mini" viewBox="${viewBox}" preserveAspectRatio="xMidYMid meet" aria-hidden="true">
    <defs>
      <pattern id="grid${id}" width="${width0 / 10}" height="${height0 / 10}" patternUnits="userSpaceOnUse">
        <path d="M ${width0 / 10} 0 L 0 0 0 ${height0 / 10}" fill="none" stroke="#2c5a96" stroke-opacity="0.12" stroke-width="${stroke}"/>
      </pattern>
      <filter id="shadow${id}" x="-25%" y="-25%" width="150%" height="150%">
        <feDropShadow dx="0" dy="${height0 * 0.012}" stdDeviation="${width0 * 0.018}" flood-color="#000" flood-opacity="0.6"/>
      </filter>
    </defs>
    <rect width="${width0}" height="${height0}" fill="#fbfaf6" filter="url(#shadow${id})"/>
    <rect width="${width0}" height="${height0}" fill="url(#grid${id})"/>
    ${rects}${empty}
  </svg>`;
}
