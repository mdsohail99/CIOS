import '@testing-library/jest-dom/vitest';
import './i18n';

// jsdom omits canvas 2D contexts and logs noisy "Not implemented" errors when
// BrowserViewport renders frames in unit tests; provide a harmless null stub.
if (typeof HTMLCanvasElement !== 'undefined') {
  Object.defineProperty(HTMLCanvasElement.prototype, 'getContext', {
    configurable: true,
    value: () => null,
  });
}
