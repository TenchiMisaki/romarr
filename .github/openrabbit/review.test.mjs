import assert from 'node:assert/strict';
import test from 'node:test';
import { holdReason, rateLimit, run } from './review.mjs';

const now = Date.parse('2026-12-02T18:33:46Z');
const reset = Date.parse('2026-12-03T00:00:00Z');
const head = 'ddf6b383dc7c405c737cd37b33df5bd245def5df';
const repository = 'TenchiMisaki/romarr';
const reviewApiUrl = `https://api.github.com/repos/${repository}/pulls/77/reviews`;
const reviewUrl = `https://github.com/${repository}/pull/77#pullrequestreview-1`;
const marker = '<!-- romarr-openrabbit-review:v1 -->\n';
const context = 'openrabbit/openrouter-hold';
const budgetContext = day => `openrabbit/free-requests/${day}`;
const today = () => new Date(Date.now()).toISOString().slice(0, 10);
const budgetStatus = (used, day = today()) => ({
  context: budgetContext(day), state: 'success', description: `used:${used}`,
  creator: { login: 'github-actions[bot]' },
});
const smallChange = { changed_files: 2, additions: 20, deletions: 4 };
const largeChange = { changed_files: 41, additions: 6134, deletions: 853 };

test('the recorded daily quota uses the millisecond epoch in provider metadata', () => {
  const body = { error: { code: 429, metadata: {
    headers: { 'X-RateLimit-Reset': String(reset) },
  } } };
  const hold = rateLimit(new Response(null, { status: 429 }), body, now);
  assert.equal(hold, `until:${reset}`);
  assert.match(holdReason(hold, true, reset - 1), /2026-12-03T00:00:00.000Z/);
  assert.equal(holdReason(hold, false, reset), null);
});

test('honor the later deadline and require confirmation if no reset is provided', () => {
  const response = new Response(null, {
    status: 429, headers: { 'Retry-After': '120', 'X-RateLimit-Reset': String((now + 60_000) / 1000) },
  });
  assert.equal(rateLimit(response, {}, now), `until:${now + 120_000}`);
  assert.equal(rateLimit(new Response(), { error: { type: 'rate_limit_exceeded' } }, now), 'unknown');
  assert.equal(rateLimit(new Response(), { choices: [{ error: { code: 429 } }] }, now), 'unknown');
  assert.equal(rateLimit(new Response(null, { status: 403 }), {}, now), null);
  assert.match(holdReason('unknown', false, now), /must be confirmed/);
  assert.equal(holdReason('unknown', true, now), null);
  assert.throws(() => holdReason('broken', false, now), /Unrecognized/);
});

