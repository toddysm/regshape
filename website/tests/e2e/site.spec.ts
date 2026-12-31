/** Check production accessibility, content, native mobile navigation, links, and assets. */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Locator, type Page } from '@playwright/test';
import { findBySource, listPages, neighbours } from '../../src/navigation.mjs';
import { docsVersion, REPO_URL, SITE_ORIGIN } from '../../src/site.config.mjs';
import { resolveLink } from '../../src/lib/links.mjs';
import { description as markdownDescription, linkTargets } from '../../src/lib/markdown.mjs';
import { repoRoot, sitePath } from '../../src/lib/paths.mjs';

/** The theme's two supported persisted display overrides. */
type Mode = 'light' | 'dark';

const themeKey = 'toddysm-site-theme';
const wcag22AA = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22a', 'wcag22aa'];
const examples: Array<{ name: string; path: string; section?: string }> = [
  { name: 'Home', path: sitePath('') },
  { name: 'Get started', path: sitePath('get-started') },
  { name: 'guide', path: sitePath('guides/artifact-pull'), section: 'Guides' },
  { name: 'CLI page', path: sitePath('cli/manifest'), section: 'CLI' },
  { name: 'library page', path: sitePath('library/downloads'), section: 'Python library' },
];

/**
 * Open a production route after setting the persisted theme.
 * @param page Browser tab.
 * @param path Deployment-prefixed pathname.
 * @param mode Explicit light or dark override.
 * @returns Resolves after theme initialization and font loading.
 * @throws Navigation, storage, or theme assertion failures propagate.
 */
async function open(page: Page, path: string, mode: Mode): Promise<void> {
  await page.addInitScript(({ key, value }) => {
    localStorage.setItem(key, value);
  }, { key: themeKey, value: mode });
  await page.goto(path);
  await expect(page.locator('html')).toHaveAttribute('data-theme', mode);
  await page.evaluate(async () => {
    await document.fonts.ready;
  });
}

/**
 * Reach an element using forward keyboard navigation, not programmatic focus.
 * @param page Browser tab.
 * @param target Single intended focus stop.
 * @returns Resolves when the element receives focus.
 * @throws If the element is not reachable within 60 tab stops.
 */
async function tabTo(page: Page, target: Locator): Promise<void> {
  for (let count = 0; count < 60; count++) {
    await page.keyboard.press('Tab');
    if (await target.evaluate((element) => element === document.activeElement)) return;
  }
  throw new Error(`Element was not keyboard-reachable: ${target}`);
}

/**
 * Find a real authored link between published pages with a nonempty fragment.
 * @returns Source pathname and rewritten target URL from the shared resolver.
 * @throws If sources are invalid or no qualifying authored link exists.
 */
function crossPageFragment(): { source: string; target: string } {
  const root = repoRoot();
  const pages = listPages();
  const published = new Set(pages.map((page) => sitePath(page.path)));
  const siteOrigin = new URL(SITE_ORIGIN).origin;

  for (const source of pages) {
    const sourcePath = sitePath(source.path);
    const markdown = readFileSync(join(root, source.source), 'utf8');
    for (const link of linkTargets(markdown)) {
      if (link.kind !== 'link') continue;
      const href = resolveLink({ source: source.source, href: link.href, root, pages });
      const target = new URL(href, SITE_ORIGIN);
      if (
        target.origin === siteOrigin &&
        published.has(target.pathname) &&
        target.pathname !== sourcePath &&
        target.hash.length > 1
      ) {
        return { source: sourcePath, target: href };
      }
    }
  }
  throw new Error('Published Markdown must contain a real cross-page link with a heading fragment.');
}

