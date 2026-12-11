// Type-checks the renderer, ignoring errors inside the vendored Live2D Cubism SDK
// (src/renderer/WebSDK), which is upstream code written for a non-strict compiler.
// TypeScript cannot exempt imported files from checking, so the errors are filtered here.
import { spawnSync } from 'node:child_process';

const VENDOR = /^src[\\/]renderer[\\/]WebSDK[\\/]/;

const result = spawnSync('npx', ['tsc', '--noEmit', '-p', 'tsconfig.web.json', '--composite', 'false', '--pretty', 'false'], {
  encoding: 'utf8',
  shell: process.platform === 'win32',
});

if (result.error) {
  console.error(result.error);
  process.exit(1);
}

const lines = `${result.stdout}${result.stderr}`.split(/\r?\n/);
const errors = lines.filter((line) => /error TS\d+/.test(line));
const appErrors = errors.filter((line) => !VENDOR.test(line));

appErrors.forEach((line) => console.error(line));
console.log(`typecheck:web: ${appErrors.length} error(s) in app code (${errors.length - appErrors.length} ignored in vendored WebSDK)`);
process.exit(appErrors.length > 0 ? 1 : 0);
