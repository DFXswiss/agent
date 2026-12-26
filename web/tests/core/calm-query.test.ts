// U-WEB-calm-query (ADR-796, C4, C5 and D-796-4): the state of a calm sub-page in its address – order and filters as
// query keys, the search text in the fragment, which a browser never sends.
import { describe, expect, it } from 'vitest';
import {
  activeKeys,
  addressWith,
  FRAGMENT_KEYS,
  QUERY_TEXT_KEY,
  readAddress,
  searchMatches,
  SEARCH_KEY,
  SORT_KEY,
  withAddress,
  withQuery,
} from '../../src/core/calm/query';

describe('calm query', () => {
  it('names the keys of the search and the order', () => {
    expect([SEARCH_KEY, SORT_KEY]).toEqual(['q', 'sort']);
  });

  it('sets, replaces and removes keys without touching the others or the input', () => {
    const params = new URLSearchParams('tab=ci&state=open&old=1');
    const next = withQuery(params, { state: 'closed now', old: null, sort: 'name', owner: '' });
    expect(next.toString()).toBe('tab=ci&state=closed+now&sort=name');
    expect(params.toString()).toBe('tab=ci&state=open&old=1');
    expect(withQuery(next, { sort: '' }).toString()).toBe('tab=ci&state=closed+now');
    expect(withQuery(next, {}).toString()).toBe(next.toString());
  });

  it('reads the search text from the fragment and every other key from the query', () => {
    const address = { search: '?q=in-the-query&state=open&other=1', hash: '#q=a%20b&state=in-the-fragment' };
    expect(readAddress(address, ['q', 'state', 'owner'])).toEqual({ q: 'a b', state: 'open', owner: '' });
    expect(readAddress({ search: '', hash: '' }, ['q', 'sort'])).toEqual({ q: '', sort: '' });
    expect(readAddress({ search: '?sort=name', hash: '' }, [])).toEqual({});
  });

  it('writes the search text to the fragment and every other key to the query', () => {
    const address = { search: '?tab=ci&state=open', hash: '' };
    const searched = withAddress(address, { q: 'Büro Zürich', state: 'closed', sort: 'name' });
    expect(searched).toEqual({ search: '?tab=ci&state=closed&sort=name', hash: '#q=B%C3%BCro+Z%C3%BCrich' });
    expect(address).toEqual({ search: '?tab=ci&state=open', hash: '' });
    // a change of the query keeps the fragment, a change of the fragment keeps the query
    expect(withAddress(searched, { sort: null })).toEqual({ search: '?tab=ci&state=closed', hash: searched.hash });
    expect(withAddress(searched, { q: 'x' })).toEqual({ search: searched.search, hash: '#q=x' });
    // removing the last key of a part leaves the part empty
    expect(withAddress(searched, { q: null, tab: null, state: '', sort: null })).toEqual({ search: '', hash: '' });
    expect(withAddress({ search: '', hash: '#q=a&part=2' }, { q: '' })).toEqual({ search: '', hash: '#part=2' });
    expect(withAddress({ search: '', hash: '' }, {})).toEqual({ search: '', hash: '' });
  });

  it('keeps the text of a query of the query language in the fragment beside the search text (WM-11)', () => {
    expect(QUERY_TEXT_KEY).toBe('query');
    expect([...FRAGMENT_KEYS]).toEqual([SEARCH_KEY, QUERY_TEXT_KEY]);
    const address = { search: '?query=in-the-query&state=open', hash: '#query=assignee%20%3D%20Ada&q=x' };
    expect(readAddress(address, ['query', 'q', 'state'])).toEqual({ query: 'assignee = Ada', q: 'x', state: 'open' });
    // both texts go to the fragment in one change, every other key to the query; the query of the address keeps none
    const written = withAddress({ search: '?state=open', hash: '' }, { query: 'title ~ "Büro"', q: 'a', sort: 'name' });
    expect(written).toEqual({ search: '?state=open&sort=name', hash: '#query=title+%7E+%22B%C3%BCro%22&q=a' });
    expect(written.search).not.toContain('query');
    expect(withAddress(written, { query: null })).toEqual({ search: written.search, hash: '#q=a' });
  });

  it('adds the filters of a page to the address a link leads to', () => {
    expect(addressWith('/all', {})).toBe('/all');
    expect(addressWith('/all', { state: 'open', owner: null, sort: '' })).toBe('/all?state=open');
    // what the address holds stays unless a filter replaces or removes it; the search text goes to the fragment
    expect(addressWith('/all?tab=ci&state=old#part=2', { state: 'open', q: 'a b' })).toBe(
      '/all?tab=ci&state=open#part=2&q=a+b',
    );
    expect(addressWith('/all?state=old#q=x', { state: null, q: null })).toBe('/all');
  });

  it('lists the keys that have a value, in their order', () => {
    expect(activeKeys({ q: '', state: 'open', owner: 'me' }, ['owner', 'q', 'state', 'missing'])).toEqual([
      'owner',
      'state',
    ]);
  });

  it('matches a search anywhere in the text, trimmed and without case, by locale', () => {
    expect(searchMatches('Zürich Hauptsitz', '  ZÜRICH ', 'de')).toBe(true);
    expect(searchMatches('Zürich Hauptsitz', 'sitz', 'en')).toBe(true);
    expect(searchMatches('Zürich Hauptsitz', 'bern', 'en')).toBe(false);
    expect(searchMatches('anything', '   ', 'en')).toBe(true);
  });
});
