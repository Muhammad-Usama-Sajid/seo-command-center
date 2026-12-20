// Build-time SEO gate: fails (exit 1) if any built page breaks a basic rule.
// Run after `astro build`; CI uses it to block merging a broken change.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';

const DIST = 'dist';
const files = [];
(function walk(dir) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p);
    else if (name.endsWith('.html')) files.push(p);
  }
})(DIST);

const problems = [];
const titles = new Map();
for (const file of files) {
  const html = readFileSync(file, 'utf8');
  const noindex = /<meta name="robots" content="[^"]*noindex/i.test(html);
  const title = /<title>([^<]*)<\/title>/i.exec(html)?.[1]?.trim();
  const say = (msg) => problems.push(`${file}: ${msg}`);
  if (!title) say('missing <title>');
  else if (!noindex) titles.set(title, [...(titles.get(title) ?? []), file]);
  if (!noindex) {
    if (!/<meta name="description" content="[^"]+"/i.test(html)) say('missing meta description');
    if (!/<link rel="canonical" href="https?:\/\/[^"]+"/i.test(html)) say('missing absolute canonical');
    const h1 = (html.match(/<h1[\s>]/gi) ?? []).length;
    if (h1 !== 1) say(`${h1} <h1> elements (want 1)`);
  }
  for (const m of html.matchAll(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/gi)) {
    try { JSON.parse(m[1]); } catch (e) { say(`invalid JSON-LD: ${e.message}`); }
  }
  for (const m of html.matchAll(/<img\b[^>]*>/gi)) if (!/\balt=/.test(m[0])) say(`img without alt: ${m[0].slice(0, 80)}`);
}
for (const [title, where] of titles) if (where.length > 1) problems.push(`duplicate title "${title}": ${where.join(', ')}`);

if (problems.length) {
  console.error(`SEO check failed (${problems.length}):\n- ` + problems.join('\n- '));
  process.exit(1);
}
console.log(`SEO check passed: ${files.length} pages.`);
