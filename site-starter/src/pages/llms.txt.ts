import type { APIRoute } from 'astro';
import { getCollection } from 'astro:content';
import seo from '../../seo.config.json';

// /llms.txt (llmstxt.org): a plain-Markdown map of the site for AI agents.
export const GET: APIRoute = async ({ site }) => {
  const indexable = (d: { robots?: string }) => !/noindex/i.test(d.robots ?? '');
  const pages = (await getCollection('pages', ({ data }) => indexable(data)));
  const posts = (await getCollection('blog', ({ data }) => !data.draft && indexable(data)))
    .sort((a, b) => b.data.pubDate.valueOf() - a.data.pubDate.valueOf());
  const link = (path: string) => new URL(path, site).href;
  const out = [`# ${seo.site.name}`, '', `> ${seo.site.description}`, '', '## Pages', ''];
  for (const p of pages) {
    const path = p.id === 'index' ? '/' : `/${p.id.replace(/\/index$/, '')}/`;
    out.push(`- [${p.data.title}](${link(path)})${p.data.description ? `: ${p.data.description}` : ''}`);
  }
  if (posts.length) {
    out.push('', '## Blog', '');
    for (const p of posts) out.push(`- [${p.data.title}](${link(`/blog/${p.id}/`)})${p.data.description ? `: ${p.data.description}` : ''}`);
  }
  return new Response(out.join('\n') + '\n', { headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
};
