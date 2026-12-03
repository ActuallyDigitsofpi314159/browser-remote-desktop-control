const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, '..', 'remote_client_low_latency.html'), 'utf8');
function source(from, until) { return html.slice(html.indexOf(from), html.indexOf(until)); }

test('receiver requests immediate video and a small separate audio jitter buffer', () => {
  const context = vm.createContext({receiverHint: 'unsupported'});
  vm.runInContext(source('function tuneReceiver(', 'function bitrateBits('), context);
  const video = {track:{kind:'video'}, jitterBufferTarget:null, playoutDelayHint:null};
  const audio = {track:{kind:'audio'}, jitterBufferTarget:null, playoutDelayHint:null};
  context.tuneReceiver(video);
  context.tuneReceiver(audio);
  assert.equal(video.jitterBufferTarget, 0);
  assert.equal(video.playoutDelayHint, 0);
  assert.equal(audio.jitterBufferTarget, 20);
  assert.equal(audio.playoutDelayHint, .02);
  assert.match(context.receiverHint, /target 0 ms/);
  assert.doesNotThrow(() => context.tuneReceiver({track:{kind:'video'}}));
  assert.equal(context.receiverHint, 'unsupported');
});

test('rejected modern buffer hints still allow the legacy hint', () => {
  const context = vm.createContext({receiverHint:'unsupported'});
  vm.runInContext(source('function tuneReceiver(', 'function bitrateBits('), context);
  const receiver = {track:{kind:'video'}, playoutDelayHint:null};
  Object.defineProperty(receiver, 'jitterBufferTarget', {set() {throw new Error('unsupported');}});
  context.tuneReceiver(receiver);
  assert.equal(receiver.playoutDelayHint, 0);
  assert.equal(context.receiverHint, 'legacy 0 ms');
});

function peerContext(onPeer, extra = {}) {
  class Peer {
    constructor(config) { this.config = config; this.kinds = []; onPeer(this); }
    addTransceiver(kind, options) { this.kinds.push([kind, options.direction]); return {receiver:{}}; }
    createDataChannel(label, options) { return {label, options}; }
    createOffer() { return new Promise(()=>{}); }
  }
  const context = vm.createContext(Object.assign({performance,RTCPeerConnection:Peer,URL,Date,Array,
    ui:{invite:{value:'test'},network:{value:'stable'},host:{},secret:{}},
    decodeConnectionLink:()=>({host:'https://example.com',hostname:'example.com',proof:'test',link:'test'}),
    controllerScreen:()=>({width:1280,height:720}),prepareAudio(){},cleanup(){},save(){},put(){},hostCursor(){},
    setTimeout:()=>1,clearTimeout(){},gameMouse:false,soundEnabled:true,pc:null,wantConnection:false,
    connectAttempt:0,iceServers:null,turnAvailable:false,relaySmoothing:null,
    clockSamples:[],hostClockOffset:null,shownFrames:new Map(),hostFrames:new Map(),e2eMeasuredAt:0,
    startFps:()=>60,streamFps:60,fpsBehind:0,fpsHealthy:0,fpsGraceUntil:0,fpsProbe:null,fpsProbeFailed:false,
    wantHardwareDecoder:()=>false,checkDecodeCaps(){},hwDecode:false}, extra));
  vm.runInContext(source('function connect(', 'function scheduleDisconnectedRecovery('), context);
  return context;
}

test('by default the receiver uses the browser decoder with no encoded-frame transform', async () => {
  let peer;
  peerContext(value => { peer = value; }).connect(true);
  await new Promise(setImmediate);
  assert.equal('encodedInsertableStreams' in peer.config, false);
  assert.deepEqual(peer.kinds, [['video', 'recvonly'], ['audio', 'recvonly']]);
  assert.deepEqual(JSON.parse(JSON.stringify(peer.config.iceServers)), [{urls:'stun:stun.cloudflare.com:3478'}]);
});

