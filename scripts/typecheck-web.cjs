const { spawnSync } = require('node:child_process');
const { rmSync } = require('node:fs');
const { resolve, sep } = require('node:path');

const root = resolve(__dirname, '..');
const declarations = resolve(root, '.typecheck', 'websdk');
const tsc = require.resolve('typescript/bin/tsc');

// Only remove generated declarations within this checkout, never SDK sources.
if (!declarations.startsWith(`${root}${sep}.typecheck${sep}`)) {
  throw new Error('SDK declaration output must stay inside .typecheck');
}
rmSync(declarations, { recursive: true, force: true });

function check(label, args) {
  console.log(`\n[${label}]`);
  const result = spawnSync(process.execPath, [tsc, ...args], {
    cwd: root,
    stdio: 'inherit',
  });
  if (result.error) throw result.error;
  return result.status ?? 1;
}

const sdk = check('WebSDK: check source and emit declarations', [
  '-p', 'tsconfig.websdk.json',
]);
// SDK semantic errors must not prevent reporting application errors as well.
const app = check('Application: strict type check', [
  '--noEmit', '-p', 'tsconfig.web.json', '--composite', 'false',
]);

console.log(`\nWebSDK: ${sdk === 0 ? 'PASS' : 'FAIL'}; Application: ${app === 0 ? 'PASS' : 'FAIL'}`);
process.exitCode = sdk === 0 && app === 0 ? 0 : 1;
