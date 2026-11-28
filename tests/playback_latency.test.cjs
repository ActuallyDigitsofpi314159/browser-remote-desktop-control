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

function connectContext(fastPreferred, onPeer) {
  class Peer {
    constructor(config) { this.config = config; this.kinds = []; onPeer(this); }
    addTransceiver(kind, options) { this.kinds.push([kind, options.direction]); return {receiver:{}}; }
    createDataChannel(label, options) { return {label, options}; }
    createOffer() { return new Promise(()=>{}); }
  }
  const context = vm.createContext({performance,RTCPeerConnection:Peer,
    ui:{invite:{value:'test'},network:{value:'stable'},host:{},secret:{}},
    decodeConnectionLink:()=>({host:'https://example.com',hostname:'example.com',proof:'test',link:'test'}),
    controllerScreen:()=>({width:1280,height:720}),prepareAudio(){},cleanup(){},save(){},put(){},
    setTimeout:()=>1,gameMouse:false,soundEnabled:true,fastPreferred});
  vm.runInContext(source('function playbackMode(', 'function playbackUi('), context);
  vm.runInContext(source('function connect(', 'function scheduleDisconnectedRecovery('), context);
  return context;
}

test('fast playback uses the browser decoder with no encoded-frame transform', () => {
  let peer;
  connectContext(true, value => { peer = value; }).connect(true);
  assert.equal(peer.dkPlayback, 'fast');
  assert.equal('encodedInsertableStreams' in peer.config, false);
  assert.deepEqual(peer.kinds, [['video', 'recvonly'], ['audio', 'recvonly']]);
  assert.equal(peer.transform, undefined);
});

test('standard playback is recorded on the peer for the offer', () => {
  let peer;
  connectContext(false, value => { peer = value; }).connect(true);
  assert.equal(peer.dkPlayback, 'standard');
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
