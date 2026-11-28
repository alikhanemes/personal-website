import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import vm from 'node:vm';

const source = await readFile(new URL('../static/engagement.js', import.meta.url), 'utf8');
const settle = async () => { for (let i = 0; i < 4; i++) await new Promise(setImmediate); };
function page({ images = [], preview = false } = {}) {
  const listeners = {}, calls = [], frames = [], retries = [];
  let bounds = { top: 1500, bottom: 1501 };
  const end = { dataset: { readUrl: '/posts/article/read' }, getBoundingClientRect: () => bounds,
    parentElement: { querySelectorAll: () => images } };
  const document = { visibilityState: 'visible',
    querySelector: () => preview ? null : end, querySelectorAll: () => [],
    addEventListener: (type, fn) => { listeners[type] = fn; } };
  const window = { innerHeight: 800, scrollY: 0,
    addEventListener: (type, fn) => { listeners[type] = fn; } };
  let ok = true;
  vm.runInNewContext(source, { document, window, AbortSignal,
    requestAnimationFrame: (fn) => { frames.push(fn); return frames.length; },
    setTimeout: (fn) => retries.push(fn), clearTimeout() {},
    fetch: async (url, options) => { calls.push({ url, options }); return { ok }; } });
  return { calls, listeners, document, window, retries,
    bottom: () => { bounds = { top: 650, bottom: 651 }; }, fail: () => { ok = false; },
    async tick() { while (frames.length) frames.shift()(); await settle(); },
    async scroll() { window.scrollY = 100; listeners.scroll?.(); await this.tick(); } };
}

test('opening an article and scrolling halfway do not count; reaching its end counts once', async () => {
  const p = page();
  await p.tick();
  assert.equal(p.calls.length, 0);
  await p.scroll();
  assert.equal(p.calls.length, 0);
  p.bottom();
  await p.scroll();
  assert.equal(p.calls.length, 1);
  assert.equal(p.calls[0].url, '/posts/article/read');
  assert.equal(p.calls[0].options.method, 'PUT');
  assert.deepEqual(JSON.parse(p.calls[0].options.body), { completed: true });
  await p.scroll();
  assert.equal(p.calls.length, 1);
});

test('a visible end needs scrolling, a visible tab, and settled images', async () => {
  const imageListeners = {};
  const img = { complete: false, addEventListener: (type, fn) => { imageListeners[type] = fn; } };
  const p = page({ images: [img] });
  p.bottom();
  p.listeners.resize();
  await p.tick();
  assert.equal(p.calls.length, 0);
  await p.scroll();
  assert.equal(p.calls.length, 0);
  p.document.visibilityState = 'hidden';
  img.complete = true;
  imageListeners.load();
  await p.tick();
  assert.equal(p.calls.length, 0);
  p.document.visibilityState = 'visible';
  p.listeners.visibilitychange();
  await p.tick();
  assert.equal(p.calls.length, 1);
});

test('failed completion requests retry at most three times', async () => {
  const p = page();
  p.bottom(); p.fail();
  await p.scroll();
  while (p.retries.length) { p.retries.shift()(); await p.tick(); }
  await p.scroll();
  assert.equal(p.calls.length, 3);
});

test('private previews do not send reading events', async () => {
  const p = page({ preview: true });
  await p.scroll();
  assert.equal(p.calls.length, 0);
});

const toolsSource = await readFile(new URL('../editor-src/image-tools.js', import.meta.url), 'utf8');
const { cropPixels, imageFiles } = await import(`data:text/javascript;base64,${Buffer.from(toolsSource).toString('base64')}`);
test('crop selection preserves pixel coordinates for asymmetric images', () => {
  assert.deepEqual(cropPixels(1600, 900, { left: 10, right: 20, top: 25, bottom: 5 }),
    { x: 160, y: 225, width: 1120, height: 630 });
  assert.deepEqual(cropPixels(1, 1, { left: 0, right: 0, top: 0, bottom: 0 }),
    { x: 0, y: 0, width: 1, height: 1 });
});
test('clipboard image items are inserted once, with a files fallback', () => {
  const image = { type: 'image/png', name: 'clipboard.png' };
  const item = { kind: 'file', type: image.type, getAsFile: () => image };
  assert.deepEqual(imageFiles({ items: [item], files: [image] }), [image]);
  assert.deepEqual(imageFiles({ files: [image, { type: 'text/plain' }] }), [image]);
  assert.deepEqual(imageFiles({ items: [{ ...item, getAsFile: () => null }], files: [image] }), [image]);
});
