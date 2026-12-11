import type { ElectronBridge, PreloadApi } from '../../preload/index';

// Both are undefined when the renderer runs as a plain web page (npm run dev:web / build:web).
declare global {
  interface Window {
    electron?: ElectronBridge;
    api?: PreloadApi;
  }
}

export {};
