// Neutral scale cues for the eye-level preview. These procedural materials
// do not create new survey geometry, appear in coverage, or affect the GLB.
import * as THREE from 'three';

export function finish(material,usage) {
  material.customProgramCacheKey=()=> 'campus-preview-'+usage;
  material.onBeforeCompile=shader=>{
    shader.vertexShader='varying vec3 modelPoint;\n'+shader.vertexShader.replace(
      '#include <begin_vertex>','#include <begin_vertex>\n modelPoint=(modelMatrix*vec4(position,1.0)).xyz;');
    const wall=`{
      float h=mod(modelPoint.y-1.0+.0001,5.);
      float base=1.0-smoothstep(.103,.118,h);
      float contact=.18*exp(-h*4.)+.24*exp(-abs(4.-h)*2.8);
      vec3 plaster=mix(diffuseColor.rgb,vec3(.21,.24,.21),base)*(1.-contact);
      diffuseColor.rgb=mix(diffuseColor.rgb,plaster,nearAmount);
    }`;
    const floor=`{
      vec2 st=modelPoint.xz/TILE_SIZE;
      vec2 sm=max(fwidth(st),vec2(.0001));
      vec2 joints=1.-smoothstep(vec2(.002),vec2(.003)+sm,abs(fract(st-.5)-.5));
      float joint=max(joints.x,joints.y);
      float grain=fract(sin(dot(floor(st),vec2(12.9898,78.233)))*43758.5453);
      float value=1.+(grain-.5)*.045-joint*.16;
      CEILING_PANELS
      diffuseColor.rgb *= mix(1.,value,nearAmount);
    }`;
    const ceiling=`if(abs(mod(modelPoint.y+2.5,5.)-2.5)<.016){
      vec2 uv=abs(fract(st/vec2(4.,5.))-.5);
      float panel=(1.-smoothstep(.081,.095,uv.x))*(1.-smoothstep(.067,.080,uv.y));
      value+=panel*1.65;
    }`;
    const code=usage==='wall'?wall:floor.replace('TILE_SIZE',usage==='ground'?'1.45':'0.72')
      .replace('CEILING_PANELS',usage==='slab'?ceiling:'');
    shader.fragmentShader='varying vec3 modelPoint;\n'+shader.fragmentShader.replace(
      '#include <color_fragment>','#include <color_fragment>\n'+
      'float nearAmount = 1.0-smoothstep(13.,38.,length(cameraPosition-modelPoint));\n'+code);
  };
  return material;
}

export function lightScene(scene,renderer,compact=false) {
  const hemi=new THREE.HemisphereLight(0xfffbf1,0xc3cbbd,1.84);
  const sun=new THREE.DirectionalLight(0xfff0d5,2.1);
  sun.position.set(-20,230,-100);
  sun.target.position.set(145,0,40);
  sun.castShadow=!compact;
  const size=window.innerWidth<650?1024:2048;
  sun.shadow.mapSize.set(size,size);
  Object.assign(sun.shadow.camera,{left:-238,right:238,top:209,bottom:-209,near:1,far:670});
  sun.shadow.camera.updateProjectionMatrix();
  sun.shadow.normalBias=.09;
  sun.shadow.bias=-.00022;
  const rim=new THREE.DirectionalLight(0xd7e5ff,1.05);
  rim.position.set(1,.7,1);
  scene.add(hemi,sun,sun.target,rim);
  renderer.shadowMap.enabled=!compact;
  renderer.shadowMap.type=THREE.PCFSoftShadowMap;
  renderer.shadowMap.autoUpdate=false;
  renderer.shadowMap.needsUpdate=true;
  const slab=finish(new THREE.MeshLambertMaterial({color:'#d2decf'}),'ground');
  const ground=new THREE.Mesh(new THREE.PlaneGeometry(1500,1400),slab);
  ground.rotation.x=-Math.PI/2;
  ground.position.set(154,-.048,39);
  ground.receiveShadow=true;
  scene.add(ground);
}
