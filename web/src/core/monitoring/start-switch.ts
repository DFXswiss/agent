// The switch of the device capacity on the start page (ADR-1291, feature `start_device_capacity`): on, the start page
// of net free shows the devices' "Net free over time" below the subscriptions' one and the hourly charts of the used
// device capacity, which the monitoring page shows as well. A module of its own, so the start page reads the switch
// without the monitoring code; the chart code (uPlot) loads only when a chart is drawn (06-web.md section 12.2).
import type { StoreState } from '../store';
import { DEVICE_CAPACITY_CHARTS, featureOn } from '../work/features';

export const START_DEVICE_CAPACITY = 'start_device_capacity';

/** Whether this hub has the hourly charts of the used device capacity switched on. */
export const startDeviceCapacityOn = (state: StoreState): boolean =>
  featureOn(state.config.config, START_DEVICE_CAPACITY);

/** Whether the start page shows the device capacity: the switch, and the routes of the device capacity charts
 *  (`device_capacity_charts`), whose "Net free over time" it shows. */
export const startDevicesOn = (state: StoreState): boolean =>
  startDeviceCapacityOn(state) && featureOn(state.config.config, DEVICE_CAPACITY_CHARTS);
