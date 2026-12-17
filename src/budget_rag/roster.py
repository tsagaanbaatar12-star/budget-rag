"""Which organizations belong to the minister's budget portfolio, by fiscal year and by evidence.

Three official lists do not agree, so each row says which one it rests on:
- Shilendans budget types 31 and 16391, as they stand today (88 organizations), and the 6 aimag departments the owner
  added on the audit's evidence (shilendans.AUDITED_ORGS),
- the 2025 consolidated audit (САГ-2026/17/НА-СТА-ТЕЗ), pages 48-51: central and sport bodies by name, culture
  bodies in the aimags and the capital only as one line per aimag,
- the 2025 internal audit, page 4: 484 organizations = 28 central + 32 sport + 424 local.

The table is evidence for the owner. It does not change the portfolio the assistant answers about (that is
`shilendans.PORTFOLIO_TYPES` and `AUDITED_ORGS`). Run: `PYTHONPATH=src python -m budget_rag.roster` (cached, 1 request a second).
"""
from __future__ import annotations

import csv
import re
from collections import Counter

from . import shilendans
from .config import DATA_ROOT
from .recipients import loose_key

OUTPUT = DATA_ROOT / "shilendans_raw" / "organization_roster.csv"
FIELDS = ["org_id", "org_name", "register_no", "fiscal_year", "status", "indexed", "network", "parent_governor",
          "entity_type", "filing_group", "evidence", "evidence_date", "source_url"]
AUDIT_URL = "https://audit.mn/uploads/7097f2db6cea0d01aade3cacc6ce3c0d.pdf"
INTERNAL_URL = ("https://mocsty.gov.mn/uploads/avlqYEhyywDJtmt2BL1UVJH2ak5AIc9Z9CdUKXI8X5WjBqqVyr4FTMmnN5G3mkAB.pdf")
TDC_URL = "https://legalinfo.mn/mn/detail?lawId=17356458633481"
PORTAL = "https://shilendans.gov.mn/organization/{}"
MINISTER = "Соёл, спорт, аялал жуулчлал, залуучуудын сайд"
ENTERPRISE_GROUP = 5  # "Төрийн өмчит аж ахуй нэгж"

# Names of the 2025 audit's tables 6.1 and 6.2 (pages 48-51) that are spelled otherwise on Shilendans: the portal id.
AUDIT_IDS = {
    4076: 48, 28714: 48, 32049: 48, 33676: 48, 15204: 48, 15686: 48, 20439: 48, 43233: 48, 47094: 48, 42217: 48,
    12877: 48, 15169: 48, 40340: 48, 15981: 48, 21094: 48, 13150: 48, 20758: 48, 15105: 48, 49547: 48,
    102690: 49, 33640: 49, 20751: 49, 81885: 49, 15174: 49, 25045: 49, 55033: 49, 7076: 49, 14027: 49, 8001: 49,
    12904: 49, 33702: 49,
    20060: 50, 31957: 50, 31687: 50, 18727: 50, 16639: 50, 29180: 50, 7352: 50, 21415: 50, 44802: 50, 28820: 50,
    25342: 50, 18008: 50, 40406: 50, 31339: 50, 32909: 50, 33635: 50, 47893: 50, 24832: 50,
    51272: 51, 35813: 51, 48856: 51, 18309: 51, 6746: 51, 38971: 51, 13570: 51, 29729: 51, 18559: 51, 36899: 51,
    43556: 51, 30218: 51, 43680: 51, 33429: 51,
}
ORKHON_SPORT = "Орхон аймгийн Биеийн тамир спортын газар"  # audit page 50, not in Shilendans type 16391
_AIMAG_DEPARTMENT = re.compile(r"айм\w*\s+соёл,?\s+урла\w+.*газар|нийслэлийн\s+соёл,?\s+урла", re.I)
_LOCAL_BODY = re.compile(r"(?:айм\w*|сум\w*|дүүр\w*|хотын|нийслэл\w*)\b.*(?:соёл\w*|музей|театр|номын\s+сан|чуулга)", re.I)
_NOT_CULTURE = re.compile(r"сургууль|их\s+сургуул|цагдаа|цэрг|анги\b|байгаль\s+орчин|цэцэрлэг|спортын?\s+газар", re.I)
WORDS = ("соёлын", "соёл", "музей", "театр", "номын", "чуулга", "урлаг", "спорт", "жуулчлал")


