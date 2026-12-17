import argparse
import csv
from hashlib import sha256
from html import escape
import io
import json
import os
from pathlib import Path
import re
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from lxml import html
from pypdf import PdfReader

API = "https://api.openalex.org"
FELLOWS = "https://www.aclweb.org/portal/content/acl-fellows-2022"
FELLOW_INDEX = "https://www.aclweb.org/aclwiki/ACL_Fellows"
POSITIVE = {"数据复用", "方法采用", "方法借鉴", "正面描述"}
HEADER = re.compile(r"(?im)^\s*(?:\d+(?:\.\d+)*\s+)?(?:references|bibliography|literature cited)\s*$")
APPENDIX = re.compile(r"(?im)^\s*(?:appendix\b.*|[A-H](?:\.\d+)*\s+[A-Z][^\n]{4,95})\s*$")


def clean(value):
    value = unicodedata.normalize("NFKC", value)
    value = re.sub(r"(?<=\w)-\s*\n\s*(?=[a-z])", "", value)
    return " ".join(value.replace("\u00ad", "").split())


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def unique(items):
    return list(dict.fromkeys(x for x in items if x))


class Sources:
    def __init__(self, cache, limit, offline, emit):
        self.cache = cache
        cache.mkdir(parents=True, exist_ok=True)
        self.limit = limit
        self.offline = offline
        self.requested = 0
        self.emit = emit

    def read(self, url):
        key = sha256(url.encode()).hexdigest()
        blob = self.cache / key
        failure = self.cache / (key + ".failure")
        if blob.exists():
            self.emit("cache_hit", url=url, sha256=sha256(blob.read_bytes()).hexdigest())
            return blob.read_bytes()
        if self.offline:
            error = failure.read_text() if failure.exists() else "离线快照缺少该资源"
            raise ValueError(error)
        for attempt in range(2):
            if self.requested >= self.limit:
                raise ValueError("HTTP 预算已耗尽")
            self.requested += 1
            address = url
            if url.startswith(API) and os.getenv("OPENALEX_API_KEY"):
                address += ("&" if "?" in url else "?") + urlencode(
                    {"api_key": os.environ["OPENALEX_API_KEY"]}
                )
            self.emit("request", url=url, attempt=attempt + 1)
            try:
                request = Request(address, headers={"User-Agent": "CitationCourseResearch/1.0"})
                with urlopen(request, timeout=12) as response:
                    result = response.read(25_000_001)
                if len(result) > 25_000_000:
                    raise ValueError("响应超过 25 MB")
            except (HTTPError, URLError, TimeoutError, ValueError) as exc:
                error = f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
                if attempt == 0 and (not isinstance(exc, HTTPError) or exc.code in (429, 500, 502, 503, 504)):
                    time.sleep(0.7)
                    continue
                failure.write_text(error)
                raise ValueError(error) from None
            blob.write_bytes(result)
            self.emit("fetched", url=url, sha256=sha256(result).hexdigest())
            return result
        raise AssertionError("unreachable")

    def api(self, path, **params):
        url = API + path + ("?" + urlencode(params) if params else "")
        return json.loads(self.read(url))


def representative_works(sources, config, emit):
    scholar, scope = config["scholar"], config["scope"]
    url = scholar["faculty_url"]
    doc = html.fromstring(sources.read(url).decode("utf-8", errors="replace"))
    plain = clean(doc.text_content())
    if not all(x.casefold() in plain.casefold() for x in (scholar["name"], scholar["email"])):
        raise ValueError("学院身份消歧失败")
    heading = doc.xpath("//*[normalize-space(text())=$name]", name=scholar["publication_heading"])[0]
    publication_list = []
    for p in heading.getparent().itersiblings("p"):
        links = p.xpath(".//a[@href]")
        if not links:
            break
        text = clean(p.text_content())
        if not re.search(r"20\d\d", text):
            break
        publication_list.append((text, links[0].get("href")))
    emit("faculty_identity_verified", name=scholar["name"], url=url, listed=len(publication_list))
    works = []
    for topic in scope["focus"]:
        matches = [(text, url) for text, url in publication_list if topic["match"].casefold() in text.casefold()]
        if len(matches) != 1:
            raise ValueError(f"代表作筛选需要唯一匹配：{topic['match']}")
        text, landing = matches[0]
        doi = topic.get("doi") or "10.48550/arxiv." + landing.rsplit("/", 1)[-1]
        rec = sources.api("/works/https://doi.org/" + doi)
        ids = [a["author"]["id"] for a in rec["authorships"]
               if a["author"]["display_name"].casefold() == scholar["romanized"].casefold()]
        if not ids:
            raise ValueError(f"元数据作者未匹配：{rec['display_name']}")
        works.append({**topic, "id": rec["id"].split("/")[-1], "title": rec["display_name"],
                      "author_ids": ids, "listed_as": text, "doi": doi, "landing": landing,
                      "pdf": topic.get("pdf") or landing.replace("/abs/", "/pdf/")})
    ids = unique(i for w in works for i in w["author_ids"])
    if len(ids) > 1:
        emit("resolve_split_author_ids", ids=ids, reason="学院代表作同名作者分散于多个图谱 ID",
             action="核查原作第一页单位和邮箱，不合并图谱档案")
    for work in works:
        raw = sources.read(work["pdf"])
        page = clean(PdfReader(io.BytesIO(raw)).pages[0].extract_text())
        if scholar["romanized"].casefold() not in page.casefold() or not (
            scholar["email"].casefold() in page.casefold() or "Shanghai Jiao Tong University" in page
        ):
            raise ValueError(f"原作首页署名或单位未核实：{work['title']}")
        emit("work_verified", work=work["id"], url=work["pdf"], page=1)
    return publication_list, works


