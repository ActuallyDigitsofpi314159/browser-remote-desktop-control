const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, '..', 'remote_client_low_latency.html'), 'utf8');
function source(from, until) { return html.slice(html.indexOf(from), html.indexOf(until)); }

// [2026.12.09.2] a lost frame resent by NACK arrives after the frames that follow it: they
// wait for it, and everything is decoded in order.
function slice(frameNum, {idr = false, ref = 2, frameBits = 12, sliceType = idr ? 7 : 5} = {}) {
  const ue = v => { const b = (v + 1).toString(2); return '0'.repeat(b.length - 1) + b; };
  let bits = ue(0) + ue(sliceType) + ue(0) + frameNum.toString(2).padStart(frameBits, '0') + '1';
  while (bits.length % 8) bits += '0';
  const body = [];
  for (let i = 0; i < bits.length; i += 8) body.push(parseInt(bits.slice(i, i + 8), 2));
  return Uint8Array.from([0, 0, 0, 1, (ref << 5) | (idr ? 5 : 1), ...body, 0x80]);
}

function receiver(rtt) {
  const timers = [];
  const context = vm.createContext({
    asks: 0, hostInfo: {intraRefresh: true}, clock: 0, controlRtt: rtt, hw: null,
    performance: {now: () => context.clock},
    setTimeout: (fn, ms) => timers.push([context.clock + ms, fn]),
    EncodedVideoChunk: function (o) { Object.assign(this, o); },
    trimMap: () => {}
  });
  vm.runInContext(source('var spsFrameBits=0;', 'function hwStart('), context);
  vm.runInContext(source('function hwInSeq(', 'function hwOutput('), context);
  vm.runInContext('function hwAskKey(){asks++;}', context);
  context.spsFrameBits = 12;
  const decoded = [];
  const state = {refNum: null, lost: 0, late: 0, rtp0: null, lastRtp: null, sent: new Map(),
    decoder: {state: 'configured', decode: c => decoded.push(c.data)}};
  context.hw = state;
  const feed = (n, opts = {}) => {
    const data = slice(n, opts);
    data.n = n;
    context.hwFeed(state, {key: !!opts.idr, rtp: n * 1500, data, slice: context.sliceFrameNum(data, 12)});
  };
  const runTimers = () => { for (const [at, fn] of timers.splice(0)) { context.clock = Math.max(context.clock, at); fn(); } };
  return {context, state, decoded: () => decoded.map(d => d.n), feed, runTimers};
}

test('a resent frame that arrives in time is decoded first, then the ones that waited', () => {
  const r = receiver(20);
  r.feed(0, {idr: true}); r.feed(1); r.feed(2);
  r.feed(4); r.feed(5);           // frame 3 is late (resent)
  assert.deepEqual(r.decoded(), [0, 1, 2], 'the frames after the gap wait');
  r.context.clock = 30;
  r.feed(3);                      // it came
  assert.deepEqual(r.decoded(), [0, 1, 2, 3, 4, 5]);
  assert.equal(r.state.lost, 0, 'nothing was lost');
  assert.equal(r.state.late, 0);
  assert.equal(r.state.resent, 1);
  r.runTimers();
  assert.deepEqual(r.decoded(), [0, 1, 2, 3, 4, 5], 'the timer does nothing after');
});

test('a frame that never comes: the waiting ones are decoded when the wait is over', () => {
  const r = receiver(20);
  r.feed(0, {idr: true}); r.feed(1);
  r.feed(3); r.feed(4);           // frame 2 never comes
  assert.deepEqual(r.decoded(), [0, 1]);
  assert.equal(r.context.hwWaitMs(), 60, '1.5 round trips + 30 ms');
  r.runTimers();
  assert.deepEqual(r.decoded(), [0, 1, 3, 4]);
  assert.equal(r.state.lost, 1);
  r.feed(5);
  assert.deepEqual(r.decoded(), [0, 1, 3, 4, 5], 'then on as normal');
  r.context.clock += 1000;
  r.feed(2);                      // far too late now
  assert.equal(r.state.late, 1);
});

test('a keyframe while waiting starts afresh', () => {
  const r = receiver(20);
  r.feed(0, {idr: true}); r.feed(2); r.feed(3);
  r.feed(0, {idr: true});
  assert.deepEqual(r.decoded(), [0, 0]);
  assert.equal(r.state.hold, null);
});

test('the wait stays between 40 and 160 ms', () => {
  assert.equal(receiver(1).context.hwWaitMs(), 40);
  assert.equal(receiver(500).context.hwWaitMs(), 160);
  assert.equal(receiver(null).context.hwWaitMs(), 120, 'no round trip measured yet: 60 ms assumed');
});

// [2026.12.14] resends that keep coming too late: stop waiting (the picture froze, then jumped)
test('when 3 of 4 waits run out, frames are decoded at once for 30 s', () => {
  const r = receiver(20);
  r.feed(0, {idr: true});
  let n = 1;
  for (let i = 0; i < 4; i++) {   // a gap each time, never filled
    n++; r.feed(n); r.runTimers(); n++;
  }
  assert.equal(r.state.pauses, 1);
  const before = r.decoded().length;
  n += 2; r.feed(n);              // another gap: no wait now
  assert.equal(r.decoded().length, before + 1);
  assert.equal(r.state.hold, null);
  r.context.clock += 30001;
  n += 2; r.feed(n);              // 30 s later: waits again
  assert.equal(r.decoded().length, before + 1);
  assert.ok(r.state.hold);
});

test('waits that pay off keep going', () => {
  const r = receiver(20);
  r.feed(0, {idr: true});
  let n = 0;
  for (let i = 0; i < 6; i++) { r.feed(n + 2); r.feed(n + 1); n += 2; }
  assert.equal(r.state.resent, 6);
  assert.ok(!r.state.pauses);
  assert.deepEqual(r.decoded(), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]);
});
