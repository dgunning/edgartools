#!/usr/bin/env python
"""Find a value in a real SEC filing, so a test can assert it and a PR can cite it.

AGENTS.md asks that at least one assertion checks a specific value you looked up
in a real filing. This does the looking up::

    hatch run ground-truth 0000100493-20-000132 34741000000
    hatch run ground-truth 0000100493-20-000132 "34,741" --concept Assets
    hatch run ground-truth 0001628280-25-009088 -2139.8 --text "net loss"

It reads the filing from SEC directly and does not import ``edgar``. That is
deliberate: a value the library produced cannot be the evidence that the
library is right. Two independent sources are searched:

* **SEC's XBRL facts** for the filing, from the company-facts API. This is SEC's
  own reading of the tagged data, limited to standard taxonomies (us-gaap, dei,
  ifrs-full); a company's custom tags are not in it.
* **The filing's documents**, converted to plain text, for the number as it is
  printed (``34,741``, ``(2,139.8)``).

A value is tried at the scale you gave it and at thousands, millions and
billions, because a statement prints ``34,741`` for a fact stored as
``34741000000``.

It needs ``EDGAR_IDENTITY`` ("Your Name you@example.com"), which SEC requires on
every request. It makes a handful of GET requests and writes nothing.

Exit code 0 means every value was found at least once. Found is not the same as
right: read the line it was found on and check it is the row, the period and the
entity you mean.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser

ACCESSION = re.compile(r"^\d{10}-\d{2}-\d{6}$")
SCALES = (("as given", 1), ("thousands", 10**3), ("millions", 10**6), ("billions", 10**9))
MAX_DOC_BYTES = 40_000_000
SKIP_DOCS = re.compile(r"(^R\d+\.htm$)|(-index(-headers)?\.html?$)|(^FilingSummary)|(_(cal|def|lab|pre)\.xml$)", re.I)
BLOCK_TAGS = {"p", "div", "tr", "br", "li", "table", "h1", "h2", "h3", "h4", "h5", "h6", "title", "hr"}
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


class SecError(Exception):
    """A request to SEC failed in a way the user can act on."""


# ----------------------------------------------------------------------------
# SEC access
# ----------------------------------------------------------------------------
_last_request = 0.0


def sec_get(url: str, identity: str) -> bytes:
    """GET one SEC URL, at most about seven requests a second (SEC allows ten)."""
    global _last_request
    wait = 0.15 - (time.monotonic() - _last_request)
    if wait > 0:
        time.sleep(wait)
    request = urllib.request.Request(url, headers={"User-Agent": identity, "Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 (https URLs built below)
            body = response.read(MAX_DOC_BYTES + 1)
            if response.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise SecError(f"SEC has nothing at {url}") from exc
        if exc.code in (403, 429):
            raise SecError(f"SEC refused the request ({exc.code}). Check EDGAR_IDENTITY is a real name and email, and slow down.") from exc
        raise SecError(f"SEC returned {exc.code} for {url}") from exc
    except urllib.error.URLError as exc:
        raise SecError(f"Could not reach SEC: {exc.reason}") from exc
    finally:
        _last_request = time.monotonic()
    return body


def ciks_for_accession(accession: str, identity: str) -> list[dict]:
    """Ask SEC's full-text search which filers an accession number belongs to (filings from 2001 on)."""
    query = urllib.parse.urlencode({"q": f'"{accession}"'})
    data = json.loads(sec_get(f"https://efts.sec.gov/LATEST/search-index?{query}", identity))
    found: dict[str, dict] = {}
    for hit in data.get("hits", {}).get("hits", []):
        if not str(hit.get("_id", "")).startswith(accession + ":"):
            continue
        source = hit.get("_source", {})
        names = source.get("display_names") or []
        for position, cik in enumerate(source.get("ciks") or []):
            found.setdefault(str(int(cik)), {"cik": str(int(cik)), "name": names[position] if position < len(names) else "",
                                             "form": source.get("form") or source.get("file_type") or "",
                                             "filed": source.get("file_date") or ""})
    return list(found.values())


