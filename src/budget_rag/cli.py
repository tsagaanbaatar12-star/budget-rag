from __future__ import annotations

import argparse
from collections import Counter
import sqlite3
import sys
from pathlib import Path

from .answer import answer_question
from .config import INDEX_PATH, PUBLIC_INDEX_PATH, Settings
from .db import connect, connect_readonly
from .ingestion import ingest_all


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="budget-rag", description="Соёлын салбарын төсвийн эх сурвалжтай хайлт")
    sub = parser.add_subparsers(dest="command", required=True)
    ingest = sub.add_parser("ingest", help="бэлэн корпус ба бүтэцтэй хүснэгтүүдийг локал SQLite-д индексжүүлэх")
    ingest.add_argument("--limit", type=int, help="туршилтаар зөвхөн эхний N баримтын хэсгийг индексжүүлэх")
    ingest.add_argument("--index", type=Path, default=INDEX_PATH)
    reembed = sub.add_parser("reembed", help="баримтын хэсгүүдийг EMBEDDING_MODEL-оор дахин embed хийх, багцаар "
                                             "(Gemini-ийн өдрийн хязгаарт зогсож, дахин ажиллуулахад үргэлжилнэ)")
    reembed.add_argument("--index", type=Path, required=True,
                         help="индексийн ХУУЛБАР (жишээ нь data/index/budget_rag_gemini-embedding-001.sqlite3)")
    ask = sub.add_parser("ask", help="нэг асуулт тавих")
    ask.add_argument("question")
    ask.add_argument("--verbose", action="store_true", help="хайлтын оноо болон chunk ID харуулах")
    ask.add_argument("--index", type=Path, default=INDEX_PATH)
    chat = sub.add_parser("chat", help="терминалын интерактив асуулт-хариулт")
    chat.add_argument("--verbose", action="store_true")
    chat.add_argument("--index", type=Path, default=INDEX_PATH)
    anomalies = sub.add_parser("anomalies", help="нягтлах шаардлагатай (ердийн бус) гүйлгээний жагсаалт")
    anomalies.add_argument("--top", type=int, default=10, help="хэдэн гүйлгээ харуулах")
    anomalies.add_argument("--evaluate", action="store_true", help="зохиомол 20 гүйлгээ нэмж recall хэмжих")
    anomalies.add_argument("--runs", type=int, default=10, help="үнэлгээг хэдэн удаа санамсаргүй давтах")
    anomalies.add_argument("--with-ceiling", action="store_true",
                           help="үнэлгээнд худалдан авалтын хязгаарын 2 шинжийг загварт нэмж харьцуулах")
    anomalies.add_argument("--with-repeat-variants", action="store_true",
                           help="өөр бичлэгтэй тушаалын дугаар бүхий зохиомол давталтаар үнэлэх")
    anomalies.add_argument("--index", type=Path, default=INDEX_PATH)
    evaluate = sub.add_parser("eval", help="20 асуултын үнэлгээ (eval/questions.csv), үр дүн eval/results/-д")
    evaluate.add_argument("--llm", action="store_true", help="тайлбарыг Gemini-ээр бичүүлж үнэлэх (үнэгүй хязгаарт)")
    evaluate.add_argument("--label", default="", help="үр дүнгийн файлын нэрийн төгсгөл (жишээ нь baseline)")
    evaluate.add_argument("--index", type=Path, default=INDEX_PATH)
    evaluate.add_argument("--pause", type=float, default=0.0,
                          help="секунд асуулт хооронд (Gemini-ийн минутын үнэгүй хязгаарт хүрэхгүйн тулд, жишээ нь 6)")
    evaluate.add_argument("--retrieval", action="store_true",
                          help="зөвхөн баримтын хайлт: зөв хэсгийн байр (Hit@1, Hit@5, MRR), хариу бичихгүй")
    evaluate.add_argument("--verification", action="store_true",
                          help="зөвхөн ишлэлийн шалгалт: eval/verification_cases.jsonl-ийн үнэн хариулт болон утгыг нь "
                               "эргүүлсэн хувилбарууд (Gemini, индекс хэрэггүй)")
    evaluate.add_argument("--questions", type=Path, default=None,
                          help="асуултын өөр CSV (жишээ нь eval/hard_questions.csv); анхдагч нь eval/questions.csv")
    collect = sub.add_parser("collect", help="Шилэн данснаас 5 саяас дээш зарлагын гүйлгээ татах (кэштэй, 1 хүсэлт/сек)")
    collect.add_argument("--org", type=int, nargs="+", help="Зөвхөн эдгээр байгууллага (өгөхгүй бол яам + бүх харьяа)")
    collect.add_argument("--years", type=int, nargs="+", default=[2023, 2024, 2025, 2026])
    collect.add_argument("--list-orgs", action="store_true", help="Байгууллагын жагсаалтыг л харуулах")
    collect.add_argument("--refresh-gaps", action="store_true",
                         help="маягтгүй, тайлангүй, ашиглах мөргүй саруудыг порталаас дахин шалгах")
    complete = sub.add_parser("completeness", help="тайлагналт дутуу байж болзошгүй байгууллагууд (нягтлах)")
    complete.add_argument("--year", type=int, help="зөвхөн энэ он")
    complete.add_argument("--top", type=int, default=15)
    complete.add_argument("--index", type=Path, default=INDEX_PATH)
    execution = sub.add_parser("collect-execution",
                               help="Шилэн данснаас төсвийн гүйцэтгэл (маягт 1590) татах (кэштэй, 1 хүсэлт/сек)")
    execution.add_argument("--org", type=int, nargs="+", help="Зөвхөн эдгээр байгууллага")
    execution.add_argument("--years", type=int, nargs="+", default=[2023, 2024, 2025, 2026])
    monthly = sub.add_parser("collect-execution-months",
                             help="маягт 1590-ийн сар бүрийн тайланг татах (кэштэй, 1 хүсэлт/сек, тасарвал үргэлжилнэ)")
    monthly.add_argument("--years", type=int, nargs="+", default=[2023, 2024, 2025, 2026])
    monthly.add_argument("--months", type=int, nargs="+", default=list(range(1, 13)))
    monthly.add_argument("--org", type=int, nargs="+", help="Зөвхөн эдгээр байгууллага")
    monthly.add_argument("--refresh", choices=("none", "missing", "all"), default="none",
                         help="кэшлэсэн «тайлан алга» (missing) эсвэл бүх (all) сарын төлөвийг дахин асуух")
    sub.add_parser("collect-revenue",
                   help="ҮСХ-ноос нэгдсэн болон орон нутгийн төсвийн орлогыг төрлөөр татах (4 хүсэлт)")
    sub.add_parser("collect-population", help="ҮСХ-ноос аймаг, нийслэлийн хүн амыг хот/хөдөөгөөр татах (2 хүсэлт)")
    sub.add_parser("llm-check", help="LLM API (Gemini) холболтыг нэг богино асуултаар шалгах")
    counts = sub.add_parser("usage", help="вэб апп-д ирсэн асуултын тоо, өдрөөр (асуултын текст хадгалдаггүй)")
    counts.add_argument("--days", type=int, default=30)
    publish = sub.add_parser("publish-index", help="вэб апп-д зориулж индексийн нийтийн хуулбар (deploy/) гаргах")
    publish.add_argument("--index", type=Path, default=INDEX_PATH)
    publish.add_argument("--target", type=Path, default=PUBLIC_INDEX_PATH)
    return parser


