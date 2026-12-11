import * as THREE from 'three';

const boxOf = mesh => new THREE.Box3().setFromObject(mesh, true);
const v = (x,y,z) => new THREE.Vector3(x,y,z);

// Derive the passage from registered features of the supplied GLB. Older
// buildings without this entrance still support sections and all four plans.
export function inspectPortal(root) {
  const part = tag => root.getObjectByName('obs_court_'+tag);
  const door = part('door_panel_0_instances');
  const pad = part('entry_pad'), last = part('second_step');
  const facade = part('spandrel'), base = part('plinth_left');
  if (![door,pad,last,facade,base].every(p=>p?.isMesh)) return null;
  const panel = boxOf(door), landing = boxOf(pad), upper = boxOf(facade);
  const size = panel.getSize(v()), mid = panel.getCenter(v());
  if (size.z < 5 || size.z > 10 || size.x > .25 || size.y < 1.95) return null;
  const width = (size.z+.08)/6;
  const line = mid.z-width/2;
  const z = line-width/2+.04;
  // Split out the leaf just to one side of the centre post. All six panels
  // are originally in one mesh. No material or texture is fetched externally.
  const g = door.geometry.index ? door.geometry.toNonIndexed() : door.geometry.clone();
  g.applyMatrix4(door.matrixWorld);
  const p = g.attributes.position;
  const open = [], fixed = [];
  for(let i=0;i<p.count;i+=3) {
    const cz = (p.getZ(i)+p.getZ(i+1)+p.getZ(i+2))/3;
    (Math.abs(cz-line) < width/2 ? open : fixed).push(i,i+1,i+2);
  }
  if(open.length < 6 || !fixed.length) { g.dispose(); return null; }
  const moving = g.clone();
  g.setIndex(fixed);
  moving.setIndex(open);
  const hinge = v(mid.x,0,z);
  moving.translate(-hinge.x,0,-hinge.z);
  moving.computeBoundingSphere();
  const leaf = new THREE.Mesh(moving,door.material);
  leaf.position.copy(hinge);
  leaf.name='PortalDoor';
  leaf.userData.movable=true;
  const rest = new THREE.Mesh(g,door.material);
  rest.name='PortalFixed';
  door.removeFromParent();
  // Reuse the same parent category so clipping behaves like the rest of the facade.
  root.add(leaf,rest);
  const lower=boxOf(base), tread=boxOf(last);
  return {leaf, panel, pad:landing, last:tread, upper, lower, line,
    face:mid.x, native:!!root.getObjectByName('room_landing')};
}

export function linkPortal(portal, section) {
  if(!portal) return;
  const {pad,upper,panel,lower} = portal;
  const ground = section.floors.get('1'), second = section.floors.get('2');
  const atDoor = layer => {
    const pos = layer.floor.geometry.attributes.position;
    const zs = upper.getCenter(v()).z;
    const edge = [];
    // The local slab edge at the centre of the passage, not a hardcoded door pose.
    const idx=layer.floor.geometry.index;
    const y=layer.y;
    for(let i=0; i<idx.count;i+=3) {
      for(let j=0;j<3;j++){
        const a=idx.getX(i+j),b=idx.getX(i+(j+1)%3);
        if(Math.abs(pos.getY(a)-y)>.01 || Math.abs(pos.getY(b)-y)>.01)continue;
        const za=pos.getZ(a),zb=pos.getZ(b);
        if((za>zs)===(zb>zs))continue;
        const x=THREE.MathUtils.lerp(pos.getX(a),pos.getX(b),(zs-za)/(zb-za));
        if(x<portal.face && x>=portal.face-3) edge.push(x);
      }
    }
    return Math.max(...edge);
  };
  const x = atDoor(ground), x2=atDoor(second);
  if(!Number.isFinite(x)||!Number.isFinite(x2)) return;
  // The simplified plan has the old continuous parapet. Mask only its return
  // at this observed opening. The real window mullions stay in the model.
  for(const [slab,r] of [[ground,x],[second,x2]]) {
    const mat = slab.rim.material.clone();
    mat.clippingPlanes = [section.plane];
    mat.customProgramCacheKey = ()=>'portal-rim';
    mat.onBeforeCompile=shader=>{
      shader.uniforms.opening = {value:new THREE.Vector4(r-1.005,portal.face,upper.min.z,upper.max.z)};
      shader.vertexShader='varying vec2 worldXZ;\n'+shader.vertexShader.replace(
        '#include <begin_vertex>','#include <begin_vertex>\nworldXZ=position.xz;');
      shader.fragmentShader='varying vec2 worldXZ; uniform vec4 opening;\n'+shader.fragmentShader.replace(
        '#include <clipping_planes_fragment>','#include <clipping_planes_fragment>\n'+
        'if(worldXZ.x>opening.x && worldXZ.x<opening.y && worldXZ.y>opening.z && worldXZ.y<opening.w)discard;');
    };
    slab.rim.material=mat;
  }
  if (portal.native) return;
  const mat = new THREE.MeshStandardMaterial({color:'#babbb5',roughness:.94});
  const add=(a,b,c,d,e,f)=>{
    if(d-a<.001||e-b<.001||f-c<.001)return;
    const mesh=new THREE.Mesh(new THREE.BoxGeometry(d-a,e-b,f-c),mat);
    mesh.name='PortalLanding';
    mesh.position.set((a+d)/2,(b+e)/2,(c+f)/2);
    section.root.add(section.clip(mesh));
  };
  add(x,pad.min.y,upper.min.z,pad.min.x,ground.y,upper.max.z);
  add(pad.min.x,pad.min.y,upper.min.z,lower.min.x,ground.y,pad.min.z);
  add(pad.min.x,pad.min.y,pad.max.z,lower.min.x,ground.y,upper.max.z);
  add(pad.min.x,pad.max.y,panel.min.z,pad.min.x+(panel.min.x-pad.min.x)/2,(pad.max.y+ground.y)/2,panel.max.z);
  for(const [a,b] of [[upper.min.z-.14,upper.min.z+.01],[upper.max.z-.01,upper.max.z+.14]]){
    add(x,pad.min.y,a,lower.max.x-.08,ground.y+4,b);
    add(x2,ground.y+4,a,lower.max.x-.08,second.y+4,b);
  }
  add(x2,upper.max.y,upper.min.z,panel.min.x,second.y,upper.max.z);
}

export function walkView(portal, progress) {
  const {face,last,pad,line,leaf} = portal;
  // The eye rises on the two outside treads and again at the interior return.
  const smooth = THREE.MathUtils.smoothstep;
  const x = THREE.MathUtils.lerp(last.max.x+5.25, face-8.5,progress);
  const y = 1.60 + pad.max.y*smooth(last.max.x-x,-.20,last.max.x-pad.max.x+.25)
    + (1-pad.max.y)*smooth(face-x,.12,face-pad.min.x+.2);
  leaf.rotation.y = -1.49 * smooth(face-x,-3,-.24) * (1-smooth(face-x,1.9,4.7));
  return {eye:v(x,y,line), target:v(x-6,y+.02,line),fov:67};
}
