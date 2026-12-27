// Initialize Next's server runtime before importing its routing test helper.
import 'next/dist/server/node-environment-baseline';
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { unstable_getResponseFromNextConfig } from 'next/experimental/testing/server';
import nextConfig from '../next.config';

const vercelHost = 'qbi-visualizer.vercel.app';
const basePath = '/us/qbi-calculator';
const publicUrl = `https://www.policyengine.org${basePath}`;

function request(path: string, forwardedHost = vercelHost) {
  return unstable_getResponseFromNextConfig({
    url: `https://${vercelHost}${path}`,
    headers: { 'x-forwarded-host': forwardedHost },
    nextConfig,
  });
}

test('redirects the bare calculator path directly to the public URL', async () => {
  const response = await request(basePath);
  assert.equal(response.status, 308);
  assert.equal(response.headers.get('location'), publicUrl);
});

test('preserves the subpage and query string on a direct Vercel visit', async () => {
  const response = await request(`${basePath}/law?year=2026`);
  assert.equal(response.status, 308);
  assert.equal(response.headers.get('location'), `${publicUrl}/law?year=2026`);
});

test('leaves proxied and preview requests alone', async () => {
  for (const host of ['www.policyengine.org', 'qbi-visualizer-preview.vercel.app']) {
    const response = await request(`${basePath}/law`, host);
    assert.equal(response.headers.get('location'), null, host);
  }
});

test('keeps the existing origin root and robots redirects first', async () => {
  for (const path of ['/', '/robots.txt']) {
    const response = await request(path);
    const suffix = path === '/' ? '' : path;
    assert.equal(response.status, 308);
    assert.equal(response.headers.get('location'), `https://${vercelHost}${basePath}${suffix}`);
  }
});