def _collect(org_ids: list[int] | None, years: list[int], list_only: bool, refresh_gaps: bool = False) -> None:
    from datetime import date

    from .config import DATA_ROOT
    from .shilendans import CSV_FIELDS, MONTH_FIELDS, ORG_FIELDS, Client, collect, find_portfolio_orgs, write_csv

    out_dir = DATA_ROOT / "shilendans_raw"
    client = Client(cache_dir=out_dir / "cache")
    orgs = find_portfolio_orgs(client)
    if org_ids:
        orgs = [org for org in orgs if org.id in set(org_ids)]
    write_csv([org.as_row() for org in orgs], out_dir / "organizations.csv", ORG_FIELDS)
    groups = Counter(f"{org.group} ({org.location})" for org in orgs)
    print(f"{len(orgs)} байгууллага: " + "; ".join(f"{name} {n}" for name, n in sorted(groups.items())))
    if list_only:
        for org in orgs:
            print(f"  {org.id:>6}  {org.group:<14} {org.location:<11} {org.name}")
        return
    today = date.today()
    last_month = {today.year: today.month - 1}  # this month's report is not due yet
    print(f"Он: {years}. Хүсэлт бүрийн хооронд 1 сек хүлээнэ; татсан хариу кэшлэгдэнэ.")
    records, months, problems = collect(client, orgs, years, last_month=last_month, refresh_gaps=refresh_gaps)
    write_csv(records, out_dir / "transactions_portfolio.csv")
    write_csv(months, out_dir / "report_months.csv", MONTH_FIELDS)
    (out_dir / "collect_problems.txt").write_text("\n".join(problems), encoding="utf-8")
    print(f"\n{len(records)} гүйлгээ -> {out_dir / 'transactions_portfolio.csv'}")
    print(f"Шинэ хүсэлт: {client.requests_made}; анхааруулга: {len(problems)} (collect_problems.txt)")


