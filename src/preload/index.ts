/**
 * Preload bridge.
 *
 * Runs sandboxed, so it may only import 'electron'. Every IPC channel the renderer can
 * reach is listed below: a compromised renderer (e.g. XSS from backend-supplied content)
 * cannot talk to arbitrary main-process channels.
 */
import { contextBridge, ipcRenderer, IpcRendererEvent } from 'electron';

type Mode = 'window' | 'pet';

export interface ConfigFile {
  filename: string;
  name: string;
}

/** Renderer -> main, fire and forget. */
const SEND_CHANNELS = new Set([
  'set-ignore-mouse-events',
  'toggle-force-ignore-mouse',
  'show-context-menu',
  'update-component-hover',
  'pre-mode-changed',
  'renderer-ready-for-mode-change',
  'mode-change-rendered',
  'update-config-files',
  'window-minimize',
  'window-maximize',
  'window-close',
  'window-unfullscreen',
]);

/** Renderer -> main, request/response. */
const INVOKE_CHANNELS = new Set([
  'get-platform',
  'get-screen-capture',
]);

/** Main -> renderer. */
const RECEIVE_CHANNELS = new Set([
  'mode-changed',
  'pre-mode-changed',
  'force-ignore-mouse-changed',
  'toggle-force-ignore-mouse',
  'toggle-input-subtitle',
  'toggle-scroll-to-resize',
  'mic-toggle',
  'interrupt',
  'switch-character',
  'window-maximized-change',
  'window-fullscreen-change',
]);

function assertChannel(allowed: Set<string>, channel: string): void {
  if (!allowed.has(channel)) {
    throw new Error(`IPC channel not allowed: ${channel}`);
  }
}

type Listener = (event: IpcRendererEvent, ...args: any[]) => void;

/**
 * Subscribe to a main -> renderer channel. Returns an unsubscribe function.
 * (Function identity is not preserved across contextBridge, so removeListener(channel, fn)
 * from the renderer cannot match the registered handler; use the returned function instead.)
 */
function subscribe(channel: string, listener: Listener): () => void {
  assertChannel(RECEIVE_CHANNELS, channel);
  const handler: Listener = (event, ...args) => listener(event, ...args);
  ipcRenderer.on(channel, handler);
  return () => {
    ipcRenderer.removeListener(channel, handler);
  };
}

function subscribeNoEvent<T extends unknown[]>(channel: string, callback: (...args: T) => void) {
  return subscribe(channel, (_event, ...args) => callback(...(args as T)));
}

const electronBridge = {
  ipcRenderer: {
    send: (channel: string, ...args: unknown[]) => {
      assertChannel(SEND_CHANNELS, channel);
      ipcRenderer.send(channel, ...args);
    },
    invoke: (channel: string, ...args: unknown[]) => {
      assertChannel(INVOKE_CHANNELS, channel);
      return ipcRenderer.invoke(channel, ...args);
    },
    on: subscribe,
    removeAllListeners: (channel: string) => {
      assertChannel(RECEIVE_CHANNELS, channel);
      ipcRenderer.removeAllListeners(channel);
    },
  },
  process: {
    platform: process.platform,
  },
};

const api = {
  setIgnoreMouseEvents: (ignore: boolean) => ipcRenderer.send('set-ignore-mouse-events', ignore),
  toggleForceIgnoreMouse: () => ipcRenderer.send('toggle-force-ignore-mouse'),
  onForceIgnoreMouseChanged: (callback: (isForced: boolean) => void) => subscribeNoEvent('force-ignore-mouse-changed', callback),
  showContextMenu: () => ipcRenderer.send('show-context-menu'),
  onModeChanged: (callback: (mode: Mode) => void) => subscribeNoEvent('mode-changed', callback),
  onMicToggle: (callback: () => void) => subscribeNoEvent('mic-toggle', callback),
  onInterrupt: (callback: () => void) => subscribeNoEvent('interrupt', callback),
  updateComponentHover: (componentId: string, isHovering: boolean) => {
    ipcRenderer.send('update-component-hover', componentId, isHovering);
  },
  onToggleInputSubtitle: (callback: () => void) => subscribeNoEvent('toggle-input-subtitle', callback),
  onToggleScrollToResize: (callback: () => void) => subscribeNoEvent('toggle-scroll-to-resize', callback),
  onSwitchCharacter: (callback: (filename: string) => void) => subscribeNoEvent('switch-character', callback),
  setMode: (mode: Mode) => ipcRenderer.send('pre-mode-changed', mode),
  updateConfigFiles: (files: ConfigFile[]) => ipcRenderer.send('update-config-files', files),
};

export type ElectronBridge = typeof electronBridge;
export type PreloadApi = typeof api;

contextBridge.exposeInMainWorld('electron', electronBridge);
contextBridge.exposeInMainWorld('api', api);
