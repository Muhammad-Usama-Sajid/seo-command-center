// @ts-check
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { defineConfig } from 'astro/config';
import sitemap from '@astrojs/sitemap';

const seo = JSON.parse(readFileSync(new URL('./seo.config.json', import.meta.url), 'utf8'));

// Pages that must stay out of the sitemap: noindex, drafts, or canonicalised elsewhere.
// (SEO Command Center flags sitemap entries like these as errors.)
const ROUTES = [
  { dir: 'src/content/pages', url: (slug) => `/${slug}/` },
  { dir: 'src/content/blog', url: (slug) => `/blog/${slug}/` },
];

function walk(dir) {
  let out = [];
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) out = out.concat(walk(full));
    else if (/\.(md|mdx)$/.test(name)) out.push(full);
  }
  return out;
}

function excludedFromSitemap() {
  const excluded = new Set();
  for (const route of ROUTES) {
    let files = [];
    try { files = walk(route.dir); } catch { continue; }
    for (const file of files) {
      const fm = readFileSync(file, 'utf8').split(/^---\s*$/m)[1] ?? '';
      const robots = /^robots:\s*(.*)$/m.exec(fm)?.[1] ?? '';
      const canonical = /^canonical:\s*["']?([^"'\n]+)/m.exec(fm)?.[1]?.trim();
      const draft = /^draft:\s*true\s*$/m.test(fm);
      let slug = relative(route.dir, file).split(sep).join('/').replace(/\.(md|mdx)$/, '');
      slug = slug === 'index' ? '' : slug.replace(/\/index$/, '');
      const path = route.url(slug).replace(/\/+/g, '/');
      const self = new URL(path, seo.site.url).href;
      if (/noindex/i.test(robots) || draft || (canonical && canonical !== self)) excluded.add(self);
    }
  }
  return excluded;
}

const excluded = excludedFromSitemap();

export default defineConfig({
  site: seo.site.url,
  trailingSlash: 'always',
  build: { format: 'directory' },
  integrations: [sitemap({ filter: (page) => !excluded.has(page) })],
});
