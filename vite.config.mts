// Standalone web build of the renderer (npm run dev:web / build:web).
import path from 'path';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react-swc';
import {
  rendererAliases, staticLibsPlugin, cspPlugin, onRollupWarn,
} from './vite.shared';

export default defineConfig(({ mode }) => {
  const outDir = mode === 'web' ? 'dist/web' : 'dist/renderer';
  return {
    plugins: [staticLibsPlugin(), cspPlugin(), react()],
    resolve: {
      alias: rendererAliases,
    },
    root: path.join(__dirname, 'src/renderer'),
    publicDir: path.join(__dirname, 'src/renderer/public'),
    base: './',
    server: {
      port: 3000,
    },
    build: {
      outDir: path.join(__dirname, outDir),
      emptyOutDir: true,
      assetsDir: 'assets',
      rollupOptions: {
        input: {
          main: path.join(__dirname, 'src/renderer/index.html'),
        },
        onwarn: onRollupWarn,
      },
    },
  };
});
