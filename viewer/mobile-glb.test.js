import {strict as assert} from 'node:assert';
import {test} from 'node:test';
import {compactModel} from './mobile-glb.js';

// Two instances of one triangle, with a reflected instance in a translated parent.
// The tests run without WebGL, any private geometry or an external server.
function fixture(edit=()=>{}){
  const doc={
    asset:{version:'2.0'},scene:0,scenes:[{nodes:[0]}],
    buffers:[{byteLength:80}],
    bufferViews:[{buffer:0,byteLength:36},{buffer:0,byteOffset:36,byteLength:36},
                 {buffer:0,byteOffset:72,byteLength:6}],
    accessors:[{bufferView:0,type:'VEC3',componentType:5126,count:3},
               {bufferView:1,type:'VEC3',componentType:5126,count:3},
               {bufferView:2,type:'SCALAR',componentType:5123,count:3}],
    materials:[[1,.5,0,1],[0,0,1,1]].map(baseColorFactor=>({pbrMetallicRoughness:{baseColorFactor}})),
    meshes:[0,1].map(material=>({primitives:[{attributes:{POSITION:0,NORMAL:1},indices:2,material}]})),
    nodes:[{name:'Teaching',children:[1,2],translation:[3,2,1]},{name:'wall',mesh:0},
           {name:'wall2',mesh:1,translation:[4,0,0],scale:[-2,1,1]}]
  };
  const bin=Buffer.alloc(80);
  bin.set(new Uint8Array(new Float32Array([0,0,0,1,0,0,0,1,0, 0,0,1,0,0,1,0,0,1]).buffer));
  bin.set([0,0,1,0,2,0],72);
  edit(doc,bin);
  const json=JSON.stringify(doc),length=Math.ceil(json.length/4)*4;
  const bytes=Buffer.alloc(28+length+bin.length,32);
  [0x46546c67,2,bytes.length,length,0x4e4f534a].forEach((n,i)=>bytes.writeUInt32LE(n,i*4));
  bytes.write(json,20);
  bytes.writeUInt32LE(bin.length,20+length);
  bytes.writeUInt32LE(0x004e4942,24+length);
  bytes.set(bin,28+length);
  return bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.byteLength);
}

test('compact scene batches solids and preserves scale, winding, normals and per-vertex colours',async()=>{
  const root=await compactModel(fixture());
  const children=root.getObjectByName('Teaching').children;
  assert.equal(children.length,1);
  const g=children[0].geometry;
  assert.deepEqual([...g.index.array],[0,1,2,3,5,4]);
  assert.deepEqual([...g.attributes.position.array],[3,2,1,4,2,1,3,3,1, 7,2,1,5,2,1,7,3,1]);
  assert.equal(g.attributes.normal.getZ(3),1);
  assert.equal(g.attributes.color.getZ(3),1);
  assert.equal(g.attributes.color.getY(2),128/255);
  assert.equal(g.attributes.color.normalized,true);
});

test('door, floors and separate study zones remain independently selectable',async()=>{
  const door='obs_court_door_panel_0_instances';
  const root=await compactModel(fixture(d=>{d.nodes[2].name=door;}));
  assert.equal(root.getObjectByName('Teaching').children.length,2);
  assert.ok(root.getObjectByName(door).isMesh);
  const levels=await compactModel(fixture(d=>{d.nodes[1].name='Floor_3';d.nodes[2].name='Floor_4';}));
  assert.deepEqual(levels.children[0].children.map(m=>m.userData.floor),['3','4']);
  const studies=await compactModel(fixture(d=>{d.nodes[0].extras={campusDrafts:{schema:1}};}));
  assert.equal(studies.children[0].userData.campusDrafts.schema,1);
  assert.ok(studies.getObjectByName('wall2').isGroup);
});

test('rejects broken buffers, external resources, non-triangles, cycles and invalid indices',async()=>{
  for(const edit of [
    d=>{d.buffers[0].uri='https://invalid.example/';},
    d=>{d.nodes[0].children.push(0);},
    d=>{d.accessors[0].count=3e8;},
    d=>{d.bufferViews[0].byteOffset=2;},
    d=>{d.meshes[0].primitives[0].mode=1;},
    (d,bin)=>{bin[76]=8;},
    d=>{d.nodes[1].matrix=[1,2];}
  ])await assert.rejects(compactModel(fixture(edit)),{reason:'data'});
  await assert.rejects(compactModel(fixture().slice(0,-8)),{reason:'data'});
  await assert.rejects(compactModel(fixture(d=>{d.materials=Array(1025).fill(d.materials[0]);})),{reason:'limit'});
});