test('the GPU decoder takes encoded frames only when chosen (or switched to)', async () => {
  let peer;
  const context = peerContext(value => { peer = value; }, {wantHardwareDecoder:() => true});
  context.connect(true);
  await new Promise(setImmediate);
  assert.equal(peer.config.encodedInsertableStreams, true);
  assert.equal(context.hwDecode, true);
});

test('TURN relay logins from the host are used for the peer', async () => {
  let peer, request;
  const relay = [{urls:['stun:stun.cloudflare.com:3478']},{urls:['turn:turn.cloudflare.com:3478?transport=udp'],username:'u',credential:'c'}];
  const fetch = async (url, options) => { request = [url, options]; return Response.json({iceServers:relay, relay:true}); };
  const context = peerContext(value => { peer = value; }, {fetch, AbortController});
  context.connect(true);
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(request[0], 'https://example.com/ice');
  assert.equal(request[1].headers['X-Remote-Secret'], 'test');
  assert.deepEqual(JSON.parse(JSON.stringify(peer.config.iceServers)), relay);
  assert.equal(context.turnAvailable, true);
});

test('an older host without /ice falls back to STUN', async () => {
  let peer;
  const context = peerContext(value => { peer = value; }, {fetch: async () => new Response('', {status:404}), AbortController});
  context.connect(true);
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(JSON.parse(JSON.stringify(peer.config.iceServers)), [{urls:'stun:stun.cloudflare.com:3478'}]);
  assert.equal(context.turnAvailable, false);
});

test('a cancelled connection does not start a peer after the relay lookup', async () => {
  let peers = 0;
  let release;
  const context = peerContext(() => { peers++; }, {AbortController,
    fetch: () => new Promise(resolve => { release = () => resolve(Response.json({iceServers:[], relay:false})); })});
  context.connect(true);
  await new Promise(setImmediate);
  context.wantConnection = false;
  release();
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(peers, 0);
});

test('fingers become numbered touch contacts and end with up or cancel', () => {
  const sent = [];
  const context = vm.createContext({Array, Object, control:{readyState:'open'}, touchSlots:{}, touchStates:{},
    sendControl: message => sent.push(JSON.parse(JSON.stringify(message))),
    pointerPosition: touch => ({x:touch.clientX/100, y:touch.clientY/100})});
  vm.runInContext(source('function touchSlot(', 'ui.stage.addEventListener("touchstart"'), context);
  const event = touches => ({cancelable:true, defaultPrevented:false, preventDefault(){this.defaultPrevented=true;}, changedTouches:touches});
  const first = event([{identifier:41, clientX:10, clientY:20}]);
  context.sendTouches(first, null);
  assert.equal(first.defaultPrevented, true, 'stops iOS from also sending mouse clicks');
  context.sendTouches(event([{identifier:77, clientX:50, clientY:50}]), null);
  context.sendTouches(event([{identifier:41, clientX:12, clientY:22}]), null);
  context.sendTouches(event([{identifier:41, clientX:12, clientY:22}]), 'up');
  context.sendTouches(event([{identifier:90, clientX:1, clientY:1}]), null);
  context.sendTouches(event([{identifier:77, clientX:50, clientY:50}]), 'cancel');
  assert.deepEqual(sent.map(m => m.points.map(p => [p.id, p.state])), [
    [[0,'down']], [[1,'down']], [[0,'move']], [[0,'up']], [[0,'down']], [[1,'cancel']]]);
  assert.deepEqual(sent[2].points[0], {id:0, x:.12, y:.22, state:'move'});
  assert.deepEqual(JSON.parse(JSON.stringify(context.touchSlots)), {90:0});
});