def _print_review(connection: sqlite3.Connection, top: int) -> None:
    from .anomaly import review_list  # imported here: ML libraries load only when needed

    print("НЯГТЛАХ ГҮЙЛГЭЭНҮҮД — Isolation Forest-ын оноогоор эрэмбэлэв.")
    print("Анхаар: энэ жагсаалт бусдаас ЯЛГААТАЙ гүйлгээг харуулна; зөрчил гэсэн үг БИШ.\n")
    for _, row in review_list(connection, top=top).iterrows():
        print(
            f"#{row['if_rank']} (LOF эрэмбэ #{row['lof_rank']}) {row['transaction_date']} — "
            f"{row['amount_mnt']:,.2f} ₮ — {row['recipient_display']}"
        )
        if row.get("org_name"):
            print(f"   Төлөгч: {row['org_name']}")
        print(f"   Утга: {row['description_display']}")
        for reason in row["reasons"]:
            print(f"   • {reason}")
        print(f"   Эх сурвалж: {row['source_url']} (CSV мөр {row['csv_row']})\n")


def _print_completeness(connection: sqlite3.Connection, year: int | None, top: int) -> None:
    from .anomaly import display_name  # the review view hides private individuals
    from .completeness import DISCLAIMER, describe, review_list

    items = review_list(connection, year)
    print(f"ТАЙЛАГНАЛТ ДУТУУ БАЙЖ БОЛЗОШГҮЙ — НЯГТЛАХ ({year or 'бүх он'}): {len(items)} байгууллага-жил.")
    print(f"Анхаар: {DISCLAIMER}\n")
    for number, item in enumerate(items[:top], 1):
        print(f"{number}. {item.org_name} — {item.year}")
        for line in describe(item, display_name):
            print(f"   • {line}")
        print()


def _print_ceiling(connection: sqlite3.Connection, top: int) -> None:
    from .anomaly import NEAR_CEILING_SHARE, SPLIT_WINDOW_DAYS, ceiling_list

    rows, counts = ceiling_list(connection, top=top)
    print("ХУДАЛДАН АВАЛТЫН ДЭЭД ХЯЗГААРТАЙ ХОЛБООТОЙ — НЯГТЛАХ (2024-01-03-ны 02 тогтоол: 20 / 100 / 150 сая ₮).")
    print(f"{counts['rows']} мөрөөс: хязгаараас {round((1 - NEAR_CEILING_SHARE) * 100)}%-иас бага доогуур "
          f"{counts['near_ceiling']}; {SPLIT_WINDOW_DAYS} хоногт нэг хүлээн авагчид тус бүр хязгаараас бага ч "
          f"нийлээд давсан {counts['split_over_ceiling']}; хоёулаа {counts['both']}.")
    print("Анхаар: хязгаар нь нэг төлбөрт биш, худалдан авалтын төсөвт өртөгт хамаарна; урьдчилгаа, хэсэгчилсэн "
          "төлбөр, тушаалаар олгосон санхүүжилт ч ийм харагдана. Гэрээтэй нь тулгаж шалгана.\n")
    for number, (_, row) in enumerate(rows.iterrows(), 1):
        print(f"{number}. {row['transaction_date']} — {row['amount_mnt']:,.2f} ₮ — {row['recipient_display']}")
        if row.get("org_name"):
            print(f"   Төлөгч: {row['org_name']}")
        print(f"   Утга: {row['description_display']}")
        for reason in row["reasons"]:
            print(f"   • {reason}")
        print(f"   Эх сурвалж: {row['source_url']} (CSV мөр {row['csv_row']})\n")


