import { describe, expect, it } from 'vitest';

import { assistantName, brandLetters, stripWake, wakeAliases, wakeRegex } from './assistantName';

describe('assistantName', () => {
  it('defaults to Ultron', () => {
    expect(assistantName(null)).toBe('Ultron');
    expect(assistantName({})).toBe('Ultron');
  });

  it('uses the configured name', () => {
    expect(assistantName({ assistant_name: 'Outlaw' })).toBe('Outlaw');
  });
});

describe('wake aliases', () => {
  it('keeps Ultron aliases by default', () => {
    const wake = wakeRegex('Ultron');
    expect(wake.test('Ultron what time is it')).toBe(true);
    expect(wake.test('hey ultron')).toBe(true);
    expect(wake.test('outlaw open chrome')).toBe(false);
  });

  it('accepts Outlaw, Ultron, and Whisper near-misses', () => {
    const wake = wakeRegex('Outlaw');
    expect(wake.test('Outlaw what time is it')).toBe(true);
    expect(wake.test('out law open chrome')).toBe(true);
    expect(wake.test('outlaws')).toBe(true);
    expect(wake.test('outlow please')).toBe(true);
    expect(wake.test('Ultron still works')).toBe(true);
    expect(wake.test('hello there')).toBe(false);
  });

  it('strips the wake word from the command', () => {
    const wake = wakeRegex('Outlaw');
    expect(stripWake('Outlaw, open Spotify', wake)).toBe('open Spotify');
    expect(stripWake('out law', wake)).toBe('Yes?');
  });

  it('lists Outlaw aliases including Ultron', () => {
    const aliases = wakeAliases('Outlaw').map((a) => a.toLowerCase());
    expect(aliases).toEqual(expect.arrayContaining(['outlaw', 'out law', 'outlaws', 'outlow', 'ultron']));
  });
});

describe('brandLetters', () => {
  it('dots the HUD brand', () => {
    expect(brandLetters('Ultron')).toBe('U·L·T·R·O·N');
    expect(brandLetters('Outlaw')).toBe('O·U·T·L·A·W');
  });
});
