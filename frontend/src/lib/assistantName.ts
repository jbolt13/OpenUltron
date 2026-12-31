/** Configurable HUD name and wake-word aliases. Default remains Ultron. */

export const DEFAULT_ASSISTANT_NAME = 'Ultron';

const ULTRON_ALIASES = ['ultron', 'ultrons', 'ultran', 'altron', 'alltron', 'all tron', 'ul tron', 'ultra on'];
const OUTLAW_ALIASES = ['outlaw', 'outlaws', 'out law', 'out-law', 'outlow', 'out low'];

export type AssistantIdentity = {
  assistant_name?: string;
  wake_aliases?: string[];
  hud_accent?: string;
  kokoro_voice?: string;
  brand?: string;
};

let currentName = DEFAULT_ASSISTANT_NAME;

export function setAssistantName(name: string): void {
  currentName = name.trim() || DEFAULT_ASSISTANT_NAME;
}

export function assistantName(id?: AssistantIdentity | null): string {
  const n = (id?.assistant_name || '').trim();
  return n || currentName || DEFAULT_ASSISTANT_NAME;
}

export function brandLetters(name: string): string {
  return name
    .toUpperCase()
    .split('')
    .filter((ch) => /[A-Z0-9]/.test(ch))
    .join('·');
}

export function wakeAliases(name: string, extra: string[] = []): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  const add = (phrase: string) => {
    const key = phrase.trim().toLowerCase().replace(/[\s-]+/g, ' ');
    if (!key || seen.has(key)) return;
    seen.add(key);
    out.push(phrase.trim());
  };
  add(name);
  for (const a of ULTRON_ALIASES) add(a);
  if (name.trim().toLowerCase() === 'outlaw') for (const a of OUTLAW_ALIASES) add(a);
  for (const a of extra) add(a);
  return out.sort((a, b) => b.length - a.length);
}

function aliasSource(aliases: string[]): string {
  return aliases
    .map((a) =>
      a
        .split(/[\s-]+/)
        .filter(Boolean)
        .map((p) => p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
        .join('[\\s-]+'),
    )
    .join('|');
}

export function wakeRegex(name: string, extra: string[] = []): RegExp {
  return new RegExp(`\\b(?:${aliasSource(wakeAliases(name, extra))})\\b`, 'i');
}

export function stripWake(said: string, wake: RegExp): string {
  return said.replace(new RegExp(`^.*?${wake.source}[,.!?]?\\s*`, 'i'), '') || 'Yes?';
}