def search_names(client: shilendans.Client, word: str) -> list[dict]:
    search = " AND ".join(["status:true", "isActive:true", "isWish:false", "step:2", f"name:*{word}*"])
    return client.get("/orgs/findOrgListByRequestedFields",
                      {"search": search, "size": 10000, "sort": "name",
                       "requestedFields": "id,name,budgetGovernor,refCityId,registerNo"},
                      shilendans.MINISTRY_ID, service=shilendans.ORG_SERVICE).get("content", [])


def _row(org_id: int, name: str, register: str, year: int, status: str, indexed: bool, network: str, evidence: str,
         date: str, url: str, governor: str = MINISTER, entity: str = "төсөвт байгууллага",
         group: int | str = shilendans.BUDGET_GROUP) -> dict:
    return dict(zip(FIELDS, (org_id, " ".join(name.split()), register, year, status, "yes" if indexed else "no", network,
                             governor, entity, group, evidence, date, url)))


def build(client: shilendans.Client, checked_on: str) -> list[dict]:
    rows: list[dict] = []
    portfolio = shilendans.find_portfolio_orgs(client)
    for org in portfolio:
        sport = org.sector == "Спорт"
        local = not sport and org.id not in AUDIT_IDS
        audited = org.id in shilendans.AUDITED_ORGS
        network = "спорт" if sport else "орон нутгийн соёл" if local else "төвийн"
        enterprise = shilendans.find_recurring_id(client, org.id, 2025) is None \
            and shilendans.find_other_group(client, org.id, 2025) is not None
        kind = {"entity": "төрийн өмчит аж ахуйн нэгж" if enterprise else "төсөвт байгууллага",
                "group": ENTERPRISE_GROUP if enterprise else shilendans.BUDGET_GROUP}
        add = lambda year, status, evidence, date, url, governor=MINISTER: rows.append(  # noqa: E731
            _row(org.id, org.name, org.register_no, year, status, True, network, evidence, date, url, governor, **kind))
        if audited:
            page = 50 if sport else 49
            add(2025, "in_scope", f"2025 оны нэгтгэсэн аудитын нэрсийн хүснэгт, {page}-р хуудас. Шилэн данс аймгийн төсвийн "
                "төрөлд бүртгэсэн. Эзний 2026-12-16-ны шийдвэрээр нэмсэн", "2026", f"{AUDIT_URL}#page={page}")
            for year in (2023, 2024, 2026):
                add(year, "unresolved", "Зөвхөн 2025 оны аудитаар нотлогдсон. Тухайн оны нэрсийн жагсаалт олдоогүй",
                    checked_on, PORTAL.format(org.id))
            continue
        for year in (2023, 2024):
            before = ("Монгол Улсын сайд, Олимп, нийтийн биеийн тамир, спортын Үндэсний хорооны дарга" if sport
                      else "Соёлын сайд")
            governor = before if year == 2023 else f"{before} (анх баталсан), {MINISTER} (2024-08-30-ны тодотгол)"
            add(year, "unresolved", "Шилэн дансны одоогийн ангилал. Тухайн оны нэрсийн жагсаалт олдоогүй, захирагчийг "
                "төсвийн хуулийн 6.1-ээр бичсэн", checked_on, PORTAL.format(org.id), governor)
        if org.id in AUDIT_IDS:
            page = AUDIT_IDS[org.id]
            add(2025, "in_scope", f"2025 оны нэгтгэсэн аудитын нэрсийн хүснэгт, {page}-р хуудас", "2026",
                f"{AUDIT_URL}#page={page}")
        elif local and _AIMAG_DEPARTMENT.search(org.name):
            add(2025, "in_scope", "2025 оны нэгтгэсэн аудит аймаг бүрийг Соёл урлагийн газрын дор нэг мөрөөр нэгтгэсэн, "
                "49–50-р хуудас", "2026", f"{AUDIT_URL}#page=49")
        else:
            add(2025, "unresolved", "Аудитын нэрсийн хүснэгтэд нэрээр алга. Шилэн дансны одоогийн ангиллаар багцад "
                "бүртгэлтэй", checked_on, PORTAL.format(org.id))
        add(2026, "in_scope", "Шилэн дансны төсвийн төрөл " + ("16391" if sport else "31"), checked_on,
            PORTAL.format(org.id))

    known = {org.id for org in portfolio}
    found = {int(item["id"]): item for word in WORDS for item in search_names(client, word)}
    for org_id, item in sorted(found.items()):
        name, register = str(item["name"]), str(item.get("registerNo") or "")
        if org_id in known:
            continue
        if loose_key(name) == loose_key(ORKHON_SPORT):
            rows.append(_row(org_id, name, register, 2025, "in_scope", False, "спорт",
                             "2025 оны нэгтгэсэн аудитын нэрсийн хүснэгт, 50-р хуудас. Шилэн дансны 16391 төрөлд алга",
                             "2026", f"{AUDIT_URL}#page=50"))
        elif _NOT_CULTURE.search(name):
            continue
        elif _AIMAG_DEPARTMENT.search(name):
            rows.append(_row(org_id, name, register, 2025, "in_scope", False, "орон нутгийн соёл",
                             "2025 оны нэгтгэсэн аудит энэ аймгийг Соёл урлагийн газрын дор нэгтгэсэн, 49–50-р хуудас. "
                             "Шилэн дансны 31 төрөлд алга", "2026", f"{AUDIT_URL}#page=49"))
        elif _LOCAL_BODY.search(name):
            rows.append(_row(org_id, name, register, 2025, "unresolved", False, "орон нутгийн соёл",
                             "2025 оны дотоод аудит орон нутгийн 424 байгууллагыг багцад тоолсон (4-р хуудас) ч нэрсийг "
                             "жагсаагаагүй", "2025", f"{INTERNAL_URL}#page=4"))
    tdc = found.get(5061)
    if tdc:
        kind = {"entity": "төрийн өмчит аж ахуйн тооцоот үйлдвэрийн газар", "group": ENTERPRISE_GROUP}
        name, register = str(tdc["name"]), str(tdc.get("registerNo") or "")
        rows.append(_row(5061, name, register, 2025, "unresolved", False, "аялал жуулчлал",
                         "Засгийн газрын 2025-05-07-ны 219-р тогтоол сайдын багцад хамааруулсан, харин 2025 оны "
                         "нэгтгэсэн аудит «Аялал жуулчлалын үндэсний төв ТӨҮГ»-ыг харьяаллын бус гэж бичсэн (32-р "
                         "хуудас, нэр нь өөр тул ижил байгууллага эсэх нь батлагдаагүй). Шилэн дансанд байгаль орчны яамны 13 төрөлд бүртгэлтэй", "2025-05-07", TDC_URL, **kind))
        rows.append(_row(5061, name, register, 2026, "unresolved", False, "аялал жуулчлал",
                         "219-р тогтоол хүчинтэй. 2026 оны 3, 6, 10-р сарын 1116 маягт порталд алга", checked_on, TDC_URL, **kind))
    return rows


def main() -> None:
    from datetime import date

    client = shilendans.Client(cache_dir=DATA_ROOT / "shilendans_raw" / "cache")
    rows = build(client, date.today().isoformat())
    with OUTPUT.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"{len(rows)} мөр -> {OUTPUT}")
    for key, number in sorted(Counter((r["fiscal_year"], r["status"], r["indexed"], r["network"]) for r in rows).items()):
        print(key, number)


if __name__ == "__main__":
    main()