function fixture(changeSize = { changed_files: 11, additions: 40, deletions: 10 }) {
  const fork = { full_name: repository };
  const state = { hold: null, providerCalls: 0, published: [], budget: [], wait: false, latest: head };
  const env = {
    GITHUB_REPOSITORY: repository, OPENRABBIT_PR: '77', OPENRABBIT_HEAD: head,
    GITHUB_RUN_ID: '1', GITHUB_TOKEN: 'fixture', OPENROUTER_API_KEY: 'fixture',
  };
  async function fetch(input, init) {
    const request = new Request(input, init);
    const { hostname, pathname } = new URL(request.url);
    if (hostname === 'openrouter.ai') {
      state.providerCalls += 1;
      const body = await request.text();
      (state.payloads ??= []).push(body);
      if (state.providerPlan) return state.providerPlan(request, state.providerCalls);
      if (state.rateLimitResponse) return state.rateLimitResponse;
      if (state.delayedBody) {
        return new Response(new ReadableStream({
          start(controller) {
            const complete = () => {
              request.signal.removeEventListener('abort', abort);
              controller.enqueue(new TextEncoder().encode('{"choices":[]}'));
              controller.close();
            };
            const abort = () => {
              clearTimeout(timer);
              controller.error(request.signal.reason);
            };
            const timer = setTimeout(complete, 120);
            request.signal.addEventListener('abort', abort, { once: true });
          },
        }), { headers: { 'Content-Type': 'application/json' } });
      }
      if (state.unreadableStatus) {
        return new Response(new ReadableStream({
          start(controller) {
            controller.error(new Error('Fixture: provider body read failed'));
          },
        }), { status: state.unreadableStatus, headers: { 'Retry-After': '120' } });
      }
      return state.wait ? Response.json({ error: { code: 429 } }, {
        status: 429, headers: { 'Retry-After': '120' },
      }) : Response.json({ choices: [] });
    }
    if (pathname.includes('/statuses/') && request.method === 'POST') {
      const status = await request.json();
      if (status.context === context) {
        state.hold = status;
      } else {
        assert.match(status.context, /^openrabbit\/free-requests\/\d{4}-\d{2}-\d{2}$/);
        if (state.budgetWriteFails) return new Response(null, { status: 503 });
        const saved = { ...status, creator: { login: 'github-actions[bot]' } };
        state.budget.unshift(saved);
        return Response.json(state.invalidBudgetReceipt ? status : saved);
      }
      return Response.json(status);
    }
    if (pathname.endsWith('/statuses')) {
      return Response.json(state.hold ? [state.hold, ...state.budget] : state.budget);
    }
    if (pathname.endsWith('/reviews')) {
      if (request.method === 'POST') {
        const review = await request.json();
        state.published.push({ ...review, state: 'COMMENTED', user: { login: 'github-actions[bot]' } });
        return Response.json({ html_url: reviewUrl });
      }
      return Response.json(state.published);
    }
    assert.match(pathname, /\/pulls\/\d+$/);
    return Response.json({
      state: 'open', draft: false, ...changeSize,
      head: { sha: state.latest, repo: fork }, base: { ref: 'main', repo: fork },
    });
  }
  async function review({ llmApiUrl, llmApiKey, llmModel }) {
    assert.match(llmApiKey, /^[a-f0-9]{64}$/);
    if (state.probeUnauthorized) {
      for (const headers of [{}, { Authorization: 'Bearer invalid-fixture' }]) {
        const denied = await globalThis.fetch(`${llmApiUrl}/chat/completions`, {
          method: 'POST', headers, body: '{}', signal: AbortSignal.timeout(1500),
        });
        assert.equal(denied.status, 401);
        assert.equal(state.providerCalls, 0);
        assert.equal(state.budget.length, 0);
      }
    }
    for (let attempt = 0; attempt < (state.requestedCalls ?? 1); attempt++) {
      const response = await globalThis.fetch(`${llmApiUrl}/chat/completions`, {
        method: 'POST', headers: { Authorization: `Bearer ${llmApiKey}` },
        body: JSON.stringify({ model: llmModel, messages: [] }), signal: AbortSignal.timeout(1500),
      });
      state.relayStatus = response.status;
      if (!response.ok && !state.tryPartialReview) throw new Error('Review provider returned an error.');
    }
    if (state.reviewArrivesBeforePost) state.published.push({
      commit_id: head, state: 'COMMENTED', body: marker + 'Other review',
      user: { login: 'github-actions[bot]' }, html_url: reviewUrl,
    });
    await globalThis.fetch(reviewApiUrl, {
      method: 'POST', body: JSON.stringify({ commit_id: head, event: 'COMMENT', body: 'Review' }),
    });
  }
  const invoke = (mode = 'review') => run({ mode, env, fetch, review });
  return { state, env, invoke };
}

test('uses the configured free model for all PR sizes, including unknown size', async t => {
  const small = 'nvidia/nemotron-3.5-lightning:free';
  const large = 'nvidia/nemotron-3.5-lightning:free';
  const cases = [
    ['small diff', { changed_files: 2, additions: 20, deletions: 4 }, small],
    ['both small-diff limits', { changed_files: 10, additions: 400, deletions: 100 }, small],
    ['too many files', { changed_files: 11, additions: 5, deletions: 5 }, large],
    ['too many changed lines', { changed_files: 1, additions: 400, deletions: 101 }, large],
    ['missing statistics', { changed_files: 1, additions: 2 }, large],
    ['malformed statistics', { changed_files: 1, additions: -1, deletions: 0 }, large],
  ];
  for (const [label, size, model] of cases) {
    await t.test(label, async () => {
      const { state, invoke } = fixture(size);
      await invoke();
      assert.equal(JSON.parse(state.payloads[0]).model, model);
    });
  }
});

