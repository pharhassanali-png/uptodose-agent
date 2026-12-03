"""
تحقق آلي من المراجع — Reference checker (free public APIs, no keys).

* PMID  → NCBI E-utilities esummary: the record must exist, and its year / first author
          must agree with the citation text.
* DOI   → Crossref works API: the DOI must resolve.
* Paper citations without an ID → PubMed search by the citation text; a single confident hit is
          reported as a suggested PMID, otherwise "not verified".
* Guidelines, labels, textbooks → cannot be checked automatically: listed for the pharmacist.

Nothing here decides on its own: results are shown in the Telegram preview so the owner approves
with the facts in front of him.
"""
import re
import time

import requests

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
UA = {"User-Agent": "UpToDose-agent/1.0 (educational Instagram account; contact via GitHub)"}
PMID_RE = re.compile(r"PMID[:\s]*?(\d{6,9})", re.I)
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s;,]+[^\s;,.)])")
YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-4]\d)\b")
PAPER_HINT = re.compile(r"et al|\d{4};\s*\d+|\bvol\b|J\.|Lancet|N Engl J Med|JAMA|BMJ|Ann Intern Med", re.I)


def _get(url, **params):
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=30)
            if r.status_code == 429:
                time.sleep(2 + attempt * 2)
                continue
            return r
        except requests.RequestException:
            time.sleep(2)
    return None


def check_pmid(pmid, text):
    r = _get(f"{EUTILS}/esummary.fcgi", db="pubmed", id=pmid, retmode="json")
    if r is None or r.status_code != 200:
        return "unknown", "تعذر الاتصال بـ PubMed"
    rec = (r.json().get("result") or {}).get(pmid) or {}
    if not rec or rec.get("error"):
        return "bad", f"PMID {pmid} غير موجود في PubMed"
    title = rec.get("title", "")
    year = (rec.get("pubdate") or "")[:4]
    author = (rec.get("sortfirstauthor") or "").split(" ")[0]
    problems = []
    years = YEAR_RE.findall(text)
    if years and year and year not in years:
        problems.append(f"السنة في PubMed {year}")
    if author and author.lower() not in text.lower():
        problems.append(f"المؤلف الأول في PubMed {author}")
    if problems:
        return "mismatch", f"PMID موجود لكن لا يطابق: {', '.join(problems)} — «{title[:90]}»"
    return "ok", f"PubMed: «{title[:90]}»"


def check_doi(doi):
    r = _get(f"https://api.crossref.org/works/{doi}")
    if r is None:
        return "unknown", "تعذر الاتصال بـ Crossref"
    if r.status_code == 404:
        return "bad", f"DOI {doi} غير موجود"
    if r.status_code != 200:
        return "unknown", f"Crossref HTTP {r.status_code}"
    title = ((r.json().get("message") or {}).get("title") or [""])[0]
    return "ok", f"Crossref: «{title[:90]}»"


def search_pubmed(text):
    term = re.sub(r"[^\w\s.;:-]", " ", text)[:250]
    r = _get(f"{EUTILS}/esearch.fcgi", db="pubmed", term=term, retmode="json", retmax=2)
    if r is None or r.status_code != 200:
        return None
    ids = (r.json().get("esearchresult") or {}).get("idlist") or []
    return ids[0] if len(ids) == 1 else None


def check_reference(text):
    text = str(text)
    m = PMID_RE.search(text)
    if m:
        return check_pmid(m.group(1), text)
    m = DOI_RE.search(text)
    if m:
        return check_doi(m.group(1))
    if PAPER_HINT.search(text):
        pmid = search_pubmed(text)
        if pmid:
            status, note = check_pmid(pmid, text)
            if status == "ok":
                return "suggest", f"وُجد في PubMed: PMID {pmid} — {note}"
        return "unverified", "دراسة بدون PMID/DOI ولم أجدها بالبحث — تحقق منها"
    return "manual", "دليل/نشرة/مرجع — يحتاج مراجعتك"


ICON = {"ok": "✅", "suggest": "🟡", "mismatch": "⚠️", "bad": "❌", "unverified": "⚠️", "manual": "📘", "unknown": "❔"}


def check_all(refs):
    out = []
    for ref in refs or []:
        status, note = check_reference(ref)
        out.append({"ref": str(ref), "status": status, "note": note})
        time.sleep(0.4)  # NCBI asks for ≤3 requests/second without a key
    return out


def summary_lines(results):
    return [f"{ICON.get(r['status'], '•')} [{i}] {r['note']}" for i, r in enumerate(results, 1)]


def has_errors(results):
    return any(r["status"] in ("bad", "mismatch") for r in results)
