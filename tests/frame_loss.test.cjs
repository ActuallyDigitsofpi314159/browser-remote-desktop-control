const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, '..', 'remote_client_low_latency.html'), 'utf8');
function source(from, until) { return html.slice(html.indexOf(from), html.indexOf(until)); }

// A slice NAL (Annex B): first_mb 0, slice_type, pps 0, then frame_num in frameBits bits.
function slice(frameNum, {idr = false, ref = 2, frameBits = 12, sliceType = idr ? 7 : 5} = {}) {
  const ue = v => { const b = (v + 1).toString(2); return '0'.repeat(b.length - 1) + b; };
  let bits = ue(0) + ue(sliceType) + ue(0) + frameNum.toString(2).padStart(frameBits, '0') + '1';
  while (bits.length % 8) bits += '0';
  const body = [];
  for (let i = 0; i < bits.length; i += 8) body.push(parseInt(bits.slice(i, i + 8), 2));
  return Uint8Array.from([0, 0, 0, 1, (ref << 5) | (idr ? 5 : 1), ...body, 0x80]);
}

function receiver(intraRefresh) {
  const context = vm.createContext({asks: 0, hostInfo: {intraRefresh}, clock: 0, performance: {now: () => context.clock}});
  vm.runInContext(source('var spsFrameBits=0;', 'function hwStart('), context);
  vm.runInContext('function hwAskKey(){asks++;}', context);
  context.spsFrameBits = 12;
  return context;
}

test('frame_num is read from a slice header', () => {
  const context = receiver(false);
  assert.deepEqual({...context.sliceFrameNum(slice(37), 12)}, {num: 37, ref: 2, idr: false});
  assert.deepEqual({...context.sliceFrameNum(slice(0, {idr: true}), 12)}, {num: 0, ref: 2, idr: true});
});

test('a missing frame asks for a keyframe once the GPU decoder is on its own', () => {
  const context = receiver(false), state = {refNum: null, lost: 0};
  for (const n of [0, 1, 2, 3]) context.hwFrameCheck(state, slice(n, {idr: n === 0}));
  assert.equal(state.lost, 0, 'no false alarms');
  context.hwFrameCheck(state, slice(5));  // frame 4 never arrived
  assert.equal(state.lost, 1);
  assert.equal(context.asks, 1);
  context.hwFrameCheck(state, slice(6));
  assert.equal(state.lost, 1, 'back in step');
});

test('non-reference pictures do not move frame_num on', () => {
  const context = receiver(false), state = {refNum: null, lost: 0};
  context.hwFrameCheck(state, slice(0, {idr: true}));
  context.hwFrameCheck(state, slice(1, {ref: 0}));
  context.hwFrameCheck(state, slice(1));
  context.hwFrameCheck(state, slice(2));
  assert.equal(state.lost, 0);
});

test('with NVENC intra-refresh a lost frame still asks for a keyframe (it smeared until the sweep)', () => {
  const context = receiver(true), state = {refNum: null, lost: 0};
  context.hwFrameCheck(state, slice(0, {idr: true}));
  context.clock = 5000;
  context.hwFrameCheck(state, slice(3));
  assert.equal(state.lost, 1);
  assert.equal(context.asks, 1);
  assert.equal(state.broken, true);
  assert.equal(state.holdUntil, 6200, 'the last good picture is held for 1.2 s at most');
});

test('frames lost all the time: it stops holding the picture (only asks)', () => {
  const context = receiver(true), state = {refNum: null, lost: 0};
  for (let k = 0; k < 6; k++) {
    context.clock = 1000 + k * 1500;
    context.hwLost(state);
  }
  assert.equal(state.holds.length, 4, 'four holds in 10 s, then no more');
  assert.equal(state.holdUntil, 1000 + 3 * 1500 + 1200);
  assert.equal(context.asks, 6);
  context.clock = 30000;
  context.hwLost(state);
  assert.equal(state.holdUntil, 31200, 'holds again once it has calmed down');
});

test('frame_num wraps at its maximum', () => {
  const context = receiver(false), state = {refNum: 4095, lost: 0};
  context.hwFrameCheck(state, slice(0));
  assert.equal(state.lost, 0);
});

test('a relay among the ICE servers is waited for, plain STUN is not', () => {
  const context = vm.createContext({});
  vm.runInContext(source('function hasRelayServers(', 'function waitForIceGatheringComplete('), context);
  assert.equal(context.hasRelayServers([{urls: 'stun:stun.cloudflare.com:3478'}]), false);
  assert.equal(context.hasRelayServers([{urls: ['stun:a:3478', 'turn:b:3478?transport=udp']}]), true);
  assert.equal(context.hasRelayServers([{url: 'turns:c:443'}]), true);
  assert.equal(context.hasRelayServers(null), false);
});
