const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');

function loadModule(relativePath, globals = {}) {
  const source = fs.readFileSync(path.join(__dirname, '..', relativePath), 'utf8');
  const result = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  });
  const exports = {};
  vm.runInNewContext(result.outputText, {
    exports,
    TextDecoder,
    URL,
    URLSearchParams,
    setTimeout,
    clearTimeout,
    window: { location: { href: 'http://local.test/', search: '' } },
    ...globals,
  });
  return exports;
}

test('audio playback sends the display text to both chat and subtitles independently of the emotion action', async () => {
  const chat = [];
  const subtitles = [];
  const queued = [];
  const modules = {
    react: { useRef: current => ({ current }), useCallback: fn => fn, useEffect() {} },
    'react-i18next': { useTranslation: () => ({}) },
    '@/context/ai-state-context': { useAiState: () => ({ aiState: 'speaking' }) },
    '@/context/subtitle-context': { useSubtitle: () => ({ setSubtitleText: text => subtitles.push(text) }) },
    '@/context/chat-history-context': { useChatHistory: () => ({
      appendResponse() {}, appendAIMessage: text => chat.push(text),
    }) },
    '@/context/websocket-context': { useWebSocket: () => ({ sendMessage() {} }) },
    '@/hooks/canvas/use-live2d-expression': { useLive2DExpression: () => ({}) },
    '@/utils/task-queue': { audioTaskQueue: { addTask: task => queued.push(task) } },
    '@/utils/audio-manager': { audioManager: { setCurrentAudio() {}, clearCurrentAudio() {} } },
    '@/components/ui/toaster': {}, '@cubismsdksamples/lappdefine': {},
  };
  class TestAudio extends EventTarget {
    load() { this.dispatchEvent(new Event('ended')); }
  }
  const { useAudioTask } = loadModule('src/renderer/src/hooks/utils/use-audio-task.ts', {
    require: id => modules[id], Audio: TestAudio,
  });
  const { addAudioTask } = useAudioTask();
  const expected = ['반가워.', '왜 그래?', '정말?', '예시 [joy] 그대로.'];
  for (const [i, text] of expected.entries()) {
    await addAudioTask({ displayText: { text }, expressions: [[5, 'k', 'xxy', 5][i]], audioBase64: 'wav' });
    await queued.shift()();
  }
  assert.deepEqual(chat, expected);
  assert.deepEqual(subtitles, expected);
});
const modelUrl = 'http://local.test/live2d-models/alexia/Alexia.model3.json';
const expressionParameters = {
  yf: ['outfit'],
  yfmz: ['outfit', 'hood'],
  yjys1: ['right'],
  yjys2: ['left'],
  zs1: ['pose'],
};
const indices = [...new Set(Object.values(expressionParameters).flat())];

test('AI commands share the manual model selection and its conflict and restore rules', () => {
  const studio = loadModule('src/renderer/WebSDK/src/lappappearancestudio.ts');
  assert.equal(studio.appearanceDebugEnabled, false);
  const changed = [];
  const model = {
    getParameterCount: () => indices.length,
    getParameterId: (index) => ({ getString: () => ({ s: indices[index] }) }),
    addParameterValueByIndex: (index) => changed.push(indices[index]),
  };
  const load = () => {
    const appearance = studio.startAppearanceModel(modelUrl);
    for (const [name, parameters] of Object.entries(expressionParameters)) {
      const json = JSON.stringify({ Parameters: parameters.map(Id => ({ Id, Value: 30 })) });
      appearance.registerExpression(name, new TextEncoder().encode(json).buffer, model);
    }
    appearance.ready();
    return appearance;
  };
  let appearance = load();
  const selected = () => [...studio.getAppearanceSnapshot().activeIds];
  const command = (...commands) => studio.applyAppearanceCommands(commands, modelUrl);

  command('set:outfit.pajama_hood_up');
  assert.deepEqual(selected(), ['yf']);
  studio.setAppearanceOutfit('yfmz');
  assert.deepEqual(selected(), ['yfmz']);
  command('set:eyes.right_purple', 'set:eyes.right_purple', 'set:eyes.left_purple', 'set:pose.arms_crossed');
  assert.deepEqual(selected(), ['yjys1', 'yjys2', 'zs1']);

  studio.applyAppearanceCommands(['reset'], 'http://local.test/other.model3.json');
  command('set:yf', 'set:Param16', { command: 'reset' });
  assert.deepEqual(selected(), ['yjys1', 'yjys2', 'zs1']);

  command('clear:eyes.right_purple', 'clear-slot:outfit');
  assert.deepEqual(selected(), ['yjys2', 'zs1']);
  command('clear-slot:eyes');
  assert.deepEqual(selected(), ['zs1']);
  appearance = load();
  assert.deepEqual(selected(), ['zs1']);
  appearance.apply(model);
  assert.deepEqual(changed, ['pose']);

  command('set:outfit.pajama_hood_down');
  assert.deepEqual(selected(), ['yfmz']);
  command('reset');
  assert.deepEqual(selected(), []);

  command('set:eyes.right_purple');
  studio.startAppearanceModel('http://local.test/shizuku.model3.json');
  load();
  assert.deepEqual(selected(), []);
});