test('phones ask for the area the stream is shown in, inside the safe area', () => {
  const run = (innerWidth, innerHeight, scale, insets) => {
    const probe = {};
    const context = vm.createContext({Math, Number, parseFloat, touchDevice:true, windowsScale:scale, ui:{safeProbe:probe},
      getComputedStyle: () => insets ? {paddingTop:insets[0]+'px', paddingRight:insets[1]+'px', paddingBottom:insets[2]+'px', paddingLeft:insets[3]+'px'} : {},
      window:{devicePixelRatio:3, innerWidth, innerHeight, screen:{width:402, height:874}}});
    vm.runInContext(source('function controllerScreen(', 'function updateReceiverPixels('), context);
    return JSON.parse(JSON.stringify(context.controllerScreen()));
  };
  const modes = [[1206,2622],[2622,1206]];
  assert.deepEqual(run(402, 800, null), {width:1206, height:2400, touch:true, dpr:3, modes});
  assert.deepEqual(run(874, 380, 200), {width:2622, height:1140, touch:true, dpr:3, scale:200, modes});
  // iPhone 16 Pro from the Home Screen: Dynamic Island and home bar in portrait,
  // the island and rounded corners on both sides in landscape.
  assert.deepEqual(run(402, 874, null, [62, 0, 34, 0]), {width:1206, height:2334, touch:true, dpr:3, modes});
  assert.deepEqual(run(874, 402, null, [0, 62, 21, 62]), {width:2250, height:1142, touch:true, dpr:3, modes},
    'odd pixel counts are rounded down to even');
  // Under 100% (Windows' smallest): a bigger Windows screen at 100%, shrunk to
  // fit, capped at what encoders take (4096x2304, and 4096 either way).
  const desktop = (width, height, scale) => {
    const context = vm.createContext({Math, Number, parseFloat, touchDevice:false, windowsScale:scale, ui:{},
      window:{devicePixelRatio:1, innerWidth:width, innerHeight:height, screen:{width, height}}});
    vm.runInContext(source('function controllerScreen(', 'function updateReceiverPixels('), context);
    return JSON.parse(JSON.stringify(context.controllerScreen()));
  };
  assert.deepEqual(desktop(1280, 720, 50), {width:2560, height:1440, dpr:1, scale:100, shrink:50});
  assert.deepEqual(desktop(1280, 720, 25), {width:4096, height:2304, dpr:1, scale:100, shrink:31});
  assert.deepEqual(desktop(1280, 720, 125), {width:1280, height:720, dpr:1, scale:125});
  assert.deepEqual(run(874, 380, 50), {width:4096, height:1780, touch:true, dpr:3, scale:100, shrink:64,
    modes:[[1884,4096],[4096,1884]]});
  const bare = vm.createContext({});
  vm.runInContext(source('function safeInsets(', 'function updateReceiverPixels('), bare);
  assert.deepEqual(JSON.parse(JSON.stringify(bare.safeInsets())), {top:0, right:0, bottom:0, left:0}, 'no probe, no insets');
});

test('the GPU decoder is used only where it works, and Automatic switches to it before lowering the frame rate', () => {
  const store = {}, sent = [], reconnects = [];
  const context = vm.createContext({Math, Number, String, parseInt, Date, performance,
    localStorage:{getItem:k => store[k] ?? null, setItem:(k, v) => { store[k] = v; }, removeItem:k => { delete store[k]; }},
    VideoDecoder:function(){}, EncodedVideoChunk:function(){}, MediaStreamTrackGenerator:function(){},
    RTCRtpReceiver:{prototype:{createEncodedStreams(){}}}, decoderChoice:'auto', hwDecode:false, hwBroken:false,
    hwCapable:true, notifyInput(){}, scheduleReconnect:m => reconnects.push(m), sendControl:m => sent.push(m)});
  vm.runInContext(source('function hwSupported(', 'function avcCodec('), context);
  assert.equal(context.wantHardwareDecoder(), false, 'Automatic starts with the browser decoder');
  assert.equal(context.tryHardwareDecoder(), true);
  assert.match(reconnects[0], /hardware video decoder/);
  assert.equal(context.wantHardwareDecoder(), true, 'remembered on this device');
  store.dkHwDecode = 'off';
  assert.equal(context.tryHardwareDecoder(), false, 'not again after it failed here');
  context.hwCapable = false; delete store.dkHwDecode;
  assert.equal(context.tryHardwareDecoder(), false, 'not where the GPU decoder is unavailable');
  context.decoderChoice = 'browser';
  assert.equal(context.wantHardwareDecoder(), false);
  context.decoderChoice = 'hardware';
  assert.equal(context.wantHardwareDecoder(), true);
  context.hwBroken = true;
  assert.equal(context.wantHardwareDecoder(), false, 'falls back for the session after errors');
  delete context.MediaStreamTrackGenerator; context.hwBroken = false;
  assert.equal(context.wantHardwareDecoder(), false, 'browsers without it (Safari, Firefox)');
});

