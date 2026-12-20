import { defineCollection } from 'astro:content';
import { glob } from 'astro/loaders';
import { z } from 'astro/zod';

// Frontmatter keys SEO Command Center edits through approved proposals:
//   title, description, heading, canonical, robots, schema
// Keep these names; the engine's Git adapter maps to them.
const seoFields = {
  title: z.string().min(1).max(120),
  description: z.string().max(320).optional(),
  heading: z.string().optional(),         // visible H1; defaults to title
  canonical: z.string().url().optional(), // defaults to the page's own URL
  robots: z.string().optional(),          // e.g. "noindex, follow"
  schema: z.union([z.record(z.string(), z.any()), z.array(z.record(z.string(), z.any()))]).optional(),
  image: z.string().optional(),           // social share image path
};

const pages = defineCollection({
  loader: glob({ pattern: '**/*.{md,mdx}', base: './src/content/pages' }),
  schema: z.object({ ...seoFields, nav: z.boolean().default(false) }),
});

const blog = defineCollection({
  loader: glob({ pattern: '**/*.{md,mdx}', base: './src/content/blog' }),
  schema: z.object({
    ...seoFields,
    pubDate: z.coerce.date(),
    updatedDate: z.coerce.date().optional(),
    author: z.string().default('default'), // key in seo.config.json "authors"
    draft: z.boolean().default(false),
    tags: z.array(z.string()).default([]),
  }),
});

export const collections = { pages, blog };
