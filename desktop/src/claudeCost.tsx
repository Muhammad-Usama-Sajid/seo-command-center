import { useEffect, useState } from 'react';
import { claudeApi, type ClaudeInfo } from './api';

/** Plain words: which account Claude Code would run on, and who pays. Shown before anything starts Claude. */
export function claudeCostText(info: ClaudeInfo | null): string {
  if (!info) return '';
  if (!info.installed) return "Claude Code isn't installed on this PC, so Claude won't run.";
  return info.account === 'api_key'
    ? 'Claude runs with the ANTHROPIC_API_KEY set on this PC. Anthropic bills it per use.'
    : 'Claude runs on the Claude Code login on this PC. It counts against your Claude plan.';
}

/** Which Claude account this PC would use (null while loading). */
export function useClaudeInfo(): ClaudeInfo | null {
  const [info, setInfo] = useState<ClaudeInfo | null>(null);
  useEffect(() => { claudeApi.info().then(setInfo).catch(() => setInfo(null)); }, []);
  return info;
}

/** For buttons that take screenshots: whether Claude Code then reviews them, and on which account. */
export function designReviewNote(info: ClaudeInfo | null, when = 'Afterwards'): string {
  if (!info) return '';
  if (!info.installed) return `${when}, screenshots are taken for the UI/UX review (free, no AI). Claude Code isn't installed, so there is no Claude design review.`;
  return `${when}, Claude Code reviews the design screenshots. ${claudeCostText(info)}`;
}