test('loopback relay denies missing and incorrect tokens before spending quota', async () => {
  const { state, invoke } = fixture();
  state.probeUnauthorized = true;
  assert.match(await invoke(), /OpenRabbit reviewed/);
  assert.equal(state.providerCalls, 1);
  assert.equal(state.budget[0].description, 'used:1');
});

test('the estimate does not block a large review with requests remaining', async () => {
  const { state, invoke } = fixture(largeChange);
  state.budget = [budgetStatus(38)];
  assert.equal(await invoke('check'), null);
  assert.equal(state.providerCalls, 0);
  assert.match(await invoke(), /OpenRabbit reviewed/);
  assert.equal(state.providerCalls, 1);
  assert.equal(state.budget[0].description, 'used:39');
  assert.equal(state.published.length, 1);
});

test('an exhausted daily budget prevents starting a review', async () => {
  const { state, invoke } = fixture(largeChange);
  state.budget = [budgetStatus(45)];
  assert.match(await invoke('check'), /no requests remain/);
  assert.match(await invoke(), /no requests remain/);
  assert.equal(state.providerCalls, 0);
  assert.deepEqual(state.published, []);
});

test('the request ceiling blocks over-budget calls and partial review publication', async () => {
  const { state, invoke } = fixture(smallChange);
  state.budget = [budgetStatus(41)];
  state.requestedCalls = 5;
  state.tryPartialReview = true;
  assert.match(await invoke(), /budget exhausted before review publication/);
  assert.equal(state.providerCalls, 4);
  assert.equal(state.relayStatus, 429);
  assert.equal(state.budget[0].description, 'used:45');
  assert.deepEqual(state.published, []);
});

test('quota accounting starts over on the next UTC day', async () => {
  const { state, invoke } = fixture(smallChange);
  const yesterday = new Date(Date.now() - 86_400_000).toISOString().slice(0, 10);
  state.budget = [budgetStatus(45, yesterday)];
  assert.match(await invoke(), /OpenRabbit reviewed/);
  assert.equal(state.budget[0].context, budgetContext(today()));
  assert.equal(state.budget[0].description, 'used:1');
});

test('untrusted or unwritable counts stop before spending quota', async () => {
  const invalid = fixture(smallChange);
  invalid.state.budget = [{ ...budgetStatus(1), creator: { login: 'another-user' } }];
  await assert.rejects(invalid.invoke(), /Invalid OpenRabbit free-request count/);
  assert.equal(invalid.state.providerCalls, 0);

  const unavailable = fixture(smallChange);
  unavailable.state.budgetWriteFails = true;
  await assert.rejects(unavailable.invoke(), /free-request count could not be saved/);
  assert.equal(unavailable.state.providerCalls, 0);
  assert.deepEqual(unavailable.state.published, []);

  const unconfirmed = fixture(smallChange);
  unconfirmed.state.invalidBudgetReceipt = true;
  await assert.rejects(unconfirmed.invoke(), /free-request count could not be saved/);
  assert.equal(unconfirmed.state.providerCalls, 0);
  assert.equal(unconfirmed.state.budget[0].description, 'used:1');
});

test('one 429 creates a shared hold and later PRs never reach the provider', async () => {
  const { state, env, invoke } = fixture();
  state.wait = true;
  assert.match(await invoke(), /hold recorded/);
  assert.equal(state.hold.context, context);
  assert.match(state.hold.description, /^until:\d{13}$/);
  assert.equal(state.providerCalls, 1);
  env.OPENRABBIT_PR = '78';
  assert.match(await invoke('check'), /hold active/);
  assert.match(await invoke(), /hold active/);
  assert.equal(state.providerCalls, 1);
  assert.deepEqual(state.published, []);
});