for (const mode of ['light', 'dark'] as const) {
  for (const example of examples) {
    test(`${example.name} meets Web Content Accessibility Guidelines 2.2 A/AA in ${mode}`, async ({ page }) => {
      await open(page, example.path, mode);
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();

      const notice = page.getByRole('complementary', { name: 'Documentation version' });
      await expect(notice).toContainText(`RegShape ${docsVersion.label}`);
      await expect(notice).toContainText(
        `The latest release is ${docsVersion.latestRelease}.`,
      );
      await expect(notice.getByRole('link', { name: docsVersion.latestRelease, exact: true }))
        .toHaveAttribute('href', `${REPO_URL}/releases/tag/v${docsVersion.latestRelease}`);

      if (example.section) {
        const sidebar = page.getByRole('navigation', { name: `${example.section} pages`, exact: true });
        const current = sidebar.locator('a[aria-current="page"]');
        await expect(current).toHaveCount(1);
        await expect(current).toHaveAttribute('href', example.path);
      }

      const results = await new AxeBuilder({ page }).withTags(wcag22AA).analyze();
      expect(results.violations).toEqual([]);
    });
  }
}

test('Home preserves spaces around the break-mode tracking link', async ({ page }) => {
  await page.goto(sitePath(''));
  const sentence = page.getByRole('link', {
    name: 'the break-mode tracking issue',
    exact: true,
  }).locator('..');
  await expect(sentence).toContainText(
    'Follow the break-mode tracking issue for its status.',
    { useInnerText: true },
  );
});

test(`Get started preserves spaces in the ${docsVersion.latestRelease} command list`, async ({ page }) => {
  await page.goto(sitePath('get-started'));
  const commands = page.locator('main p').filter({
    hasText: 'In 0.1.1, the available commands and groups are',
  });
  await expect(commands).toHaveText(
    'In 0.1.1, the available commands and groups are auth, blob, catalog, docker, layout, manifest, ping, referrer, and tag.',
    { useInnerText: true },
  );
});

test('a production guide uses the description from its source Markdown', async ({ page }) => {
  const guide = findBySource('docs/guides/homebrew-install.md');
  if (!guide) {
    throw new Error('The Homebrew installation guide is not in the publication allowlist');
  }

  const markdown = readFileSync(join(repoRoot(), guide.source), 'utf8');
  await page.goto(sitePath(guide.path));
  await expect(page.locator('meta[name="description"]'))
    .toHaveAttribute('content', markdownDescription(markdown));
});

test('the skip link is the first keyboard stop and focuses main content', async ({ page }) => {
  await page.goto(sitePath(''));
  await page.keyboard.press('Tab');
  const skip = page.getByRole('link', { name: 'Skip to content', exact: true });
  await expect(skip).toBeFocused();
  await expect(skip).toBeInViewport();
  await page.keyboard.press('Enter');
  await expect(page.locator('main#main')).toBeFocused();
});

test('an authored cross-page fragment link lands on its rendered heading', async ({ page, baseURL }) => {
  const fragment = crossPageFragment();
  await page.goto(fragment.source);
  const link = page.locator(`main a[href=${JSON.stringify(fragment.target)}]`).first();
  await expect(link).toBeVisible();
  await link.click();

  const target = new URL(fragment.target, baseURL);
  await expect(page).toHaveURL(target.href);
  const id = decodeURIComponent(target.hash.slice(1));
  const heading = page.locator(
    `main :is(h1,h2,h3,h4,h5,h6)[id=${JSON.stringify(id)}]`,
  );
  await expect(heading).toHaveCount(1);
  await expect(heading).toBeInViewport();
});

for (const route of ['guides/artifact-pull', 'cli/manifest', 'library/downloads']) {
  test(`${route} has working section-scoped previous and next links`, async ({ page }) => {
    const adjacent = neighbours(route);
    if (!adjacent.previous || !adjacent.next) {
      throw new Error(`Pager fixture must have both neighbours: ${route}`);
    }

    const currentPath = sitePath(route);
    await page.goto(currentPath);
    const pager = page.getByRole('navigation', { name: 'Previous and next', exact: true });
    const previous = pager.locator(`a[href=${JSON.stringify(sitePath(adjacent.previous.path))}]`);
    const next = pager.locator(`a[href=${JSON.stringify(sitePath(adjacent.next.path))}]`);
    await expect(previous).toBeVisible();
    await expect(next).toBeVisible();
    await next.click();
    await expect.poll(() => new URL(page.url()).pathname).toBe(sitePath(adjacent.next.path));

    const back = page.getByRole('navigation', { name: 'Previous and next', exact: true })
      .locator(`a[href=${JSON.stringify(currentPath)}]`);
    await expect(back).toBeVisible();
    await back.click();
    await expect.poll(() => new URL(page.url()).pathname).toBe(currentPath);
  });
}

