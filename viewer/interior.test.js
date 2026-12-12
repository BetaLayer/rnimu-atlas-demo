import assert from 'node:assert/strict';
import test from 'node:test';
import {Vector3} from 'three';
import {doorwayPath} from './interior.js';

test('walking through a shared threshold stays inside the passage in both directions',()=>{
  const north={eye:new Vector3(91.16,12.6,48.91),target:new Vector3(86,12.4,48.72),fov:74};
  const south={eye:new Vector3(91.22,12.62,53.35),target:new Vector3(85.3,12.1,53.6),fov:65};
  const portal=[91.16,12.615,51.12];
  const snapshot=JSON.stringify([north,south,portal]);
  for(const [a,b] of [[north,south],[south,north]]){
    const pose=doorwayPath(a,b,portal);
    const sign=Math.sign(b.eye.z-a.eye.z);
    let last=a.eye;
    for(let i=0;i<=200;i++){
      const {eye,target}=pose(i/200);
      assert(Math.abs(eye.x-portal[0])<.08);
      assert(Math.abs(eye.y-portal[1])<.025);
      assert((eye.z-last.z)*sign>=-1e-8);
      assert(eye.distanceTo(last)<.05);
      assert(eye.distanceTo(target)>4);
      if(Math.abs(eye.z-portal[2])<.29)assert((target.z-eye.z)*sign>4);
      last=eye;
    }
    assert(last.distanceTo(b.eye)<1e-6);
    assert(pose(1).target.distanceTo(b.target)<1e-6);
    assert.equal(JSON.stringify([north,south,portal]),snapshot);
  }
});