test('an expired hold allows one exact-head review and its receipt prevents duplicate calls', async () => {
  const { state, invoke } = fixture();
  state.hold = { context, description: `until:${Date.now() - 1}` };
  assert.equal(await invoke('check'), null);
  assert.equal(state.providerCalls, 0);
  assert.match(await invoke(), /OpenRabbit reviewed/);
  assert.equal(state.published[0].body, marker + 'Review');
  assert.equal(state.published[0].commit_id, head);
  assert.match(await invoke(), /already reviewed/);
  assert.equal(state.providerCalls, 1);
  assert.equal(state.published.length, 1);
});

test('a trusted final dispatch permits one additional review of the same head', async () => {
  const { state, env, invoke } = fixture();
  assert.match(await invoke(), /OpenRabbit reviewed/);
  env.GITHUB_EVENT_NAME = 'workflow_dispatch';
  env.GITHUB_REF = 'refs/heads/main';
  env.OPENRABBIT_FINAL_REVIEW = 'true';
  assert.equal(await invoke('check'), null);
  assert.match(await invoke(), /OpenRabbit reviewed/);
  assert.equal(state.published[1].body, marker + '<!-- romarr-openrabbit-phase:final -->\nReview');
  assert.equal(state.published[1].commit_id, head);
  assert.match(await invoke(), /already reviewed/);
  assert.equal(state.providerCalls, 2);
  assert.equal(state.published.length, 2);
});

test('a final dispatch needs an initial exact-head review and trusted ref', async () => {
  const { state, env, invoke } = fixture();
  env.GITHUB_EVENT_NAME = 'workflow_dispatch';
  env.GITHUB_REF = 'refs/heads/main';
  env.OPENRABBIT_FINAL_REVIEW = 'true';
  state.published.push({
    body: marker + 'Review',
    commit_id: 'a'.repeat(40),
    state: 'COMMENTED',
    user: { login: 'github-actions[bot]' },
  });
  assert.match(await invoke('check'), /requires an initial review/);
  env.GITHUB_REF = 'refs/heads/topic';
  await assert.rejects(invoke('check'), /manual dispatch on main/);
  assert.equal(state.providerCalls, 0);
});

test('a ready event with no previous review can start the first pass', async () => {
  const { env, invoke } = fixture();
  env.OPENRABBIT_FIRST_REVIEW = 'true';
  assert.equal(await invoke('check'), null);
});

test('ready events skip a previous review while a manual dispatch can review a changed head', async () => {
  const { state, env, invoke } = fixture();
  const previousHead = 'a'.repeat(40);
  state.published.push({
    body: marker + 'First review',
    commit_id: previousHead,
    state: 'COMMENTED',
    user: { login: 'github-actions[bot]' },
  });
  env.OPENRABBIT_FIRST_REVIEW = 'true';
  assert.equal(await invoke('check'), `OpenRabbit already reviewed ${previousHead}.`);
  assert.equal(state.providerCalls, 0);
  env.OPENRABBIT_FIRST_REVIEW = 'false';
  assert.equal(await invoke('check'), null);
});

test('a stale dispatch exits without contacting OpenRouter', async () => {
  const { state, invoke } = fixture();
  state.latest = 'a'.repeat(40);
  assert.match(await invoke(), /superseded/);
  assert.equal(state.providerCalls, 0);
});

test('an unreadable provider response returns a clean 502 without a retry or hold', async () => {
  const { state, invoke } = fixture();
  state.unreadableStatus = 200;
  await assert.rejects(invoke(), /OpenRabbit review failed. No automatic review rerun/);
  assert.equal(state.relayStatus, 502);
  assert.equal(state.providerCalls, 1);
  assert.equal(state.hold, null);
  assert.deepEqual(state.published, []);
});

