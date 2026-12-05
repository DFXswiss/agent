// Probe page (WEB-01, 06-web.md section 10.2): mounts a uPlot chart exactly as the screens do, under the hub CSP. The
// spec checks that no `<style>` element appears and no CSP violation is reported. Results are written to data
// attributes, never to window globals. (There is no terminal view any more, KONZEPT E-46.)
import uPlot from 'uplot';
import 'uplot/dist/uPlot.min.css';

new uPlot(
  { width: 320, height: 160, series: [{}, { label: 'cpu', stroke: 'blue' }] },
  [
    [1, 2, 3],
    [10, 20, 15],
  ],
  document.getElementById('chart')!,
);
document.body.dataset.ready = '1';