def _print_repeat_pairs(connection: sqlite3.Connection, top: int) -> None:
    from .review import repeat_variant_payments

    items, count = repeat_variant_payments(connection, top=top)
    print(f"ТУШААЛЫН ДУГААРЫН БИЧЛЭГ ӨӨР — НЯГТЛАХ. {count} хос.")
    for item in items:
        print(item.title)
        for line in item.lines:
            print(f"   • {line}")
        for source in (item.source, *item.related_sources):
            if source:
                print(f"   Эх сурвалж: {source}")


def _print_evaluation(connection: sqlite3.Connection, runs: int, *, with_ceiling: bool = False,
                      with_repeat_variants: bool = False) -> None:
    from .anomaly import CEILING_FEATURES, EXCLUSION_REASONS, FEATURES, INJECTION_TYPES, evaluate

    result = evaluate(connection, runs=runs, description_variants=with_repeat_variants)
    with_rules = (evaluate(connection, runs=runs, columns=FEATURES + CEILING_FEATURES,
                           description_variants=with_repeat_variants) if with_ceiling else None)
    excluded = result["excluded"]
    print(f"ML-д оруулаагүй {sum(excluded.values())} мөр (хариулт эдгээрийг нийтэлснээр нь харуулна):")
    for key, label in EXCLUSION_REASONS.items():
        if excluded.get(key):
            print(f"  {excluded[key]:>5}  {label}")
    print(
        f"Үнэлгээ: {result['rows']} мөр (жинхэнэ + {result['fakes']} зохиомол), {result['runs']} удаа давтав.\n"
        f"Recall@{result['fakes']} = эхний {result['fakes']} мөрөнд зохиомол гүйлгээний хэдэн хувь орсон бэ.\n"
    )
    labels = {"isolation_forest": "Isolation Forest", "lof": "LOF", "largest_amount": "Зөвхөн дүнгээр эрэмбэлэх"}
    for name, (mean, std) in result["recall"].items():
        print(f"  {labels[name]:<26} {mean:6.1%} ± {std:.1%}")
    print(f"  {'Санамсаргүй таавар':<26} {result['chance']:6.1%}\n")
    print("Төрөл тус бүрээр (барьсан хувь):")
    print(f"  {'':<18}" + "".join(f"{labels[n][:16]:>18}" for n in labels))
    for kind in INJECTION_TYPES:
        print(f"  {kind:<18}" + "".join(f"{result['by_type'][n][kind]:>18.0%}" for n in labels))
    if with_rules:
        mean, std = with_rules["recall"]["isolation_forest"]
        print(f"\nХязгаарын 2 шинжийг загварт нэмбэл: Isolation Forest {mean:.1%} ± {std:.1%} (нэмээгүй: "
              f"{result['recall']['isolation_forest'][0]:.1%}). Төрлөөр: "
              + ", ".join(f"{kind} {share:.0%}" for kind, share in with_rules["by_type"]["isolation_forest"].items()))

    if with_repeat_variants:
        with_variants = evaluate(connection, runs=runs, columns=[*FEATURES, "notation_variant_repeats"],
                                 description_variants=True)
        before = result["by_type"]["isolation_forest"]["duplicate_payment"]
        after = with_variants["by_type"]["isolation_forest"]["duplicate_payment"]
        mean, std = with_variants["recall"]["isolation_forest"]
        print(f"\nБичлэгийн ялгаатай давталтын шинжийг загварт нэмэхэд нийт Recall {mean:.1%} ± {std:.1%}.")
        print(f"Давталтын Recall {before:.1%} → {after:.1%}. "
              f"Хос олох дүрэм зохиомол давталтын {result['notation_variant_recall']:.1%}-д таарсан.")


def _print_retrieval(connection: sqlite3.Connection, settings: Settings) -> int:
    from .evaluation import retrieval_questions, retrieval_scores

    questions = retrieval_questions()
    scores = retrieval_scores(connection, settings, questions=questions)
    print(f"Баримтын хайлт: {settings.embedding_model}, {len(questions)} асуулт (зөв хэсэг эхний 10-д)")
    for name, label in (("hybrid", "Апп-ын холимог оноо"), ("dense", "Зөвхөн утгаар (embedding)")):
        score = scores[name]
        print(f"  {label:28} Hit@1 {score['hit1']:.0%}  Hit@5 {score['hit5']:.0%}  MRR {score['mrr']:.3f}")
    print("  Асуулт бүрийн байр (холимог / утгаар):")
    for question_id, _, _ in questions:
        hybrid, dense = scores["hybrid"]["ranks"][question_id], scores["dense"]["ranks"][question_id]
        print(f"    {question_id:4} {hybrid or '-':>3} / {dense or '-':>3}")
    return 0


