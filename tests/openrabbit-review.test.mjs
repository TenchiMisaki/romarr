import assert from 'node:assert/strict';
import { test } from 'node:test';
import { run } from '../.github/openrabbit/review.mjs';

const repository = 'TenchiMisaki/romarr';
const pullUrl = `https://api.github.com/repos/${repository}/pulls/1`;
const reviewsUrl = `${pullUrl}/reviews`;
const reviewUrl = 'https://github.com/TenchiMisaki/romarr/pull/1#pullrequestreview-1';
const head = 'a'.repeat(40);

async function exerciseReview(commitId) {
  const submissions = [];
  const originalFetch = globalThis.fetch;
  const result = await run({
    mode: 'review',
    env: {
      GITHUB_REPOSITORY: repository,
      GITHUB_TOKEN: 'test-github-token',
      OPENRABBIT_PR: '1',
      OPENRABBIT_HEAD: head,
      OPENROUTER_API_KEY: 'test-provider-token',
    },
    fetch: async (input, init) => {
      const request = new Request(input, init);
      if (request.url === pullUrl && request.method === 'GET') {
        return Response.json({
          state: 'open',
          draft: false,
          head: { sha: head, repo: { full_name: repository } },
          base: { ref: 'main', repo: { full_name: repository } },
          changed_files: 1,
          additions: 1,
          deletions: 1,
        });
      }
      const url = new URL(request.url);
      if (request.method === 'GET' &&
          (url.href.startsWith(`${reviewsUrl}?`) ||
           (url.origin === 'https://api.github.com' &&
            url.pathname.startsWith(`/repos/${repository}/commits/`) &&
            url.pathname.endsWith('/statuses')))) {
        return Response.json([]);
      }
      if (request.url === reviewsUrl && request.method === 'POST') {
        submissions.push({
          method: request.method,
          body: await request.json(),
          contentLength: request.headers.get('content-length'),
        });
        return Response.json({ html_url: reviewUrl }, { status: 201 });
      }
      throw new Error(`Unexpected request: ${request.method} ${request.url}`);
    },
    review: async () => {
      const body = JSON.stringify({ body: 'Review body', commit_id: commitId, event: 'COMMENT' });
      await globalThis.fetch(reviewsUrl, {
        method: 'POST',
        headers: { 'content-type': 'application/json', 'content-length': String(body.length) },
        body,
      });
    },
  });
  assert.equal(globalThis.fetch, originalFetch);
  return { result, submissions };
}

test('publishes the marked review as a POST for the verified head', async () => {
  const { result, submissions } = await exerciseReview(head);
  assert.equal(result, `OpenRabbit reviewed ${head}: ${reviewUrl}`);
  assert.deepEqual(submissions, [{
    method: 'POST',
    body: {
      body: '<!-- romarr-openrabbit-review:v1 -->\nReview body',
      commit_id: head,
      event: 'COMMENT',
    },
    contentLength: null,
  }]);
});

test('does not publish a review for a different commit', async () => {
  const { result, submissions } = await exerciseReview('b'.repeat(40));
  assert.equal(result, 'PR head changed during review.');
  assert.deepEqual(submissions, []);
});
