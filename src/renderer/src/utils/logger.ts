/* eslint-disable no-console */
/**
 * Verbose logging that is stripped to no-ops in production builds.
 * Use console.error directly for real errors; those should always be visible.
 */
const enabled = import.meta.env.DEV;

const noop = (..._args: unknown[]): void => {};

export const logger = {
  log: enabled ? console.log.bind(console) : noop,
  info: enabled ? console.info.bind(console) : noop,
  warn: enabled ? console.warn.bind(console) : noop,
  debug: enabled ? console.debug.bind(console) : noop,
};