def filing_documents(cik: str, accession: str, identity: str) -> list[dict]:
    """The filing's files, largest readable documents first."""
    folder = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}"
    listing = json.loads(sec_get(f"{folder}/index.json", identity))
    documents = []
    for item in listing.get("directory", {}).get("item", []):
        name = item.get("name", "")
        if not name.lower().endswith((".htm", ".html", ".txt")) or SKIP_DOCS.search(name):
            continue
        size = int(item.get("size") or 0)
        documents.append({"name": name, "size": size, "url": f"{folder}/{name}"})
    # The complete-submission .txt repeats every document; use it only when there is nothing else.
    separate = [d for d in documents if d["name"] != f"{accession}.txt"]
    return sorted(separate or documents, key=lambda d: -d["size"])


def company_facts(cik: str, accession: str, identity: str) -> list[dict]:
    """SEC's XBRL facts that came from this filing."""
    try:
        data = json.loads(sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json", identity))
    except SecError:
        return []
    return facts_for_accession(data, accession)


def facts_for_accession(data: dict, accession: str) -> list[dict]:
    facts = []
    for taxonomy, concepts in (data.get("facts") or {}).items():
        for concept, body in concepts.items():
            for unit, rows in (body.get("units") or {}).items():
                for row in rows:
                    if row.get("accn") == accession:
                        period = f"{row['start']} to {row['end']}" if row.get("start") else f"at {row.get('end')}"
                        facts.append({"concept": f"{taxonomy}:{concept}", "unit": unit, "value": row.get("val"), "period": period,
                                      "form": row.get("form"), "filed": row.get("filed")})
    return facts


# ----------------------------------------------------------------------------
# Values
# ----------------------------------------------------------------------------
@dataclass(frozen=True)
class Wanted:
    """A value as the user typed it, and as a number."""
    raw: str
    number: Decimal


def parse_value(raw: str) -> Wanted:
    """'34,741' -> 34741; '(2,139.8)' -> -2139.8; '$1.5' -> 1.5. Raises ValueError on anything else."""
    text = raw.strip().replace("$", "").replace(",", "").replace("\u2212", "-").replace(" ", "")
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{raw!r} is not a number. Use --text to search for words.") from exc
    if not number.is_finite():
        raise ValueError(f"{raw!r} is not a finite number.")
    return Wanted(raw=raw, number=-number if negative else number)


def printed(number: Decimal) -> str:
    """A magnitude the way a filing prints it: 34741 -> '34,741'; 2139.8 -> '2,139.8'."""
    number = abs(number).normalize()
    if number == number.to_integral_value():
        return f"{int(number):,}"
    whole, _, fraction = f"{number:f}".partition(".")
    return f"{int(whole):,}.{fraction}"


def printed_forms(number: Decimal) -> list[tuple[str, str]]:
    """(scale name, printed text) for the value read at each scale, where that leaves a number a statement could print."""
    forms, seen = [], set()
    for name, factor in SCALES:
        scaled = abs(number) / factor
        if scaled < 1 and factor != 1:
            continue
        if scaled != round(scaled, 2 if factor > 1 else 6):  # "34.741 billion" is not something a statement prints
            continue
        text = printed(scaled)
        if len(text.replace(",", "").replace(".", "")) < 2 and factor != 1:
            continue  # a single digit matches everywhere
        if text not in seen:
            seen.add(text)
            forms.append((name if factor == 1 else f"in {name}", text))
    return forms


def match_facts(wanted: Wanted, facts: list[dict], concept: str | None) -> list[dict]:
    """Facts whose value equals the wanted number at some scale. A sign difference is reported, not hidden."""
    hits = []
    for fact in facts:
        if concept and concept.lower() not in fact["concept"].lower():
            continue
        try:
            value = Decimal(str(fact["value"]))
        except (InvalidOperation, TypeError):
            continue
        for name, factor in SCALES:
            if abs(value) == abs(wanted.number) * factor and value != 0:
                same_sign = (value < 0) == (wanted.number < 0)
                hits.append({**fact, "scale": name if factor == 1 else f"you gave it in {name}", "sign_matches": same_sign})
                break
    return sorted(hits, key=lambda h: (not h["sign_matches"], h["concept"], h["period"]))


# ----------------------------------------------------------------------------
# Documents
# ----------------------------------------------------------------------------
class _Text(HTMLParser):
    """HTML to text. A table row becomes one line with cells separated by ' | ', so a label stays beside its numbers
    even when each cell wraps its text in a block element, as filings do."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0
        self.rows = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "ix:header", "head"):
            self.hidden += 1
        elif tag == "tr":
            self.rows += 1
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" | ")
        elif tag in BLOCK_TAGS:
            self.parts.append(" " if self.rows else "\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "ix:header", "head"):
            self.hidden = max(0, self.hidden - 1)
        elif tag == "tr":
            self.rows = max(0, self.rows - 1)
            self.parts.append("\n")
        elif tag == "table":
            self.rows = 0
            self.parts.append("\n")
        elif tag in BLOCK_TAGS:
            self.parts.append(" " if self.rows else "\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def to_lines(body: bytes, name: str) -> list[str]:
    text = body.decode("utf-8", errors="replace")
    if name.lower().endswith((".htm", ".html")) or "<html" in text[:2000].lower():
        parser = _Text()
        parser.feed(text)
        text = "".join(parser.parts)
    lines = []
    for line in text.replace("\xa0", " ").splitlines():
        line = re.sub(r"(\s*\|\s*)+", " | ", re.sub(r"[ \t]+", " ", CONTROL.sub("", line))).strip(" |")
        if line:
            lines.append(line)
    return lines


def number_pattern(text: str) -> re.Pattern:
    """Match a printed number on its own, not inside a longer one: '4,741' must not match '34,741' or '4,741.5'."""
    return re.compile(rf"(?<![\d,.]){re.escape(text)}(?![\d,]|\.\d)")


def search_lines(lines: list[str], patterns: list[tuple[str, re.Pattern]], near: str | None, limit: int) -> list[dict]:
    hits = []
    for number, line in enumerate(lines, 1):
        for label, pattern in patterns:
            found = pattern.search(line)
            if not found or (near and near.lower() not in line.lower()):
                continue
            start = max(0, found.start() - 110)
            excerpt = ("…" if start else "") + line[start:found.end() + 60] + ("…" if found.end() + 60 < len(line) else "")
            negative = line[max(0, found.start() - 2):found.start()].strip().endswith(("(", "-", "\u2212", "\u2013"))
            hits.append({"line": number, "as": label, "excerpt": excerpt, "printed_negative": negative})
            break
        if len(hits) >= limit:
            break
    return hits


# ----------------------------------------------------------------------------
# Report
# ----------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("accession", help="accession number, like 0000100493-20-000132")
    ap.add_argument("values", nargs="*", help="numbers to look for: 34741000000, '34,741', '(2,139.8)'")
    ap.add_argument("--concept", help="only XBRL facts whose concept contains this, e.g. Assets")
    ap.add_argument("--text", action="append", default=[], help="also search the documents for these words; repeatable")
    ap.add_argument("--near", help="only report document lines that also contain this, e.g. 'Total assets'")
    ap.add_argument("--cik", help="the filer's CIK, if the accession number cannot be resolved")
    ap.add_argument("--max-docs", type=int, default=12, help="how many of the filing's documents to read (default 12)")
    ap.add_argument("--limit", type=int, default=6, help="how many hits to print per value and source (default 6)")
    args = ap.parse_args(argv)

    if not ACCESSION.match(args.accession):
        print(f"{args.accession!r} is not an accession number. It looks like 0000100493-20-000132.", file=sys.stderr)
        return 2
    if not args.values and not args.text:
        print("Give at least one value, or --text to search for words.", file=sys.stderr)
        return 2
    identity = os.environ.get("EDGAR_IDENTITY", "").strip()
    if "@" not in identity:
        print('Set EDGAR_IDENTITY first: export EDGAR_IDENTITY="Your Name you@example.com". SEC requires it on every request.',
              file=sys.stderr)
        return 2
    try:
        wanted = [parse_value(v) for v in args.values]
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    try:
        filers = [{"cik": str(int(args.cik)), "name": "", "form": "", "filed": ""}] if args.cik else ciks_for_accession(args.accession, identity)
        if not filers:
            print(f"SEC's full-text search does not know {args.accession}. It covers filings from 2001 on; check the number, "
                  "or pass --cik.", file=sys.stderr)
            return 2
        documents, filer = None, None
        for candidate in filers:
            try:
                documents, filer = filing_documents(candidate["cik"], args.accession, identity), candidate
                break
            except SecError:
                continue
        if documents is None:
            print(f"Could not open the filing folder for {args.accession} under CIK {', '.join(f['cik'] for f in filers)}.", file=sys.stderr)
            return 2
        facts = company_facts(filer["cik"], args.accession, identity)
        read = []
        for document in documents[: args.max_docs]:
            if document["size"] > MAX_DOC_BYTES:
                continue
            read.append((document, to_lines(sec_get(document["url"], identity), document["name"])))
    except SecError as exc:
        print(exc, file=sys.stderr)
        return 2

    index_url = (f"https://www.sec.gov/Archives/edgar/data/{filer['cik']}/{args.accession.replace('-', '')}/"
                 f"{args.accession}-index.htm")
    described = " ".join(x for x in (filer["form"], filer["name"], f"filed {filer['filed']}" if filer["filed"] else "") if x)
    print(f"Filing {args.accession}" + (f": {CONTROL.sub('', described)}" if described else ""))
    print(f"  {index_url}")
    print(f"  {len(facts)} XBRL fact(s) from SEC for this filing; {len(read)} of {len(documents)} document(s) read\n")

    missing = 0
    for want in wanted:
        fact_hits = match_facts(want, facts, args.concept)
        forms = printed_forms(want.number)
        patterns = [(f"{text} ({name})", number_pattern(text)) for name, text in forms]
        doc_hits = [(d["name"], hit) for d, lines in read for hit in search_lines(lines, patterns, args.near, args.limit)]
        print(f"{want.raw}")
        if fact_hits:
            for hit in fact_hits[: args.limit]:
                sign = "" if hit["sign_matches"] else "  ** opposite sign to the value you gave **"
                scale = "" if hit["scale"] == "as given" else f"  ({hit['scale']})"
                print(f"  XBRL  {hit['concept']} = {hit['value']} {hit['unit']}, {hit['period']}{scale}{sign}")
            if len(fact_hits) > args.limit:
                print(f"  XBRL  … and {len(fact_hits) - args.limit} more; narrow with --concept")
        else:
            print("  XBRL  no fact with this value" + (f" under a concept containing {args.concept!r}" if args.concept else "")
                  + ("" if facts else " (SEC has no XBRL facts for this filing)"))
        if doc_hits:
            for name, hit in doc_hits[: args.limit]:
                flag = "  [printed as negative]" if hit["printed_negative"] else ""
                print(f"  TEXT  {name}:{hit['line']}  as {hit['as']}{flag}\n        {hit['excerpt']}")
            if len(doc_hits) > args.limit:
                print(f"  TEXT  … and {len(doc_hits) - args.limit} more line(s); narrow with --near")
        else:
            print("  TEXT  not printed in the documents read (tried " + ", ".join(text for _, text in forms) + ")"
                  + (f" on a line containing {args.near!r}" if args.near else ""))
        if not fact_hits and not doc_hits:
            missing += 1
            print("  NOT FOUND in this filing.")
        print()

    for phrase in args.text:
        pattern = re.compile(re.escape(phrase), re.I)
        hits = [(d["name"], hit) for d, lines in read for hit in search_lines(lines, [("text", pattern)], None, args.limit)]
        print(f'"{phrase}"')
        for name, hit in hits[: args.limit]:
            print(f"  TEXT  {name}:{hit['line']}\n        {hit['excerpt']}")
        if not hits:
            missing += 1
            print("  NOT FOUND in the documents read.")
        print()

    if missing:
        print(f"{missing} value(s) not found. Do not assert a value you could not find; check the accession number, the period "
              "and whether the number belongs to a different filing (an amendment restates the original).")
        return 1
    print("Found is not the same as right: check each line is the row, period and entity you mean, then cite the\n"
          "filing and accession number in the test and in the PR.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
