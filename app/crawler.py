"""Bounded public career-page discovery; never claims exhaustive HTML coverage."""
import re
import json
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
import httpx
from bs4 import BeautifulSoup
import ipaddress
import socket

AGENT = "NLJobSearchAgent/0.1"
EARLY = re.compile(r"\b(graduate|new grad|early career|early talent|junior|trainee(?:ship)?|starter|afgestudeerd|entry.level)\b", re.I)
TECH = re.compile(r"\b(software|developer|engineer|engineering|data|cloud|devops|quantitative|quant|trader|trading|technology|technologie|cyber|analytics|IT|ICT|programmer)\b", re.I)
NL = re.compile(r"\b(netherlands|nederland|amsterdam|rotterdam|utrecht|eindhoven|delft|den haag|the hague|amstelveen|zaandam|leiden|haarlem|tilburg|groningen|arnhem|nijmegen|enschede|veldhoven|hilversum|hoofddorp|breda|zwolle|amersfoort|maastricht|s\s*-?hertogenbosch|den bosch|dordrecht|almere|apeldoorn|leeuwarden|netherlands remote|NL)\b", re.I)

def classify(title, location, description=""):
    early = bool(EARLY.search(title))
    tech = bool(TECH.search(title+" "+description[:3000]))
    nl = bool(NL.search(location))
    return "match" if early and tech and nl else "review" if early and tech and not location.strip() else "review" if nl and tech and EARLY.search(description[:5000]) else "other"

def validate_url(url):
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password or p.port not in (None,80,443):
        raise ValueError("Unsupported URL")
    for result in socket.getaddrinfo(p.hostname, p.port or 443, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(result[4][0]).is_global:
            raise ValueError("Non-public address refused")

def crawl(website, career, limit=35):
    jobs, errors, visited, robots = {}, [], set(), {}
    queue = [career or website] if career or website else []
    if not queue:
        return [], "manual_review", ["Add an official website or careers URL"], 0
    with httpx.Client(timeout=12, headers={"User-Agent": AGENT}, follow_redirects=False) as client:
        def raw(url):
            for _ in range(5):
                validate_url(url)
                response = client.get(url)
                if response.is_redirect:
                    url = urljoin(url,response.headers["location"])
                    continue
                response.raise_for_status()
                return response
            raise ValueError("Too many redirects")

        def get(url):
            p=urlsplit(url)
            origin=p.scheme+"://"+p.netloc
            if origin not in robots:
                parser=RobotFileParser()
                try:
                    rr=raw(origin+"/robots.txt")
                    parser.parse(rr.text.splitlines())
                except httpx.HTTPStatusError as e:
                    if e.response.status_code not in (404,410):
                        raise
                    parser.parse([])
                robots[origin]=parser
            if not robots[origin].can_fetch(AGENT,url):
                raise ValueError("Blocked by robots.txt")
            return raw(url)

        def add(title, location, url, description=""):
            if not title or not url: return
            if urlsplit(url).scheme not in ("https","http"): return
            description=BeautifulSoup(str(description),"html.parser").get_text(" ",strip=True)
            jobs[url]={"title":str(title)[:500],"location":str(location or "")[:500],"url":url,"classification":classify(str(title),str(location or ""),description)}

        # Prefer complete listing APIs when a board URL is explicitly known or discovered.
        def board(url):
            p=urlsplit(url); host=p.hostname or ""; parts=p.path.strip("/").split("/")
            if not parts or not parts[0]: return False
            token=parts[0]
            if not re.fullmatch(r"[A-Za-z0-9_-]+",token): return False
            if host in ("boards.greenhouse.io","job-boards.greenhouse.io"):
                data=get("https://boards-api.greenhouse.io/v1/boards/"+token+"/jobs?content=true").json()
                for j in data["jobs"]: add(j["title"],j.get("location",{}).get("name",""),j["absolute_url"],j.get("content",""))
                return True
            if host in ("jobs.lever.co","jobs.eu.lever.co"):
                domain="api.eu.lever.co" if host=="jobs.eu.lever.co" else "api.lever.co"
                data=get("https://"+domain+"/v0/postings/"+token+"?mode=json").json()
                for j in data: add(j["text"],j.get("categories",{}).get("location",""),j["hostedUrl"],j.get("descriptionPlain",""))
                return True
            if host=="jobs.ashbyhq.com":
                data=get("https://api.ashbyhq.com/posting-api/job-board/"+token).json()
                for j in data["jobs"]: add(j["title"],j.get("location",""),j["jobUrl"],j.get("descriptionPlain",""))
                return True
            return False

        def structured(obj, url):
            if isinstance(obj,list):
                for item in obj: structured(item,url)
            elif isinstance(obj,dict):
                types=obj.get("@type",[])
                if types=="JobPosting" or isinstance(types,list) and "JobPosting" in types:
                    locations=obj.get("jobLocation",[])
                    if isinstance(locations,dict): locations=[locations]
                    loc=[]
                    for item in locations:
                        if not isinstance(item,dict): continue
                        address=item.get("address",{})
                        if isinstance(address,dict):
                            loc.extend(str(address.get(k,"")) for k in ("addressLocality","addressRegion","addressCountry"))
                        elif isinstance(address,str): loc.append(address)
                    add(obj.get("title")," ".join(loc),urljoin(url,obj.get("url") or url),obj.get("description",""))
                for key in ("@graph","mainEntity","itemListElement","item"):
                    if key in obj: structured(obj[key],url)

        api_seen=False
        while queue and len(visited)<limit:
            url=queue.pop(0).split("#")[0]
            if url in visited: continue
            visited.add(url)
            try:
                if board(url):
                    api_seen=True
                    if career==url: return list(jobs.values()),"board_processed",errors,len(visited)
                    continue
                res=get(url)
                soup=BeautifulSoup(res.text,"html.parser")
                for tag in soup.select('script[type="application/ld+json"]'):
                    try: structured(json.loads(tag.string or tag.get_text()),str(res.url))
                    except (ValueError,TypeError,KeyError): pass
                for a in soup.select("a[href]"):
                    target=urljoin(str(res.url),a["href"]).split("#")[0]
                    if urlsplit(target).scheme not in ("http","https"): continue
                    label=a.get_text(" ",strip=True)
                    if re.search(r"career|vacanc|vacatur|werken.bij|job|graduate|trainee|next|volgende",label+" "+urlsplit(target).path,re.I) or "next" in a.get("rel",[]):
                        if target not in visited and target not in queue and len(queue)<limit*10:
                            queue.append(target)
            except Exception as exc:
                errors.append(f"{url}: {str(exc)[:300]}")
    if queue: errors.append("Page budget reached; more pages may exist")
    errors.append("HTML discovery is not exhaustive; dynamic pages and unrecognised ATS need review")
    return list(jobs.values()),"partial" if jobs or api_seen or len(errors)>1 else "manual_review",errors,len(visited)
