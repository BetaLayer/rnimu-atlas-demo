import * as THREE from 'three';
import {evidenceColors, planTrace} from './map-evidence.js';

export function gridUniforms() {
  return {
    evidenceGrid: {value:null}, evidenceOrigin: {value:new THREE.Vector2()},
    evidenceSize: {value:new THREE.Vector2(1,1)}, evidenceEnabled: {value:0},
    evidencePartial: {value:new THREE.Color(evidenceColors.partial)},
    evidenceCovered: {value:new THREE.Color(evidenceColors.covered)},
  };
}
export function updateGrid(uniforms, evidence) {
  uniforms.evidenceGrid.value?.dispose();
  uniforms.evidenceGrid.value = null;
  if (!evidence?.cells.length) return;
  const {nx,nz,origin,step,cells} = evidence;
  const bytes = new Uint8Array(nx*nz);
  for (const c of cells) bytes[c.iz*nx+c.ix] = c.state==='covered'?255:128;
  const texture = new THREE.DataTexture(bytes,nx,nz,THREE.RedFormat);
  texture.minFilter = texture.magFilter = THREE.NearestFilter;
  texture.generateMipmaps = false;
  texture.unpackAlignment = 1;
  texture.needsUpdate = true;
  uniforms.evidenceGrid.value=texture;
  uniforms.evidenceOrigin.value.set(...origin);
  uniforms.evidenceSize.value.set(nx*step,nz*step);
}

// Attach to the existing physical floor material, keeping lighting, holes and depth testing.
// In the exterior architectural mesh the same treatment applies only to low horizontal paving.
export function surveyFloor(material, uniforms, exteriorArchitecture=false) {
  const decorate = material.onBeforeCompile.bind(material);
  material.customProgramCacheKey=()=> 'survey-ground-' + (exteriorArchitecture?'exterior':'floor');
  material.onBeforeCompile=shader=>{
    decorate(shader);
    Object.assign(shader.uniforms,uniforms);
    shader.vertexShader='varying vec3 surveyPoint; varying float surveyHorizontal;\n'+shader.vertexShader.replace(
      '#include <begin_vertex>','#include <begin_vertex>\n surveyPoint=position; surveyHorizontal=abs(normal.y);');
    const declarations='varying vec3 surveyPoint; varying float surveyHorizontal; uniform sampler2D evidenceGrid; uniform vec2 evidenceOrigin,evidenceSize; uniform float evidenceEnabled; uniform vec3 evidencePartial,evidenceCovered;\n';
    const visible=exteriorArchitecture?' && surveyPoint.y>=-.15 && surveyPoint.y<=.75':'';
    // Place the overlay after the baseline colour and diagonal hatching.
    shader.fragmentShader=declarations+shader.fragmentShader.replace('#include <alphamap_fragment>',`
      if (evidenceEnabled>.5 && surveyHorizontal>.8 ${visible}) {
        vec2 uv=(surveyPoint.xz-evidenceOrigin)/evidenceSize;
        if(all(greaterThanEqual(uv,vec2(0.))) && all(lessThan(uv,vec2(1.)))) {
          float state=texture2D(evidenceGrid,uv).r;
          if(state>.25) diffuseColor.rgb=state>.75 ? evidenceCovered : evidencePartial;
        }
      }
      #include <alphamap_fragment>`);
  };
  return material;
}

function addFan(groups, key, vertices) {
  if (!groups.has(key)) groups.set(key, []);
  const points = groups.get(key);
  for (let i=1;i<vertices.length-1;i++) points.push(...vertices[0],...vertices[i],...vertices[i+1]);
}

export function evidencePatches(parent, regions, top) {
  // Batch by state and culling mode even when thousands of observations are present.
  const world=new Map(), plan=new Map();
  for (const surface of regions) {
    addFan(world,surface.state+(surface.one_sided?' front':''),surface.displayVertices||surface.vertices);
    const coords=planTrace(surface);
    if (coords) addFan(plan,surface.state,coords.map(([x,z])=>[x,top,z]));
  }
  const combined=new THREE.Group();
  const make=(chunks,represent)=>{
    const group=new THREE.Group();group.name=represent;combined.add(group);
    for(const [key,values] of chunks) {
      const [state,front]=key.split(' ');
      const geom=new THREE.BufferGeometry();
      geom.setAttribute('position',new THREE.Float32BufferAttribute(values,3));
      const mesh=new THREE.Mesh(geom,new THREE.MeshBasicMaterial({color:evidenceColors[state],
        side:front?THREE.FrontSide:THREE.DoubleSide,depthTest:true,depthWrite:false,
        polygonOffset:true,polygonOffsetFactor:-3,polygonOffsetUnits:-3}));
      mesh.renderOrder=3;group.add(mesh);
    }
  };
  make(world,'surface');make(plan,'plan');
  parent.add(combined);return combined;
}
export function removePatches(group) {
  if (!group) return;
  group.removeFromParent();
  group.traverse(obj=>{obj.geometry?.dispose();obj.material?.dispose();});
}