def _print_eval(connection: sqlite3.Connection, settings: Settings, use_llm: bool, label: str,
                questions_path: Path | None = None, pause: float = 0.0) -> None:
    from datetime import date

    from .evaluation import CATEGORIES, RESULTS_DIR, load_questions, run, save, summary

    questions = load_questions(questions_path) if questions_path else None
    results = run(connection, settings, use_llm=use_llm, questions=questions, pause=pause)
    print(f"{len(results)} АСУУЛТЫН ҮНЭЛГЭЭ — {'Gemini ' + settings.llm_model if use_llm else 'хиймэл оюунгүй (баримтын эх текст)'}\n")
    for r in results:
        rank = f" [зөв баримт #{r.gold_rank}]" if r.gold_rank else ""
        reread = f"\n      → {r.reread}" if r.reread else ""
        shown = {"unchecked": " [эх текст: шалгалтад тэнцээгүй]", "llm_failed": " [эх текст: үйлчилгээ ажиллаагүй]"}
        print(f"{'✓' if r.passed else '✗'} {r.question.id} {r.route:<9} {r.question.question}{rank}"
              f"{shown.get(r.excerpt_shown, '')}{reread}")
        for problem in r.problems:
            print(f"      – {problem}")
    totals = summary(results)
    print()
    for category, name in CATEGORIES.items():
        passed, total = totals[category]
        print(f"{name:<13} {passed}/{total}")
    passed, total = totals["all"]
    print(f"{'Нийт':<13} {passed}/{total} ({passed / max(1, total):.0%})")
    found, searched = totals["retrieval"]
    print(f"Баримтын хайлт: зөв баримт эхний {settings.top_k}-д {found}/{searched}")
    if use_llm:
        unchecked, llm_failed = totals["unchecked"][0], totals["llm_failed"][0]
        print(f"Тайлбарын оронд эх текст харуулсан: {unchecked + llm_failed} "
              f"(ишлэлийн шалгалтад тэнцээгүй {unchecked}, үйлчилгээ ажиллаагүй {llm_failed})")
    prefix = f"{questions_path.stem}_" if questions_path else ""
    path = RESULTS_DIR / f"{date.today()}_{prefix}{label or ('llm' if use_llm else 'no-llm')}.csv"
    save(results, path)
    print(f"\nҮр дүн: {path}")


def _ask(connection: sqlite3.Connection, settings: Settings, question: str, verbose: bool) -> None:
    answer, route = answer_question(connection, settings, question, verbose=verbose)
    print(f"[{route.kind.upper()}] {route.reason}\n")
    print(answer)


def _collect_execution(org_ids: list[int] | None, years: list[int]) -> None:
    from datetime import date

    from .config import DATA_ROOT
    from .shilendans import EXECUTION_FIELDS, Client, collect_execution, find_portfolio_orgs, write_csv

    out_dir = DATA_ROOT / "shilendans_raw"
    client = Client(cache_dir=out_dir / "cache")
    orgs = find_portfolio_orgs(client)
    if org_ids:
        orgs = [org for org in orgs if org.id in set(org_ids)]
    today = date.today()
    print(f"{len(orgs)} байгууллага, он: {years}. Хүсэлт бүрийн хооронд 1 сек; кэшлэгдэнэ.")
    records, problems = collect_execution(client, orgs, years, last_month={today.year: today.month - 1})
    write_csv(records, out_dir / "execution_1590.csv", EXECUTION_FIELDS)
    (out_dir / "execution_problems.txt").write_text("\n".join(problems), encoding="utf-8")
    print(f"\n{len(records)} мөр -> {out_dir / 'execution_1590.csv'}")
    print(f"Шинэ хүсэлт: {client.requests_made}; анхааруулга: {len(problems)} (execution_problems.txt)")


