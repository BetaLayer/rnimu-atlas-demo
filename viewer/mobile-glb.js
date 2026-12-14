// The release format is a static, self-contained Forma GLB. A general scene
// loader expands every repeated wall into Object3D + BufferGeometry clones.
// Instead write transforms directly into one GPU buffer per visible batch.
// No fetches, external resources, animation, JS from the file or persistence.
import * as THREE from 'three';
import {finish} from './finishes.js';

const fail=reason=>{throw Object.assign(Error('Invalid static scene'),{reason});};
const check=ok=>{if(!ok)fail('data');};
const index=n=>Number.isSafeInteger(n) && n>=0;
const budget=(n,max)=>{if(n>max)fail('limit');};
const pause=()=>new Promise(resolve=>setTimeout(resolve,0));
const finite=(a,n)=>Array.isArray(a)&&a.length===n&&a.every(Number.isFinite);
const modes={SCALAR:1,VEC2:2,VEC3:3};
const formats={5121:Uint8Array,5123:Uint16Array,5125:Uint32Array,5126:Float32Array};

function parse(bytes){
  const dv=new DataView(bytes);
  const u32=at=>dv.getUint32(at,true);
  check(bytes.byteLength>=28 && u32(0)===0x46546c67 && u32(4)===2 && u32(8)===bytes.byteLength);
  const length=u32(12), start=28+length;
  budget(length,10*1024*1024);
  check(u32(16)===0x4e4f534a && start<=bytes.byteLength && u32(start-4)===0x004e4942);
  const size=u32(start-8);
  check(size+start===bytes.byteLength);
  const doc=JSON.parse(new TextDecoder().decode(new Uint8Array(bytes,20,length)));
  check(doc.asset?.version==='2.0' && doc.buffers?.length===1 && !doc.buffers[0].uri &&
    index(doc.buffers[0].byteLength) && size>=doc.buffers[0].byteLength &&
    !doc.skins?.length && !doc.animations?.length);
  check([doc.nodes,doc.meshes,doc.accessors,doc.bufferViews,doc.materials].every(Array.isArray));
  budget(doc.nodes.length,40000);budget(doc.materials.length,1024);budget(doc.images?.length||0,8);
  function slice(id,type,offset=0,count){
    const view=doc.bufferViews[id];
    check(index(id) && view?.buffer===0 && !view.byteStride && index(view.byteLength) && index(offset));
    const at=view.byteOffset??0;
    check(index(at) && at+view.byteLength<=size && offset<=view.byteLength);
    const n=count??(view.byteLength-offset);
    check(index(n) && (start+at+offset)%type.BYTES_PER_ELEMENT===0 &&
      n*type.BYTES_PER_ELEMENT<=view.byteLength-offset);
    return new type(bytes,start+at+offset,n);
  }
  const sources=new Map();
  function attribute(id,kind){
    const a=doc.accessors[id];
    check(index(id) && a?.type===kind && index(a.count) && a.count>0 && !a.sparse && !a.normalized);
    check(kind==='SCALAR'?[5121,5123,5125].includes(a.componentType):a.componentType===5126);
    if(!sources.has(id))sources.set(id,slice(a.bufferView,formats[a.componentType],a.byteOffset,a.count*modes[kind]));
    return sources.get(id);
  }
  function geometry(p) {
    check((p.mode??4)===4 && !p.targets && !p.extensions);
    const pos=attribute(p.attributes.POSITION,'VEC3');
    const norm=attribute(p.attributes.NORMAL,'VEC3');
    const uv=p.attributes.TEXCOORD_0==null?null:attribute(p.attributes.TEXCOORD_0,'VEC2');
    const inds=attribute(p.indices,'SCALAR');
    check(pos.length===norm.length && (!uv||uv.length*3===2*pos.length) && inds.length%3===0);
    return {pos,norm,uv,inds};
  }
  return {doc,slice,geometry};
}

function matrix(node){
  if(node.matrix){
    check(finite(node.matrix,16));
    return new THREE.Matrix4().fromArray(node.matrix);
  }
  const t=node.translation||[0,0,0],q=node.rotation||[0,0,0,1],s=node.scale||[1,1,1];
  check(finite(t,3)&&finite(q,4)&&finite(s,3));
  return new THREE.Matrix4().compose(new THREE.Vector3(...t),new THREE.Quaternion(...q),new THREE.Vector3(...s));
}

// Read dimensions before decoding to keep the large gallery JPEG within
// the mobile GPU's texture limit. Reject invalid or oversized images early.
function dimensions(data){
  const dv=new DataView(data.buffer,data.byteOffset,data.byteLength);
  if(dv.getUint32(0)===0x89504e47)return [dv.getUint32(16),dv.getUint32(20)];
  check(dv.getUint16(0)===0xffd8);
  for(let i=2;i+8<data.length;){
    check(data[i]===255);
    if(data[i+1]===255){i++;continue;}
    const marker=data[i+1],n=dv.getUint16(i+2);
    if([192,193,194].includes(marker))return [dv.getUint16(i+7),dv.getUint16(i+5)];
    check(n>=2 && marker!==218);i+=n+2;
  }
  fail('data');
}