test('socket gate discards previous, interrupted, forwarded, and mismatched model turns', () => {
  const { AppearanceConversation } = loadModule('src/renderer/src/services/appearance-conversation.ts');
  const gate = new AppearanceConversation();
  const context = { client_uid: 'own-client', conf_uid: 'mio' };
  const model = (conf = context) => gate.accept({ type: 'set-model-and-conf', ...conf });
  const request = () => gate.outgoing({ type: 'text-input', text: '잠옷 입어.' }).appearance_request_id;
  const send = (type, requestId, fields = {}) => gate.accept({
    type,
    appearance_request_id: requestId,
    ...context,
    ...fields,
  });
  const start = (requestId) => send('control', requestId, { text: 'conversation-chain-start' });
  model();
  const previous = request();
  const active = request();
  start(previous);
  assert.equal(send('appearance', previous), false);
  assert.equal(send('appearance', active), false);
  start(active);
  assert.equal(send('appearance', active), true);
  assert.equal(send('appearance', active, { forwarded: true }), false);
  assert.equal(send('appearance', active, { client_uid: 'another-speaker' }), false);
  assert.equal(send('appearance', active, { conf_uid: 'other' }), false);
  send('appearance-turn-end', previous);
  assert.equal(send('appearance', active), true);
  gate.outgoing({ type: 'interrupt-signal' });
  assert.equal(send('appearance', active), false);

  const interrupted = request();
  start(interrupted);
  gate.accept({ type: 'interrupt-signal', forwarded: true });
  assert.equal(send('appearance', interrupted), false);

  const replaced = request();
  start(replaced);
  gate.outgoing({ type: 'switch-config' });
  assert.equal(send('appearance', replaced), false);
  model();
  const complete = request();
  start(complete);
  send('appearance-turn-end', complete);
  assert.equal(send('appearance', complete), false);

  const socketClosed = request();
  start(socketClosed);
  gate.resetConnection();
  assert.equal(send('appearance', socketClosed), false);
});

test('appearance feedback waits for a Cubism update and reports actual selection', async () => {
  const studio = loadModule('src/renderer/WebSDK/src/lappappearancestudio.ts');
  const modelId = new URL(modelUrl).pathname;
  let current = true;
  const request = (command) => studio.applyAppearanceAction(command, modelId, modelUrl, () => current);
  const appearance = studio.startAppearanceModel(modelUrl);
  assert.equal((await request('reset')).status, 'model_not_ready');
  const appliedParameters = [];
  const model = {
    getParameterCount: () => indices.length,
    getParameterId: (index) => ({ getString: () => ({ s: indices[index] }) }),
    addParameterValueByIndex: (index, value) => appliedParameters.push([indices[index], value]),
  };
  for (const [name, parameters] of Object.entries(expressionParameters)) {
    const json = JSON.stringify({ Parameters: parameters.map(Id => ({ Id, Value: 30 })) });
    appearance.registerExpression(name, new TextEncoder().encode(json).buffer, model);
  }
  appearance.ready();
  const next = request('set:outfit.pajama_hood_up');
  assert.deepEqual([...studio.getAppearanceSnapshot().activeIds], []);
  appearance.apply(model);
  await Promise.resolve();
  assert.deepEqual([...studio.getRenderedAppearanceIds()], []);
  assert.deepEqual(appliedParameters, [['outfit', 30]]);
  appearance.confirmFrame();
  assert.equal((await next).status, 'applied');
  assert.deepEqual([...(await next).active_ids], ['yf']);

  const same = request('set:outfit.pajama_hood_up');
  appearance.apply(model);
  appearance.confirmFrame();
  assert.equal((await same).status, 'already_applied');

  const invalid = request('set:outfit.other');
  appearance.apply(model);
  appearance.confirmFrame();
  assert.equal((await invalid).status, 'rejected');
  assert.deepEqual([...(await invalid).active_ids], ['yf']);
  assert.equal((await studio.applyAppearanceAction('reset', '/other', modelUrl, () => true)).status, 'model_mismatch');

  const superseded = request('set:pose.arms_crossed');
  current = false;
  appearance.apply(model);
  appearance.confirmFrame();
  assert.equal((await superseded).status, 'stale_turn');
  current = true;
  assert.equal((await request('reset')).status, 'timeout');
  appearance.apply(model);
  appearance.confirmFrame();
  assert.deepEqual([...studio.getRenderedAppearanceIds()], ['yf']);
  appearance.fail('Model fetch failed');
  assert.equal((await request('reset')).status, 'model_not_ready');
});

