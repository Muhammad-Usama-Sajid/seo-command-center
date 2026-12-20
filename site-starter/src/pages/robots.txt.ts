import type { APIRoute } from 'astro';
import seo from '../../seo.config.json';

// robots.txt generated from seo.config.json so AI-crawler policy lives in one place.
export const GET: APIRoute = ({ site }) => {
  const blocked = Object.entries(seo.aiCrawlers)
    .filter(([bot, allowed]) => !bot.startsWith('$') && allowed === false)
    .map(([bot]) => bot);
  const lines = ['User-agent: *', 'Allow: /', ''];
  for (const bot of blocked) lines.push(`User-agent: ${bot}`, 'Disallow: /', '');
  lines.push(`Sitemap: ${new URL('/sitemap-index.xml', site).href}`, '');
  return new Response(lines.join('\n'), { headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
};