def _collect_execution_months(years: list[int], months: list[int], org_ids: list[int] | None, refresh: str) -> None:
    from datetime import date

    from .config import DATA_ROOT
    from .shilendans import (EXECUTION_MONTH_FIELDS, EXECUTION_STATUS_FIELDS, Client, collect_execution_months,
                             find_portfolio_orgs, merge_csv)

    out_dir = DATA_ROOT / "shilendans_raw"
    client = Client(cache_dir=out_dir / "cache")
    orgs = [org for org in find_portfolio_orgs(client) if not org_ids or org.id in set(org_ids)]
    today = date.today()
    periods = [(year, month) for year in years for month in months if (year, month) < (today.year, today.month)]
    print(f"{len(orgs)} байгууллага, {len(periods)} сар. Хүсэлт бүрийн хооронд 1 сек; сар бүрийн дараа хадгална.")
    problems: list[str] = []
    for period in periods:  # saved after each month, so an interrupted run loses nothing
        statuses, records, failed = collect_execution_months(client, orgs, [period], today=today.isoformat(),
                                                             refresh=refresh, log=lambda line: print(line, flush=True))
        keys = {(str(row["org_id"]), row["report_month"]) for row in statuses}
        merge_csv(out_dir / "execution_1590_status.csv", statuses, EXECUTION_STATUS_FIELDS, keys)
        merge_csv(out_dir / "execution_1590_monthly.csv", records, EXECUTION_MONTH_FIELDS, keys)
        problems += failed
    for line in problems:
        print(f"  ! {line}")
    print(f"Шинэ хүсэлт: {client.requests_made}; алдаа: {len(problems)}")


