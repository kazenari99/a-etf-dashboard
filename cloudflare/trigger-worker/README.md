# Pages workflow trigger (Cloudflare Worker)

GitHub's `schedule` trigger is often 8–13 hours late and sometimes skips whole days, so the
dashboard can fall behind. This Worker uses a Cloudflare Cron Trigger to call the GitHub API
and dispatch `.github/workflows/pages.yml` on `main`:

- 20:31 and 22:13 Beijing time, Monday–Friday (`31 12 * * MON-FRI`, `13 14 * * MON-FRI` UTC), after the 20:00 data-ready time.

The workflow skips a dispatched run when today's snapshot is already published, so the
GitHub cron and this Worker together still publish at most once per trading day. The Worker
has no HTTP handler; it only runs on its schedule.

## One-time setup (repository owner)

1. **Create a fine-grained token** at GitHub → Settings → Developer settings →
   Personal access tokens → Fine-grained tokens:
   - Resource owner: `kazenari99`
   - Repository access: *Only select repositories* → `a-etf-dashboard`
   - Repository permissions: **Actions: Read and write** (Metadata: Read-only is added
     automatically). Nothing else.
   - Pick an expiry and note it; the Worker stops dispatching when the token expires.
2. **Store it as a Worker secret** (never in `wrangler.toml` or code):

   ```bash
   cd cloudflare/trigger-worker
   npx wrangler login
   npx wrangler secret put GITHUB_TOKEN
   ```

   If Wrangler asks whether to create the Worker because it does not exist yet, answer yes.
3. **Deploy**:

   ```bash
   npx wrangler deploy
   ```

## Checking it works

- Cloudflare dashboard → Workers → `a-etf-dashboard-trigger` → Settings → Triggers lists the
  two crons; *Logs* (or `npx wrangler tail`) shows `dispatched pages.yml@main` or the error.
- GitHub → Actions → *Publish ETF dashboard* shows runs with event `workflow_dispatch`.
- A `401`/`403` error means the token expired or lacks Actions write on this repository;
  `404` means the repository/workflow path or the token's repository selection is wrong.

To rotate the token, create a new one and run `npx wrangler secret put GITHUB_TOKEN` again.
To stop the trigger, `npx wrangler delete` or remove the crons and redeploy.