def sample(sources, work, scope, emit):
    result = sources.api("/works", filter=f"cites:{work['id']},is_oa:true",
                         sort="cited_by_count:desc", per_page=scope["per_work_pool"],
                         select="id,display_name,publication_date,doi,authorships,best_oa_location,locations,cited_by_count")
    valid = []
    seen = set()
    for i, item in enumerate(result["results"], 1):
        item["rank"] = i
        title = re.sub(r"[\W_]", "", clean(item["display_name"]).casefold())
        date = item["publication_date"] or ""
        if not date or not max(str(scope["first_year"]), work["published"]) <= date <= scope["cutoff"]:
            emit("exclude_date", work=work["id"], title=item["display_name"], date=date, rank=i)
        elif title in seen:
            emit("exclude_duplicate", work=work["id"], title=item["display_name"], rank=i)
        else:
            valid.append(item)
            seen.add(title)
    if work.get("priority_title"):
        head = valid[:4]
        tail = valid[4:]
        preferred = [x for x in tail if re.search(work["priority_title"], x["display_name"], re.I)]
        valid = head + preferred + [x for x in tail if x not in preferred]
    return result["meta"]["count"], len(result["results"]), valid[:scope["per_work_checks"]]


def pdf_options(item):
    locs = [item["best_oa_location"] or {}, *item["locations"]]
    urls = [x.get("pdf_url") for x in locs]
    doi = item["doi"] or ""
    if "10.18653/v1/" in doi:
        urls.append("https://aclanthology.org/" + doi.rsplit("/", 1)[-1] + ".pdf")
    if "10.48550/arxiv." in doi:
        urls.append("https://arxiv.org/pdf/" + doi.rsplit("arxiv.", 1)[-1])
    for location in locs:
        page = location.get("landing_page_url") or ""
        if "arxiv.org/abs/" in page:
            urls.append(page.replace("/abs/", "/pdf/"))
    return unique(urls)


def get_pages(sources, item, scope, emit, eid):
    for url in pdf_options(item)[:scope["max_pdf_versions"]]:
        try:
            raw = sources.read(url)
            if not raw.startswith(b"%PDF"):
                raise ValueError("响应无 PDF 签名")
            doc = PdfReader(io.BytesIO(raw))
            pages = [p.extract_text() for p in doc.pages[:scope["max_pdf_pages"]]]
            if sum(map(len, pages)) < 1200:
                raise ValueError("文本层不足")
            return url, pages
        except Exception as exc:
            emit("try_other_public_version", evidence=eid, url=url, reason=str(exc)[:130])
    return "", []


def regions(pages):
    in_refs = False
    for page, raw in enumerate(pages, 1):
        header = HEADER.search(raw)
        if header:
            if header.start():
                yield page, "正文", clean(raw[:header.start()])
            in_refs = True
            raw = raw[header.end():]
        appendix = APPENDIX.search(raw) if in_refs else None
        if appendix:
            if appendix.start():
                yield page, "参考文献", clean(raw[:appendix.start()])
            in_refs = False
            raw = raw[appendix.start():]
        yield page, "参考文献" if in_refs else "正文或附录", clean(raw)