def _llm_check(settings: Settings) -> int:
    """One short request with a tiny evidence passage: is the key valid, the model there, [E1] cited?"""
    import time

    from .generation import LlmError, evidence_prompt, gemini_models, generate

    print(f"LLM_PROVIDER={settings.llm_provider}; LLM_MODEL={settings.llm_model}")
    if settings.llm_provider == "none":
        print("LLM холбогдоогүй. .env файлд LLM_PROVIDER=gemini, GEMINI_API_KEY=... гэж бичнэ үү (.env.example-г үз).")
        return 1
    try:
        if settings.llm_provider == "gemini":
            models = gemini_models(settings)
            if settings.llm_model not in models:
                lite = [name for name in models if "flash" in name] or models
                print(f"'{settings.llm_model}' загвар энэ түлхүүрт алга. Боломжтой: {', '.join(lite[:12])}")
                return 1
            print(f"Түлхүүр хүчинтэй; '{settings.llm_model}' загвар байна.")
        prompt = evidence_prompt(
            "Энэ туслах юуны тухай асуултад хариулдаг вэ?",
            [("check", "Энэ туслах Соёл, спорт, аялал жуулчлал, залуучуудын яамны төсвийн талаарх асуултад "
                       "эх сурвалжтай хариулна.")],
        )
        started = time.monotonic()
        reply = generate(settings, prompt)
    except LlmError as exc:
        print(f"LLM ажилласангүй: {exc}")
        return 1
    print(f"Хариу ({time.monotonic() - started:.1f} сек):\n{reply}")
    if "[E1]" not in reply:
        print("Анхаар: хариу эх сурвалжийн [E1] тэмдгийг дурдсангүй — заавар дагалтыг шалгана уу.")
    print("OK: LLM холбогдсон. Одоо `ask` эсвэл `chat` командаар асуулт тавьж шалгана уу.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        settings = Settings.load()
        if args.command == "collect":
            _collect(args.org, args.years, args.list_orgs, args.refresh_gaps)
            return 0
        if args.command == "collect-execution":
            _collect_execution(args.org, args.years)
            return 0
        if args.command == "collect-execution-months":
            _collect_execution_months(args.years, args.months, args.org, args.refresh)
            return 0
        if args.command == "llm-check":
            return _llm_check(settings)
        if args.command == "usage":
            from .usage import daily, kinds, usage_path

            rows = daily(days=args.days)
            print(f"Асуултын тоо ({usage_path() or 'тоолохгүй: BUDGET_RAG_USAGE=off'}):")
            for row in rows:
                print("  " + "; ".join(f"{key} {value}" for key, value in row.items()))
            if not rows:
                print("  одоогоор тоолсон асуулт алга")
            for key, title in (("topics", "Асуултын төрөл"), ("needs", "Хариулаагүй асуулт юу хүссэн"),
                               ("years", "Асуусан он")):
                found = kinds(days=args.days)[key]
                if found:
                    print(f"\n{title}:")
                    for row in found:
                        print("  " + "; ".join(f"{name} {value}" for name, value in row.items()))
            return 0
        if args.command == "publish-index":
            from .db import publish_index

            result = publish_index(args.index, args.target)
            print(f"{args.target}: {result['bytes'] / 1_000_000:.1f} MB; хувь хүний регистрийн хэш нуусан: "
                  f"{result['hidden_registers']} мөр. Хүлээн авагчийг нууцалсан {result['private_rows']} мөр. "
                  "Git-д commit хийж push хийхэд апп шинэчлэгдэнэ.")
            return 0
        if args.command == "collect-revenue":
            import time

            from .national_revenue import collect, collect_local, parse, parse_local

            path = collect()
            periods = sorted({row.period for row in parse(path)})
            print(f"{path}: {periods[0]}..{periods[-1]} ({len(periods)} сар, өссөн дүнгээр).")
            time.sleep(1)  # one request per second
            local = collect_local()
            years = sorted({row.year for row in parse_local(local)})
            print(f"{local}: орон нутгийн төсөв {years[0]}..{years[-1]} (жилээр). Дараа нь `ingest`.")
            return 0
        if args.command == "collect-population":
            from .population import collect as collect_population, parse as parse_population

            path = collect_population()
            years = sorted({row.year for row in parse_population(path)})
            print(f"{path}: хүн ам {years[0]}..{years[-1]} (аймаг, нийслэл, хот/хөдөө). Дараа нь `ingest`.")
            return 0
        if args.command == "ingest":
            outcomes = ingest_all(args.index, settings, limit=args.limit)
            print(f"Локал индекс: {args.index}")
            for name, (count, refreshed) in outcomes.items():
                state = "шинэчилсэн" if refreshed else "өөрчлөлтгүй"
                print(f"- {name}: {count} мөр/хэсэг ({state})")
            print("Гүйлгээний тоон асуулт SQL template-ээр ажиллана; LLM-д SQL үүсгүүлэхгүй.")
            return 0
        if not args.index.is_file():
            raise FileNotFoundError(f"Индекс олдсонгүй: {args.index}. Эхлээд `python -m budget_rag ingest` ажиллуулна уу.")
        connection = connect_readonly(args.index) if args.command == "anomalies" else connect(args.index)
        try:
            if args.command == "reembed":
                from .ingestion import reembed

                done, left = reembed(connection, settings)
                print(f"{settings.embedding_model}: {done} хэсэг embed хийлээ, {left} үлдэв."
                      + (" Дахин ажиллуулбал үргэлжилнэ (Gemini-ийн өдрийн хязгаар бол маргааш)." if left else " Бүгд бэлэн."))
                return 0
            if args.command == "ask":
                _ask(connection, settings, args.question, args.verbose)
                return 0
            if args.command == "completeness":
                _print_completeness(connection, args.year, args.top)
                return 0
            if args.command == "eval" and args.verification:
                from .verification_check import load_cases, measure

                print("\n".join(measure(load_cases()).lines()))
                return 0
            if args.command == "eval" and args.retrieval:
                return _print_retrieval(connection, settings)
            if args.command == "eval":
                _print_eval(connection, settings, args.llm, args.label, args.questions, args.pause)
                return 0
            if args.command == "anomalies":
                if args.evaluate:
                    _print_evaluation(connection, args.runs, with_ceiling=args.with_ceiling,
                                      with_repeat_variants=args.with_repeat_variants)
                else:
                    _print_review(connection, args.top)
                    _print_repeat_pairs(connection, args.top)
                    _print_ceiling(connection, args.top)
                return 0
            print("Төсвийн мэдээлэл хайх горим. Гарахдаа exit эсвэл quit бичнэ үү.")
            while True:
                try:
                    question = input("\nАсуулт> ").strip()
                except EOFError:
                    print()
                    break
                except KeyboardInterrupt:
                    print()
                    break
                if question.casefold() in {"exit", "quit", "гарах"}:
                    break
                if question:
                    _ask(connection, settings, question, args.verbose)
            return 0
        finally:
            connection.close()
    except (FileNotFoundError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"Алдаа: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