test('keyframes are marked to allow lost frames, and the codec is read from them', () => {
  const context = vm.createContext({});
  vm.runInContext(source('function avcCodec(', 'function hwStart('), context);
  // A real x264 baseline SPS (1366x768, with an emulation-prevention byte) + PPS + slice start.
  const sps = [0x67,0x42,0xc0,0x2a,0xda,0x01,0x58,0x18,0x79,0xb8,0x40,0x00,0x00,0x03,0x00,0x40,0x00,0x00,0x1e,0x23,0xc6,0x0c,0xa8];
  const data = new Uint8Array([0,0,0,1,...sps,0,0,0,1,0x68,0xce,0x0f,0xc8,0,0,0,1,0x65,0x88,0x84]);
  assert.equal(context.avcCodec(data), 'avc1.42C02A');
  const before = Array.from(data);
  assert.equal(context.allowFrameGaps(data), true);
  const changed = Array.from(data).map((v, i) => v ^ before[i]).filter(Boolean);
  assert.equal(changed.length, 1, 'one bit in one byte');
  // (checked against FFmpeg-style parsing: only gaps_in_frame_num_value_allowed_flag changes)
  assert.equal(data[9], 0x81, 'the flag after max_num_ref_frames (same bytes as the FFmpeg-checked patch)');
  assert.equal(context.allowFrameGaps(data), true, 'already allowed');
  assert.equal(context.allowFrameGaps(new Uint8Array([0,0,0,1,0x67,100,0,40,0xac])), false, 'not High profile');
  assert.equal(context.allowFrameGaps(new Uint8Array([0,0,0,1,0x65,0x88])), false, 'no SPS');
});

test('autoplay suspension is explained immediately even if resume stays pending', async () => {
  let resolveResume;
  const notifications = [];
  const audio = {state:'suspended',resume:()=>new Promise(resolve=>{resolveResume=resolve;})};
  const context = vm.createContext({window:{AudioContext:class{}},document:{addEventListener(){}},soundEnabled:true,
    audioContext:audio,audioReceived:true,audioPlaybackError:'',updateAudioHint(){},
    notifyInput:message=>notifications.push(message),ui:{notice:{textContent:''}}});
  vm.runInContext(source('function prepareAudio(', 'function playRemoteAudio('), context);
  const preparing = context.prepareAudio();
  assert.match(context.audioPlaybackError, /Click the stream/);
  assert.match(notifications[0], /enable audio/);
  audio.state='running'; resolveResume();
  assert.equal(await preparing, true);
  assert.equal(context.audioPlaybackError, '');
});

test('a stream gesture retries suspended audio without waiting for an autoplay rejection', async () => {
  let resumes=0,attached=0;
  const track={},audio={state:'suspended',resume:async()=>{resumes++;audio.state='running';}};
  const context = vm.createContext({window:{AudioContext:class{}},document:{addEventListener(){}},soundEnabled:true,
    audioContext:audio,audioReceived:true,audioSource:null,audioPlaybackError:'',updateAudioHint(){},notifyInput(){},
    ui:{notice:{textContent:''},audio:{srcObject:{getAudioTracks:()=>[track]}}},playRemoteAudio:value=>{assert.equal(value,track);attached++;}});
  vm.runInContext(source('function prepareAudio(', 'function playRemoteAudio('), context);
  context.unlockAudioFromGesture();
  await new Promise(setImmediate);
  assert.equal(resumes, 1);
  assert.equal(attached, 1);
  context.unlockAudioFromGesture();
  assert.equal(resumes, 1);
});

