// U-WEB-ui-choices: whether a text is the one searched for (`isWhole`), as the search itself compares them: the case and
// the white space make no difference, and an empty search is no text at all.
import { describe, expect, it } from 'vitest';
import { isWhole, matching } from '../../src/ui/lists/choices';

describe('isWhole', () => {
  it.each(['', ' ', ' \t\n'])('is never true for the blank search %j', (query) => {
    expect(isWhole('', query, 'en')).toBe(false);
    expect(isWhole(' ', query, 'en')).toBe(false);
    expect(isWhole('Team 1', query, 'en')).toBe(false);
  });

  it.each([
    ['Team 1', 'Team 1'],
    ['Team 1', '  tEAM \t 1 '],
    [' Team   1', 'team 1'],
    ['ÜBERSICHT', 'übersicht'],
  ])('takes %j for the search %j, which it looks like', (text, query) => {
    expect(isWhole(text, query, 'de')).toBe(true);
    expect(matching([text], (item) => [item], query, 'de')).toEqual([text]);
  });

  it('compares the case by the language of the page', () => {
    expect(isWhole('IĞDIR', 'ığdır', 'tr')).toBe(true);
    expect(isWhole('IĞDIR', 'ığdır', 'en')).toBe(false);
  });

  it.each([
    ['Team 10', 'Team 1'],
    ['Team 1', 'Team 10'],
    ['Team 1', 'Team1'],
    ['', 'Team 1'],
  ])('is false for %j and the search %j', (text, query) => expect(isWhole(text, query, 'en')).toBe(false));
});
