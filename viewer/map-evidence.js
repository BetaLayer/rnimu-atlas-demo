// The signed-in coverage API reports surveyed plan cells and physical surface polygons separately.
export const evidenceColors = {partial:'#e6b447', covered:'#49a98d'};

function point(value, dims) {
  return Array.isArray(value) && value.length === dims && value.every(Number.isFinite);
}
function observed(item) {
  return item && item.independent_views > 0 && Object.hasOwn(evidenceColors, item.state);
}
export function readEvidence(snapshot, level) {
  const f = snapshot?.field;
  if (!snapshot || String(snapshot.level) !== level || snapshot.probability_pending ||
      f?.version !== 1 || f.default_state !== 'unseen' || !point(f.bounds,4) ||
      !point(f.origin,2) || !Number.isFinite(f.step_m) || f.step_m <= 0 ||
      !Array.isArray(f.cells) || !Array.isArray(snapshot.surfaces)) return null;
  const nx = Math.ceil((f.bounds[2]-f.origin[0])/f.step_m);
  const nz = Math.ceil((f.bounds[3]-f.origin[1])/f.step_m);
  if (nx<1 || nz<1 || nx>4096 || nz>4096 || nx*nz>2e6) return null;
  const cells = f.cells.filter(c=>observed(c) && Number.isInteger(c.ix) && c.ix>=0 && c.ix<nx &&
    Number.isInteger(c.iz) && c.iz>=0 && c.iz<nz);
  const walls = snapshot.surfaces.filter(s=>observed(s) && Array.isArray(s.vertices) &&
    s.vertices.length>=3 && s.vertices.every(v=>point(v,3)));
  return {nx,nz,origin:f.origin,step:f.step_m,cells,walls};
}

// A vertical wall is edge-on in plan. Show a narrow strip on the observed side.
export function planTrace(surface) {
  const vertices = surface.vertices;
  const projection = vertices.map(([x,,z])=>[x,z]);
  let twiceArea = 0;
  for (let i=0;i<projection.length;i++) {
    const [x,z] = projection[i], [u,v] = projection[(i+1)%projection.length];
    twiceArea += x*v - u*z;
  }
  if (Math.abs(twiceArea) > .06) return projection;
  const segment = surface.segment;
  if (!Array.isArray(segment) || segment.length<2 || !segment.every(p=>point(p,2))) return null;
  const [a,b] = segment, dx=b[0]-a[0], dz=b[1]-a[1], length=Math.hypot(dx,dz);
  if (length<.02) return null;
  const normal=[-dz/length,dx/length];
  let lo=-.16, hi=.16;
  if (surface.one_sided) {
    const first=vertices[0], second=vertices[1], third=vertices[2];
    const u=second.map((n,i)=>n-first[i]), v=third.map((n,i)=>n-first[i]);
    const nx=u[1]*v[2]-u[2]*v[1], nz=u[0]*v[1]-u[1]*v[0];
    lo=0; hi=normal[0]*nx+normal[1]*nz>=0 ? .34 : -.34;
  }
  const offset=(p,t)=>[p[0]+normal[0]*t,p[1]+normal[1]*t];
  return [offset(a,lo),offset(b,lo),offset(b,hi),offset(a,hi)];
}
