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
    controllerScreen:()=>({width:1280,height:720}),prepareAudio(){},cleanup(){},save(){},put(){},
    setTimeout:()=>1,clearTimeout(){},gameMouse:false,soundEnabled:true,pc:null,wantConnection:false,
    connectAttempt:0,iceServers:null,turnAvailable:false,relaySmoothing:null}, extra));
  vm.runInContext(source('function connect(', 'function scheduleDisconnectedRecovery('), context);
  return context;
}

test('the receiver uses the browser decoder with no encoded-frame transform', async () => {
  let peer;
  peerContext(value => { peer = value; }).connect(true);
  await new Promise(setImmediate);
  assert.equal('encodedInsertableStreams' in peer.config, false);
  assert.deepEqual(peer.kinds, [['video', 'recvonly'], ['audio', 'recvonly']]);
  assert.deepEqual(JSON.parse(JSON.stringify(peer.config.iceServers)), [{urls:'stun:stun.cloudflare.com:3478'}]);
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
  const bare = vm.createContext({});
  vm.runInContext(source('function safeInsets(', 'function updateReceiverPixels('), bare);
  assert.deepEqual(JSON.parse(JSON.stringify(bare.safeInsets())), {top:0, right:0, bottom:0, left:0}, 'no probe, no insets');
});

test('playback mode no longer depends on WebCodecs or encoded streams', () => {
  assert.doesNotMatch(html, /RTCRtpScriptTransform|createEncodedStreams|VideoDecoder|encodedInsertableStreams/);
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
