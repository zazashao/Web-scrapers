"""
Queerspace Magazine scraper — collects article links, headlines, and full
article text from queerspacemagazine.com, saving each article as a .txt
file (plus one combined corpus file).

Intended use: personal research / corpus-building, not redistribution of
the scraped content. Please check queerspacemagazine.com/robots.txt and
the site's terms yourself before running this at scale, and keep the
delay between requests set to something polite (1-2 seconds is default).

Usage:
    pip install requests beautifulsoup4
    python scrape_queerspace.py --max-articles 50 --output-dir queerspace_corpus

Arguments:
    --max-pages     max listing pages to crawl (default: crawl until none left)
    --max-articles  stop after collecting this many articles (optional)
    --output-dir    folder to save .txt files into (default: queerspace_corpus)
    --delay         seconds to wait between requests (default: 1.5)
    --start-page    which listing page to start from (default: 1)
"""

import argparse
import re
import time
import sys
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://queerspacemagazine.com"
LISTING_URL = "https://queerspacemagazine.com/stories/"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; QueerspaceCorpusResearchBot/1.0; "
                  "personal research use)"
}

# Article URLs are single root-level slugs, e.g. /some-article-title/
ARTICLE_URL_RE = re.compile(r"^https://queerspacemagazine\.com/([a-zA-Z0-9\-]+)/?$")
NON_ARTICLE_SLUGS = {
    "stories", "about", "category", "author", "page", "tag",
    "wp-content", "privacy-policy", "contact", "",
}

BODY_END_MARKERS = ["PREV POST", "NEXT POST", "Copyright \u00a9", "Copyright ©"]

# e.g. "Aug 2, 2023" or "August 2, 2023"
DATE_RE = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},\s+\d{4}\b"
)
BYLINE_RE = re.compile(r"^By\s+(.+)$", re.IGNORECASE)


def slugify(url: str) -> str:
    slug = url.rstrip("/").split("/")[-1]
    return re.sub(r"[^a-zA-Z0-9\-_]", "", slug)[:150] or "untitled"


def get_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(HEADERS)
    return session


def collect_article_links(session: requests.Session, start_page: int,
                           max_pages: int, delay: float) -> list:
    """Crawl listing pages, return [(url, headline), ...] deduplicated by URL.
    Stops when a page 404s or has no article links (end of pagination)."""
    seen = {}
    for page in range(start_page, max_pages + 1):
        url = LISTING_URL if page == 1 else f"{LISTING_URL}page/{page}/"
        print(f"Listing page {page}: {url}")
        try:
            resp = session.get(url, timeout=20)
            if resp.status_code == 404:
                print("  404 — no more pages, stopping.")
                break
            resp.raise_for_status()
        except requests.RequestException as e:
            print(f"  Failed to fetch listing page {page}: {e}")
            break

        soup = BeautifulSoup(resp.text, "html.parser")
        found_this_page = 0
        for a in soup.find_all("a", href=True):
            href = urljoin(BASE_URL, a["href"]).split("?")[0].split("#")[0]
            m = ARTICLE_URL_RE.match(href)
            if not m:
                continue
            slug = m.group(1).lower()
            if slug in NON_ARTICLE_SLUGS or slug.startswith("page"):
                continue

            text = a.get_text(strip=True)
            if len(text) > 8 and text.lower() not in ("read full story", "read more"):
                if href not in seen or len(text) > len(seen[href]):
                    seen[href] = text
            elif href not in seen:
                seen[href] = ""
            found_this_page += 1

        if found_this_page == 0:
            print("  No article links found on this page — stopping.")
            break

        time.sleep(delay)

    return [(url, headline) for url, headline in seen.items() if headline]


def _normalize(s: str) -> str:
    """Normalize quotes/dashes so og:title text reliably matches the
    rendered page text even when curly vs. straight punctuation differs."""
    replacements = {
        "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
        "\u2013": "-", "\u2014": "-", "\u00a0": " ",
    }
    for old, new in replacements.items():
        s = s.replace(old, new)
    return re.sub(r"\s+", " ", s.strip().lower())