test('an unreadable 429 response still records the provider hold from headers', async () => {
  const { state, invoke } = fixture();
  state.unreadableStatus = 429;
  assert.match(await invoke(), /hold recorded/);
  assert.equal(state.hold.context, context);
  assert.match(state.hold.description, /^until:\d{13}$/);
  assert.equal(state.relayStatus, 429);
  assert.equal(state.providerCalls, 1);
  assert.deepEqual(state.published, []);
});

test('a slow provider body can finish after the old relay deadline', async t => {
  const timeout = AbortSignal.timeout.bind(AbortSignal);
  t.mock.method(AbortSignal, 'timeout', ms => {
    if (ms === 180_000) return timeout(30);
    if (ms === 285_000) return timeout(1000);
    return timeout(ms);
  });
  const { state, invoke } = fixture();
  state.delayedBody = true;
  assert.match(await invoke(), /OpenRabbit reviewed/);
  assert.equal(state.providerCalls, 1);
  assert.equal(state.published.length, 1);
  assert.equal(state.hold, null);
});

test('an expired provider deadline fails cleanly without a retry or hold', async t => {
  const timeout = AbortSignal.timeout.bind(AbortSignal);
  t.mock.method(AbortSignal, 'timeout', ms => timeout(ms === 285_000 ? 30 : ms));
  const { state, invoke } = fixture();
  state.delayedBody = true;
  await assert.rejects(invoke(), /OpenRabbit review failed. No automatic review rerun/);
  assert.equal(state.relayStatus, 502);
  assert.equal(state.providerCalls, 1);
  assert.deepEqual(state.published, []);
  assert.equal(state.hold, null);
});

test('rate-limit diagnostics separate upstream capacity from account quota without logging provider text', async t => {
  const warn = t.mock.method(console, 'warn', () => {});
  const scenarios = [
    { source: 'upstream_provider_shared_pool', logged: 'upstream_provider_shared_pool', retryAfter: null },
    { source: 'openrouter_free_tier_per_minute', logged: 'openrouter_free_tier_per_minute', retryAfter: '120' },
    { source: 'openrouter_free_tier_daily', logged: 'openrouter_free_tier_daily', retryAfter: '120' },
    { source: 'unexpected sensitive provider text', logged: 'unclassified', retryAfter: null },
  ];
  for (const { source, logged, retryAfter } of scenarios) {
    const { state, invoke } = fixture();
    state.rateLimitResponse = Response.json({
      error: {
        code: 429,
        message: 'sensitive error body',
        metadata: { limit_source: source, raw: 'sensitive provider details' },
      },
    }, { status: 429, headers: retryAfter ? { 'Retry-After': retryAfter } : {} });
    assert.match(await invoke(), /hold recorded/);
    assert.equal(state.relayStatus, 429);
    assert.equal(state.providerCalls, 1);
    assert.deepEqual(state.published, []);
    if (retryAfter || source === 'upstream_provider_shared_pool') {
      assert.match(state.hold.description, /^until:\d{13}$/);
    }
    else assert.equal(state.hold.description, 'unknown');
    assert.match(await invoke('check'), /hold active/);
    assert.equal(state.providerCalls, 1);
    assert.deepEqual(warn.mock.calls.at(-1)?.arguments, [
      `OpenRouter rate limit (HTTP 429, source: ${logged}).`,
    ]);
  }
});

test('a confirmed upstream limit without reset gets a five-minute cooldown', () => {
  const body = { error: { code: 429, metadata: { limit_source: 'upstream_provider_shared_pool' } } };
  const response = new Response(null, { status: 429 });
  const ends = now + 300_000;
  const hold = rateLimit(response, body, now);
  assert.equal(hold, `until:${ends}`);
  assert.ok(holdReason(hold, false, ends - 1));
  assert.equal(holdReason(hold, false, ends), null);
  assert.equal(rateLimit(new Response(null, {
    status: 429, headers: { 'Retry-After': '600' },
  }), body, now), `until:${now + 600_000}`);
  assert.equal(rateLimit(response, {
    error: { code: 429, metadata: { limit_source: 'openrouter_free_tier_daily' } },
  }, now), 'unknown');
});

