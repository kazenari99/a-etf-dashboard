// Dispatches the Pages workflow on a reliable schedule; GitHub's own cron is often hours
// late or dropped. Only a scheduled handler: no fetch handler, so nothing is exposed over HTTP.
export default {
  async scheduled(controller, env, ctx) {
    ctx.waitUntil(dispatch(env, controller.cron));
  },
};

async function dispatch(env, cron) {
  if (!env.GITHUB_TOKEN) throw new Error('GITHUB_TOKEN secret is not set');
  const url = `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${env.WORKFLOW}/dispatches`;
  for (let attempt = 1; attempt <= 3; attempt++) {
    const res = await fetch(url, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'a-etf-dashboard-trigger',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ ref: env.REF }),
    });
    // 204 No Content on success (200 if the API returns run details).
    if (res.ok) {
      console.log(`dispatched ${env.WORKFLOW}@${env.REF} (cron ${cron})`);
      return;
    }
    const detail = (await res.text()).slice(0, 300);
    // 4xx other than 429 is a configuration problem (token, scope, path): retrying won't help.
    if (res.status < 500 && res.status !== 429) {
      throw new Error(`dispatch failed: ${res.status} ${detail}`);
    }
    console.warn(`dispatch attempt ${attempt} failed: ${res.status} ${detail}`);
    await new Promise((r) => setTimeout(r, attempt * 5000));
  }
  throw new Error('dispatch failed after 3 attempts');
}