test('the page, its script and the Python host share one build number', () => {
  const meta = /name="dk-remote-build" content="([\d.]+)"/.exec(html)[1];
  assert.equal(/var CLIENT_BUILD="([\d.]+)"/.exec(html)[1], meta);
  const host = fs.readFileSync(path.join(__dirname, '..', 'remote_host.py'), 'utf8');
  assert.equal(/BUILD_VERSION = "([\d.]+)"/.exec(host)[1], meta);
});

test('a page opened from a web address connects in its own tab', () => {
  const run = (protocol, framed) => {
    const window = {}; window.self = window; window.top = framed ? {} : window;
    const context = vm.createContext({touchDevice:false, window, location:{href:protocol + '//x/', protocol}});
    vm.runInContext(source('function needsNewTab(', 'function openConnection('), context);
    return context.needsNewTab();
  };
  assert.equal(run('https:', false), false);
  assert.equal(run('https:', true), true, 'inside an editor preview');
  assert.equal(run('file:', false), true);
});

test('end-to-end latency: host frames are matched to shown frames on one clock', () => {
  const context = vm.createContext({Math, Number, Array, Map, Object, metrics:{}, clockSamples:[], hostClockOffset:null,
    shownFrames:new Map(), hostFrames:new Map(), e2eMeasuredAt:0, renderFps:60,
    performance:{timeOrigin:1000000, now:() => 500}});
  vm.runInContext(source('function ms(', 'function decodeConnectionLink('), context);
  vm.runInContext(source('function hostClock(', 'function requestFrames('), context);
  assert.match(context.endToEndText(NaN), /Waiting/);
  // The host's clock runs 2000 ms ahead. A ping sent at 100, answered after 20 ms.
  context.hostClock(1000000 + 100 + 10 + 2000, 100, 20);
  context.hostClock(1000000 + 300 + 40 + 2000 + 30, 300, 80); // a slow one doesn't win
  assert.equal(context.hostClockOffset, 2000);
  // Frame 77 handed over at host time 1002400 (receiver 1000400), shown at 1000435:
  // 35 ms to the screen plus 6 ms capture/encode. Either order of arrival works.
  context.hostFrameStamps([[77, 1002400, 6]]);
  context.frameShown(77, 1000435);
  assert.equal(context.metrics.e2e, 41);
  context.frameShown(78, 1000452);
  context.hostFrameStamps([[78, 1002410, 6], ['bad'], [79, 1002420, null]]);
  assert.ok(context.metrics.toScreen > 35 && context.metrics.toScreen < 42);
  assert.match(context.endToEndText(30), /^\d+ ms \(host send → screen \d+ ms measured, \+ capture\/encode ≈ 6 ms\)$/);
  // Without matched frames: added up from the parts.
  context.e2eMeasuredAt = -10000; context.metrics = {local:20};
  assert.equal(context.endToEndText(30), '≈ 40 ms (added up: network 15 ms + receive → screen 20 ms + capture/encode ≈ 5 ms)');
});

test("Windows' pointer shape is shown over the picture", () => {
  const video = {style:{cursor:''}}, stage = {style:{cursor:''}};
  const context = vm.createContext({ui:{video, stage}, hostMouseLocked:null, followWindowsMouse:false});
  vm.runInContext(source('var HOST_CURSORS=', 'function syncHostMouse('), context);
  context.hostCursor('pointer');
  assert.equal(video.style.cursor, 'pointer');
  assert.equal(stage.style.cursor, 'pointer');
  context.hostCursor('url(evil)');
  assert.equal(video.style.cursor, '', 'only known cursor names');
  context.hostCursor('none');
  assert.equal(video.style.cursor, 'none');
});

