import { randomBytes } from 'node:crypto';
import { once } from 'node:events';
import { appendFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const repository = 'TenchiMisaki/romarr';
const github = `https://api.github.com/repos/${repository}`;
const openrouter = 'https://openrouter.ai/api/v1';
const holdContext = 'openrabbit/openrouter-hold';
const budgetContextPrefix = 'openrabbit/free-requests/';
const freeReviewBudget = 45; // The remaining five of the default 50 are left for other clients.
// PR #60 installed OpenRabbit. Its commit keeps the account-wide hold across pushes and PRs.
const holdCommit = 'd4380ebbdd2e58d9b8682932da93dcc3b70afad7';
const upstreamCooldownMs = 5 * 60_000;
const relayBudgetMs = 285_000;
const retryTimeoutMs = 30_000;
const replyReserveMs = 5_000;
const maxRequestBytes = 16 * 1024 * 1024;
const reviewMarker = '<!-- romarr-openrabbit-review:v1 -->\n';
const finalReviewMarker = reviewMarker + '<!-- romarr-openrabbit-phase:final -->\n';

function resetTime(value) {
  if (!/^\d{10}([0-9]{3})?$/.test(String(value ?? ''))) return 0;
  const epoch = Number(value);
  return epoch < 1e12 ? epoch * 1000 : epoch;
}

export function rateLimit(response, payload, now = Date.now()) {
  const error = payload?.error ?? payload?.choices?.[0]?.error;
  const metadata = error?.metadata;
  if (response.status !== 429 && error?.code !== 429 &&
      error?.type !== 'rate_limit_exceeded' && error?.code !== 'rate_limit_exceeded' &&
      metadata?.error_type !== 'rate_limit_exceeded') return null;

  const headers = Object.fromEntries(Object.entries(metadata?.headers ?? {}).map(
    ([name, value]) => [name.toLowerCase(), String(value)],
  ));
  const retryTimes = [response.headers.get('retry-after'), headers['retry-after']].map(value => {
    if (!value) return 0;
    return /^\d+$/.test(value) ? now + Number(value) * 1000 : Date.parse(value);
  });
  const next = Math.max(
    ...retryTimes.filter(Number.isFinite),
    resetTime(response.headers.get('x-ratelimit-reset')),
    resetTime(headers['x-ratelimit-reset']),
  );
  if (next > now && next < 1e14) return `until:${next}`;
  if (metadata?.limit_source === 'upstream_provider_shared_pool') {
    return `until:${now + upstreamCooldownMs}`;
  }
  return 'unknown';
}

export function holdReason(description, recovered, now = Date.now()) {
  if (description === undefined || description === 'cleared') return null;
  if (description === 'unknown') return recovered ? null : 'provider recovery must be confirmed';
  const until = /^until:(\d{13})$/.exec(description);
  if (!until) throw new Error('Unrecognized stored OpenRouter hold.');
  return Number(until[1]) > now ? `until ${new Date(Number(until[1])).toISOString()}` : null;
}

function reviewPlan(pull) {
  const { changed_files: files, additions, deletions } = pull;
  const knownSize = [files, additions, deletions].every(count => Number.isSafeInteger(count) && count >= 0);
  const lines = additions + deletions;
  const small = knownSize && files <= 10 && lines <= 500;
  // OpenRabbit uses multiple passes for large diffs and may request extra source for each pass.
  const estimatedRequests = !knownSize ? 24 : small ? 4 : files <= 20 && lines <= 800 ? 8
    : Math.min(freeReviewBudget, Math.max(16, Math.ceil(lines / 400) + 4, Math.ceil(files / 3) + 4));
  // Use one available free text model for both diff sizes; size still controls the request budget.
  const model = 'nvidia/nemotron-3.5-lightning:free';
  return { estimatedRequests, model, small };
}

export async function run({ mode, env, fetch, review }) {
  const number = env.OPENRABBIT_PR;
  const head = env.OPENRABBIT_HEAD;
  const pullUrl = `${github}/pulls/${number}`;
  const reviewsUrl = `${pullUrl}/reviews`;
  if (env.GITHUB_REPOSITORY !== repository || !/^[1-9]\d*$/.test(number ?? '') ||
      !/^[a-f0-9]{40}$/.test(head ?? '') || !env.GITHUB_TOKEN) {
    throw new Error('Invalid OpenRabbit target or missing GitHub token.');
  }

  async function api(url, body) {
    const response = await fetch(url, {
      method: body ? 'POST' : 'GET',
      headers: {
        accept: 'application/vnd.github+json',
        authorization: `Bearer ${env.GITHUB_TOKEN}`,
        'content-type': 'application/json',
      },
      body: body ? JSON.stringify(body) : undefined,
      redirect: 'error',
      signal: AbortSignal.timeout(15_000),
    });
    if (!response.ok) throw new Error(`GitHub OpenRabbit state request failed (HTTP ${response.status}).`);
    return response;
  }

  async function getCurrentPull() {
    const pr = await (await api(pullUrl)).json();
    const current = pr.state === 'open' && pr.draft === false && pr.head?.sha === head &&
      pr.head.repo?.full_name === repository && pr.base?.repo?.full_name === repository &&
      pr.base.ref === 'main';
    return current ? pr : null;
  }

  const pull = await getCurrentPull();
  if (!pull) return 'PR is closed, draft, out of scope, or superseded.';
  const recovered = env.GITHUB_EVENT_NAME === 'workflow_dispatch' &&
    env.GITHUB_REF === 'refs/heads/main' && env.OPENRABBIT_PROVIDER_RECOVERED === 'true';

  async function findInPages(url, select, lastPage = () => false) {
    for (let page = 1; ; page += 1) {
      const response = await api(`${url}?per_page=100&page=${page}`);
      const entries = await response.json();
      const match = entries.find(select);
      if (match || lastPage(entries) || !response.headers.get('link')?.includes('rel="next"')) return match;
    }
  }

  const statusList = `${github}/commits/${holdCommit}/statuses`;
  const status = await findInPages(statusList, entry =>
    entry.context === holdContext);
  const reason = holdReason(status?.description, recovered);
  if (reason) return `OpenRouter hold active: ${reason}.`;

  const firstReview = env.OPENRABBIT_FIRST_REVIEW === 'true';
  const finalReview = env.OPENRABBIT_FINAL_REVIEW === 'true';
  // GITHUB_REF binds the dispatch to the trusted workflow on main; getCurrentPull checks the PR base.
  if (finalReview && (firstReview || env.GITHUB_EVENT_NAME !== 'workflow_dispatch' ||
      env.GITHUB_REF !== 'refs/heads/main')) {
    throw new Error('Final OpenRabbit reviews require a manual dispatch on main.');
  }

  const postedReview = entry => entry.state === 'COMMENTED' &&
    entry.user?.login === 'github-actions[bot]' && entry.body?.startsWith(reviewMarker);

  function existingReview() {
    return findInPages(reviewsUrl, entry =>
      postedReview(entry) && (firstReview || entry.commit_id === head) &&
      (!finalReview || entry.body.startsWith(finalReviewMarker)));
  }

  const existing = await existingReview();
  if (existing) return `OpenRabbit already reviewed ${existing.commit_id}.`;
  if (finalReview && !await findInPages(reviewsUrl, entry => postedReview(entry) &&
      entry.commit_id === head && !entry.body.startsWith(finalReviewMarker))) {
    return 'Final OpenRabbit review requires an initial review of this exact head.';
  }
  const plan = reviewPlan(pull);
  const utcDay = () => new Date(Date.now()).toISOString().slice(0, 10);
  let budget;
  async function loadBudget() {
    const day = utcDay();
    if (budget?.day === day) return;
    const context = budgetContextPrefix + day;
    const latest = await findInPages(statusList, entry => entry.context === context,
      entries => /^\d{4}-\d{2}-\d{2}T/.test(entries.at(-1)?.created_at ?? '') &&
        entries.at(-1).created_at.slice(0, 10) < day);
    if (latest && (latest.creator?.login !== 'github-actions[bot]' ||
        latest.state !== 'success' || !/^used:\d{1,2}$/.test(latest.description ?? '') ||
        Number(latest.description.slice(5)) > freeReviewBudget)) {
      throw new Error('Invalid OpenRabbit free-request count.');
    }
    budget = { day, context, used: latest ? Number(latest.description.slice(5)) : 0 };
  }

  await loadBudget();
  const remainingRequests = freeReviewBudget - budget.used;
  console.log(`OpenRabbit free-request budget: ${remainingRequests} tracked requests left; review estimates ${plan.estimatedRequests}.`);
  if (remainingRequests < plan.estimatedRequests) {
    return 'OpenRabbit deferred: tracked UTC daily budget below the estimated review request count.';
  }
  if (mode === 'check') return null;
  if (mode !== 'review' || !env.OPENROUTER_API_KEY) throw new Error('Missing OpenRouter API key.');

  async function saveHold(description) {
    await api(`${github}/statuses/${holdCommit}`, {
      state: 'success',
      context: holdContext,
      description,
      target_url: `https://github.com/${repository}/actions/runs/${env.GITHUB_RUN_ID}`,
    });
  }

  let hold;
  let persisted = false;
  let quotaExhausted = false;
  let deadlineExhausted = false;
  let quotaWriteFailed = false;
  let debitQueue = Promise.resolve();

  function debitFreeRequest() {
    // Workflow jobs share one concurrency group. Serialize debits within a job as well.
    const debit = debitQueue.then(async () => {
      if (quotaWriteFailed) throw new Error('OpenRabbit free-request count could not be saved.');
      await loadBudget();
      if (budget.used >= freeReviewBudget) return false;
      const used = budget.used + 1;
      try {
        const description = `used:${used}`;
        const saved = await (await api(`${github}/statuses/${holdCommit}`, {
          state: 'success', context: budget.context, description,
        })).json();
        if (saved.context !== budget.context || saved.description !== description ||
            saved.state !== 'success' || saved.creator?.login !== 'github-actions[bot]') {
          throw new Error('OpenRabbit free-request acknowledgement did not match.');
        }
      } catch (error) {
        quotaWriteFailed = true;
        throw error;
      }
      budget.used = used;
      return true;
    });
    debitQueue = debit.catch(() => {});
    return debit;
  }
  let reviewUrl;
  let outdated = false;
  let duplicate = false;
  let posting = false;
  let requestCount = 0;
  let retryCount = 0;
  const jobDeadline = resetTime(env.OPENRABBIT_JOB_DEADLINE_MS);
  const originalFetch = globalThis.fetch;
  // Use an ephemeral bearer token for the loopback relay; never expose the provider key.
  const relayToken = randomBytes(32).toString('hex');
  // OpenRabbit uses its own Undici fetch. Route that client through a loopback endpoint.
  const relay = createServer(async (request, reply) => {
    if (request.method !== 'POST' || request.url !== '/api/v1/chat/completions') {
      reply.writeHead(404).end();
      return;
    }
    if (request.headers.authorization !== `Bearer ${relayToken}`) {
      reply.writeHead(401).end();
      return;
    }
    try {
      if (hold || quotaExhausted || deadlineExhausted) {
        reply.writeHead(429).end();
        return;
      }
      if (!await getCurrentPull()) {
        outdated = true;
        reply.writeHead(409).end();
        return;
      }
      // Buffer once so a retry replays the exact request without logging its contents.
      const started = performance.now();
      const requestNumber = ++requestCount;
      const chunks = [];
      let size = 0;
      for await (const chunk of request) {
        size += chunk.length;
        if (size > maxRequestBytes) {
          reply.writeHead(413).end();
          return;
        }
        chunks.push(chunk);
      }
      const requestBody = Buffer.concat(chunks, size);
      const remaining = () => Math.floor(Math.min(
        relayBudgetMs - (performance.now() - started),
        jobDeadline ? jobDeadline - Date.now() : relayBudgetMs,
      ));
      const retryBudgeted = jobDeadline > 0 && remaining() >= relayBudgetMs - replyReserveMs;
      for (let attempt = 1; attempt <= 2; attempt += 1) {
        const available = remaining();
        if (available <= replyReserveMs) {
          deadlineExhausted = jobDeadline > 0 && jobDeadline - Date.now() <= replyReserveMs;
          throw new Error('Provider time budget exhausted.');
        }
        const timeout = attempt === 2 ? Math.min(retryTimeoutMs, available - replyReserveMs)
          : retryBudgeted ? Math.min(relayBudgetMs - retryTimeoutMs - replyReserveMs, available - replyReserveMs)
            : Math.min(relayBudgetMs, jobDeadline ? available - replyReserveMs : relayBudgetMs);
        if (!await debitFreeRequest()) {
          quotaExhausted = true;
          reply.writeHead(429).end();
          return;
        }
        const afterDebit = remaining();
        if (afterDebit <= replyReserveMs) {
          deadlineExhausted = jobDeadline > 0 && jobDeadline - Date.now() <= replyReserveMs;
          throw new Error('Provider time budget exhausted.');
        }
        const signal = AbortSignal.timeout(Math.min(timeout, afterDebit - replyReserveMs));
        const response = await fetch(`${openrouter}/chat/completions`, {
          method: 'POST',
          headers: {
            authorization: `Bearer ${env.OPENROUTER_API_KEY}`,
            'content-type': 'application/json',
          },
          body: requestBody,
          redirect: 'error',
          signal,
        });
        const headersMs = Math.round(performance.now() - started);
        let body;
        try {
          body = await response.text();
        } catch (error) {
          const socketClosed = error?.cause?.code === 'UND_ERR_SOCKET' ||
            error?.cause?.code === 'ECONNRESET';
          const reason = signal.aborted ? 'relay deadline expired'
            : socketClosed ? 'upstream socket closed' : 'body read failed';
          console.warn(`OpenRabbit request ${requestNumber}, attempt ${attempt}: body read failed (HTTP ${response.status}, ${reason}, headers ${headersMs}ms, total ${Math.round(performance.now() - started)}ms).`);
          if (retryBudgeted && attempt === 1 && response.status === 200 &&
              (signal.aborted || socketClosed) && remaining() > replyReserveMs + retryTimeoutMs / 2 && !hold) {
            if (!await getCurrentPull()) {
              outdated = true;
              reply.writeHead(409).end();
              return;
            }
            if (hold || remaining() <= replyReserveMs + retryTimeoutMs / 2) throw error;
            retryCount += 1;
            continue;
          }
          // A 429 can still carry a usable reset in its headers even if its body failed.
          if (response.status !== 429) throw error;
        }
        let payload;
        try {
          payload = JSON.parse(body);
        } catch {
          // A non-JSON body carries no embedded rate-limit metadata.
        }
        const limit = rateLimit(response, payload);
        if (limit) {
          const metadata = (payload?.error ?? payload?.choices?.[0]?.error)?.metadata;
          const source = [
            'openrouter_free_tier_daily',
            'openrouter_free_tier_per_minute',
            'upstream_provider_shared_pool',
          ].includes(metadata?.limit_source) ? metadata.limit_source : 'unclassified';
          console.warn(`OpenRouter rate limit (HTTP ${response.status}, source: ${source}).`);
          if (!hold) hold = limit;
          await saveHold(hold);
          persisted = true;
          reply.writeHead(429).end();
          return;
        }
        const elapsedMs = Math.round(performance.now() - started);
        console.log(`OpenRabbit request ${requestNumber}, attempt ${attempt}: read the provider response (HTTP ${response.status}, headers ${headersMs}ms, total ${elapsedMs}ms).`);
        reply.writeHead(response.status, { 'content-type': 'application/json' }).end(body);
        return;
      }
    } catch {
      if (jobDeadline > 0 && jobDeadline - Date.now() <= replyReserveMs) deadlineExhausted = true;
      reply.writeHead(502).end();
    }
  });
  relay.listen(0, '127.0.0.1');
  await once(relay, 'listening');
  const relayOrigin = `http://127.0.0.1:${relay.address().port}`;

  globalThis.fetch = async (input, init) => {
    const request = new Request(input, init);
    if (request.url.startsWith(`${relayOrigin}/`)) return originalFetch(input, init);
    if (request.url === reviewsUrl && request.method === 'POST') {
      if (posting) throw new Error('OpenRabbit review publication is already in progress.');
      posting = true;
      try {
        const body = await request.clone().json();
        if (body.commit_id !== head || body.event !== 'COMMENT') {
          outdated = true;
          throw new Error('PR head changed before publishing the OpenRabbit review.');
        }
        const existing = await existingReview();
        if (reviewUrl || existing) {
          if (!reviewUrl) {
            duplicate = true;
            reviewUrl = existing.html_url;
          }
          return Response.json({ html_url: reviewUrl });
        }
        if (jobDeadline > 0 && Date.now() >= jobDeadline) deadlineExhausted = true;
        if (hold || quotaExhausted || quotaWriteFailed || deadlineExhausted) {
          throw new Error('OpenRabbit stopped before the review could be completed.');
        }
        if (!await getCurrentPull()) {
          outdated = true;
          throw new Error('PR head changed before publishing the OpenRabbit review.');
        }
        const marked = new Request(request, { method: 'POST', body: JSON.stringify({
          ...body, body: (finalReview ? finalReviewMarker : reviewMarker) + body.body,
        }) });
        marked.headers.delete('content-length');
        const response = await fetch(marked);
        if (response.ok) reviewUrl = (await response.clone().json()).html_url;
        return response;
      } finally {
        posting = false;
      }
    }
    return fetch(input, init);
  };

  console.log(`OpenRabbit model: ${plan.model} (${plan.small ? 'small diff' : 'large or unknown diff'}).`);
  try {
    await review({
      owner: 'TenchiMisaki', repo: 'romarr', pullNumber: Number(number),
      githubToken: env.GITHUB_TOKEN, llmApiKey: relayToken,
      llmProvider: 'openrouter', llmApiUrl: `${relayOrigin}/api/v1`, llmModel: plan.model,
      reviewMode: 'summary', toneMode: 'balanced', reviewLens: 'default',
    });
  } catch {
    if (!hold && !outdated && !quotaExhausted && !quotaWriteFailed && !deadlineExhausted) {
      throw new Error('OpenRabbit review failed. No automatic review rerun.');
    }
  } finally {
    globalThis.fetch = originalFetch;
    relay.close();
    console.log(`OpenRabbit provider requests: ${requestCount}; request retries: ${retryCount}.`);
  }

  if (quotaWriteFailed) throw new Error('OpenRabbit free-request count could not be saved.');
  if (deadlineExhausted) return 'OpenRabbit review deadline reached before publication.';
  if (quotaExhausted) return 'OpenRabbit deferred: tracked UTC daily request budget exhausted before review publication.';
  if (hold && !persisted) throw new Error('OpenRouter limited the review, but hold verification failed.');
  if (hold) return `OpenRouter hold recorded: ${holdReason(hold, false) ?? 'reset reached'}.`;
  if (outdated) return 'PR head changed during review.';
  if (duplicate) return `OpenRabbit already reviewed ${head}.`;
  if (!reviewUrl) throw new Error('No OpenRabbit review publication receipt.');
  if (status?.description === 'unknown') await saveHold('cleared');
  return `OpenRabbit reviewed ${head}: ${reviewUrl}`;
}

async function main() {
  const mode = process.argv[2];
  const result = await run({
    mode,
    env: process.env,
    fetch: globalThis.fetch,
    review: async context => {
      const { runReview } = await import(
        new URL('../../../.openrabbit-source/dist/reviewer.js', import.meta.url)
      );
      await runReview(context);
    },
  });
  if (result) {
    console.log(result);
    if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, result + '\n');
    const exact = process.env.OPENRABBIT_HEAD;
    const conclusion = result.startsWith(`OpenRabbit reviewed ${exact}:`) ||
      result === `OpenRabbit already reviewed ${exact}.` ? 'success' :
      result === 'OpenRabbit review deadline reached before publication.' ? 'timed_out' : 'neutral';
    appendFileSync(process.env.GITHUB_OUTPUT, `conclusion=${conclusion}\n`);
  }
  if (mode === 'check') appendFileSync(process.env.GITHUB_OUTPUT, `eligible=${result === null}\n`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main().catch(error => {
    console.error(error.message);
    process.exitCode = 1;
  });
}
