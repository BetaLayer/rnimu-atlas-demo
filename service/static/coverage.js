export const tones = {
  unseen: { color: '#cb5a50', label: 'Нет подтверждённых ракурсов' },
  needed: { color: '#cb4039', label: 'Нужны фото' },
  partial: { color: '#d29414', label: 'Мало ракурсов' },
  covered: { color: '#16887e', label: 'Достаточно ракурсов' },
};
export const pct = (n) => (Number.isFinite(n) ? Math.round(100 * n) + '%' : 'нет оценки');
export function tone(p) {
  if (p.evidence_state === 'unseen' || p.independent_views === 0) return 'unseen';
  if (tones[p.state]) return p.state;
  if (!Number.isFinite(p.p_need)) return 'unseen';
  return p.p_need >= 0.7 ? 'needed' : p.p_need >= 0.3 ? 'partial' : 'covered';
}
export function coverageField(c) {
  const field = c?.field;
  return !c?.probability_pending && field?.version === 1 && field.default_state === 'unseen' &&
    field.step_m > 0 && field.bounds?.length === 4 && field.origin?.length === 2 && Array.isArray(field.cells)
    ? field : null;
}
export function fieldCell(field, x, z) {
  const ix = Math.floor((x - field.origin[0]) / field.step_m);
  const iz = Math.floor((z - field.origin[1]) / field.step_m);
  return field.cells.find((c) => c.ix === ix && c.iz === iz);
}
// Plan polygons in metres. Open courtyards are outdoor ground, indoor atriums remain holes.
export const isPavedDetail = (f) => ['warm_paving', 'gray_paving', 'step'].includes(f.kind);
export function groundPolygons(layer, context) {
  if (layer.id !== 'outside') return layer.features.filter((f) => f.kind === 'floor');
  const ground = layer.features.filter((f) => f.kind === 'paving' || f.kind === 'lawn');
  ground.push(...context.filter(isPavedDetail));
  for (const f of layer.features.filter((f) => f.kind === 'building')) {
    for (const outline of f.holes || []) ground.push({ outline, holes: [] });
  }
  return ground;
}
export function polygonPath(f) {
  return [f.outline, ...(f.holes || [])]
    .map((ring) => 'M' + ring.map((p) => p.join(' ')).join('L') + 'Z').join('');
}
export const surfaceStatus = (p) => tone(p) === 'unseen' ? tones.unseen.label : tones[tone(p)].label + ' · ' + pct(p.p_need);
export const namedSurface = (p) =>
  (p.label || 'Участок') + ' · ' + surfaceStatus(p);
export function corners(p) {
  return Array.isArray(p.vertices) &&
    p.vertices.length >= 3 &&
    p.vertices.every((x) => x.length === 3 && x.every(Number.isFinite))
    ? p.vertices
    : null;
}
export function trace(p) {
  if (
    Array.isArray(p.segment) &&
    p.segment.length > 1 &&
    p.segment.every((x) => x.length === 2 && x.every(Number.isFinite))
  )
    return p.segment;
  return corners(p)?.map(([x, , z]) => [x, z]) || [];
}
export function surfaceData(c) {
  return c && !c.probability_pending && Array.isArray(c.surfaces)
    ? c.surfaces.filter((p) => Number.isFinite(p.p_need) && p.p_need >= 0 && p.p_need <= 1)
    : [];
}
export function choices(c) {
  if (!c || c.probability_pending || !Array.isArray(c.recommendations)) return [];
  const cells = new Map((c.cells || []).map((p) => [p.id, p]));
  return c.recommendations
    .filter((p) => p && p.id && [p.x, p.z, p.target_x, p.target_z].every(Number.isFinite))
    .slice(0, 3)
    .map((p) => ({ ...cells.get(p.id), ...p }));
}