def inspect(work, item, pages, eid, emit):
    areas = list(regions(pages))
    # 先用明确的别名定位，参考文献用全题名或 arXiv 编号核验关系。
    name = re.compile(work["aliases"], 0 if work["kind"] == "method" else re.I)
    bib = work["bibliography"]
    refs = [n for n, area, text in areas if area == "参考文献" and (
        bib in text.casefold() or work["landing"].rsplit("/", 1)[-1] in text)]
    if not refs:
        refs = [n for n, _, text in areas if bib in text.casefold() and n > len(pages) / 2]
    first = [(n, m.start(), text) for n, area, text in areas if area != "参考文献" and n <= 2
             for m in name.finditer(text)]
    emit("expand_context", evidence=eid, first_two_page_hits=len(first), reference_pages=unique(refs),
         reason="首页与引言不足以判定用途", action="检查实验、数据与附录")
    hits = []
    for n, area, text in areas:
        if area == "参考文献":
            continue
        for m in name.finditer(text):
            if m.start() and text[max(0, m.start()-12):m.start()].endswith("arxiv.org/"):
                continue
            before = text[max(0, m.start() - 115):m.start()].lower()
            after = text[m.end():min(len(text), m.end() + 140)].lower()
            near = before + " @ " + after
            closer = before[-75:] + " @ " + after[:75]
            citation = re.search(r"^(?:\s*\(?(?:he\s+et\s+al\.|\[\s*\d+))", after)
            if work["kind"] == "data" and re.search(
                r"(data|questions?|problems?|samples?).{0,30}(from|of|on)\s+@|"
                r"(train|filter|sample|use|mix|subset|drawn from|sourced from|construct).{0,58}@|"
                r"@.{0,90}(train(?:ing)? (?:data|set)|randomly sample|select \d|from which \d)", near
            ) and re.search(r"train|rl |fine.tun|select|filter|sample|mix|curat|construct", near):
                label, score = "数据复用", 5
            elif work["kind"] == "data" and re.search(r"similar fashion|following the (?:procedure|practice)|inspired by", closer):
                label, score = "方法借鉴", 4
            elif work["kind"] == "method" and re.search(
                r"experiment|we (?:implement|reproduce|replicate|adapt)|includ.{0,40}baseline|"
                r"baseline.{0,42}@|@.{0,50}(?:baseline|use the external)", near
            ):
                label, score = "实验基线", 5
            elif re.search(r"(reliable|high.quality|effective|improve.{0,20}over baseline)", closer) and citation:
                label, score = "正面描述", 3
            else:
                label, score = "介绍或用途待核", 1
            quote = clean(text[max(0, m.start()-125):m.end()+150]).split()
            center = len(clean(text[max(0, m.start()-125):m.start()]).split())
            # 短引仅保留定位所需的连续文本。
            quote = " ".join(quote[max(0, center-8):center+10])
            hits.append((score, label, n, quote))
    raw_count = len(hits)
    hits.sort(key=lambda h: (-h[0], h[2]))
    if not hits:
        return {"status":"全文已取得，正文锚点未定位","intent":"用途未知","hits":[],
                "reference_pages":unique(refs),"body_hits":raw_count}
    return {"status":"已核对正文与文末条目" if refs else "正文锚点已定位，文末映射待核",
            "intent": hits[0][1] if refs else "用途待核",
            "hits":[{"intent":label,"page":page,"quote":quote} for _,label,page,quote in hits[:3]],
            "reference_pages":unique(refs),"body_hits":raw_count}


def honors(sources, contributors, emit, eid):
    found = []
    for url in (FELLOWS, FELLOW_INDEX):
        try:
            doc = html.fromstring(sources.read(url).decode("utf-8", errors="replace"))
        except ValueError as exc:
            emit("honor_source_unavailable", evidence=eid, url=url, reason=str(exc))
            continue
        if url == FELLOWS:
            known = {clean(x.text_content()).casefold() for x in doc.xpath("//strong|//h3|//h4")}
        else:
            known = {clean(x.text_content()).casefold() for x in doc.xpath("//li")}
        for name in contributors:
            if name.casefold() in known and name not in [x["name"] for x in found]:
                found.append({"name":name,"role":"ACL Fellow 名录同名匹配","url":url})
    emit("verify_citing_authors", evidence=eid, author_count=len(contributors), matches=found)
    return found


