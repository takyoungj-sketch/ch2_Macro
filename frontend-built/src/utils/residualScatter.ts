/** 금액대별 오차 산점도의 표시 계산. 통계 기준은 바꾸지 않고 크기만 따로 둔다. */

export const RESIDUAL_SCATTER_HEIGHT_PX = 240;
export const RESIDUAL_SCATTER_FONT_PX = 12;
export const RESIDUAL_SCATTER_POINT_PX = 5;
export const RESIDUAL_SCATTER_CLIPPED_POINT_PX = 4;

export type ResidualScatterPoint = { x: number; y: number };

export type ResidualScatterMark = ResidualScatterPoint & {
  clipped: boolean;
  leftPct: number;
  topPct: number;
};

export type ResidualScatterModel = {
  bound: number;
  heightPx: number;
  fontPx: number;
  pointPx: number;
  clippedPointPx: number;
  clippedCount: number;
  yTicks: number[];
  xTicks: number[];
  marks: ResidualScatterMark[];
};

export function residualScatterModel(points: ResidualScatterPoint[]): ResidualScatterModel | null {
  if (points.length < 5) return null;
  const xs = points.map((p) => p.x);
  const ys = points.map((p) => p.y).sort((a, b) => a - b);
  const q = (r: number) => ys[Math.min(ys.length - 1, Math.max(0, Math.floor(ys.length * r)))];
  const bound = Math.max(10, Math.min(120, Math.max(Math.abs(q(0.02)), Math.abs(q(0.98)))));
  const minX = Math.min(...xs);
  const maxX = Math.max(...xs);
  const spanX = maxX - minX || 1;
  const tickStep = bound >= 100 ? 100 : bound >= 50 ? 50 : bound >= 20 ? 20 : 10;
  const topPct = (y: number) => {
    const c = Math.max(-bound, Math.min(bound, y));
    return 50 - (c / bound) * 50;
  };
  return {
    bound,
    heightPx: RESIDUAL_SCATTER_HEIGHT_PX,
    fontPx: RESIDUAL_SCATTER_FONT_PX,
    pointPx: RESIDUAL_SCATTER_POINT_PX,
    clippedPointPx: RESIDUAL_SCATTER_CLIPPED_POINT_PX,
    clippedCount: points.filter((p) => Math.abs(p.y) > bound).length,
    yTicks: [-tickStep, 0, tickStep],
    xTicks: Array.from({ length: 5 }, (_, index) => minX + (maxX - minX) * index / 4),
    marks: points.map((p) => ({
      ...p,
      clipped: Math.abs(p.y) > bound,
      leftPct: ((p.x - minX) / spanX) * 100,
      topPct: topPct(p.y),
    })),
  };
}
