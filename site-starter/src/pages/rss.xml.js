import rss from '@astrojs/rss';
import { getCollection } from 'astro:content';
import seo from '../../seo.config.json';

export async function GET(context) {
  const posts = (await getCollection('blog', ({ data }) => !data.draft && !/noindex/i.test(data.robots ?? '')))
    .sort((a, b) => b.data.pubDate.valueOf() - a.data.pubDate.valueOf());
  return rss({
    title: `${seo.site.name} blog`,
    description: seo.site.description,
    site: context.site,
    items: posts.map((post) => ({
      title: post.data.title,
      description: post.data.description,
      pubDate: post.data.pubDate,
      link: `/blog/${post.id}/`,
    })),
  });
}