test('the production logo and local stylesheets load successfully under the base', async ({ page }) => {
  await page.goto(sitePath(''));
  const logo = page.locator('header img').first();
  await expect(logo).toBeVisible();
  await expect.poll(() => logo.evaluate((element) =>
    element instanceof HTMLImageElement && element.complete && element.naturalWidth > 0,
  )).toBe(true);

  const src = await logo.getAttribute('src');
  if (!src) throw new Error('Header logo must have a src attribute');
  const logoUrl = new URL(src, page.url());
  expect(logoUrl.origin).toBe(new URL(page.url()).origin);
  expect(logoUrl.pathname.startsWith(`${sitePath('')}`)).toBe(true);
  const logoResponse = await page.request.get(logoUrl.href);
  expect(logoResponse.status(), logoUrl.href).toBe(200);
  expect(logoResponse.headers()['content-type']).toMatch(/^image\//u);

  const hrefs = await page.locator('link[rel~="stylesheet"]').evaluateAll((elements) =>
    elements.map((element) => element.getAttribute('href')),
  );
  const styles: URL[] = [];
  for (const href of hrefs) {
    if (!href) throw new Error('Stylesheet link must have an href attribute');
    const url = new URL(href, page.url());
    if (url.origin === new URL(page.url()).origin) styles.push(url);
  }
  expect(styles.length).toBeGreaterThan(0);
  for (const style of styles) {
    expect(style.pathname.startsWith('/regshape/')).toBe(true);
    const response = await page.request.get(style.href);
    expect(response.status(), style.href).toBe(200);
    expect(response.headers()['content-type']).toMatch(/^text\/css/u);
  }
});

test.describe('375px viewport without JavaScript', () => {
  test.use({ viewport: { width: 375, height: 812 }, javaScriptEnabled: false });

  for (const example of examples) {
    test(`${example.name} has no horizontal page overflow`, async ({ page }) => {
      await page.goto(example.path);
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
      const dimensions = await page.evaluate(() => ({
        width: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth),
        viewport: document.documentElement.clientWidth,
      }));
      expect(dimensions.width).toBeLessThanOrEqual(dimensions.viewport);
    });
  }

  for (const example of examples.filter((entry) => entry.section)) {
    test(`${example.section} menu opens and navigates using only the keyboard`, async ({ page }) => {
      const route = listPages().find((entry) => sitePath(entry.path) === example.path)?.path;
      if (!route) throw new Error(`Mobile fixture must be published: ${example.path}`);
      const next = neighbours(route).next;
      if (!next) throw new Error(`Mobile fixture must have a next page: ${route}`);

      await page.goto(example.path);
      const summary = page.locator('summary').filter({ hasText: `${example.section} menu` });
      await expect(summary).toHaveCount(1);
      await expect(summary).toBeVisible();
      const menu = summary.locator('..');
      await expect(menu).not.toHaveAttribute('open', '');

      await tabTo(page, summary);
      await page.keyboard.press('Enter');
      await expect(menu).toHaveAttribute('open', '');

      const sidebar = menu.getByRole('navigation', {
        name: `${example.section} pages`,
        exact: true,
      });
      await expect(sidebar.locator('a[aria-current="page"]'))
        .toHaveAttribute('href', example.path);
      const destination = sidebar.getByRole('link', { name: next.label, exact: true });
      await expect(destination).toBeVisible();
      await tabTo(page, destination);
      await expect(destination).toBeFocused();
      await page.keyboard.press('Enter');
      await expect.poll(() => new URL(page.url()).pathname).toBe(sitePath(next.path));
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    });
  }
});
