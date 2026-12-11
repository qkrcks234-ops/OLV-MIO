import { defineConfig, externalizeDepsPlugin } from 'electron-vite';
import react from '@vitejs/plugin-react-swc';
import {
  rendererAliases, staticLibsPlugin, cspPlugin, onRollupWarn,
} from './vite.shared';

export default defineConfig({
  main: {
    plugins: [externalizeDepsPlugin()],
  },
  preload: {
    plugins: [externalizeDepsPlugin()],
  },
  renderer: {
    resolve: {
      alias: rendererAliases,
    },
    plugins: [staticLibsPlugin(), cspPlugin(), react()],
    build: {
      rollupOptions: {
        onwarn: onRollupWarn,
      },
    },
  },
});
