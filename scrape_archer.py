"""
Archer Magazine scraper — collects article links, headlines, and full
article text from archermagazine.com.au, saving each article as a .txt
file (plus one combined corpus file).

Intended use: personal research / corpus-building (e.g. linguistic
corpus construction), not redistribution of the scraped content.
Please check https://archermagazine.com.au/robots.txt and the site's
terms yourself before running this at scale, and keep the delay between
requests set to something polite (1-2 seconds is the default here).

Usage:
    pip install requests beautifulsoup4
    python scrape_archer.py --max-articles 50 --output-dir archer_corpus

Arguments:
    --max-pages     max listing pages to crawl (auto-detected if omitted)
    --max-articles  stop after collecting this many articles (optional)
    --output-dir    folder to save .txt files into (default: archer_corpus)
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

BASE_URL = "https://archermagazine.com.au"
LISTING_URL = "https://archermagazine.com.au/category/articles/"

# Identify the scraper honestly. Edit the contact detail if you want site
# owners to be able to reach you about crawl behaviour.
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; ArcherCorpusResearchBot/1.0; "
                  "personal research use)"
}

ARTICLE_URL_RE = re.compile(r"^https://archermagazine\.com\.au/\d{4}/\d{2}/[^/?]+/?$")
PAGED_RE = re.compile(r"[?&]paged=(\d+)")

# Text markers where real article body ends and boilerplate
# (comments, related stories, newsletter box, etc.) begins.
BODY_END_MARKERS = [
    "Read more stories about:",
    "Leave a Comment",
    "Related stories",
    "Sign up for our newsletter",
    "Popular articles",
    "Donate to Archer Magazine",
    "Want queer content in your inbox?",
]

DATE_LINE_RE = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},\s+\d{4}\b"
)
BYLINE_RE = re.compile(r"^By:\s*(.+)$", re.IGNORECASE)


def slugify(url: str) -> str:
    """Turn an article URL into a filesystem-safe filename."""
    slug = url.rstrip("/").split("/")[-1]
    return re.sub(r"[^a-zA-Z0-9\-_]", "", slug)[:150] or "untitled"


def get_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(HEADERS)
    return session


def detect_last_page(session: requests.Session) -> int:
    """Look at the listing page's pagination links to find the last page."""
    try:
        resp = session.get(LISTING_URL, timeout=20)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"Could not fetch listing page to detect pagination: {e}")
        return 1
    soup = BeautifulSoup(resp.text, "html.parser")
    max_page = 1
    for a in soup.find_all("a", href=True):
        m = PAGED_RE.search(a["href"])
        if m:
            max_page = max(max_page, int(m.group(1)))
    return max_page