function stalledBody(request) {
  return new Response(new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode('{"choices":'));
      request.signal.addEventListener('abort', () => controller.error(request.signal.reason), { once: true });
    },
  }));
}

test('one stalled HTTP 200 body retries the same model request and posts only one review', async t => {
  const cases = [
    ['small diff', { changed_files: 2, additions: 20, deletions: 4 }, 'nvidia/nemotron-3.5-lightning:free'],
    ['large diff', { changed_files: 11, additions: 20, deletions: 4 }, 'nvidia/nemotron-3.5-lightning:free'],
  ];
  for (const [label, size, model] of cases) {
    await t.test(label, async t => {
      const timeout = AbortSignal.timeout.bind(AbortSignal);
      t.mock.method(AbortSignal, 'timeout', ms => timeout(ms === 250_000 ? 25 : ms));
      const { state, env, invoke } = fixture(size);
      env.OPENRABBIT_JOB_DEADLINE_MS = String(Date.now() + 600_000);
      state.providerPlan = (request, attempt) =>
        attempt === 1 ? stalledBody(request) : Response.json({ choices: [] });
      assert.match(await invoke(), /OpenRabbit reviewed/);
      assert.equal(state.providerCalls, 2);
      const request = JSON.stringify({ model, messages: [] });
      assert.deepEqual(state.payloads, [request, request]);
      assert.equal(state.budget[0].description, 'used:2');
      assert.equal(state.published.length, 1);
      assert.equal(state.hold, null);
    });
  }
});

test('two stalled bodies end the review without a third request', async t => {
  const timeout = AbortSignal.timeout.bind(AbortSignal);
  t.mock.method(AbortSignal, 'timeout', ms => timeout([250_000, 30_000].includes(ms) ? 25 : ms));
  const { state, env, invoke } = fixture();
  env.OPENRABBIT_JOB_DEADLINE_MS = String(Date.now() + 600_000);
  state.providerPlan = stalledBody;
  await assert.rejects(invoke(), /No automatic review rerun/);
  assert.equal(state.providerCalls, 2);
  assert.equal(state.relayStatus, 502);
  assert.deepEqual(state.published, []);
});

test('a 429 on the second attempt records a hold without further requests', async t => {
  const timeout = AbortSignal.timeout.bind(AbortSignal);
  t.mock.method(AbortSignal, 'timeout', ms => timeout(ms === 250_000 ? 25 : ms));
  const { state, env, invoke } = fixture();
  env.OPENRABBIT_JOB_DEADLINE_MS = String(Date.now() + 600_000);
  state.providerPlan = (request, attempt) => attempt === 1 ? stalledBody(request)
    : Response.json({ error: { code: 429 } }, { status: 429, headers: { 'Retry-After': '120' } });
  assert.match(await invoke(), /hold recorded/);
  assert.equal(state.providerCalls, 2);
  assert.equal(state.hold.context, context);
  assert.deepEqual(state.published, []);
});

test('an early socket close does not retry if the job lacks the retry budget', async () => {
  const { state, env, invoke } = fixture();
  env.OPENRABBIT_JOB_DEADLINE_MS = String(Date.now() + 100_000);
  state.providerPlan = () => new Response(new ReadableStream({
    start(controller) {
      controller.error(new Error('Fixture: socket closed', { cause: { code: 'UND_ERR_SOCKET' } }));
    },
  }));
  await assert.rejects(invoke(), /No automatic review rerun/);
  assert.equal(state.providerCalls, 1);
  assert.deepEqual(state.published, []);
});

test('a review posted during analysis prevents a second exact-head publication', async () => {
  const { state, invoke } = fixture();
  state.reviewArrivesBeforePost = true;
  assert.match(await invoke(), /already reviewed/);
  assert.equal(state.providerCalls, 1);
  assert.equal(state.published.length, 1);
  assert.equal(state.published[0].body, marker + 'Other review');
});
