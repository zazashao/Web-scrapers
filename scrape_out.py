"""
Out.com (Out Magazine) scraper — collects article links from major
section/category pages and full article text, saving everything into
one combined .txt file.

IMPORTANT LIMITATION: Out.com's category pages (e.g. /celebs, /news) use
a "Load More" JS button for older articles beyond the first ~15-25 per
section. This script only reads the initial server-rendered HTML, so it
captures the most recent articles per section, not the full historical
archive. To go deeper into a single section's history, browse that
section in an actual browser, click "Load More" a few times, then save
the page HTML and let me write a parser for that saved file instead.

Intended use: personal research / corpus-building, not redistribution of
the scraped content. Please check out.com/robots.txt and the site's terms
yourself before running this at scale, and keep the delay reasonable.

Usage:
    pip install requests beautifulsoup4
    python scrape_out.py --max-articles 50 --output-file out_corpus.txt

Arguments:
    --sections      comma-separated list of section paths to crawl
                    (default: a broad built-in list covering all nav sections)
    --max-articles  stop after collecting this many articles (optional)
    --output-file   single .txt file to save all articles into
    --delay         seconds to wait between requests (default: 1.5)
"""

import argparse
import re
import time
import sys
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.out.com"

DEFAULT_SECTIONS = [
    "celebs", "gay-music", "film", "gay-tv-shows", "theater", "drag",
    "fashion", "art", "gay-athletes", "books", "events", "weddings",
    "money", "health", "relationships", "gay-fitness", "beauty",
    "travel-nightlife", "news", "trending", "voices", "gay-entertainment",
    "gay-lifestyle",
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; OutCorpusResearchBot/1.0; "
                  "personal research use)"
}

# Articles are /<section>/<slug> (exactly two path segments)
ARTICLE_URL_RE = re.compile(r"^https://www\.out\.com/([a-zA-Z0-9\-]+)/([a-zA-Z0-9\-]+)/?$")
EXCLUDE_FIRST_SEGMENT = {"authors", "out100", "contact", "about"}
EXCLUDE_SECOND_SEGMENT = {"vault", "voting"}

BODY_END_MARKERS = ["FROM OUR SPONSORS", "The Latest"]
SOCIAL_MARKER_WORDS = {
    "follow:", "twitter", "instagram", "facebook", "tiktok", "x",
    "youtube", "threads", "bluesky", "linkedin",
}


def slugify(url: str) -> str:
    parts = url.rstrip("/").split("/")
    slug = "-".join(parts[-2:]) if len(parts) >= 2 else parts[-1]
    return re.sub(r"[^a-zA-Z0-9\-_]", "", slug)[:150] or "untitled"


def get_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(HEADERS)
    return session


def collect_article_links(session: requests.Session, sections: list, delay: float) -> list:
    """Visit each section page once, collect article links found in the
    initial server-rendered HTML. Deduplicated by URL, order preserved."""
    seen = {}
    for section in sections:
        url = f"{BASE_URL}/{section}"
        print(f"Section: {url}")
        try:
            resp = session.get(url, timeout=20)
            if resp.status_code == 404:
                print(f"  404 — skipping section '{section}'.")
                continue
            resp.raise_for_status()
        except requests.RequestException as e:
            print(f"  Failed to fetch section '{section}': {e}")
            continue

        soup = BeautifulSoup(resp.text, "html.parser")
        found_this_section = 0
        for a in soup.find_all("a", href=True):
            href = urljoin(BASE_URL, a["href"]).split("?")[0].split("#")[0]
            m = ARTICLE_URL_RE.match(href)
            if not m:
                continue
            seg1, seg2 = m.group(1).lower(), m.group(2).lower()
            if seg1 in EXCLUDE_FIRST_SEGMENT or seg2 in EXCLUDE_SECOND_SEGMENT:
                continue

            text = a.get_text(strip=True)
            if len(text) > 8:
                if href not in seen or len(text) > len(seen[href]):
                    seen[href] = text
            elif href not in seen:
                seen[href] = ""
            found_this_section += 1

        print(f"  Found {found_this_section} candidate links.")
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
    # article title with no site-logo/nav pollution, unlike soup.find("h1")
    # which can match the site header logo or a nav widget instead.
    title = ""
    meta_title = soup.find("meta", attrs={"property": "og:title"})
    if meta_title and meta_title.get("content"):
        title = meta_title["content"].strip()
    if not title:
        h1 = soup.find("h1")
        title = h1.get_text(strip=True) if h1 else url

    date = ""
    meta_date = soup.find("meta", attrs={"property": "article:published_time"})
    if meta_date and meta_date.get("content"):
        date = meta_date["content"][:10]

    # Author: first link to an /authors/ profile page
    author = ""
    author_link = soup.find("a", href=re.compile(r"/authors/[a-z0-9\-]+", re.I))
    if author_link:
        author = author_link.get_text(strip=True)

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

    # Body starts after the "See Full Bio" / "Follow:" author-bio block,
    # searched for only after the title to avoid matching an unrelated
    # earlier occurrence elsewhere on the page.
    found_bio = False
    for i in range(body_start_idx, len(lines)):
        if "see full bio" in lines[i].lower():
            body_start_idx = i + 1
            found_bio = True
            break

    # Skip past short social/follow marker lines right after the bio link
    while (
        body_start_idx < len(lines)
        and (
            lines[body_start_idx].strip().lower() in SOCIAL_MARKER_WORDS
            or len(lines[body_start_idx].strip()) < 4
        )
    ):
        body_start_idx += 1

    body_end_idx = len(lines)
    for i in range(body_start_idx, len(lines)):
        if any(marker.lower() in lines[i].lower() for marker in BODY_END_MARKERS):
            body_end_idx = i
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
    parser = argparse.ArgumentParser(description="Scrape Out.com articles into one .txt file.")
    parser.add_argument("--sections", type=str, default=None,
                         help="Comma-separated section paths (default: broad built-in list).")
    parser.add_argument("--max-articles", type=int, default=None,
                         help="Stop after collecting this many articles.")
    parser.add_argument("--output-file", type=str, default="out_corpus.txt",
                         help="Single .txt file to save all articles into.")
    parser.add_argument("--delay", type=float, default=1.5,
                         help="Seconds to wait between requests.")
    args = parser.parse_args()

    sections = args.sections.split(",") if args.sections else DEFAULT_SECTIONS
    output_path = Path(args.output_file)

    session = get_session()

    print(f"Crawling {len(sections)} section pages...")
    articles_list = collect_article_links(session, sections, args.delay)
    print(f"\nFound {len(articles_list)} unique article links.\n")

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
    print("\nNote: this only covers the most recent articles per section")
    print("(Out.com loads older articles via a JS 'Load More' button that")
    print("this script cannot trigger).")


if __name__ == "__main__":
    sys.exit(main())