async function texture(asset,id,maxSize){
  const entry=asset.doc.textures?.[id],image=asset.doc.images?.[entry?.source];
  check(image && !image.uri && ['image/jpeg','image/png'].includes(image.mimeType));
  const data=asset.slice(image.bufferView,Uint8Array);
  const [w,h]=dimensions(data);
  check(w*h>0);
  budget(w*h,10000000);budget(Math.max(w,h),8192);
  const factor=Math.min(1,maxSize/Math.max(w,h));
  const width=Math.max(1,Math.round(w*factor)),height=Math.max(1,Math.round(h*factor));
  const blob=new Blob([data],{type:image.mimeType});
  let bitmap;
  try{
    bitmap=await createImageBitmap(blob,{resizeWidth:width,resizeHeight:height,
      resizeQuality:'medium',colorSpaceConversion:'none',premultiplyAlpha:'none'});
    if(bitmap.width!==width||bitmap.height!==height){bitmap.close();bitmap=null;}
  }catch{/* WebViews without ImageBitmap resizing use a small canvas. */}
  if(!bitmap){
    const url=URL.createObjectURL(blob);
    try{
      const img=new Image();
      img.src=url;await img.decode();
      bitmap=document.createElement('canvas');
      bitmap.width=width;bitmap.height=height;
      bitmap.getContext('2d').drawImage(img,0,0,width,height);
    }finally{URL.revokeObjectURL(url);}
  }
  const tex=new THREE.Texture(bitmap);
  const s=asset.doc.samplers?.[entry.sampler];
  if(s?.wrapS===10497)tex.wrapS=THREE.RepeatWrapping;
  if(s?.wrapT===10497)tex.wrapT=THREE.RepeatWrapping;
  tex.flipY=false;tex.colorSpace=THREE.SRGBColorSpace;
  tex.needsUpdate=true;
  tex.addEventListener('dispose',()=>bitmap.close?.());
  return tex;
}

function styleOf(material){
  const name=material.name;
  if(name==='calcite'||name==='smooth_stone'||name==='int_light'||name==='int_window' ||
     material.alphaMode==='BLEND'||material.emissiveFactor||material.pbrMetallicRoughness.baseColorTexture)
    return name;
  return 'solid';
}

function materialFor(style,src,tex){
  const pbr=src.pbrMetallicRoughness;
  const params={vertexColors:true,side:src.doubleSided?THREE.DoubleSide:THREE.FrontSide};
  if(tex)params.map=tex;
  if(src.alphaMode==='BLEND'){
    params.transparent=true;
    params.depthWrite=false;
    params.opacity=pbr.baseColorFactor?.[3]??1;
  }
  const unlit=src.extensions?.KHR_materials_unlit;
  const m=unlit?new THREE.MeshBasicMaterial(params):new THREE.MeshLambertMaterial(params);
  m.name=style;
  m.forceSinglePass=true;
  if(style==='calcite')finish(m,'wall');
  if(style==='smooth_stone')finish(m,'slab');
  if(!unlit){
    if(style==='int_window'){m.emissive.set(0xc5e3fc);m.emissiveIntensity=.45;}
    if(style==='int_light'){m.emissive.set(0xfffbe0);m.emissiveIntensity=1.2;}
    if(src.emissiveFactor){
      m.emissive.fromArray(src.emissiveFactor);
      m.emissiveIntensity=src.extensions?.KHR_materials_emissive_strength?.emissiveStrength??1;
    }
  }
  return m;
}

function compile(group,material){
  const positions=new Float32Array(group.vertices*3),normals=new Int8Array(group.vertices*3);
  const rgb=new Uint8Array(group.vertices*3);
  const uv=group.uv?new Float32Array(group.vertices*2):null;
  const indices=group.vertices>65535?new Uint32Array(group.indices):new Uint16Array(group.indices);
  const normalMatrix=new THREE.Matrix3(),point=new THREE.Vector3(),normal=new THREE.Vector3();
  let base=0,out=0;
  for(const item of group.pieces){
    const {geo,matrix:world,color}=item;
    normalMatrix.getNormalMatrix(world);
    const mirrored=world.determinant()<0;
    const count=geo.pos.length/3,offset=base*3;
    const r=Math.round(color[0]*255),g=Math.round(color[1]*255),b=Math.round(color[2]*255);
    for(let i=0;i<geo.pos.length;i+=3){
      const o=offset+i;
      point.fromArray(geo.pos,i).applyMatrix4(world).toArray(positions,o);
      normal.fromArray(geo.norm,i).applyNormalMatrix(normalMatrix);
      normals[o]=Math.round(127*normal.x);normals[o+1]=Math.round(127*normal.y);normals[o+2]=Math.round(127*normal.z);
      rgb[o]=r;rgb[o+1]=g;rgb[o+2]=b;
    }
    if(uv)uv.set(geo.uv,base*2);
    for(let i=0;i<geo.inds.length;i+=3){
      const a=geo.inds[i],b=geo.inds[i+1],c=geo.inds[i+2];
      check(a<count && b<count && c<count);
      indices[out++]=base+a;indices[out++]=base+(mirrored?c:b);indices[out++]=base+(mirrored?b:c);
    }
    base+=count;
  }
  const geometry=new THREE.BufferGeometry();
  geometry.setAttribute('position',new THREE.BufferAttribute(positions,3));
  geometry.setAttribute('normal',new THREE.BufferAttribute(normals,3,true));
  geometry.setAttribute('color',new THREE.BufferAttribute(rgb,3,true));
  if(uv)geometry.setAttribute('uv',new THREE.BufferAttribute(uv,2));
  geometry.setIndex(new THREE.BufferAttribute(indices,1));
  geometry.computeBoundingBox();geometry.computeBoundingSphere();
  check(Number.isFinite(geometry.boundingSphere.radius));
  const mesh=new THREE.Mesh(geometry,material);
  mesh.name=group.name;
  mesh.userData.range=group.range;
  mesh.userData.floor=group.floor;
  mesh.userData.minY=geometry.boundingBox.min.y;
  return mesh;
}

