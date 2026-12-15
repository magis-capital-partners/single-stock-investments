// Only a completed evaluation that advanced the local SQLite feed clock can
// refresh a running collector. Slow imports and archival work share the main
// loop, so they cannot be the only opportunity to report that progress.
export function evaluationHeartbeat({ publish, available, checkLease, onError, clock = Date.now }) {
  let state = 'starting', latest = null, sent = 0, attempted = 0;
  let pending = null, transitioning = false;

  async function running(at) {
    checkLease();
    attempted = clock();
    await publish('running', null, at);
    sent = Date.parse(at);
  }

  function advanced(at) {
    const time = Date.parse(at);
    if (!Number.isFinite(time) || time <= Date.parse(latest) || time > clock()) return;
    latest = at;
    if (state !== 'running' || transitioning || pending || !available()) return;
    if (time - sent < 60000 || clock() - attempted < 30000) return;
    // Never hold the evaluation loop on a remote write. Drop overlapping
    // pulses rather than queueing old timestamps behind a slow response.
    pending = running(at).catch(onError).finally(() => { pending = null; });
  }

  // Lifecycle transitions come from the single watch loop. They take priority
  // and drain an in-flight pulse before changing state or releasing ownership.
  async function report(status, error = null) {
    transitioning = true;
    try {
      if (pending) await pending;
      if (status === 'running') {
        if (!latest || !available()) return;
        if (state === 'running' && Date.parse(latest) - sent < 60000) return;
        await running(latest);
      } else {
        if (status === 'degraded') latest = null;
        state = status;
        await publish(status, error);
        return;
      }
      state = status;
    } finally {
      transitioning = false;
    }
  }

  return { advanced, report };
}
