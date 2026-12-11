/**
 * Renderer build settings shared by electron.vite.config.ts (Electron app)
 * and vite.config.ts (standalone web build), so the two cannot drift apart.
 */
import { resolve } from 'path';
import { normalizePath, type Plugin } from 'vite';
import { viteStaticCopy } from 'vite-plugin-static-copy';

const root = __dirname;
const fromRoot = (...segments: string[]) => resolve(root, ...segments);

export const rendererAliases = {
  '@': fromRoot('src/renderer/src'),
  '@framework': fromRoot('src/renderer/WebSDK/Framework/src'),
  '@cubismsdksamples': fromRoot('src/renderer/WebSDK/src'),
  '/src': fromRoot('src/renderer/src'),
};

/** Runtime files loaded by URL (VAD worklet/models, ONNX wasm, Cubism core) rather than bundled. */
export function staticLibsPlugin() {
  const libs = [
    'node_modules/@ricky0123/vad-web/dist/vad.worklet.bundle.min.js',
    'node_modules/@ricky0123/vad-web/dist/silero_vad_v5.onnx',
    'node_modules/@ricky0123/vad-web/dist/silero_vad_legacy.onnx',
    'node_modules/onnxruntime-web/dist/*.wasm',
    'src/renderer/WebSDK/Core/live2dcubismcore.js',
  ];
  return viteStaticCopy({
    targets: libs.map((src) => ({ src: normalizePath(fromRoot(src)), dest: './libs/' })),
  });
}

/**
 * Content-Security-Policy for production builds.
 *
 * - The backend URL is user-configurable, so http(s)/ws(s) hosts can't be pinned.
 * - 'unsafe-eval', 'wasm-unsafe-eval' and blob: workers are required by onnxruntime-web (VAD).
 * - Inline and remote scripts stay blocked, which is what matters against injected content.
 * Not applied in dev: the React refresh preamble is an inline script.
 */
const CSP = [
  "default-src 'self'",
  "script-src 'self' 'unsafe-eval' 'wasm-unsafe-eval' blob:",
  "worker-src 'self' blob:",
  "style-src 'self' 'unsafe-inline'",
  'img-src * data: blob:',
  'media-src * data: blob:',
  'connect-src * data: blob:',
  'font-src * data:',
  'frame-src http: https:',
  "object-src 'none'",
  "base-uri 'self'",
].join('; ');

export function cspPlugin(): Plugin {
  return {
    name: 'inject-csp',
    apply: 'build',
    transformIndexHtml(html) {
      return html.replace(
        '<head>',
        `<head>\n    <meta http-equiv="Content-Security-Policy" content="${CSP}" />`,
      );
    },
  };
}

/** onnxruntime-web emits noisy, harmless eval warnings during bundling. */
export function onRollupWarn(warning: { message: string }, warn: (w: any) => void) {
  if (warning.message.includes('onnxruntime')) return;
  warn(warning);
}
