"""Small, dependency-free mixing and mastering knowledge base for FLLink.

One article is one Markdown file in fllink/knowledge/articles; its file name is the slug in
fllink://knowledge/<slug>. To add an article, add a file there. It starts with a header:

    ---
    title: Kick and bass: weight without masking
    order: 20
    keywords: kick bass low end sub masking maskierung
    ---

`order` sorts the index, `keywords` are extra search words (also German ones) that the text does not contain.
The first line of the text is the summary shown in the index. Search, the MCP resources and knowledge() in
scripts pick a new file up by themselves.
"""

from __future__ import annotations

import re
from pathlib import Path

ARTICLES = Path(__file__).parent / "articles"


def _load(folder: Path = ARTICLES) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    found = []
    for file in sorted(folder.glob("*.md")):
        _, header, body = file.read_text(encoding="utf-8").split("---\n", 2)
        meta = dict(line.split(": ", 1) for line in header.splitlines() if ": " in line)
        found.append((int(meta.get("order", 1000)), file.stem, meta["title"], body.strip("\n"), meta.get("keywords", "")))
    found.sort()
    return ({slug: (title, body) for _, slug, title, body, _ in found},
            {slug: keywords for _, slug, _, _, keywords in found if keywords})


# slug -> (title, text), in index order; slug -> extra search words
TOPICS, _ALIASES = _load()


def _plain(text: str) -> str:
    text = text.casefold().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _summary(body: str) -> str:
    return body.split("\n", 1)[0].strip()


def search(query: str) -> str:
    """Return a Markdown index or ranked matches with stable FLLink resource URIs."""
    words = set(_plain(query).split()) - {"und", "der", "die", "das", "and", "the", "of", "a", "in"}
    ranked: list[tuple[int, str]] = []
    for slug, (title, body) in TOPICS.items():
        title_text = _plain(title)
        slug_text = _plain(slug)
        aliases = _plain(_ALIASES.get(slug, ""))
        body_text = _plain(body)
        score = 0
        for word in words:
            if word in title_text.split():
                score += 8
            elif word in slug_text.split():
                score += 7
            elif word in aliases.split():
                score += 6
            elif len(word) >= 4 and (word in title_text or word in aliases):
                score += 3
            elif word in body_text.split():
                score += 1
        if score:
            ranked.append((score, slug))

    if not words:
        ranked = [(0, slug) for slug in TOPICS]
        heading = "# FLLink mixing and mastering knowledge"
    elif ranked:
        ranked.sort(key=lambda item: (-item[0], list(TOPICS).index(item[1])))
        heading = f"# FLLink knowledge matches for {query.strip()}"
    else:
        return f"No bundled FLLink knowledge matched {query.strip()!r}."

    rows = [heading, ""]
    for _, slug in ranked:
        title, body = TOPICS[slug]
        rows.append(f"- [{title}](fllink://knowledge/{slug}) — {_summary(body)}")
    return "\n".join(rows)


def ask(query: str = "") -> str:
    """The article for a slug or fllink://knowledge/<slug>, else the ranked matches; "" lists every topic.
    In scripts: print(knowledge("kick und bass")). Works without FL."""
    slug = query.strip().lower().removeprefix("fllink://knowledge/")
    if slug in TOPICS:
        title, body = TOPICS[slug]
        return f"# {title}\n\n{body}"
    return search(query)