test('correlated requests deduplicate pending results and reject old turns and other speakers', async () => {
  const { AppearanceConversation } = loadModule('src/renderer/src/services/appearance-conversation.ts');
  const gate = new AppearanceConversation();
  const instance = { client_uid: 'local', conf_uid: 'mio' };
  gate.accept({ type: 'set-model-and-conf', ...instance });
  const request = gate.outgoing({ type: 'text-input' });
  const scope = {
    ...instance, conversation_id: 'history', turn_id: 'turn', model_id: '/alexia', speaker_id: 'local',
    appearance_request_id: request.appearance_request_id,
  };
  gate.accept({ type: 'control', text: 'conversation-chain-start', ...scope });
  assert.equal(gate.accept({ type: 'appearance', ...scope }), false);
  const action = { type: 'appearance', ...scope, action_id: 'unique', requested_action: 'reset' };
  let calls = 0;
  let resolve;
  const execution = new Promise((callback) => { resolve = callback; });
  const apply = () => { calls++; return execution; };
  const accept = (message) => gate.receiveAction(message, apply, () => ['yf']);
  const first = accept(action);
  const duplicate = accept(action);
  assert.equal(calls, 1);
  assert.equal((await accept({ ...action, requested_action: 'clear-slot:eyes' })).status, 'rejected');
  assert.equal((await accept({ ...action, speaker_id: 'other' })).status, 'rejected');
  assert.equal((await accept({ ...action, model_id: '/other' })).status, 'model_mismatch');
  assert.equal((await accept({ ...action, turn_id: 'previous' })).status, 'stale_turn');
  assert.equal((await accept({ ...action, forwarded: true })).status, 'rejected');
  resolve({ status: 'applied', active_ids: [] });
  const ack = await first;
  assert.equal(ack.status, 'applied');
  assert.equal(ack.request_id, action.action_id);
  assert.equal(ack.turn_id, action.turn_id);
  assert.equal((await duplicate).status, 'applied');
  assert.equal(calls, 1);

  gate.outgoing({ type: 'interrupt-signal' });
  assert.equal((await accept(action)).status, 'stale_turn');
  gate.resetConnection();
  assert.equal((await accept(action)).status, 'rejected');
  assert.equal(calls, 1);
});
test('a playback packet belongs to one live turn and settles only once', () => {
  const { AppearanceConversation } = loadModule('src/renderer/src/services/appearance-conversation.ts');
  const gate = new AppearanceConversation();
  gate.accept({ type: 'set-model-and-conf', client_uid: 'client', conf_uid: 'config' });
  const start = () => {
    const request = gate.outgoing({ type: 'text-input' });
    const scope = { ...request, client_uid: 'client', conf_uid: 'config', speaker_id: 'client',
      turn_id: request.appearance_request_id, conversation_id: 'history', model_id: '/alexia' };
    gate.accept({ ...scope, type: 'control', text: 'conversation-chain-start' });
    return { ...scope, type: 'audio' };
  };
  const events = [];
  let packet = start();
  assert.equal(gate.bindPlayback({ ...packet, forwarded: true }, () => {}), undefined);
  const playing = gate.bindPlayback(packet, value => events.push(value));
  assert.equal(gate.bindPlayback(packet, () => {}), undefined);
  assert.deepEqual(events, []);
  playing(true);
  playing(false);
  assert.deepEqual(events, [true]);
  packet = start();
  const cancelled = gate.bindPlayback(packet, value => events.push(value));
  gate.outgoing({ type: 'interrupt-signal' });
  cancelled(true);
  const failed = gate.bindPlayback(start(), value => events.push(value));
  failed(false);
  failed(true);
  assert.deepEqual(events, [true, false]);
});