def scrape_article(session: requests.Session, url: str) -> dict:
    resp = session.get(url, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    # Title: prefer <meta property="og:title"> — reliably the exact
    # article title with no site-logo/nav pollution.
    title = ""
    meta_title = soup.find("meta", attrs={"property": "og:title"})
    if meta_title and meta_title.get("content"):
        title = meta_title["content"].strip()
    if not title and soup.title:
        title = re.sub(r"\s*\|\s*Queerspace Magazine\s*$", "", soup.title.get_text(strip=True))
    if not title:
        for tag_name in ("h1", "h2"):
            h = soup.find(tag_name)
            if h and len(h.get_text(strip=True)) > 4:
                title = h.get_text(strip=True)
                break

    # Work on the whole page's flattened text, anchored by the reliable
    # title match — avoids guessing which <article>/<div> is the real
    # content container, which can silently pick up nav widgets instead.
    raw_text = soup.body.get_text("\n", strip=True) if soup.body else ""
    lines = [ln for ln in raw_text.split("\n") if ln.strip()]

    title_idx = -1
    title_norm = _normalize(title)
    for i, line in enumerate(lines):
        if _normalize(line) == title_norm:
            title_idx = i
            break
    if title_idx == -1:
        for i, line in enumerate(lines):
            if len(title_norm) > 10 and title_norm[:30] in _normalize(line):
                title_idx = i
                break
    body_start_idx = title_idx + 1 if title_idx >= 0 else 0

    # Author: find the "By NAME" byline heading, searching after the title
    author = ""
    search_start = body_start_idx
    for i in range(search_start, min(search_start + 5, len(lines))):
        m = BYLINE_RE.match(lines[i])
        if m:
            author = m.group(1).strip()
            body_start_idx = i + 1
            break

    # Date: search near the top of the page for a date pattern
    date = ""
    for line in lines[: body_start_idx + 3] if body_start_idx else lines[:10]:
        m = DATE_RE.search(line)
        if m:
            date = m.group(0)
            break

    # Body ends at nav markers, copyright footer, or a repeated heading
    # that's just the author's name again (the closing bio box).
    body_end_idx = len(lines)
    for i in range(body_start_idx, len(lines)):
        line = lines[i]
        if any(marker.lower() in line.lower() for marker in BODY_END_MARKERS):
            body_end_idx = min(body_end_idx, i)
            break
        if author and line.strip().lower() == author.strip().lower():
            body_end_idx = min(body_end_idx, i)
            break

    body_lines = lines[body_start_idx:body_end_idx]
    skip_exact = {"advertisement", title.strip().lower()}
    body_lines = [
        ln for ln in body_lines
        if ln.strip().lower() not in skip_exact and len(ln.strip()) > 1
    ]
    body = "\n\n".join(body_lines)

    return {"url": url, "title": title, "author": author, "date": date, "body": body}


def save_article(article: dict, output_file) -> None:
    output_file.write(f"Title: {article['title']}\n")
    output_file.write(f"Author: {article['author']}\n")
    output_file.write(f"Date: {article['date']}\n")
    output_file.write(f"URL: {article['url']}\n")
    output_file.write("\n" + "=" * 60 + "\n\n")
    output_file.write(article["body"])
    output_file.write("\n\n" + "#" * 60 + "\n\n")


def main():
    parser = argparse.ArgumentParser(description="Scrape Queerspace Magazine articles into one .txt file.")
    parser.add_argument("--max-pages", type=int, default=100,
                         help="Max listing pages to crawl (stops earlier if pagination ends).")
    parser.add_argument("--max-articles", type=int, default=None,
                         help="Stop after collecting this many articles.")
    parser.add_argument("--output-file", type=str, default="queerspace_corpus.txt",
                         help="Single .txt file to save all articles into.")
    parser.add_argument("--delay", type=float, default=1.5,
                         help="Seconds to wait between requests.")
    parser.add_argument("--start-page", type=int, default=1,
                         help="Listing page to start crawling from.")
    args = parser.parse_args()

    output_path = Path(args.output_file)

    session = get_session()

    print(f"Crawling listing pages starting at {args.start_page} (cap: {args.max_pages})")
    articles_list = collect_article_links(session, args.start_page, args.max_pages, args.delay)
    print(f"\nFound {len(articles_list)} article links.\n")

    if args.max_articles:
        articles_list = articles_list[: args.max_articles]

    scraped = 0
    failed = 0

    with open(output_path, "w", encoding="utf-8") as output_file:
        for i, (url, headline) in enumerate(articles_list, start=1):
            print(f"[{i}/{len(articles_list)}] {headline}")
            try:
                article = scrape_article(session, url)
            except requests.RequestException as e:
                print(f"  Failed to fetch article: {e}")
                failed += 1
                time.sleep(args.delay)
                continue

            if not article["body"]:
                print("  Warning: extracted empty body, skipping.")
                failed += 1
                time.sleep(args.delay)
                continue

            save_article(article, output_file)
            scraped += 1
            time.sleep(args.delay)

    print(f"\nDone. Scraped {scraped} articles, {failed} failed.")
    print(f"Everything saved in: {output_path.resolve()}")


if __name__ == "__main__":
    sys.exit(main())
