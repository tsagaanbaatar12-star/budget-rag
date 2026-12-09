from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from .answer import answer_question
from .config import INDEX_PATH, Settings
from .db import connect
from .ingestion import ingest_all


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="budget-rag", description="Соёлын салбарын төсвийн эх сурвалжтай хайлт")
    sub = parser.add_subparsers(dest="command", required=True)
    ingest = sub.add_parser("ingest", help="бэлэн корпус ба бүтэцтэй хүснэгтүүдийг локал SQLite-д индексжүүлэх")
    ingest.add_argument("--limit", type=int, help="туршилтаар зөвхөн эхний N баримтын хэсгийг индексжүүлэх")
    ingest.add_argument("--index", type=Path, default=INDEX_PATH)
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
    anomalies.add_argument("--index", type=Path, default=INDEX_PATH)
    collect = sub.add_parser("collect", help="Шилэн данснаас 5 саяас дээш зарлагын гүйлгээ татах (кэштэй, 1 хүсэлт/сек)")
    collect.add_argument("--org", type=int, default=4076, help="Шилэн дансны байгууллагын дугаар")
    collect.add_argument("--years", type=int, nargs="+", default=[2023, 2024, 2025, 2026])
    return parser


def _collect(org_id: int, years: list[int]) -> None:
    from .config import DATA_ROOT
    from .shilendans import Client, collect, write_csv

    out_dir = DATA_ROOT / "shilendans_raw"
    client = Client(cache_dir=out_dir / "cache")
    print(f"Байгууллага {org_id}, он: {years}. Хүсэлт бүрийн хооронд 1 сек хүлээнэ; кэштэй.")
    records, problems = collect(client, org_id, years)
    path = out_dir / f"transactions_{org_id}.csv"
    write_csv(records, path)
    (out_dir / f"collect_problems_{org_id}.txt").write_text("\n".join(problems), encoding="utf-8")
    print(f"\n{len(records)} гүйлгээ -> {path}")
    print(f"Шинэ хүсэлт: {client.requests_made}; анхааруулга: {len(problems)}")


def _print_review(connection: sqlite3.Connection, top: int) -> None:
    from .anomaly import review_list  # imported here: ML libraries load only when needed

    print("НЯГТЛАХ ГҮЙЛГЭЭНҮҮД — Isolation Forest-ын оноогоор эрэмбэлэв.")
    print("Анхаар: энэ жагсаалт бусдаас ЯЛГААТАЙ гүйлгээг харуулна; зөрчил гэсэн үг БИШ.\n")
    for _, row in review_list(connection, top=top).iterrows():
        print(
            f"#{row['if_rank']} (LOF эрэмбэ #{row['lof_rank']}) {row['transaction_date']} — "
            f"{row['amount_mnt']:,.2f} ₮ — {row['recipient_display']}"
        )
        print(f"   Утга: {row['description_display']}")
        for reason in row["reasons"]:
            print(f"   • {reason}")
        print(f"   Эх сурвалж: {row['source_url']} (CSV мөр {row['csv_row']})\n")


def _print_evaluation(connection: sqlite3.Connection, runs: int) -> None:
    from .anomaly import INJECTION_TYPES, evaluate

    result = evaluate(connection, runs=runs)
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


def _ask(connection: sqlite3.Connection, settings: Settings, question: str, verbose: bool) -> None:
    answer, route = answer_question(connection, settings, question, verbose=verbose)
    print(f"[{route.kind.upper()}] {route.reason}\n")
    print(answer)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        settings = Settings.load()
        if args.command == "collect":
            _collect(args.org, args.years)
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
        connection = connect(args.index)
        try:
            if args.command == "ask":
                _ask(connection, settings, args.question, args.verbose)
                return 0
            if args.command == "anomalies":
                if args.evaluate:
                    _print_evaluation(connection, args.runs)
                else:
                    _print_review(connection, args.top)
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