def collect_article_links(session: requests.Session, start_page: int,
                           max_pages: int, delay: float) -> list:
    """Crawl listing pages, return [(url, headline), ...] in order found,
    deduplicated by URL."""
    seen = {}
    for page in range(start_page, max_pages + 1):
        url = LISTING_URL if page == 1 else f"{LISTING_URL}?paged={page}"
        print(f"Listing page {page}/{max_pages}: {url}")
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
            href = urljoin(BASE_URL, a["href"])
            if not ARTICLE_URL_RE.match(href):
                continue
            text = a.get_text(strip=True)
            # Prefer a real headline over "Read more" links or empty
            # (image-wrapping) links; keep the first good text seen.
            if href not in seen or (
                len(text) > 8 and text.lower() != "read more"
                and len(text) > len(seen.get(href, ""))
            ):
                if len(text) > 8 and text.lower() != "read more":
                    seen[href] = text
                elif href not in seen:
                    seen[href] = seen.get(href, "")
            found_this_page += 1

        if found_this_page == 0:
            print("  No article links found on this page — stopping.")
            break

        time.sleep(delay)

    # Drop any entries where we never found a real headline text
    articles = [(url, headline) for url, headline in seen.items() if headline]
    return articles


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
    """Fetch one article page and extract headline, author, date, body."""
    resp = session.get(url, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    # Title: prefer <meta property="og:title"> — this is reliably the
    # exact article title with no site-logo pollution, unlike soup.find("h1")
    # which can match the site's header logo instead of the post title.
    title = ""
    meta_title = soup.find("meta", attrs={"property": "og:title"})
    if meta_title and meta_title.get("content"):
        title = meta_title["content"].strip()
    if not title and soup.title:
        title = re.sub(r"\s*-\s*Archer Magazine\s*$", "", soup.title.get_text(strip=True))
    if not title:
        h1 = soup.find("h1")
        title = h1.get_text(strip=True) if h1 else url

    # Date — prefer the reliable <meta property="article:published_time">
    date = ""
    meta_date = soup.find("meta", attrs={"property": "article:published_time"})
    if meta_date and meta_date.get("content"):
        date = meta_date["content"][:10]  # YYYY-MM-DD

    # Work on the whole page's flattened text, anchored by the reliable
    # title match above — this avoids needing to guess which <article> or
    # <div> element is the "real" content container, which varies by theme
    # and can silently pick up nav widgets or unrelated snippets instead.
    raw_text = soup.body.get_text("\n", strip=True) if soup.body else ""
    lines = [ln for ln in raw_text.split("\n") if ln.strip()]

    title_idx = -1
    title_norm = _normalize(title)
    for i, line in enumerate(lines):
        if _normalize(line) == title_norm:
            title_idx = i
            break
    if title_idx == -1:
        # Fuzzy fallback: first line containing a good chunk of the title
        for i, line in enumerate(lines):
            if len(title_norm) > 10 and title_norm[:30] in _normalize(line):
                title_idx = i
                break
    body_start_idx = title_idx + 1 if title_idx >= 0 else 0

    # Find author via "By: Name" line, searching only after the title
    author = ""
    search_start = body_start_idx
    for i in range(search_start, min(search_start + 5, len(lines))):
        m = BYLINE_RE.match(lines[i])
        if m:
            author = m.group(1).strip()
            body_start_idx = i + 1
            break

    # Skip past the date line too, if present shortly after the byline
    for i in range(body_start_idx, min(body_start_idx + 3, len(lines))):
        if DATE_LINE_RE.search(lines[i]):
            body_start_idx = i + 1
            break

    # Find where the real article body ends (before comments/related/etc.)
    body_end_idx = len(lines)
    for i in range(body_start_idx, len(lines)):
        if any(marker.lower() in lines[i].lower() for marker in BODY_END_MARKERS):
            body_end_idx = i
            break

    body_lines = lines[body_start_idx:body_end_idx]
    # Drop obvious ad/boilerplate noise lines
    skip_exact = {"advertisement", "read more", title.strip().lower()}
    body_lines = [
        ln for ln in body_lines
        if ln.strip().lower() not in skip_exact and len(ln.strip()) > 1
    ]

    body = "\n\n".join(body_lines)

    return {
        "url": url,
        "title": title,
        "author": author,
        "date": date,
        "body": body,
    }


def save_article(article: dict, output_file) -> None:
    output_file.write(f"Title: {article['title']}\n")
    output_file.write(f"Author: {article['author']}\n")
    output_file.write(f"Date: {article['date']}\n")
    output_file.write(f"URL: {article['url']}\n")
    output_file.write("\n" + "=" * 60 + "\n\n")
    output_file.write(article["body"])
    output_file.write("\n\n" + "#" * 60 + "\n\n")


def main():
    parser = argparse.ArgumentParser(description="Scrape Archer Magazine articles into one .txt file.")
    parser.add_argument("--max-pages", type=int, default=None,
                         help="Max listing pages to crawl (auto-detected if omitted).")
    parser.add_argument("--max-articles", type=int, default=None,
                         help="Stop after collecting this many articles.")
    parser.add_argument("--output-file", type=str, default="archer_corpus.txt",
                         help="Single .txt file to save all articles into.")
    parser.add_argument("--delay", type=float, default=1.5,
                         help="Seconds to wait between requests.")
    parser.add_argument("--start-page", type=int, default=1,
                         help="Listing page to start crawling from.")
    args = parser.parse_args()

    output_path = Path(args.output_file)

    session = get_session()

    max_pages = args.max_pages or detect_last_page(session)
    print(f"Crawling listing pages {args.start_page}..{max_pages}")

    articles_list = collect_article_links(session, args.start_page, max_pages, args.delay)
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