def html_report(out, config, selection, rows, coverage):
    esc = lambda s: escape(str(s), quote=True)
    title = config["scholar"]["name"] + "代表作引用核查"
    parts = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             f'<title>{esc(title)}</title>',
             '<style>body{font:16px/1.65 system-ui;margin:3em auto;max-width:1000px;padding:0 1em;color:#142836}a{color:#125776}article{margin:1.2em 0;padding:0 0 1em;border-bottom:1px solid #d5dfe6}small{color:#385265}h1,h2,h3{line-height:1.3}code{font-size:.92em}</style>',
             f'<h1>{esc(title)}</h1><p>规则智能体原始输出 · 调查截止 {esc(config["scope"]["cutoff"])} · 自动标签供复核</p>',
             f'<p><a href="{esc(config["scholar"]["faculty_url"])}">上海交通大学学院身份与代表作列表</a>。在指定研究方向各选一篇，记录图谱分裂并回查原论文署名。</p>']
    for entry in selection:
        key = entry["id"]
        count = coverage[key]
        parts.append(f'<h2>{esc(entry["topic"])}</h2><p><a href="{esc(entry["pdf"])}">{esc(entry["title"])}</a></p>')
        parts.append(f'<p>开放引文接口记录 {count["open_alex_oa"]} 条，扫描 {count["pool"]} 条，抽样 {count["sample"]} 篇，成功取得 {count["fulltext"]} 篇，正文及文末匹配 {count["grounded"]} 篇。论文可同时出现多种用途，统计按主标签和单篇计数。</p>')
        for r in (r for r in rows if r["target"] == key):
            link = r["version"] or r["link"]
            parts.append(f'<article id="{r["id"]}"><h3>{r["id"]}　<a href="{esc(link)}">{esc(r["title"])}</a></h3>')
            parts.append(f'<p>{esc(r["status"])} · {esc(r["intent"])} · 图谱排名 {r["rank"]}</p>')
            for h in r["hits"]:
                parts.append(f'<p><a href="{esc(link)}#page={h["page"]}">PDF 第 {h["page"]} 页</a>　<q>{esc(h["quote"])}</q></p>')
            for a in r["honors"]:
                parts.append(f'<p><a href="{esc(a["url"])}">{esc(a["name"])} · {esc(a["role"])}</a>。该项为合作论文署名线索。</p>')
            parts.append('</article>')
    parts.append('<p>全文覆盖与定位受 PDF 可访问性、参考文献分区、规则别名和样本选择影响。证据用于描述样本内用途。个人表态与效果归因需要独立证据。</p></html>')
    (out/"report.html").write_text("\n".join(parts), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="从学院发表记录追踪后续引文和正文证据")
    parser.add_argument("--input", type=Path, default=Path("input.json"))
    parser.add_argument("--cache", type=Path, default=Path("snapshot"))
    parser.add_argument("--out", type=Path, default=Path("run"))
    parser.add_argument("--offline", action="store_true")
    a = parser.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    config = json.loads(a.input.read_text(encoding="utf-8"))
    scope = config["scope"]
    with (a.out/"trace.jsonl").open("w", encoding="utf-8") as trace:
        def emit(event, **details):
            trace.write(json.dumps({"event":event, **details}, ensure_ascii=False) + "\n")
            trace.flush()

        sources = Sources(a.cache, scope["http_budget"], a.offline, emit)
        publications, selection = representative_works(sources, config, emit)
        rows, coverage = [], {}
        for w in selection:
            total, pool, chosen = sample(sources, w, scope, emit)
            picks = []
            for item in chosen:
                eid = f"E{len(rows)+1:02d}"
                print(eid, item["display_name"], flush=True)
                link = item["doi"] or item["id"]
                authors = unique(x["author"]["display_name"] for x in item["authorships"])
                version, pages = get_pages(sources, item, scope, emit, eid)
                outcome = inspect(w, item, pages, eid, emit) if pages else {
                    "status":"全文未取得或不可解析","intent":"用途未知","hits":[],
                    "reference_pages":[],"body_hits":0}
                hon = honors(sources, authors, emit, eid) if pages and outcome["body_hits"] else []
                row = {"id":eid,"target":w["id"],"citing_id":item["id"],"rank":item["rank"],
                       "title":item["display_name"],"date":item["publication_date"],"link":link,
                       "version":version,"authors":authors,"honors":hon,**outcome}
                emit("classify" if pages else "stop_missing_fulltext", evidence=eid,
                     status=row["status"], intent=row["intent"], hits=row["body_hits"])
                picks.append(row)
                rows.append(row)
            coverage[w["id"]] = {
                "open_alex_oa":total,"pool":pool,"sample":len(chosen),
                "fulltext":sum(bool(x["version"]) for x in picks),
                "grounded":sum(x["status"]=="已核对正文与文末条目" for x in picks),
                "positive_auto":sum(x["intent"] in POSITIVE for x in picks),
                "intents":{key:sum(x["intent"]==key for x in picks)
                           for key in sorted({x["intent"] for x in picks})}}
        emit("finished", http_calls=sources.requested, offline=a.offline)
    dump(a.out/"input.json", config)
    dump(a.out/"selection.json", {"listed":publications,"selected":selection})
    dump(a.out/"coverage.json", coverage)
    dump(a.out/"evidence.json", rows)
    with (a.out/"evidence.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows({k:json.dumps(v, ensure_ascii=False) if isinstance(v, list) else v
                          for k,v in r.items()} for r in rows)
    html_report(a.out, config, selection, rows, coverage)


if __name__ == "__main__":
    main()
