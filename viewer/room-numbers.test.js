import {strict as assert} from 'node:assert';
import {test} from 'node:test';
import {rankRooms,labelBudget} from './room-numbers.js';

test('zoom retains named halls, adds detail progressively and eventually permits all rooms',()=>{
  const counts=[.75,1,2,3.5,5,7,9,12,15,17,30].map(s=>labelBudget(257,4,s));
  assert.ok(counts[0]>=4 && counts[1]<=10);
  assert.ok(counts[3]>=24 && counts[3]<=34);
  assert.ok(counts[5]<85 && counts[6]<125);
  assert.deepEqual(counts.slice(-2),[257,257]);
  assert.ok(counts.slice(1,-1).every((n,i)=>n>counts[i]));
  assert.equal(labelBudget(0,0,1),0);
  assert.equal(labelBudget(4,4,.1),4);
});

test('progressive order spreads landmarks across a wing while preserving the original room indices',()=>{
  const rooms=Array.from({length:101},(_,i)=>[i*4,0,String(1000+i),i%2?'overview':'detail']);
  const first=rankRooms(rooms);
  assert.equal(first,rankRooms(rooms));
  // The neighbouring overview rooms at 99 and 49 outrank 100 and 50.
  assert.deepEqual(first.ranked.slice(0,3).map(r=>r.index),[0,99,49]);
  assert.equal(new Set(first.ranked.map(r=>r.index)).size,rooms.length);
  assert.equal(rooms[1][2],'1001');
  const named=rankRooms([...rooms,[200,20,'А2','named'],[206,20,'А2','named'],[290,25,'А2','named']]);
  assert.equal(named.named,3);
  assert.equal(named.ranked[0].mate.index,102);
  assert.equal(named.ranked[2].mate,undefined);
  assert.ok(named.ranked.slice(0,3).every(r=>r.named));
});