test('a slow device asks for fewer frames, and tries more again only when it has room', () => {
  const sent = [], notices = [], store = {};
  let clock = 1000000;
  const context = vm.createContext({Math, Number, String, parseInt, Date:{now:() => clock},
    FPS_STEPS:[60,45,30,20,15], fpsChoice:null, streamFps:60, fpsBehind:0, fpsHealthy:0, fpsGraceUntil:0,
    fpsProbe:null, fpsProbeFailed:false, hostInfo:{hostBuild:'2026.12.02.1', fps:60}, metrics:{}, renderFps:null,
    document:{hidden:false}, navigator:{hardwareConcurrency:2},
    localStorage:{getItem:k => store[k] ?? null, setItem:(k, v) => { store[k] = v; }},
    sendControl:m => sent.push(m), logLine(){}, notifyInput:m => notices.push(m), tryHardwareDecoder:() => false,
    hwDecode:false, decoderChoice:'auto'});
  vm.runInContext(source('function startFps(', 'function smooth('), context);
  assert.equal(context.startFps(), 60, 'every device starts at 60');
  store.dkAutoFps = '30';
  assert.equal(context.startFps(), 60, 'rates learned by the 2026.12.02 build are forgotten');
  delete store.dkAutoFps;
  const tick = (got, done, shown, decode) => {
    Object.assign(context.metrics, {receivedFps:got, decodedFps:done, decode});
    context.renderFps = shown; clock += 1000; context.checkFrameRate();
  };
  // The Chromebook from the report: 60 arrive, 9 decoded, 1.3 shown.
  for (let i = 0; i < 3; i++) tick(51, 9, 1.3, 75);
  assert.equal(sent.length, 0, 'not on a short blip');
  tick(51, 9, 1.3, 75);
  assert.equal(JSON.stringify(sent.pop()), JSON.stringify({type:'fps', fps:30, auto:true}));
  assert.equal(store.dkAutoFps2, '30', 'remembered for next time');
  assert.match(notices.pop(), /couldn't keep up with 60 FPS/);
  // Right after a change there's a grace period.
  for (let i = 0; i < 5; i++) tick(30, 10, 10, 60);
  assert.equal(sent.length, 0);
  for (let i = 0; i < 4; i++) tick(30, 10, 10, 60);
  assert.equal(sent.pop().fps, 20);
  // A still screen (few frames) says nothing either way.
  clock += 10000;
  for (let i = 0; i < 10; i++) tick(3, 1, 1, 60);
  assert.equal(sent.length, 0);
  // Two minutes of easy decoding at 20: try 30 again.
  for (let i = 0; i < 119; i++) tick(20, 20, 20, 8);
  assert.equal(sent.length, 0);
  tick(20, 20, 20, 8);
  assert.equal(sent.pop().fps, 30);
  // It falls behind at 30 again: back to 20, and no more tries this session.
  clock += 10000;
  for (let i = 0; i < 4; i++) tick(30, 12, 12, 40);
  assert.equal(sent.pop().fps, 20);
  assert.equal(context.fpsProbeFailed, true);
  clock += 10000;
  for (let i = 0; i < 300; i++) tick(20, 20, 20, 8);
  assert.equal(sent.length, 0);
  // A rate picked in Settings is left alone, and old hosts are never asked.
  context.fpsChoice = 60; context.streamFps = 60; context.fpsProbeFailed = false;
  for (let i = 0; i < 10; i++) tick(60, 9, 9, 75);
  context.fpsChoice = null; context.hostInfo = {hostBuild:'2026.12.01.1', fps:60};
  for (let i = 0; i < 10; i++) tick(60, 9, 9, 75);
  assert.equal(sent.length, 0);
});