// Preserve the five named portal parts and two study subtrees needed for
// hit testing and the opening door. Hide distant trim only at overview scale.
const portalParts=new Set(['obs_court_door_panel_0_instances','obs_court_entry_pad',
  'obs_court_second_step','obs_court_spandrel','obs_court_plinth_left']);
const detailRanges=new Map([['Library_DNA',95],['SE_Inscription',115],['Window_guards',95],
  ['Hall_Consilium',100],['lib_skylight',160]]);
function groupAt(root,node){
  const next=new THREE.Group();
  next.name=node.name||'';
  if(node.extras?.campusDrafts)next.userData.campusDrafts=node.extras.campusDrafts;
  root.add(next);return next;
}

export async function compactModel(bytes,maxSize=2048){
  const asset=parse(bytes),{doc}=asset;
  const root=new THREE.Group();
  const scene=doc.scenes?.[doc.scene??0];
  const seen=new Set(),groups=new Map(),templates=new Map(),maps=new Map();
  let vertices=0,indices=0,stamp=performance.now();
  function visit(id,parent,transform,range,floor,depth){
    const node=doc.nodes[id];
    check(index(id)&&node&&!seen.has(id)&&depth<40&&!node.skin&&!node.extensions);
    seen.add(id);
    const world=transform.clone().multiply(matrix(node));
    const name=String(node.name||'');
    // Keep categories separate, even when they happen to have the same finish.
    const wrap=depth===0 || node.extras?.campusDrafts || parent.userData.campusDrafts ||
      name==='partitions' || name==='room_landing';
    const target=wrap?groupAt(parent,node):parent;
    range=detailRanges.get(name)??range;
    if(/^Floor_[1-4]$/.test(name))floor=name.slice(-1);
    if(node.mesh!=null){
      const shape=doc.meshes[node.mesh];
      check(shape && index(node.mesh) && Array.isArray(shape.primitives));
      for(const prim of shape.primitives){
        if(!templates.has(prim))templates.set(prim,asset.geometry(prim));
        const geo=templates.get(prim),source=doc.materials[prim.material],pbr=source?.pbrMetallicRoughness;
        check(index(prim.material) && pbr);
        const color=pbr.baseColorFactor??[1,1,1,1];
        check(finite(color,4)&&color.every(n=>n>=0&&n<=1));
        const style=styleOf(source),tex=pbr.baseColorTexture?.index;
        const key=[target.id,floor,range,style==='solid'?style:prim.material,!!geo.uv,!!source.doubleSided,
          portalParts.has(name)?name:''].join('|');
        if(!groups.has(key))groups.set(key,{name,target,style,source,tex,range,floor,
          uv:!!geo.uv,pieces:[],vertices:0,indices:0});
        const group=groups.get(key);
        group.pieces.push({geo,matrix:world,color});
        group.vertices+=geo.pos.length/3;group.indices+=geo.inds.length;
        vertices+=geo.pos.length/3;indices+=geo.inds.length;
        budget(vertices,1400000);budget(indices,3000000);budget(groups.size,1800);
      }
    }
    for(const child of node.children||[])visit(child,target,world,range,floor,depth+1);
  }
  check(Array.isArray(scene?.nodes));
  for(const id of scene.nodes){
    visit(id,root,new THREE.Matrix4(),0,'',0);
    if(performance.now()-stamp>10){await pause();stamp=performance.now();}
  }
  check(groups.size>0);
  for(const group of groups.values()){
    const {tex}=group;
    if(tex!=null){
      check(index(tex)&&group.uv);
      if(!maps.has(tex))maps.set(tex,await texture(asset,tex,Math.min(maxSize,2048)));
    }
    group.target.add(compile(group,materialFor(group.style,group.source,maps.get(tex))));
    group.pieces.length=0;
    if(performance.now()-stamp>10){await pause();stamp=performance.now();}
  }
  root.updateMatrixWorld(true);
  return root;
}
