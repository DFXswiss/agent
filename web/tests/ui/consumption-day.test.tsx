// U-WEB-consumption-day (KOR-35, 06-web.md section 5.2c): the test-run and job rows of the tab "Consumption" show their
// times with the date unless it is today, so they are built with a time that changes only when the local date does - a
// tick of the tab's clock within the day keeps those rows, a new day shows the dates anew. The session rows say
// relative words and take every tick (consumption-subscriptions.test.tsx).
import { renderHook } from '@testing-library/react';
import { expect, it } from 'vitest';
import { eventDay, localTimeZone } from '../../src/core/i18n';
import { useDayNow } from '../../src/ui/task-tabs/consumption/ConsumptionTab';

const options = { locale: 'en' as const, timeZone: localTimeZone() };

it('keeps the time of the rows within a day and takes the new one on the next day', () => {
  const morning = new Date(2026, 11, 2, 9, 0).getTime();
  const noon = new Date(2026, 11, 2, 12, 0).getTime();
  const tomorrow = new Date(2026, 11, 3, 9, 0).getTime();
  const { result, rerender } = renderHook(({ now }) => useDayNow(now), { initialProps: { now: morning } });
  expect(result.current).toBe(morning);
  rerender({ now: noon });
  expect(result.current).toBe(morning);
  rerender({ now: tomorrow });
  expect(result.current).toBe(tomorrow);
  rerender({ now: tomorrow + 1000 });
  expect(result.current).toBe(tomorrow);
});

it('names the local date of a time as the event times compare it', () => {
  expect(eventDay(new Date(2026, 11, 2, 9, 0).getTime(), options)).toBe(
    eventDay(new Date(2026, 11, 2, 23, 59).getTime(), options),
  );
  expect(eventDay(new Date(2026, 11, 2, 9, 0).getTime(), options)).not.toBe(
    eventDay(new Date(2026, 11, 3, 0, 0).getTime(), options),
  );
});
