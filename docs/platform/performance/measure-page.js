// The page budget of 06-web.md section 12.2a, measured as a signed-in member sees it, in any browser and environment.
// Open the page (here /subscriptions), reload it, wait until it shows its content, then paste this whole file into the
// developer console. It only reads: the browser's own timings of the load (document, every asset and API request with
// its start, its duration, the time to its first byte and the hub's own time of `Server-Timing`, and its size), then it
// opens /settings and the measured page again inside the app three times and times each until `SHOWN` is visible,
// with the requests of each visit. It prints one text block to copy; IDs and times in addresses are replaced by `{id}`
// and `…`. For another page set `SHOWN` to a selector of its content.
(async () => {
  const SHOWN = '[data-testid="subscriptions.overview"], [data-testid="subscriptions.empty"]';
  const strip = (url) =>
    url
      .replace(location.origin, '')
      .replace(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/g, '{id}')
      .replace(/(since|until|before|after)=[^&]+/g, '$1=…');
  const cell = (value, width) => String(value).padStart(width);
  const row = (entry, origin) => {
    const hub = (entry.serverTiming || []).find((timing) => timing.name === 'hub');
    return [
      strip(entry.name).slice(0, 72).padEnd(72),
      cell(Math.round(entry.startTime - origin), 6),
      cell(Math.round(entry.duration), 6),
      cell(entry.responseStart > 0 ? Math.round(entry.responseStart - entry.requestStart) : '-', 6),
      cell(hub ? Math.round(hub.duration) : '-', 6),
      cell(Math.round(entry.encodedBodySize / 1024), 6),
    ].join(' ');
  };
  const head = `${'request'.padEnd(72)}  start     ms   ttfb    hub    KiB`;
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const shown = () => {
    const element = document.querySelector(SHOWN);
    return element !== null && element.getBoundingClientRect().height > 0;
  };
  const until = (test) =>
    new Promise((resolve) => {
      const start = performance.now();
      const tick = () => {
        if (test()) resolve(performance.now() - start);
        else if (performance.now() - start > 30_000) resolve(null);
        else requestAnimationFrame(tick);
      };
      tick();
    });
  const go = (to) => {
    history.pushState({}, '', to);
    dispatchEvent(new PopStateEvent('popstate', { state: {} }));
  };
  const navigation = performance.getEntriesByType('navigation')[0];
  const out = [`${location.host} ${new Date().toISOString()} ${navigator.userAgent}`];
  out.push(
    `load: document ttfb ${Math.round(navigation.responseStart - navigation.requestStart)} ms, ` +
      `dom ${Math.round(navigation.domInteractive)} ms, load ${Math.round(navigation.loadEventEnd)} ms`,
  );
  out.push(head, ...performance.getEntriesByType('resource').map((entry) => row(entry, 0)));
  const target = location.pathname + location.search;
  for (let visit = 1; visit <= 3; visit += 1) {
    go(target.startsWith('/settings') ? '/notifications' : '/settings');
    await wait(2500);
    performance.clearResourceTimings();
    const origin = performance.now();
    go(target);
    const ms = await until(shown);
    await wait(3000);
    out.push(`in-app visit ${visit}: content after ${ms === null ? 'more than 30 s' : `${Math.round(ms)} ms`}`);
    out.push(head, ...performance.getEntriesByType('resource').map((entry) => row(entry, origin)));
  }
  console.log(out.join('\n'));
  return 'done: copy the block above';
})();
